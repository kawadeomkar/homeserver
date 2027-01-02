"""What just contracts asks each machine, and how it asks: a fixed list of reads, each one the roles make too.

READS is the whole list. A caller names a system and gives its connection, never a read, so nothing here can be asked to
write: the NAS's calls are its query, config and status methods, the Proxmox host's commands are ``pvesh get`` and the
guest agent's three reads, the router's are GETs, the tailnet's two GETs with a token that may only read the policy, and
the nodes' ``talosctl get`` of three resources that hold no key. tests/policy/test_contracts.py holds the list to that.

shapes() makes a system's reads and gives each answer's shape (contract_shape), and nothing of the answer. The machines
and their fakes are read by this same code: contract_read runs it against a machine, tests/integration/contract_fakes.py
against a fake.
"""

import json
import re
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from ansible.module_utils.contract_shape import differences, merged, shape, shared
from ansible.module_utils.opnsense_api import OPNsenseAuthError, OPNsenseClient, OPNsenseError
from ansible.module_utils.truenas_api import TrueNASCallError, TrueNASClient, TrueNASError

try:
    import yaml
except ImportError:  # the Proxmox host, whose reads are JSON alone
    yaml = None

POOL_STATES = ["ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "UNAVAIL", "REMOVED"]
SERVICE_STATES = ["RUNNING", "STOPPED"]
OPNSENSE_SERVICE = {"status": ["running", "stopped", "disabled", "unknown"]}
SMB_LOGINS = [["local", "=", True], ["builtin", "=", False], ["smb", "=", True]]
USER_FIELDS = ["id", "uid", "username", "builtin", "immutable", "full_name", "smb", "shell", "home", "locked"]
FLAT = {"extra": {"flat": True}}


def read(name, by, ask=None, **more):
    """One read: its name in the report, the roles whose code depends on the answer, what is asked (the name itself,
    unless it needs arguments), and what its answer's shape needs said: maps (the paths of mappings whose keys are
    data), optional (paths a machine may leave out), nullable (paths it may answer with null) and enums ({path: the
    values the roles know})."""
    return {"name": name, "by": by, "ask": name if ask is None else ask, **more}


READS = {
    # TrueNAS's JSON-RPC methods with their parameters.
    "nas": [
        read("system.version", ["truenas", "status"], ["system.version"]),
        read("system.ready", ["truenas"], ["system.ready"]),
        read("system.info", ["truenas", "status"], ["system.info"]),
        read("network.configuration.config", ["truenas"], ["network.configuration.config"]),
        read("interface.query", ["truenas", "status"], ["interface.query"]),
        read("interface.websocket_interface", ["truenas"], ["interface.websocket_interface"]),
        read("interface.has_pending_changes", ["truenas"], ["interface.has_pending_changes"]),
        # The seconds left for a network change's check-in, and null when none waits.
        read("interface.checkin_waiting", ["truenas"], ["interface.checkin_waiting"], nullable=["$"]),
        read(
            "pool.query",
            ["truenas", "status"],
            ["pool.query"],
            enums={"[].status": POOL_STATES, "[].topology.data[].status": POOL_STATES},
        ),
        read(
            "pool.dataset.query",
            ["truenas", "status"],
            ["pool.dataset.query", [], FLAT],
            maps=["[].user_properties"],
        ),
        read("pool.scrub.query", ["truenas", "status"], ["pool.scrub.query"]),
        read("pool.snapshottask.query", ["truenas", "status"], ["pool.snapshottask.query"]),
        read("systemdataset.config", ["truenas"], ["systemdataset.config"]),
        read("disk.details", ["truenas", "status"], ["disk.details", {"type": "BOTH"}]),
        read("disk.temperatures", ["status"], ["disk.temperatures", [], True], maps=["$"]),
        read(
            "alert.list",
            ["status"],
            ["alert.list"],
            enums={"[].level": ["INFO", "NOTICE", "WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY"]},
        ),
        read("service.query", ["truenas", "status"], ["service.query"], enums={"[].state": SERVICE_STATES}),
        read("system.general.config", ["truenas"], ["system.general.config"]),
        read("system.ntpserver.query", ["truenas"], ["system.ntpserver.query"]),
        read("mail.config", ["truenas"], ["mail.config"]),
        read("alertservice.query", ["truenas"], ["alertservice.query"], maps=["[].attributes"]),
        read("nfs.config", ["truenas"], ["nfs.config"]),
        read("sharing.nfs.query", ["truenas"], ["sharing.nfs.query"]),
        read("nfs.get_nfs3_clients", ["status"], ["nfs.get_nfs3_clients"]),
        read(
            "nfs.get_nfs4_clients",
            ["status"],
            ["nfs.get_nfs4_clients", [], {"select": ["info.address", "info.status"]}],
        ),
        read("smb.config", ["truenas"], ["smb.config"]),
        read("sharing.smb.query", ["truenas", "status"], ["sharing.smb.query"], maps=["[].options"]),
        read("user.query", ["truenas"], ["user.query", SMB_LOGINS, {"select": USER_FIELDS}]),
        read("auth.me", ["truenas"], ["auth.me"], maps=["attributes"]),
    ],
    # Commands on the Proxmox host. {node} is its name, {vmid} each VM on it, {running} each one that runs, and
    # {storage} each storage it has active.
    "proxmox": [
        # An authenticator app's entry has a description, a switched-off one says so, and a user locked out of its
        # factors has until when.
        read(
            "/access/tfa",
            ["status"],
            optional=["[].entries[].description", "[].entries[].enable", "[].tfa-locked-until", "[].totp-locked"],
        ),
        read("/storage", ["proxmox_storage", "proxmox_backup", "proxmox_vm"]),
        read(
            "/cluster/resources", ["status"], enums={"[].status": ["running", "stopped", "online", "available", "ok"]}
        ),
        read("/cluster/backup", ["proxmox_backup", "status"]),
        read("/nodes/{node}/config", ["proxmox_storage"]),
        read("/nodes/{node}/status", ["proxmox_vm", "status"]),
        read("/nodes/{node}/rrddata", ["status"], options=["--timeframe", "day", "--cf", "AVERAGE"]),
        read("/nodes/{node}/storage", ["proxmox_storage", "proxmox_vm"]),
        read("/nodes/{node}/storage/{storage}/content", ["proxmox_vm", "status"]),
        read("/nodes/{node}/tasks", ["status"], options=["--typefilter", "vzdump", "--source", "all", "--limit", "10"]),
        read("/nodes/{node}/qemu", ["proxmox_vm"], enums={"[].status": ["running", "stopped"]}),
        read("/nodes/{node}/lxc", ["proxmox_vm"]),
        read("/nodes/{node}/qemu/{vmid}/config", ["proxmox_vm"]),
        # A setting's entry says pending only while a change to it waits, and none may wait on any VM.
        read("/nodes/{node}/qemu/{vmid}/pending", ["proxmox_vm", "status"], optional=["[].pending"]),
        read("/nodes/{node}/qemu/{vmid}/rrddata", ["status"], options=["--timeframe", "day", "--cf", "AVERAGE"]),
        read("guest agent get-osinfo", ["status"], agent="get-osinfo"),
        read("guest agent get-fsinfo", ["status"], agent="get-fsinfo"),
        read("guest agent network-get-interfaces", ["haos_onboard", "status"], agent="network-get-interfaces"),
    ],
    # The router's API paths, each a GET.
    "router": [
        read("/api/core/firmware/info", ["opnsense", "status"]),
        read("/api/core/firmware/running", ["opnsense"]),
        read("/api/core/backup/backups/this", ["opnsense", "status"]),
        read("/api/diagnostics/system/system_time", ["status"]),
        read("/api/diagnostics/system/system_resources", ["status"]),
        read("/api/diagnostics/system/system_disk", ["status"]),
        read("/api/unbound/service/status", ["opnsense", "status"], enums=OPNSENSE_SERVICE),
        read("/api/unbound/settings/search_host_override", ["opnsense"]),
        read("/api/unbound/settings/search_forward", ["opnsense"]),
        read("/api/dnsmasq/service/status", ["opnsense", "status"], enums=OPNSENSE_SERVICE),
        read("/api/dnsmasq/settings/get", ["opnsense"]),
        read("/api/dnsmasq/settings/search_host", ["opnsense"]),
        read("/api/dnsmasq/settings/search_range", ["opnsense"]),
        read("/api/dnsmasq/leases/search", ["opnsense", "status"], maps=["interfaces"]),
        read("/api/firewall/source_nat/get", ["opnsense"]),
    ],
    # Tailscale's API paths, each a GET with a policy_file:read token. The policy is the user's own, so any part of it
    # may be absent.
    "tailnet": [
        read(
            "/tailnet/-/acl",
            ["tailscale_policy"],
            maps=[
                "groups",
                "hosts",
                "tagOwners",
                "ipsets",
                "postures",
                "autoApprovers.routes",
                "autoApprovers.services",
            ],
            optional=["*"],
        ),
        read("/tailnet/-/settings", ["tailscale_policy"], optional=["aclsExternalLink"]),
    ],
    # The nodes' resources, by talosctl get, each node asked by itself.
    "cluster": [
        read("extensions", ["talos"]),
        read(
            "unattendedinstallstatuses",
            ["talos"],
            enums={
                "[].spec.phase": ["pending", "installing", "waiting-for-reboot", "rebooting", "installed", "failed"]
            },
            optional=["[].spec.phase", "[].spec.error"],
        ),
        read(
            "volumestatus",
            ["talos"],
            enums={
                "[].spec.phase": [
                    "waiting",
                    "located",
                    "provisioned",
                    "prepared",
                    "ready",
                    "failed",
                    "missing",
                    "closed",
                ]
            },
        ),
    ],
}

NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
STORAGE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")


class Unread(Exception):
    """A read with no answer, and why in words that never quote the machine's: its messages may hold anything."""


def _run(argv, given):
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=given.get("timeout", 30),
            env=given.get("env"),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Unread("timed out") from None
    except OSError:
        raise Unread(f"{argv[0]} could not be run") from None
    if done.returncode != 0:
        raise Unread(f"{argv[0]} exited {done.returncode}")
    return done.stdout


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        raise Unread("the answer is not JSON") from None


def _nas(given, reads):
    """Each read's answers over one login, on the first of the addresses that answers."""
    client, why = None, "no address given"
    for host in given["hosts"]:
        try:
            client = TrueNASClient(
                host,
                given["key"],
                port=given["port"],
                validate_certs=given["validate_certs"],
                cert_sha256=given["cert_sha256"],
                timeout=given.get("timeout", 30),
                connect_wait=0,
            )
            break
        except TrueNASError as error:
            why = f"no login ({type(error).__name__})"
    if client is None:
        raise Unread(why)

    def answers(one):
        try:
            return [client.call(*one["ask"])]
        except TrueNASCallError:
            raise Unread("the NAS refused the call") from None
        except TrueNASError as error:
            raise Unread(f"no answer ({type(error).__name__})") from None

    with client:
        return {one["name"]: _attempt(answers, one) for one in reads}


def _proxmox(given, reads):
    """Each read's answers, a VM's and a storage's from every one of them, four commands at a time."""

    def pvesh(path, *options):
        return _json(_run(["pvesh", "get", path, *options, "--output-format", "json"], given))

    node = _run(["hostname", "-s"], given).strip()
    if not NODE.fullmatch(node):
        raise Unread("the host's name is not a node's")
    vms = [vm for vm in pvesh(f"/nodes/{node}/qemu") if str(vm.get("vmid", "")).isdigit()]
    running = [str(vm["vmid"]) for vm in vms if vm.get("status") == "running"]
    storages = [
        entry["storage"]
        for entry in pvesh(f"/nodes/{node}/storage")
        if entry.get("active") and STORAGE.fullmatch(str(entry.get("storage", "")))
    ]
    each = {"{vmid}": [str(vm["vmid"]) for vm in vms], "{storage}": storages}

    def answers(one):
        if "agent" in one:
            # Not every VM runs a guest agent, and one that boots does not answer yet.
            found = []
            for vmid in running:
                try:
                    found.append(_json(_run(["qm", "guest", "cmd", vmid, one["agent"]], given)))
                except Unread:
                    continue
            if running and not found:
                raise Unread("no VM's guest agent answered")
            return found
        path = one["ask"].replace("{node}", node)
        marker = next((marker for marker in each if marker in path), None)
        paths = [path.replace(marker, name) for name in each[marker]] if marker else [path]
        return [pvesh(target, *one.get("options", [])) for target in paths]

    with ThreadPoolExecutor(max_workers=4) as pool:
        found = pool.map(lambda one: _attempt(answers, one), reads)
        return {one["name"]: shaped for one, shaped in zip(reads, found, strict=True)}


def _router(given, reads):
    try:
        client = OPNsenseClient(
            (given["hosts"] or [""])[0],
            given["key"],
            given["secret"],
            port=given["port"],
            validate_certs=given["validate_certs"],
            cert_sha256=given["cert_sha256"],
            timeout=given.get("timeout", 30),
        )
    except OPNsenseError as error:
        raise Unread(f"no connection ({type(error).__name__})") from None

    def answers(one):
        try:
            return [client.get(one["ask"])]
        except OPNsenseAuthError:
            raise Unread("the key was refused, or lacks this page's privilege") from None
        except OPNsenseError as error:
            raise Unread(f"no answer ({type(error).__name__})") from None

    return {one["name"]: _attempt(answers, one) for one in reads}


def _tailnet(given, reads):
    context = ssl.create_default_context(cafile=given.get("ca") or None)
    context.minimum_version = ssl.TLSVersion.TLSv1_2

    def ask(request):
        if urllib.parse.urlsplit(request.full_url).scheme != "https":
            raise Unread("the API's address is not https")
        try:
            with urllib.request.urlopen(request, timeout=given.get("timeout", 30), context=context) as answer:
                return _json(answer.read().decode(errors="replace"))
        except urllib.error.HTTPError as error:
            raise Unread(f"HTTP {error.code}") from None
        except OSError as error:
            raise Unread(f"no answer ({type(error).__name__})") from None

    form = {
        "client_id": given["key"],
        "client_secret": given["secret"],
        "grant_type": "client_credentials",
        "scope": "policy_file:read",
    }
    granted = ask(urllib.request.Request(given["url"] + "/oauth/token", data=urllib.parse.urlencode(form).encode()))
    token = granted.get("access_token") if isinstance(granted, dict) else None
    if not isinstance(token, str):
        raise Unread("no token in the answer")

    def answers(one):
        request = urllib.request.Request(given["url"] + one["ask"], headers={"Accept": "application/json"})
        # Unredirected: urllib copies a request's other headers onto a redirect, to any scheme and any host.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        return [ask(request)]

    return {one["name"]: _attempt(answers, one) for one in reads}


def _cluster(given, reads):
    def answers(one):
        found = []
        for node in given["nodes"]:
            argv = ["talosctl", "--talosconfig", given["talosconfig"], "-e", node, "-n", node, "get", one["ask"]]
            try:
                found.append([doc for doc in yaml.safe_load_all(_run([*argv, "-o", "yaml"], given)) if doc])
            except yaml.YAMLError:
                raise Unread("the answer is not YAML") from None
        return found

    return {one["name"]: _attempt(answers, one) for one in reads}


def _attempt(answers, one):
    """One read's shape, or why it has none."""
    try:
        found = answers(one)
    except Unread as error:
        return {"unread": str(error)}
    return {"shape": merged([shape(answer, one.get("maps", ()), one.get("enums")) for answer in found])}


SYSTEMS = {"nas": _nas, "proxmox": _proxmox, "router": _router, "tailnet": _tailnet, "cluster": _cluster}


def compare(system, fakes, machine):
    """[{name, by, differences} or {name, by, unread}] for every read of a system, in the list's order: the
    fake's shapes against the machine's (contract_shape.differences). A read whose two answers share no path to
    compare also carries `nothing`, which side had nothing to show, so that it is never counted as the same."""
    out = []
    for one in READS[system]:
        fake, real = fakes.get(one["name"], {}), machine.get(one["name"], {})
        found = {"name": one["name"], "by": one["by"]}
        if "shape" not in fake:
            found["unread"] = f"the fake gave no answer: {fake.get('unread', 'not asked')}"
        elif "shape" not in real:
            found["unread"] = real.get("unread", "not asked")
        else:
            found["differences"] = differences(
                fake["shape"], real["shape"], one.get("optional", ()), one.get("nullable", ())
            )
            if not found["differences"] and not shared(fake["shape"], real["shape"]):
                empty = not shared(fake["shape"], fake["shape"])
                found["nothing"] = "the fake answers nothing" if empty else "the machine answered nothing"
        out.append(found)
    return out


def shapes(system, given):
    """{read: {"shape": ...} or {"unread": why}} for every read of a system; a system that cannot be reached at all
    leaves each one unread with the one reason."""
    try:
        return SYSTEMS[system](given, READS[system])
    except Unread as error:
        return {one["name"]: {"unread": str(error)} for one in READS[system]}
