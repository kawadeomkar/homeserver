"""What just status reports, worked out from what roles/status read, and the report as text.

The role's tasks read each host through status_read and pass the results here: status_proxmox for the Proxmox host (with
status_backup_failed_runs naming the failed backup runs whose logs are read next), status_cluster for the cluster (with
status_credentials for its credentials' expiry, read under no_log), status_nas for what truenas_info read of the NAS
with its status option, beside the Macs the configuration backs up to it; the Proxmox host's Tailscale comes as
roles/proxmox_tailscale's status entry point recorded it, and the report adds what this machine's own Tailscale says of
the tailnet's split DNS. The report play asks the apps' addresses (status_probe_targets, then the module status_probe),
passes what every host found and what the probes saw to status_report, then the report to status_text. Everything here
is pure: it runs on the controller, never connects anywhere, and is unit-tested in tests/unit/test_status_filters.py,
with the shapes captured from Proxmox VE 9.2 hosts and from the cluster on one, the NAS's as TrueNAS 25.10's API
reference documents them (and seen since on a real NAS), and Tailscale's from 1.104.2 on a Proxmox host and 1.102.4 on
a Mac.

The report is a mapping that just status --json prints as it is: every source's findings, the attention list
(problems, things to do, and sources that could not be read, each with the command that deals with it), and the exit
code just status returns: 2 when a source could not be read, else 1 when there is a problem, else 0. The commands it
suggests are configuration (status_commands), so the role names none of this repo's recipes itself. Which sources
each section is worked out from is section_sources, so a host reads only what the sections shown need
(status_host_reads), and a source no section shown needs is never missed.
"""

import base64
import html
import importlib.util
import ipaddress
import json
import math
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

try:
    from cryptography import x509
except ImportError:  # pragma: no cover - ansible-core installs it
    x509 = None


def _sibling(stem):
    """filter_plugins/<stem>.py at the repository's top, loaded by path once as homeserver_<stem>: a filter plugin
    is no module another can import."""
    name = f"homeserver_{stem}"
    if name not in sys.modules:
        path = Path(__file__).resolve().parents[3] / "filter_plugins" / f"{stem}.py"
        spec = importlib.util.spec_from_file_location(name, path)
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


# Lines, the palette, bars and lists, as every report and live output draws them.
screen = _sibling("screen")
Line, and_list = screen.Line, screen.and_list

GIB = 2**30
DAY = 24 * 3600
# Storage types proxmox_vm budgets (the disks' provisioned sizes never above the storage's size), and those whose size
# the host's own files share, which keep proxmox_vm_host_headroom_gib out of the budget: as in roles/proxmox_vm.
BUDGETED_TYPES = ("lvmthin", "zfspool", "dir", "btrfs")
HOST_SHARED_TYPES = ("zfspool", "dir", "btrfs")
GUEST_CONTENT = ("images", "rootdir")
SHORT_TYPES = {"lvmthin": "thin", "zfspool": "zfs"}
# Filesystems a guest agent lists that say nothing about space: read-only images, and the tiny ones.
IMAGE_FILESYSTEMS = ("erofs", "squashfs", "iso9660")
SMALL_FILESYSTEM = GIB
# A storage this full is a thing to do, and this full a problem.
STORAGE_TODO, STORAGE_PROBLEM = 0.8, 0.9
# The sections just status knows, in the order it shows them.
TYPES = ("admin", "vms", "nas", "router", "storage", "cluster", "apps", "tailscale", "backups")
# A guest's interfaces that are never the address it is reached at: loopback, container bridges, tunnels.
INNER_INTERFACES = ("lo", "docker", "hassio", "veth", "br-", "cni", "flannel", "tailscale", "virbr")


# ---------------------------------------------------------------------------------------------- reading ---


def _out(results, name):
    """(text, why) for one status_read result: the output when the command worked, else None and the reason."""
    result = (results or {}).get(name)
    if result is None:
        return None, "not read"
    if result.get("error"):
        return None, result["error"]
    if result.get("rc") != 0:
        lines = (result.get("stderr") or result.get("stdout") or "").strip().splitlines()
        return None, (lines[-1] if lines else f"exit status {result.get('rc')}")
    return result.get("stdout") or "", ""


def _json(results, name):
    """(data, why) for one result whose output is JSON."""
    text, why = _out(results, name)
    if text is None:
        return None, why
    try:
        return json.loads(text), ""
    except ValueError:
        return None, "not JSON"


def _agent(data):
    """A guest agent's answer, which qm guest cmd prints bare and pvesh wraps in result."""
    if isinstance(data, dict) and "result" in data:
        return data["result"]
    return data


def cpu_buckets(points, buckets=12):
    """The CPU use of the last day in `buckets` equal spans, each its points' average, None where none has data.
    Proxmox's day history has a point a minute; the first ones of a VM started since carry only the time."""
    timed = [p for p in points or [] if isinstance(p, dict) and isinstance(p.get("time"), int | float)]
    if not timed:
        return []
    end = max(p["time"] for p in timed)
    span = DAY / buckets
    sums, counts = [0.0] * buckets, [0] * buckets
    for p in timed:
        if not isinstance(p.get("cpu"), int | float) or p["time"] <= end - DAY:
            continue
        i = min(buckets - 1, int((p["time"] - (end - DAY)) // span))
        sums[i] += p["cpu"]
        counts[i] += 1
    return [round(s / c, 4) if c else None for s, c in zip(sums, counts, strict=True)]


def filesystems(found):
    """A guest agent's filesystems worth showing, each {mount, used, total}: no read-only image, none under 1 GiB."""
    out = []
    for fs in found or []:
        total, used = fs.get("total-bytes"), fs.get("used-bytes")
        if not isinstance(total, int) or not isinstance(used, int) or total < SMALL_FILESYSTEM:
            continue
        if fs.get("type") in IMAGE_FILESYSTEMS:
            continue
        out.append({"mount": fs.get("mountpoint", "?"), "used": used, "total": total})
    return sorted(out, key=lambda f: f["mount"])


def os_name(found):
    """A guest agent's OS name and version, when it says them (Talos's says neither)."""
    if not isinstance(found, dict):
        return ""
    return str(found.get("pretty-name") or "")


def guest_address(interfaces):
    """The IPv4 address a guest agent reports on the guest's own network, past its container bridges."""
    for interface in interfaces or []:
        if not isinstance(interface, dict) or str(interface.get("name") or "").startswith(INNER_INTERFACES):
            continue
        for address in interface.get("ip-addresses") or []:
            ip = str(address.get("ip-address") or "")
            if address.get("ip-address-type") == "ipv4" and not ip.startswith(("127.", "169.254.")):
                return ip
    return ""


def pending_keys(entries):
    """The settings that wait for the VM's next start, from .../pending."""
    return sorted(e["key"] for e in entries or [] if isinstance(e, dict) and ("pending" in e or "delete" in e))


INST = re.compile(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+)")


def upgrades(text):
    """What apt-get -s dist-upgrade would upgrade or install, each {package, old, new}; old is "" for a new one."""
    out = []
    for line in (text or "").splitlines():
        found = INST.match(line)
        if found:
            out.append({"package": found.group(1), "old": found.group(2) or "", "new": found.group(3)})
    return out


def upgrades_kept(text):
    """The upgrade simulation's kept answer, {key, stdout}, from the file that keeps it; {} for none, or for one that is
    not that shape (a file cut short, or from an older run), which then simply simulates again."""
    try:
        kept = json.loads(text) if text else {}
    except ValueError:
        return {}
    if isinstance(kept, dict) and isinstance(kept.get("key"), str) and isinstance(kept.get("stdout"), str):
        return {"key": kept["key"], "stdout": kept["stdout"]}
    return {}


def upgrades_to_keep(result):
    """What to keep of the simulation's result: its answer and key when it ran afresh and worked; {} when it came from
    the kept answer already, failed, or was keyed by nothing."""
    result = result if isinstance(result, dict) else {}
    if result.get("rc") != 0 or result.get("kept") or not result.get("key"):
        return {}
    return {"key": result["key"], "stdout": result.get("stdout") or ""}


# What the Proxmox API token must hold for the host's lists, by the path Proxmox checks each on ({node}, the node's
# name). Without them /cluster/resources still answers, but leaves out what the token may not see: a VM without
# VM.Audit, a storage without Datastore.Audit, the node's figures without Sys.Audit (PVE/API2/Cluster.pm), which would
# read as a host with nothing on it. The guest agent's reads need VM.GuestAgent.Audit as well.
TOKEN_PRIVILEGES = (
    ("/", "Sys.Audit"),
    ("/nodes/{node}", "Sys.Audit"),
    ("/vms", "VM.Audit"),
    ("/storage", "Datastore.Audit"),
)
AGENT_PRIVILEGE = ("/vms", "VM.GuestAgent.Audit")


def missing_privileges(permissions, node, needed=TOKEN_PRIVILEGES):
    """Which of `needed` the token lacks, each "<privilege> on <path>", from /access/permissions as the token read it:
    {path: {privilege: 1}}, each listed path's effective privileges, a path not listed taking its nearest listed
    parent's, as Proxmox's ACLs propagate."""
    permissions = permissions if isinstance(permissions, dict) else {}

    def held(path):
        while path not in permissions and path != "/":
            path = path.rsplit("/", 1)[0] or "/"
        return {name for name, on in (permissions.get(path) or {}).items() if on}

    lacking = []
    for path, privilege in needed:
        path = path.format(node=node)
        if privilege not in held(path):
            lacking.append(f"{privilege} on {path}")
    return lacking


def token_problem(results, node):
    """What the Proxmox API token could not read, beyond the host's lists: the guest agent's privilege when its reads
    were made, and every read refused it (each status_read result's `token`); "" when it read all it was asked."""
    asked_agent = any(name.startswith(("fsinfo-", "osinfo-", "network-")) for name in results)
    permissions, _ = _json(results, "permissions")
    lacking = missing_privileges(permissions, node, [AGENT_PRIVILEGE]) if asked_agent and permissions else []
    refused = sorted(name for name, result in results.items() if isinstance(result, dict) and result.get("token"))
    parts = [f"it lacks {', '.join(lacking)}"] if lacking else []
    if refused:
        parts.append(f"Proxmox refused it {len(refused)} read{'s' if len(refused) != 1 else ''} ({', '.join(refused)})")
    return f"the Proxmox API token may not read everything: {'; '.join(parts)}" if parts else ""


def running_vms(results, node=""):
    """The VMIDs of the VMs running on `node`, as status_read read them: whose day's history to read, this setup's and
    every other. From the listing of qemu-server's run directory (`running`), a <vmid>.pid for each VM running on this
    node, when it was read, else from /cluster/resources; none when neither was. A pid file a VM that died left
    behind only adds a history read the report never uses."""
    listing, _ = _out(results, "running")
    if listing is not None:
        # A VMID as Proxmox allows it (100 up, nine digits at most) and status_read's read list takes: a stray file
        # named otherwise must not put a read off that list, which would refuse the whole pass.
        return sorted({int(name[:-4]) for name in listing.split() if re.fullmatch(r"[1-9][0-9]{2,8}\.pid", name)})
    resources, _ = _json(results, "resources")
    return sorted(
        int(r["vmid"])
        for r in resources or []
        if isinstance(r, dict)
        and r.get("type") == "qemu"
        and "vmid" in r
        and r.get("status") == "running"
        and not r.get("template")
        and (not node or r.get("node") == node)
    )


def _other_vm(entry, results):
    """A VM this setup does not make, as Proxmox sees it: a template only by its name, a running VM with its use, its
    day's history and its boot disk's size (Proxmox reports no VM's disk use: disk is 0 even with a guest agent, seen on
    a Proxmox VE 9.2 host), a stopped one by its state."""
    vmid = int(entry["vmid"])
    item = {
        "vmid": vmid,
        "name": entry.get("name") or "",
        "status": "template" if entry.get("template") else entry.get("status") or "unknown",
    }
    if item["status"] != "running":
        return item
    rrd, _ = _json(results, f"rrd-{vmid}")
    return item | {
        "uptime": int(entry.get("uptime") or 0),
        "cpu": float(entry.get("cpu") or 0),
        "cores": int(entry.get("maxcpu") or 0),
        "memory": {"used": int(entry.get("mem") or 0), "total": int(entry.get("maxmem") or 0)},
        "cpu_24h": cpu_buckets(rrd),
        "boot_disk": int(entry.get("maxdisk") or 0),
    }


def proxmox(found, vms, budget_storages=(), headroom_gib=0, reboot_file="", backup_jobs=()):
    """What the Proxmox host's reads say, as the report needs it.

    `found` is {unread, node, address, results}: why the host could not be read at all (else ""), the node's name, the
    address it was reached at, and
    status_read's results by name (running, permissions, resources, hostname, node, rrd-node, rrd-<vmid>,
    pending-<vmid>, fsinfo-<vmid>, osinfo-<vmid>, network-<vmid>, content-<storage>, updates, reboot, and for the
    backups backup-jobs, backup-tasks, backups-<storage>, schedule-<job> and log-<upid>). `vms` is this repo's VMs,
    each {vmid, name, made_by, start, guest_agent, node, app}: `node` the cluster node it is, `app` {name, url, port}
    the app it serves (its address from its guest agent when `url` is empty). Every other VM on the host, another
    project's or one made by hand, is shown as Proxmox sees it (others), with its day's history when it runs, and
    never judged. Storages in `budget_storages` show their disk budget. `backup_jobs` is the backup jobs this setup
    has, as roles/proxmox_backup takes them ({id, schedule, storage, vmid, enabled}), checked against the host's.
    """
    found = found or {}
    if found.get("unread"):
        return {"unread": found["unread"]}
    results = found.get("results") or {}
    errors = []
    resources, why = _json(results, "resources")
    if resources is None:
        # A token missing, refused or forbidden is the owner's to put right, which the report then says how: status_read
        # marks such a failure with `token`, never in words alone.
        failure = results.get("resources") or {}
        return {
            "unread": f"Proxmox's API, /cluster/resources: {why}",
            "token": bool(failure.get("token")),
            # Nothing answered: pveproxy is down or listens elsewhere, which the report then says how to check.
            "unanswered": bool(failure.get("unanswered")),
        }
    node = found.get("node") or ""
    # A token that may not see the VMs, the storages or the node's figures gets /cluster/resources without them: the
    # host is then unread, saying which privileges, rather than a host with nothing on it.
    permissions, _ = _json(results, "permissions")
    lacking = missing_privileges(permissions, node) if permissions is not None else []
    if lacking:
        return {"unread": f"the Proxmox API token lacks {', '.join(lacking)}", "token": True}
    status, why = _json(results, "node")
    if status is None:
        # A read that was not asked for, for a section not shown, is no error.
        if "node" in results:
            errors.append(f"the node's status: {why}")
        status = {}
    host_entry = next((r for r in resources if r.get("type") == "node" and r.get("node") == node), {})
    rrd, _ = _json(results, "rrd-node")
    version = str(status.get("pveversion") or "")
    host = {
        "uptime": int(host_entry.get("uptime") or status.get("uptime") or 0),
        "cpu": float(host_entry.get("cpu") or 0),
        "cores": int(host_entry.get("maxcpu") or 0),
        "memory": {"used": int(host_entry.get("mem") or 0), "total": int(host_entry.get("maxmem") or 0)},
        "root": {
            "used": int((status.get("rootfs") or {}).get("used") or host_entry.get("disk") or 0),
            "total": int((status.get("rootfs") or {}).get("total") or host_entry.get("maxdisk") or 0),
        },
        "cpu_24h": cpu_buckets(rrd),
    }

    guests = {int(r["vmid"]): r for r in resources if r.get("type") == "qemu" and "vmid" in r}
    ours = {int(vm["vmid"]) for vm in vms or []}
    out_vms = []
    for vm in vms or []:
        vmid = int(vm["vmid"])
        entry = guests.get(vmid)
        item = {
            "vmid": vmid,
            "name": (entry or {}).get("name") or vm.get("name") or "",
            "status": (entry or {}).get("status", "missing") if entry else "missing",
            "made_by": vm.get("made_by", ""),
            "start": vm.get("start", ""),
        }
        if vm.get("node"):
            item["node"] = vm["node"]
        if vm.get("app"):
            app = vm["app"]
            interfaces, _ = _json(results, f"network-{vmid}")
            address = guest_address(_agent(interfaces)) if entry else ""
            port = int(app.get("port") or 80)
            url = app.get("url") or (f"http://{address}{'' if port == 80 else f':{port}'}" if address else "")
            item["app"] = {"name": app.get("name") or item["name"], "url": url}
        if entry:
            rrd, _ = _json(results, f"rrd-{vmid}")
            pending, why = _json(results, f"pending-{vmid}")
            if pending is None and f"pending-{vmid}" in results:
                errors.append(f"VM {vmid}'s pending changes: {why}")
            item |= {
                "uptime": int(entry.get("uptime") or 0),
                "cpu": float(entry.get("cpu") or 0),
                "cores": int(entry.get("maxcpu") or 0),
                # Ballooning is off on every VM here, so this is the host's view of the guest's memory.
                "memory": {"used": int(entry.get("mem") or 0), "total": int(entry.get("maxmem") or 0), "view": "host"},
                "cpu_24h": cpu_buckets(rrd),
                "pending": pending_keys(pending),
                "filesystems": [],
                "os": "",
                "agent": "",
            }
            if vm.get("guest_agent"):
                fsinfo, why = _json(results, f"fsinfo-{vmid}")
                osinfo, _ = _json(results, f"osinfo-{vmid}")
                if fsinfo is None and f"fsinfo-{vmid}" in results and item["status"] == "running":
                    item["agent"] = why
                item["filesystems"] = filesystems(_agent(fsinfo))
                item["os"] = os_name(_agent(osinfo))
        out_vms.append(item)

    others = [
        _other_vm(entry, results)
        for vmid, entry in sorted(guests.items())
        if vmid not in ours and (not node or entry.get("node") == node)
    ]

    storages = []
    for entry in sorted(
        (r for r in resources if r.get("type") == "storage" and r.get("node") == node), key=lambda r: r["storage"]
    ):
        sid, kind = entry["storage"], entry.get("plugintype", "")
        item = {
            "id": sid,
            "type": kind,
            "status": entry.get("status", ""),
            "used": int(entry.get("disk") or 0),
            "total": int(entry.get("maxdisk") or 0),
            "budget": None,
        }
        holds_guests = any(c in str(entry.get("content", "")).split(",") for c in GUEST_CONTENT)
        if sid in budget_storages and kind in BUDGETED_TYPES and holds_guests:
            content, why = _json(results, f"content-{sid}")
            if content is None:
                if f"content-{sid}" in results:
                    errors.append(f"{sid}'s volumes: {why}")
            else:
                headroom = int(headroom_gib or 0) * GIB if kind in HOST_SHARED_TYPES else 0
                item["budget"] = {
                    "provisioned": sum(int(v.get("size") or 0) for v in content if v.get("content") in GUEST_CONTENT),
                    "limit": max(item["total"] - headroom, 0),
                }
        storages.append(item)

    text, why = _out(results, "updates")
    if text is None and "updates" in results:
        errors.append(f"the pending upgrades: {why}")
    # Without the listing of which VMs run, no other VM's day history was read.
    _, why = _out(results, "running")
    if "running" in results and why:
        errors.append(f"which VMs run: {why}")
    reboot = None
    if reboot_file:
        result = results.get("reboot") or {}
        reboot = result.get("rc") == 0 if result.get("rc") in (0, 1) else None
    backed_up = backups(results, out_vms, backup_jobs, errors)
    return {
        "unread": "",
        "node": node,
        "address": str(found.get("address") or ""),
        "version": version.split("/")[1] if version.count("/") >= 1 else version,
        "kernel": str((status.get("current-kernel") or {}).get("release") or ""),
        "host": host,
        "vms": out_vms,
        "others": others,
        "storages": storages,
        "upgrades": upgrades(text) if text is not None else None,
        "reboot": reboot,
        "reboot_file": reboot_file,
        "backups": backed_up,
        "errors": errors,
        "token_problem": token_problem(results, node),
    }


# ------------------------------------------------------------------------------------------------- backups ---

# A vzdump run's log: the VMs it was asked to back up, on its first line, and each that failed, with why.
VZDUMP_JOB = re.compile(r"starting new backup job: vzdump((?: \d+)+)")
VZDUMP_STARTED = re.compile(r"Starting Backup of VM \d+")
VZDUMP_FAILED = re.compile(r"ERROR: Backup of VM (\d+) failed - (.+)")
TASK_ERROR = re.compile(r"TASK ERROR: (.+)")
# A backup run's id as status_read reads its log, and how many of the newest failed runs' logs are read.
UPID = re.compile(
    r"UPID:[A-Za-z0-9][A-Za-z0-9.-]*:[0-9A-F]{8,}:[0-9A-F]{8,}:[0-9A-F]{8,}:vzdump:[0-9]*:[A-Za-z0-9@._!-]+:"
)
FAILED_RUNS_READ = 3
KEEP_KINDS = ("last", "hourly", "daily", "weekly", "monthly", "yearly")


def _vmids(text):
    return sorted({int(v) for v in re.split(r"[,\s]+", str(text or "")) if v.isdigit()})


def _keep(prune):
    """A job's retention as {kind: count}, from pvesh's object or its text (keep-daily=7,keep-weekly=4)."""
    if isinstance(prune, str):
        prune = dict(item.split("=", 1) for item in prune.split(",") if "=" in item)
    out = {}
    for key, value in (prune or {}).items():
        kind = str(key).strip().removeprefix("keep-")
        if kind in (*KEEP_KINDS, "all") and str(value).strip().isdigit():
            out[kind] = int(value)
    return out


def _running(task):
    return not task.get("endtime") or str(task.get("status") or "RUNNING") == "RUNNING"


def _failed(task):
    """A run that finished with an error; one with warnings made its backups."""
    status = str(task.get("status") or "")
    return not _running(task) and status != "OK" and not status.startswith("WARNINGS")


def backup_failed_runs(results):
    """The ids of the newest backup runs that failed, at most FAILED_RUNS_READ: their logs say which VMs failed and
    why, and are read next."""
    tasks, _ = _json(results, "backup-tasks")
    runs = sorted((t for t in tasks or [] if isinstance(t, dict)), key=lambda t: -int(t.get("starttime") or 0))
    return [t["upid"] for t in runs if _failed(t) and UPID.fullmatch(str(t.get("upid") or ""))][:FAILED_RUNS_READ]


def _run_failures(task, log, vmids):
    """{vmid: why} for one failed run: the VMs its log says failed, or every VM it was to back up when it failed
    before any (a storage that could not be activated), with the run's own error. `vmids` are those of the jobs."""
    lines = [str(entry.get("t", "")) for entry in log or [] if isinstance(entry, dict)]
    failed = {}
    for line in lines:
        match = VZDUMP_FAILED.search(line)
        if match:
            failed[int(match.group(1))] = match.group(2).strip()
    if failed or any(VZDUMP_STARTED.search(line) for line in lines):
        return failed
    asked = next((VZDUMP_JOB.search(line) for line in lines if VZDUMP_JOB.search(line)), None)
    if asked:
        vmids = _vmids(asked.group(1))
    elif str(task.get("id") or "").isdigit():
        vmids = [int(task["id"])]
    why = next((m.group(1) for m in map(TASK_ERROR.search, reversed(lines)) if m), "") or str(task.get("status"))
    return {vmid: why for vmid in vmids}


def backups(results, vms, jobs, errors):
    """The backups of this repo's VMs: each of `jobs` (this setup's) against the host's, each VM's newest backup on its
    job's storage, and the latest failure a run's log names for it. None when the backups were not asked for. Read
    errors are added to `errors`."""
    if "backup-jobs" not in results:
        return None
    wanted = [j for j in jobs or [] if isinstance(j, dict) and j.get("id")]
    live, why = _json(results, "backup-jobs")
    if live is None:
        errors.append(f"the backup jobs: {why}")
        live = None
    hosted = {j.get("id"): j for j in live or [] if isinstance(j, dict) and j.get("type", "vzdump") == "vzdump"}
    ours = [int(vm["vmid"]) for vm in vms or []]

    def covered(job):
        if job.get("all"):
            return sorted(set(ours) - set(_vmids(job.get("exclude"))))
        return _vmids(job.get("vmid"))

    out_jobs = []
    for job in wanted:
        host = hosted.get(job["id"])
        events, _ = _json(results, f"schedule-{job['id']}")
        times = [int(e["timestamp"]) for e in events or [] if isinstance(e, dict) and "timestamp" in e]
        out_jobs.append(
            {
                "id": job["id"],
                "on_host": None if live is None else host is not None,
                "enabled": bool(int((host or {}).get("enabled", 1) or 0)) if host else False,
                "schedule": str((host or {}).get("schedule") or job.get("schedule") or ""),
                "storage": str((host or {}).get("storage") or ""),
                "wanted_storage": str(job.get("storage") or ""),
                "keep": _keep((host or {}).get("prune-backups")),
                "next_run": int(host["next-run"]) if host and host.get("next-run") else None,
                "period": times[1] - times[0] if len(times) >= 2 and times[1] > times[0] else None,
                "vmids": covered(host) if host else [],
                "wanted_vmids": sorted({int(v) for v in job.get("vmid") or []}),
            }
        )

    archives, read = {}, set()
    for storage in sorted({j["wanted_storage"] for j in out_jobs if j["wanted_storage"]}):
        content, why = _json(results, f"backups-{storage}")
        if content is None:
            if f"backups-{storage}" in results:
                errors.append(f"the backups on {storage}: {why}")
            continue
        read.add(storage)
        for volume in content:
            if isinstance(volume, dict) and volume.get("content") == "backup" and str(volume.get("vmid", "")).isdigit():
                archives.setdefault((storage, int(volume["vmid"])), []).append(volume)

    tasks, why = _json(results, "backup-tasks")
    if tasks is None and "backup-tasks" in results:
        errors.append(f"the backup runs: {why}")
    tasks = [t for t in tasks or [] if isinstance(t, dict)]
    running = [int(t.get("starttime") or 0) for t in tasks if _running(t)]
    asked = sorted({v for j in out_jobs for v in j["vmids"]})
    failures = {}
    for task in sorted(tasks, key=lambda t: int(t.get("starttime") or 0)):
        name = f"log-{task.get('upid')}"
        if not _failed(task) or name not in results:
            continue
        log, why = _json(results, name)
        if log is None:
            errors.append(f"the log of the backup run at {task.get('starttime')}: {why}")
        for vmid, reason in _run_failures(task, log, asked).items():
            failures[vmid] = {"time": int(task.get("starttime") or 0), "reason": reason}

    out_vms = []
    for vm in vms or []:
        vmid = int(vm["vmid"])
        job = next((j for j in out_jobs if j["on_host"] and j["enabled"] and vmid in j["vmids"]), None)
        storage = (job or next((j for j in out_jobs if vmid in j["wanted_vmids"]), {})).get("wanted_storage", "")
        kept = sorted(archives.get((storage, vmid), []), key=lambda v: int(v.get("ctime") or 0))
        out_vms.append(
            {
                "vmid": vmid,
                "name": vm.get("name", ""),
                "status": vm.get("status", ""),
                "job": job["id"] if job else "",
                "wanted": any(vmid in j["wanted_vmids"] for j in out_jobs),
                "read": storage in read,
                "newest": int(kept[-1].get("ctime") or 0) if kept else None,
                "size": int(kept[-1].get("size") or 0) if kept else None,
                "kept": len(kept),
                "failure": failures.get(vmid),
            }
        )
    return {"jobs": out_jobs, "vms": out_vms, "running": min(running) if running else None}


# ---------------------------------------------------------------------------------------------- the cluster ---

RECONCILE = "kustomize.toolkit.fluxcd.io/reconcile"
FLUX_NAME = "kustomize.toolkit.fluxcd.io/name"
FLUX_NAMESPACE = "kustomize.toolkit.fluxcd.io/namespace"
APP_NAME = "app.kubernetes.io/name"
APP_VERSION = "app.kubernetes.io/version"
CONTROL_PLANE_LABEL = "node-role.kubernetes.io/control-plane"
# Why a container waits that means it will not start by itself.
FAILING_REASONS = (
    "CrashLoopBackOff",
    "ImagePullBackOff",
    "ErrImagePull",
    "CreateContainerError",
    "InvalidImageName",
    "RunContainerError",
)
SECRET_MISSING = re.compile(r'secret "([^"]+)" not found')
# A pod still pending after this many seconds is stuck: a volume that does not mount, an image that never arrives.
STUCK = 600
# A node's conditions that are trouble when true.
PRESSURES = ("MemoryPressure", "DiskPressure", "PIDPressure", "NetworkUnavailable")
# Port names that are a URL scheme, for a LoadBalancer outside Traefik (Frigate's camera streams).
STREAM_SCHEMES = ("rtsp", "rtsps", "rtmp")
# Alerts that fire by design (Watchdog, InfoInhibitor) or only inform.
QUIET_SEVERITIES = ("none", "info", "")
VERSION = re.compile(r"v?\d+(?:\.\d+){0,2}")
DAY_SECONDS = 86400


def _items(data):
    return (data.get("items") or []) if isinstance(data, dict) else []


def _when(text):
    """Seconds since the epoch of an RFC 3339 time, None for anything else."""
    if not text:
        return None
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def _condition(obj, kind="Ready"):
    conditions = ((obj or {}).get("status") or {}).get("conditions") or []
    return next((c for c in conditions if isinstance(c, dict) and c.get("type") == kind), {})


def _first_line(text, limit=200):
    line = next((part.strip() for part in str(text or "").splitlines() if part.strip()), "")
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _selects(selector, labels):
    """Whether a label selector (matchLabels) picks an object with these labels; an empty one picks nothing here."""
    return bool(selector) and all((labels or {}).get(k) == v for k, v in selector.items())


def _path(text):
    return str(text or "").strip().removeprefix("./").strip("/")


def _under(path, prefix):
    path, prefix = _path(path), _path(prefix)
    return bool(prefix) and (path == prefix or path.startswith(prefix + "/"))


def _ago(seconds):
    seconds = max(int(seconds or 0), 0)
    if seconds < 3600:
        return f"{seconds // 60} m"
    if seconds < 2 * DAY_SECONDS:
        return f"{seconds // 3600} h"
    return f"{seconds // DAY_SECONDS} d"


def short_version(text):
    """A release as people say it: 10.11.11 from 10.11.11ubu2404-ls42, 11.4.12 from 11.4.12-r0-ls224."""
    found = VERSION.match(str(text or ""))
    return found.group(0) if found else str(text or "")[:12]


def image_version(deployment, name):
    """The version an app runs: its app.kubernetes.io/version label, else its own container's image tag (the one
    named after the app, else the first: Grafana's first is a sidecar)."""
    meta, spec = deployment.get("metadata") or {}, deployment.get("spec") or {}
    labelled = (meta.get("labels") or {}).get(APP_VERSION)
    if labelled:
        return short_version(labelled)
    containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
    main = next((c for c in containers if c.get("name") == name), containers[0] if containers else {})
    repository, _, tag = str(main.get("image") or "").split("@")[0].rpartition(":")
    return short_version(tag) if repository and "/" not in tag else ""


def set_at(meta, annotation):
    """When an annotation was last set, from the managed fields kubectl shows with --show-managed-fields."""
    for entry in (meta or {}).get("managedFields") or []:
        fields = ((entry.get("fieldsV1") or {}).get("f:metadata") or {}).get("f:annotations") or {}
        if f"f:{annotation}" in fields:
            return entry.get("time") or ""
    return ""


def pods_health(pods, now):
    """What an app's pods say: their restarts, when the last one ended, why any will not start by itself, and the
    Secrets any waits for."""
    restarts, last, failing, secrets = 0, None, [], []
    for pod in pods:
        status = pod.get("status") or {}
        for c in (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or []):
            restarts += int(c.get("restartCount") or 0)
            ended = _when(((c.get("lastState") or {}).get("terminated") or {}).get("finishedAt"))
            if ended and (last is None or ended > last):
                last = ended
            waiting = (c.get("state") or {}).get("waiting") or {}
            reason, missing = waiting.get("reason", ""), SECRET_MISSING.search(waiting.get("message", ""))
            if reason == "CreateContainerConfigError" and missing:
                secrets.append(missing.group(1))
            elif reason in FAILING_REASONS:
                failing.append(reason)
        scheduled = _condition(pod, "PodScheduled")
        created = _when((pod.get("metadata") or {}).get("creationTimestamp"))
        if scheduled.get("status") == "False" and scheduled.get("reason") == "Unschedulable":
            failing.append("Unschedulable: " + _first_line(scheduled.get("message"), 120))
        elif status.get("phase") == "Pending" and created and now - created > STUCK and not failing:
            failing.append(f"Pending for {_ago(now - created)}")
    return {
        "restarts": restarts,
        "last_restart": last,
        "failing": list(dict.fromkeys(failing)),
        "secrets": sorted(set(secrets)),
    }


def app_state(deployment, pods, annotation, now):
    """An app's state: running, starting, waiting (for a Secret), failing, suspended (by just suspend, which records
    its replicas in `annotation`) or stopped (scaled to zero otherwise), with what explains it."""
    meta, spec, status = (deployment.get(k) or {} for k in ("metadata", "spec", "status"))
    wanted, ready = int(spec.get("replicas", 1)), int(status.get("readyReplicas") or 0)
    recorded = str((meta.get("annotations") or {}).get(annotation, ""))
    health = pods_health(pods, now)
    out = {
        "wanted": wanted,
        "ready": ready,
        "restarts": health["restarts"],
        "last_restart": datetime.fromtimestamp(health["last_restart"], UTC).isoformat()
        if health["last_restart"]
        else "",
        "detail": "",
        "since": "",
    }
    if wanted == 0:
        if recorded.isdigit():
            return out | {"state": "suspended", "since": set_at(meta, annotation), "recorded": int(recorded)}
        return out | {"state": "stopped", "detail": "scaled to zero"}
    namespace = meta.get("namespace", "")
    if health["secrets"]:
        names = ", ".join(f"{namespace}/{s}" for s in health["secrets"])
        return out | {"state": "waiting", "detail": f"waits for the Secret {names}"}
    if health["failing"]:
        detail = ", ".join(health["failing"])
        if health["restarts"]:
            detail += f", {health['restarts']} restart{'s' if health['restarts'] != 1 else ''}"
            if health["last_restart"]:
                detail += f", the last {_ago(now - health['last_restart'])} ago"
        return out | {"state": "failing", "detail": detail}
    progressing = _condition(deployment, "Progressing")
    if progressing.get("status") == "False" and progressing.get("reason") == "ProgressDeadlineExceeded":
        return out | {"state": "failing", "detail": f"{ready} of {wanted} ready past its progress deadline"}
    if ready >= wanted:
        return out | {"state": "running"}
    return out | {"state": "starting", "detail": f"{ready} of {wanted} ready"}


def _template_labels(deployment):
    return (((deployment.get("spec") or {}).get("template") or {}).get("metadata") or {}).get("labels") or {}


def apps(deployments, pods, services, ingresses, kustomizations, apps_path, annotation, database_label, now):
    """Every app: each Ingress's backend Service, then the Deployment whose pods it selects (so the platform's
    Grafana too), and every other Deployment a Flux Kustomization under `apps_path` applies. A Deployment labelled
    `database_label` is listed under its app, the one beside it from the same Kustomization. A Kustomization under
    `apps_path` that applied nothing and is not ready is an app of its own, not applied."""
    owners = {
        (k["metadata"].get("namespace", ""), k["metadata"]["name"]): k
        for k in kustomizations
        if _under((k.get("spec") or {}).get("path"), apps_path)
    }
    late_key, _, late_value = str(database_label or "").partition("=")
    by_namespace, found = {}, {}
    for d in deployments:
        by_namespace.setdefault(d["metadata"].get("namespace", ""), []).append(d)
    service_index = {(s["metadata"].get("namespace", ""), s["metadata"]["name"]): s for s in services}

    def pods_of(d):
        selector = ((d.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
        namespace = d["metadata"].get("namespace", "")
        return [
            p
            for p in pods
            if p["metadata"].get("namespace", "") == namespace
            and _selects(selector, p["metadata"].get("labels"))
            and not p["metadata"].get("deletionTimestamp")
        ]

    def is_database(d):
        return bool(late_key) and (d["metadata"].get("labels") or {}).get(late_key) == late_value

    def entry(d):
        meta = d["metadata"]
        key = (meta.get("namespace", ""), meta["name"])
        if key not in found:
            labels = meta.get("labels") or {}
            name = labels.get(APP_NAME) or meta["name"]
            owner = (labels.get(FLUX_NAMESPACE, ""), labels.get(FLUX_NAME, ""))
            found[key] = {
                "name": name,
                "group": key[0],
                "deployment": meta["name"],
                "kustomization": owner[1] if owner in owners else "",
                "version": image_version(d, name),
                **app_state(d, pods_of(d), annotation, now),
                "urls": [],
                "streams": [],
                "databases": [],
            }
        return found[key]

    for ingress in ingresses:
        namespace = ingress["metadata"].get("namespace", "")
        balancer = ((ingress.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
        address = next((i.get("ip") for i in balancer if i.get("ip")), "")
        for rule in (ingress.get("spec") or {}).get("rules") or []:
            host = rule.get("host")
            if not host:
                continue
            for path in (rule.get("http") or {}).get("paths") or []:
                backend = ((path.get("backend") or {}).get("service") or {}).get("name", "")
                service = service_index.get((namespace, backend)) or {}
                selector = (service.get("spec") or {}).get("selector") or {}
                url = f"https://{host}{str(path.get('path') or '/').rstrip('/')}"
                for d in by_namespace.get(namespace, []):
                    if _selects(selector, _template_labels(d)) and not is_database(d):
                        app = entry(d)
                        if all(u["url"] != url for u in app["urls"]):
                            app["urls"].append({"url": url, "host": host, "address": address})
    for d in deployments:
        labels = d["metadata"].get("labels") or {}
        if (labels.get(FLUX_NAMESPACE, ""), labels.get(FLUX_NAME, "")) in owners and not is_database(d):
            entry(d)
    for d in deployments:
        if not is_database(d):
            continue
        meta = d["metadata"]
        labels = meta.get("labels") or {}
        owner = next(
            (
                a
                for a in found.values()
                if a["group"] == meta.get("namespace", "") and a["kustomization"] == labels.get(FLUX_NAME, "")
            ),
            None,
        )
        name = labels.get(APP_NAME) or meta["name"]
        database = {"name": name, "deployment": meta["name"], "version": image_version(d, name)}
        database |= app_state(d, pods_of(d), annotation, now)
        if owner is None:
            entry(d)
        else:
            owner["databases"].append(database)
    for service in services:
        spec = service.get("spec") or {}
        if spec.get("type") != "LoadBalancer":
            continue
        namespace = service["metadata"].get("namespace", "")
        balancer = ((service.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
        address = next((i.get("ip") for i in balancer if i.get("ip")), "")
        for d in by_namespace.get(namespace, []):
            key = (namespace, d["metadata"]["name"])
            if key in found and address and _selects(spec.get("selector"), _template_labels(d)):
                for port in spec.get("ports") or []:
                    scheme = port.get("name") if port.get("name") in STREAM_SCHEMES else ""
                    stream = f"{scheme}://{address}:{port['port']}" if scheme else f"{address}:{port['port']}"
                    # A port open over TCP and UDP (Frigate's WebRTC) is one address.
                    if stream not in found[key]["streams"]:
                        found[key]["streams"].append(stream)
    out = sorted(found.values(), key=lambda a: (a["group"], a["name"]))
    applied = {a["kustomization"] for a in out}
    for (_, name), k in sorted(owners.items()):
        ready = _condition(k)
        if name not in applied and ready.get("status") != "True":
            out.append(
                {
                    "name": name,
                    "group": _path((k.get("spec") or {}).get("path")).rpartition("/")[2],
                    "deployment": "",
                    "kustomization": name,
                    "version": "",
                    "state": "not applied",
                    "detail": _first_line(ready.get("message")) or "its Flux Kustomization is not ready",
                    "wanted": 0,
                    "ready": 0,
                    "restarts": 0,
                    "last_restart": "",
                    "since": "",
                    "urls": [],
                    "streams": [],
                    "databases": [],
                }
            )
    return out


def _flux_objects(items, kind):
    """How many of a Flux kind are ready, and those that are not, each with Flux's message."""
    failing, suspended = [], []
    for item in items:
        meta = item.get("metadata") or {}
        name = f"{meta.get('namespace', '')}/{meta.get('name', '')}"
        if (item.get("spec") or {}).get("suspend"):
            suspended.append(name)
            continue
        ready = _condition(item)
        if ready.get("status") != "True":
            failing.append({"name": name, "message": _first_line(ready.get("message")) or "not ready yet"})
    return {
        "kind": kind,
        "total": len(items),
        "ready": len(items) - len(failing) - len(suspended),
        "failing": failing,
        "suspended": suspended,
    }


def _flux(instances, kustomizations, remote):
    """The FluxInstance's version and state, the commit its root Kustomization applied, and the commit the branch it
    syncs points at now."""
    instance = next(iter(instances), None)
    if instance is None:
        return None
    spec, status = instance.get("spec") or {}, instance.get("status") or {}
    sync = spec.get("sync") or {}
    version = str(status.get("lastAppliedRevision") or "").partition("@")[0]
    root = next((k for k in kustomizations if _path((k.get("spec") or {}).get("path")) == _path(sync.get("path"))), {})
    revision = str((root.get("status") or {}).get("lastAppliedRevision") or "")
    ref, _, digest = revision.partition("@")
    ready = _condition(instance)
    return {
        "version": version or str((spec.get("distribution") or {}).get("version") or ""),
        "ready": ready.get("status") == "True",
        "message": _first_line(ready.get("message")),
        "ref": str(sync.get("ref") or ref),
        "path": _path(sync.get("path")),
        "applied": digest.rpartition(":")[2],
        "remote": remote,
    }


def _alerts(found):
    out = []
    for alert in found or []:
        if not isinstance(alert, dict) or (alert.get("status") or {}).get("state", "active") != "active":
            continue
        labels = alert.get("labels") or {}
        if str(labels.get("severity", "")).lower() in QUIET_SEVERITIES:
            continue
        what = next(
            (
                labels[k]
                for k in ("pod", "deployment", "statefulset", "daemonset", "job", "persistentvolumeclaim")
                if labels.get(k)
            ),
            labels.get("node") or labels.get("instance") or labels.get("service") or "",
        )
        subject = "/".join(part for part in (labels.get("namespace", ""), what) if part)
        out.append(
            {
                "name": labels.get("alertname", "?"),
                "severity": labels.get("severity", ""),
                "subject": subject,
                "since": alert.get("startsAt", ""),
            }
        )
    return sorted(out, key=lambda a: (a["severity"] != "critical", a["name"], a["subject"]))


def _etcd(text):
    """The state and health talosctl service etcd prints."""
    fields = {}
    for line in (text or "").splitlines():
        key, _, value = line.strip().partition(" ")
        if key in ("STATE", "HEALTH") and key.lower() not in fields:
            fields[key.lower()] = value.strip()
    return {"state": fields.get("state", ""), "health": fields.get("health", "")} if fields else None


def _volume_paths(pvs):
    """Where each claim's volume is on its node, for the local volumes (a local or hostPath one)."""
    out = {}
    for pv in pvs:
        spec = pv.get("spec") or {}
        claim = spec.get("claimRef") or {}
        path = (spec.get("local") or {}).get("path") or (spec.get("hostPath") or {}).get("path")
        if claim.get("name") and path:
            out[(claim.get("namespace", ""), claim["name"])] = path
    return out


def node_usage(summary, paths, volumes):
    """A node's memory, and its filesystems, from kubelet's statistics: /var (where kubelet keeps pods and images)
    and each of `volumes` ({path: label}, a Talos user volume's mount) that a claim in use lies on. Every claim on a
    volume reports that volume's whole filesystem, so one claim is enough."""
    node = (summary or {}).get("node") or {}
    memory = node.get("memory") or {}
    used, available = memory.get("workingSetBytes"), memory.get("availableBytes")
    out = {"memory": None, "filesystems": []}
    if isinstance(used, int) and isinstance(available, int):
        out["memory"] = {"used": used, "total": used + available}
    fs = node.get("fs") or {}
    if isinstance(fs.get("capacityBytes"), int):
        out["filesystems"].append(
            {"mount": "/var", "used": int(fs.get("usedBytes") or 0), "total": fs["capacityBytes"]}
        )
    found = {}
    for pod in (summary or {}).get("pods") or []:
        for volume in pod.get("volume") or []:
            claim = volume.get("pvcRef") or {}
            path = paths.get((claim.get("namespace", ""), claim.get("name", "")), "")
            prefix = max(
                (p for p in volumes or {} if path == p or path.startswith(p.rstrip("/") + "/")), key=len, default=""
            )
            if not prefix or not isinstance(volume.get("capacityBytes"), int):
                continue
            entry = found.setdefault(
                prefix,
                {"mount": volumes[prefix], "path": prefix, "used": 0, "total": 0, "claims": []},
            )
            entry["used"] = max(entry["used"], int(volume.get("usedBytes") or 0))
            entry["total"] = max(entry["total"], volume["capacityBytes"])
            name = f"{claim.get('namespace', '')}/{claim.get('name', '')}"
            if name not in entry["claims"]:
                entry["claims"].append(name)
    for prefix in sorted(found, key=lambda p: found[p]["mount"]):
        found[prefix]["claims"].sort()
        out["filesystems"].append(found[prefix])
    return out


def _gpus(node, pods):
    allocatable = (node.get("status") or {}).get("allocatable") or {}
    out = []
    for resource, count in sorted(allocatable.items()):
        if "gpu" not in resource.partition("/")[0] or str(count) in ("0", ""):
            continue
        users = set()
        for pod in pods:
            if (pod.get("spec") or {}).get("nodeName") != node["metadata"]["name"]:
                continue
            if (pod.get("status") or {}).get("phase") not in ("Running", "Pending"):
                continue
            for container in (pod.get("spec") or {}).get("containers") or []:
                limits = (container.get("resources") or {}).get("limits") or {}
                if str(limits.get(resource, "0")) not in ("0", ""):
                    users.add((pod["metadata"].get("labels") or {}).get(APP_NAME) or pod["metadata"]["name"])
        out.append({"resource": resource, "count": int(count), "used_by": sorted(users)})
    return out


def _days_left(when, now):
    seconds = _when(when)
    return None if seconds is None else int((seconds - now) // DAY_SECONDS)


def cluster(
    found,
    nodes=(),
    apps_path="",
    annotation="",
    database_label="",
    volumes=None,
    settings=None,
    pins=None,
    kubeconfig="",
    now=0,
):
    """What the cluster's reads say, as the report needs it.

    `found` is {unread, results, access}: why the cluster could not be read at all (else ""), status_read's results
    by name (nodes, deployments, pods, services, ingresses, persistentvolumes, kustomizations, helmreleases,
    fluxinstances, certificates, settings, stats-<node>, alerts, etcd, remote) and what status_credentials found in
    the credentials. `nodes` is the cluster's nodes, each {name, role}; `apps_path` the path under which Flux's
    Kustomizations apply the apps; `annotation` the one just suspend records an app's replicas in; `database_label`
    (key=value) marks an app's database; `volumes` {path: label} names the nodes' volumes; `settings` {allowlist}
    names the cluster settings' key for Traefik's allowed range; `pins` {talos, kubernetes} the versions the
    configuration pins; `kubeconfig` the kubeconfig as the kubectl commands the report suggests name it; `now`
    seconds since the epoch.
    """
    found = found or {}
    if found.get("unread"):
        return {"unread": found["unread"]}
    results = found.get("results") or {}
    listed, why = _json(results, "nodes")
    if listed is None:
        return {"unread": f"the cluster's API: {why}"}
    errors = []

    def read(name, label):
        data, why = _json(results, name)
        if data is None and name in results:
            errors.append(f"{label}: {why}")
        return data

    deployments = _items(read("deployments", "the Deployments"))
    pods = _items(read("pods", "the pods"))
    services = _items(read("services", "the Services"))
    ingresses = _items(read("ingresses", "the Ingresses"))
    kustomizations = _items(read("kustomizations", "Flux's Kustomizations"))
    helmreleases = _items(read("helmreleases", "Flux's HelmReleases"))
    instances = _items(read("fluxinstances", "the FluxInstance"))
    certificates = _items(read("certificates", "the Certificates"))
    paths = _volume_paths(_items(read("persistentvolumes", "the volumes")))
    settings_data = (read("settings", "the cluster's settings") or {}).get("data") or {}

    roles = {n.get("name"): n.get("role", "") for n in nodes or []}
    out_nodes = []
    for node in _items(listed):
        meta, status = node.get("metadata") or {}, node.get("status") or {}
        name = meta.get("name", "")
        info = status.get("nodeInfo") or {}
        talos = re.search(r"\((v[^)]+)\)", str(info.get("osImage") or ""))
        summary, why = _json(results, f"stats-{name}")
        if summary is None and f"stats-{name}" in results:
            errors.append(f"{name}'s kubelet statistics: {why}")
        usage = node_usage(summary, paths, volumes)
        out_nodes.append(
            {
                "name": name,
                "role": roles.get(name)
                or ("controlplane" if CONTROL_PLANE_LABEL in (meta.get("labels") or {}) else "worker"),
                "ready": _condition(node).get("status") == "True",
                "pressure": [c for c in PRESSURES if _condition(node, c).get("status") == "True"],
                "talos": talos.group(1) if talos else str(info.get("osImage") or ""),
                "kubelet": str(info.get("kubeletVersion") or ""),
                **usage,
                "gpus": _gpus(node, pods),
            }
        )

    balancers = []
    for service in services:
        if (service.get("spec") or {}).get("type") != "LoadBalancer":
            continue
        ingress = ((service.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
        balancers.append(
            {
                "name": service["metadata"]["name"],
                "namespace": service["metadata"].get("namespace", ""),
                "address": next((i.get("ip") for i in ingress if i.get("ip")), ""),
            }
        )

    certs = []
    for cert in certificates:
        status = cert.get("status") or {}
        ready = _condition(cert)
        certs.append(
            {
                "name": f"{cert['metadata'].get('namespace', '')}/{cert['metadata']['name']}",
                "names": (cert.get("spec") or {}).get("dnsNames") or [],
                "ready": ready.get("status") == "True",
                "message": _first_line(ready.get("message")),
                "not_after": status.get("notAfter", ""),
                "renewal": status.get("renewalTime", ""),
                "days_left": _days_left(status.get("notAfter"), now),
            }
        )

    remote_text, why = _out(results, "remote")
    if remote_text is None and "remote" in results:
        errors.append(f"the branch Flux syncs: {why}")
    remote = remote_text.split()[0] if remote_text and remote_text.split() else None
    etcd_text, why = _out(results, "etcd")
    if etcd_text is None and "etcd" in results:
        errors.append(f"etcd's state: {why}")
    alerts, why = _json(results, "alerts")
    if alerts is None and "alerts" in results:
        errors.append(f"Alertmanager's alerts: {why}")
    access = found.get("access") or {}
    settings = settings or {}
    return {
        "unread": "",
        "nodes": out_nodes,
        "apps": apps(
            deployments, pods, services, ingresses, kustomizations, apps_path, annotation, database_label, now
        ),
        "flux": _flux(instances, kustomizations, remote),
        "kustomizations": _flux_objects(kustomizations, "Kustomizations"),
        "helmreleases": _flux_objects(helmreleases, "HelmReleases"),
        "etcd": _etcd(etcd_text),
        "balancers": balancers,
        "certificates": certs,
        "allowlist": str(settings_data.get(settings.get("allowlist") or "", "")),
        "access": {
            "kubeconfig": access.get("kubeconfig", ""),
            "kubeconfig_days": _days_left(access.get("kubeconfig"), now),
            "talosconfig": access.get("talosconfig", ""),
            "talosconfig_days": _days_left(access.get("talosconfig"), now),
        },
        "alerts": _alerts(alerts) if alerts is not None else None,
        "pins": {
            "talos": str((pins or {}).get("talos") or ""),
            "kubernetes": str((pins or {}).get("kubernetes") or ""),
        },
        "kubeconfig": kubeconfig,
        "errors": errors,
    }


def _not_after(encoded):
    """When a base64-encoded PEM certificate expires, as RFC 3339; empty for anything that is not one."""
    if not encoded or x509 is None:
        return ""
    try:
        cert = x509.load_pem_x509_certificate(base64.b64decode(encoded))
    except (ValueError, TypeError):
        return ""
    return cert.not_valid_after_utc.isoformat()


def credentials(kubeconfig=None, talosconfig=None):
    """The server a kubeconfig names, and when its and a talosconfig's client certificates expire. Read under no_log,
    since both files hold the cluster's admin keys; nothing but these three values comes back."""
    kube = kubeconfig if isinstance(kubeconfig, dict) else {}
    clusters = kube.get("clusters") or [{}]
    users = kube.get("users") or [{}]
    talos = talosconfig if isinstance(talosconfig, dict) else {}
    context = (talos.get("contexts") or {}).get(talos.get("context") or "") or {}
    return {
        "server": str(((clusters[0] or {}).get("cluster") or {}).get("server") or ""),
        "kubeconfig": _not_after(((users[0] or {}).get("user") or {}).get("client-certificate-data")),
        "talosconfig": _not_after(context.get("crt")),
    }


# ---------------------------------------------------------------------------------------------- the NAS ---

# TrueNAS's alert levels that are a problem, and the one that is a thing to do; INFO and NOTICE are only listed, by
# their first sentence: TrueNAS follows it with advice (a pool's feature flags take four lines). A warning or worse
# keeps its whole text, which may go on to name the devices at fault.
NAS_ALERT_PROBLEM = ("ERROR", "CRITICAL", "ALERT", "EMERGENCY")
NAS_ALERT_TODO = ("WARNING",)
FIRST_SENTENCE = re.compile(r"(.+?[.!?])\s+(?=[A-Z])", re.S)
# Days past a scrub task's threshold before its pool counts as overdue: the task runs weekly, then waits for that.
SCRUB_GRACE_DAYS = 8
# A Mac's or a PC's backup whose newest is this many days old or more is a thing to do, never a problem: a laptop
# travels, and a PC may stay off for a while.
BACKUP_LATE_DAYS = 10
# How the report words each kind of backup to the NAS, under its key in the NAS's findings: a Mac's Time Machine backup,
# whose time is the newest snapshot Samba takes once one completes, and a PC's Veeam Agent backup, whose time is when
# its newest backup file was written, which says nothing of whether the run that wrote it succeeded. Its commands are
# status_commands' keys.
BACKUP_WORDS = {
    "time_machine": {
        "machine": "the Mac",
        "share": "Time Machine share",
        "backup": "Time Machine backup",
        "none": "no Time Machine backup to it has completed yet",
        "late": "its newest Time Machine backup completed {days} d ago",
        "line": "Macs",
        "when": "backed up",
        "command": "time_machine",
        "quota": "time_machine_quota",
    },
    "windows_backups": {
        "machine": "the PC",
        "share": "share",
        "backup": "backup",
        "none": "no Veeam backup has been written to it yet",
        "late": "its newest Veeam backup file was written {days} d ago",
        "line": "PCs",
        "when": "backup written",
        "command": "windows_backup",
        "quota": "windows_backup_quota",
    },
}
# A disk this many degrees Celsius below its own critical temperature, or nearer, is a thing to do. At or above it,
# TrueNAS's own alert (Disk Temperature Is Too Hot, critical) is among the alerts already. A critical temperature of 0
# or below is none, as that alert takes it (alert/source/disk_temp.py at TS-25.10.7).
DISK_HOT_MARGIN = 10
# The NAS's clock this many seconds or more from this machine's, either way, is a thing to do.
CLOCK_DRIFT = 60
# A port's speed as TrueNAS words its link: 10000Mb/s Twisted Pair on Linux, 1000baseT <full-duplex> or
# 10Gbase-SR in its API's examples.
LINK_SPEED = re.compile(r"(\d+(?:\.\d+)?)\s*([MG])b/s|(\d+)(G?)base", re.I)
ERROR_COUNTS = ("read_errors", "write_errors", "checksum_errors")
# A NAS service as the report names it where TrueNAS's id differs: the rest of the report says SMB.
SERVICE_NAMES = {"cifs": "SMB"}


def _plain_text(text):
    """An alert's text without the HTML TrueNAS formats some with, on one line."""
    text = re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", " ", str(text or ""), flags=re.I))
    return " ".join(html.unescape(text).split())


def _every(schedule):
    """How often a periodic snapshot task's cron schedule runs: hourly, daily, weekly or monthly."""
    schedule = schedule or {}
    if str(schedule.get("hour", "*")) == "*":
        return "hourly"
    if str(schedule.get("dom", "*")) != "*":
        return "monthly"
    if str(schedule.get("dow", "*")) != "*":
        return "weekly"
    return "daily"


def _nas_unread(state):
    message = str(state.get("msg") or "not read").rstrip(".")
    errors = state.get("errors")
    if isinstance(errors, dict) and errors:
        message += ": " + "; ".join(f"{host}: {why}" for host, why in errors.items())
    return message


def _machine_backups(backups, machines, read=False):
    """Each Time Machine share's backup, judged by `machines`, the Macs the configuration has ({share, retired}), or
    each PC's Veeam Agent backup, judged by the PCs: first a configured machine's, in their order, one whose share the
    NAS does not have included, then each share none names. Whether a machine is retired is the configuration's word,
    never the share's: TrueNAS disables a pool's shares when it is exported, and a share can be turned off by hand,
    while the machine goes on wanting its backups. With `read`, a PC's, each also says whether its files were read,
    which a disabled share, a missing dataset or a call that failed leaves them not."""
    configured = {}
    for machine in machines or []:
        if isinstance(machine, dict) and machine.get("share"):
            configured[str(machine["share"])] = bool(machine.get("retired"))

    def entry(name, backup):
        # `backup` is empty for a configured machine's share the NAS does not have.
        out = {
            "name": name,
            "dataset": str(backup.get("dataset") or ""),
            "configured": name in configured,
            "retired": configured.get(name, False),
            "share_found": bool(backup),
            "enabled": bool(backup and backup.get("enabled", True)),
            "dataset_found": bool(backup and backup.get("dataset_found", True)),
            "used": backup.get("used") or 0,
            "quota": backup.get("quota") or 0,
            "snapshots_used": backup.get("snapshots_used") or 0,
            "last_backup": backup.get("last_backup") or "",
        }
        return out | {"read": bool(backup.get("read"))} if read else out

    found = {str(b.get("name") or ""): b for b in backups or [] if isinstance(b, dict)}
    mine = [entry(name, found.pop(name, {})) for name in configured]
    return mine + [entry(name, backup) for name, backup in found.items()]


def link_speed(media):
    """A port's speed from how TrueNAS words its link: 10 Gb/s from 10000Mb/s Twisted Pair, 1 Gb/s from
    1000baseT <full-duplex>, 2.5 Gb/s from 2500baseT; the words themselves when they hold no speed."""
    text = str(media or "").strip()
    found = LINK_SPEED.search(text)
    if not found:
        return text or "speed unknown"
    if found.group(1):
        mbit = float(found.group(1)) * (1000 if found.group(2).upper() == "G" else 1)
    else:
        mbit = float(found.group(3)) * (1000 if found.group(4) else 1)
    return f"{mbit / 1000:g} Gb/s" if mbit >= 1000 else f"{mbit:g} Mb/s"


def _link(interfaces):
    """The NAS's ports, its physical interfaces (a bridge, a VLAN or a link aggregation is none): how many there are,
    how many are up, each up one's speed, and the largest MTU among those, None with none up."""
    ports = [i for i in interfaces or [] if isinstance(i, dict) and str(i.get("type") or "PHYSICAL") == "PHYSICAL"]
    up = [p for p in ports if p.get("link_state") == "LINK_STATE_UP"]
    mtus = [p["mtu"] for p in up if isinstance(p.get("mtu"), int) and not isinstance(p["mtu"], bool)]
    return {
        "ports": len(ports),
        "up": len(up),
        "speeds": [link_speed(p.get("media")) for p in up],
        "mtu": max(mtus) if mtus else None,
    }


def whole_celsius(value):
    """Degrees Celsius as the report shows them: whole, a half rounded up; None for no reading."""
    return math.floor(value + 0.5) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _natural(name):
    """A device name's sort key, nvme2n1 before nvme10n1."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def _nas_disks(state, health):
    """Every disk, grouped by pool: each pool's in its topology's order (truenas_info's status read), then the boot
    pool's, which pool.query leaves out and disk.details names (imported_zpool), then each disk in no imported pool;
    each with its reading and critical temperature in whole degrees Celsius (None where TrueNAS has none, and a
    critical temperature of 0 or below None too, since it is no threshold), its state and ZFS's error counts (none for
    the boot pool's, which are not read). A disk that is gone (`gone`) goes by the name TrueNAS last knew at its
    place, which the kernel may since have given another disk, its replacement even: it has no reading, and hides no
    disk of that name. disk.details also holds each disk's serial and model, which are never kept. Also whether the
    temperatures were read at all."""
    temperatures = health.get("temperatures")
    read = isinstance(temperatures, dict)
    temperatures = temperatures if read else {}
    out, seen = [], set()

    def add(name, pool, vdev):
        gone = bool(vdev.get("gone"))
        if not name or (name in seen and not gone):
            return
        if not gone:
            seen.add(name)
        reading = temperatures.get(name) if isinstance(temperatures.get(name), dict) and not gone else {}
        critical = whole_celsius(reading.get("critical"))
        out.append(
            {
                "name": name,
                "pool": pool,
                "temp": whole_celsius(reading.get("temp")),
                "critical": critical if critical is not None and critical > 0 else None,
                "status": str(vdev.get("status") or ""),
                "gone": gone,
                **{key: vdev.get(key) or 0 for key in ERROR_COUNTS},
            }
        )

    pools = [p for p in health.get("pools") or [] if isinstance(p, dict)]
    for pool in pools:
        for disk in pool.get("disks") or []:
            if isinstance(disk, dict):
                add(str(disk.get("name") or ""), str(pool.get("name") or ""), disk)
    imported = {str(p.get("name") or "") for p in pools}
    details = [d for d in state.get("disks") or [] if isinstance(d, dict) and d.get("name")]
    boot = [(str(d["imported_zpool"]), str(d["name"])) for d in details if d.get("imported_zpool")]
    for pool, name in sorted(boot, key=lambda disk: (disk[0], _natural(disk[1]))):
        if pool not in imported:
            add(name, pool, {})
    in_pools = {name for _, name in boot}
    rest = ({str(d["name"]) for d in details} | {str(name) for name in temperatures}) - seen - in_pools
    for name in sorted(rest, key=_natural):
        add(name, "", {})
    return out, read


def _address_key(address):
    """An address as one compares: 192.0.2.20 also for ::ffff:192.0.2.20; the text itself when it is none."""
    try:
        ip = ipaddress.ip_address(str(address).strip())
    except ValueError:
        return str(address).strip()
    mapped = getattr(ip, "ipv4_mapped", None)
    return str(mapped or ip)


def _nfs_clients(entries, known):
    """Who has the NFS shares mounted, from truenas_info's {address, clients}: each address once, with how many
    clients it is, named by `known` ({address: name}, the machines of this setup), those first in its order, then
    every other, named by none. None when they were not read."""
    if not isinstance(entries, list):
        return None
    names = {_address_key(address): str(name) for address, name in (known or {}).items()}
    order = list(names)
    counts = {}
    for entry in entries:
        address = _address_key(str(entry.get("address") or "")) if isinstance(entry, dict) else ""
        count = entry.get("clients") if address else None
        count = count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 1
        if address:
            counts[address] = max(counts.get(address, 0), count)
    clients = [{"address": a, "name": names.get(a, ""), "clients": n} for a, n in counts.items()]
    return sorted(clients, key=lambda c: order.index(c["address"]) if c["name"] else len(order))


def _unexpected_clients(clients, known):
    """The NFS clients that are no machine of this setup; none when the configuration names no machine."""
    return [c["address"] for c in clients or [] if not c["name"]] if known else []


def _unexpected_services(services, configured):
    """The services that run though the configuration keeps them stopped: `configured` is {name: {enabled, state}},
    as roles/truenas takes them."""
    out = []
    for name, wanted in (configured or {}).items():
        running = str(((services or {}).get(name) or {}).get("state") or "") == "RUNNING"
        if isinstance(wanted, dict) and str(wanted.get("state") or "") == "stopped" and running:
            out.append(str(name))
    return out


def nas(state, release="", macs=(), services=None, clients=None, static_address="", pcs=()):
    """What the NAS says, from truenas_info with its status option (roles/truenas's status entry point): its ports,
    each pool's health, capacity and last scrub, each disk's temperature, state and errors, TrueNAS's alerts, each
    periodic snapshot task's last run, the NFS and SMB services, who has the NFS shares mounted, each Time Machine
    backup against `macs`, the Macs the configuration has, each {share, retired}, each PC's Veeam Agent backup against
    `pcs`, the PCs it has, the release it runs against
    `release`, the one its role is written for, the services that run against `services`, the configuration's
    ({name: {enabled, state}}), and its clock against this machine's. `clients` names the machines of this setup by
    address, which the NFS clients are named by. `static_address` is the address it is to answer at, the first it is
    tried at: one that answered at another, its bootstrap lease, has lost it (`bootstrap`); empty compares none. A NAS
    that did not answer, refused the key or presented another
    certificate than the pinned one is {"unread": why}; a read of the disks' temperatures, of the NFS clients or of the
    PCs' backup files that failed leaves that part out, and says why in `errors`."""
    state = state if isinstance(state, dict) else {}
    health = state.get("status")
    if not state.get("api_host") or not isinstance(health, dict):
        return {"unread": _nas_unread(state)}
    pools = []
    for pool in health.get("pools") or []:
        used, available = pool.get("used"), pool.get("available")
        scan = pool.get("scan") or None
        pools.append(
            {
                "name": str(pool.get("name") or ""),
                "status": str(pool.get("status") or ""),
                "healthy": bool(pool.get("healthy")),
                "detail": str(pool.get("detail") or ""),
                "layout": str(pool.get("layout") or ""),
                "used": used or 0,
                "total": (used or 0) + (available or 0) if used is not None and available is not None else 0,
                "scan": {
                    k: scan.get(k) for k in ("function", "state", "start_time", "end_time", "percentage", "errors")
                }
                if scan
                else None,
                "scrub": pool.get("scrub") or None,
            }
        )
    nfs = (state.get("services") or {}).get("nfs") or {}
    smb = (state.get("services") or {}).get("cifs") or {}
    disks, temperatures_read = _nas_disks(state, health)
    unread = health.get("unread") if isinstance(health.get("unread"), dict) else {}
    errors = [f"the disks' temperatures: {unread['temperatures']}"] if unread.get("temperatures") else []
    errors += [f"the NFS clients: {unread['nfs_clients']}"] if unread.get("nfs_clients") else []
    errors += [f"the PCs' newest backups: {unread['veeam_backups']}"] if unread.get("veeam_backups") else []
    # Seconds the NAS's clock is ahead of this machine's, behind when negative; truenas_info read this machine's
    # halfway through the call that read the NAS's.
    nas_clock, here = _when(health.get("datetime")), _when(health.get("read_at"))
    nfs_clients = _nfs_clients(health.get("nfs_clients"), clients)
    return {
        "name": str(state.get("hostname") or ""),
        "address": str(state["api_host"]),
        "bootstrap": bool(static_address) and str(state["api_host"]) != str(static_address),
        "version": str(state.get("version") or ""),
        "release": str(release or ""),
        "ready": bool(state.get("ready")),
        "pending_network": bool(state.get("network_pending_changes")),
        "uptime": health.get("uptime_seconds"),
        "clock_drift": round(nas_clock - here) if nas_clock is not None and here is not None else None,
        "link": _link(state.get("interfaces")),
        "pools": pools,
        "disks": disks,
        "temperatures_read": temperatures_read,
        "alerts": [
            {
                "level": str(a.get("level") or "").upper(),
                "klass": str(a.get("klass") or ""),
                "text": _plain_text(a.get("text")),
                "since": a.get("datetime") or "",
            }
            for a in health.get("alerts") or []
        ],
        "snapshots": [
            {
                "dataset": str(t.get("dataset") or ""),
                "enabled": bool(t.get("enabled")),
                "every": _every(t.get("schedule")),
                "state": str(t.get("state") or ""),
                "last_run": t.get("last_run") or "",
                "error": str(t.get("error") or ""),
            }
            for t in health.get("snapshot_tasks") or []
        ],
        "nfs": {
            "enabled": bool(nfs.get("enable")),
            "state": str(nfs.get("state") or ""),
            "shares": sum(1 for share in state.get("nfs_shares") or [] if share.get("enabled", True)),
            "clients": nfs_clients,
        },
        "unexpected_clients": _unexpected_clients(nfs_clients, clients),
        "smb": {
            "enabled": bool(smb.get("enable")),
            "state": str(smb.get("state") or ""),
            "shares": sum(1 for share in state.get("smb_shares") or [] if share.get("enabled", True)),
        },
        "unexpected_services": _unexpected_services(state.get("services"), services),
        "time_machine": _machine_backups(health.get("time_machine"), macs),
        "windows_backups": _machine_backups(health.get("veeam_backups"), pcs, read=True),
        "errors": errors,
    }


# What the router's status read calls each part it reads (library/opnsense_status.py), as the report words them.
ROUTER_PARTS = {
    "version": "release",
    "updates": "updates",
    "uptime": "uptime",
    "memory": "memory",
    "disks": "disks",
    "unbound": "Unbound's service",
    "dnsmasq": "Dnsmasq's service",
    "leases": "leases",
    "backup": "configuration history",
}


def router(state, tested=(), dhcp=False):
    """What the router says, from opnsense_status (roles/opnsense's status entry point): its release against `tested`,
    the series roles/opnsense was tested on (opnsense_tested_series), on which alone it changes the router's DNS and
    DHCP; what its last update check found; its uptime, load, memory and file
    systems; its clock against this machine's, from its answer's Date header; Unbound's service, and with `dhcp` (the
    setup gives the LAN's DHCP to it, router_dhcp_range) Dnsmasq's, whether ISC's DHCP serves the LAN and the leases
    of the machines it reserves; and its newest revision against the newest backup. ISC's DHCP serves the LAN while its
    plugin, os-isc-dhcp, is installed and Dnsmasq does not run: the two cannot serve it together, and Dnsmasq runs
    beside the plugin only after a takeover whose removal of it failed, roles/opnsense refusing every other run while
    the plugin is installed. A router that did not answer,
    refused the key or presented another certificate than the pinned one is {"unread": why}; a part refused for a
    privilege the key lacks is null, its privilege in `refused`, and a part whose read failed otherwise is null, why in
    `errors`. No MAC reaches it."""
    state = state if isinstance(state, dict) else {}
    if not state.get("api_host"):
        return {"unread": str(state.get("msg") or "not read").rstrip(".")}
    system = state.get("system") if isinstance(state.get("system"), dict) else {}
    services = state.get("services") if isinstance(state.get("services"), dict) else {}
    plugins = state.get("plugins")
    dnsmasq = services.get("dnsmasq") if dhcp else None
    isc = None if not isinstance(plugins, list) else "os-isc-dhcp" in plugins and dnsmasq != "running"
    router_clock, here = _when(state.get("date")), _when(state.get("read_at"))
    return {
        "address": str(state["api_host"]),
        "version": str(state.get("version") or ""),
        "series": str(state.get("series") or ""),
        "tested": [str(s) for s in tested or []],
        "uptime": system.get("uptime"),
        "load": system.get("load"),
        "memory": system.get("memory"),
        "disks": system.get("disks"),
        "clock_drift": round(router_clock - here) if router_clock is not None and here is not None else None,
        "updates": state.get("updates") if isinstance(state.get("updates"), dict) else None,
        "unbound": services.get("unbound"),
        "dnsmasq": dnsmasq,
        "dhcp": bool(dhcp),
        "isc": isc,
        "leases": state.get("leases") if dhcp and isinstance(state.get("leases"), list) else None,
        "backup": state.get("backup") if isinstance(state.get("backup"), dict) else None,
        "refused": [
            {
                "privilege": str(r.get("privilege") or ""),
                "parts": [ROUTER_PARTS.get(p, p) for p in r.get("parts") or []],
            }
            for r in state.get("refused") or []
            if isinstance(r, dict)
        ],
        "errors": [
            f"the router's {ROUTER_PARTS.get(part, part)}: {why}"
            for part, why in sorted((state.get("errors") or {}).items())
        ],
    }


def _plain(url):
    return "http://" + url.split("://", 1)[1]


def probe_targets(found, types=()):
    """What status_probe asks: each app's https URL and its http one, sent to the address Traefik answers on, and
    the address of an app on a VM of its own (Home Assistant). Nothing when the apps are not shown."""
    if "apps" not in types_shown(types):
        return []
    out = []
    for app in ((found or {}).get("cluster") or {}).get("apps") or []:
        for url in app.get("urls") or []:
            out.append({"url": url["url"], "address": url.get("address", "")})
            out.append({"url": _plain(url["url"]), "address": url.get("address", "")})
    for vm in ((found or {}).get("proxmox") or {}).get("vms") or []:
        if (vm.get("app") or {}).get("url") and vm.get("status") == "running":
            out.append({"url": vm["app"]["url"], "address": ""})
    unique = {}
    for target in out:
        unique.setdefault(target["url"], target)
    return list(unique.values())


# --------------------------------------------------------------------------------------------- the report ---

# HTTP statuses that send the browser elsewhere.
REDIRECTS = (301, 302, 303, 307, 308)
# Days before a credential's or certificate's expiry when it becomes a thing to do; the talos role renews the
# credentials, and cert-manager the certificates, from 30 days before.
RENEW_DAYS = 30
CERT_PROBLEM_DAYS = 14


def _gib(value, decimals=None):
    """Bytes as GiB: one decimal under 10 (or always, with decimals=1), whole above."""
    gib = value / GIB
    if decimals is None:
        decimals = 1 if gib < 10 else 0
    return f"{gib:.{decimals}f}"


def _item(level, subject, text, command=""):
    return {"level": level, "subject": subject, "text": text, "command": command}


def _vm_attention(found):
    """Things to do about this repo's VMs: missing ones, stopped ones, settings waiting for a restart."""
    out, stopped = [], {}
    for vm in found.get("vms") or []:
        label = f"{vm['vmid']} {vm['name']}".strip()
        if vm["status"] == "missing":
            out.append(_item("todo", "missing", f"VM {label} is not on this host", vm.get("made_by", "")))
        elif vm["status"] != "running":
            stopped.setdefault(vm.get("start", ""), []).append(label)
        elif vm.get("pending"):
            keys = ", ".join(vm["pending"])
            out.append(
                _item("todo", "restart", f"{label} waits for a restart to apply {keys}", f"qm reboot {vm['vmid']}")
            )
    for start, labels in stopped.items():
        out.append(_item("todo", "stopped", f"{and_list(labels)} {'is' if len(labels) == 1 else 'are'} stopped", start))
    return out


def _fill_attention(subject, used, total):
    fraction = used / total if total else 0
    text = f"{fraction:.0%} full: {_gib(used)} of {_gib(total)} GiB"
    if fraction >= STORAGE_PROBLEM:
        return [_item("problem", subject, text)]
    if fraction >= STORAGE_TODO:
        return [_item("todo", subject, text)]
    return []


def _storage_attention(storages):
    out = []
    for s in storages:
        if s["status"] != "available":
            out.append(_item("problem", s["id"], f"the storage is {s['status'] or 'not available'}"))
            continue
        out += _fill_attention(s["id"], s["used"], s["total"])
        budget = s.get("budget")
        if budget and budget["provisioned"] > budget["limit"]:
            out.append(
                _item(
                    "todo",
                    s["id"],
                    f"its disks are provisioned at {_gib(budget['provisioned'])} GiB, more than the "
                    f"{_gib(budget['limit'])} GiB it can hold: as they fill, every VM on it gets I/O errors",
                    "keep its use well below 100% (pvesm status)",
                )
            )
    return out


def _host_attention(found, commands):
    out = []
    if found.get("token_problem"):
        out.append(_item("problem", "API token", found["token_problem"], commands.get("proxmox_token", "")))
    if found.get("reboot"):
        out.append(
            _item("todo", "reboot", "the host waits for a reboot an upgrade asked for", commands.get("reboot", ""))
        )
    if found.get("upgrades"):
        count = len(found["upgrades"])
        text = f"{count} package upgrade{'s' if count != 1 else ''} wait"
        out.append(_item("todo", "upgrades", text, commands.get("upgrade", "")))
    return out


# A VM's newest backup may be this much older than the run that was due, which starts at its time: a daylight-saving
# change between the next two runs moves the time worked out for the last one by an hour.
BACKUP_SLACK = 7200
ETCD_SNAPSHOT = re.compile(r"-(\d{8}T\d{6}Z)\.db$")


def _due(job, now):
    """When the job's last run was due: its next run less its period, or its next run when that has passed."""
    if not job or not job.get("next_run") or not job.get("period"):
        return None
    return job["next_run"] - job["period"] if job["next_run"] > now else job["next_run"]


def _backup_state(vm, job, unknown, running, now):
    if vm["status"] == "missing":
        return "missing"
    if unknown or (vm["job"] and not vm["read"]):
        return "unknown"
    if not vm["job"]:
        return "left out"
    if vm["failure"]:
        return "failed"
    if vm["newest"] is None:
        return "none"
    due = _due(job, now)
    if due and running is None and vm["newest"] < due - min(BACKUP_SLACK, job["period"] // 2):
        return "missed"
    return "ok"


def _backups_model(prox, snapshots, now, commands):
    """The backups section: each job with when it runs next, each VM's state (ok, failed, missed, none yet, left out
    of its job, missing, unknown) and ages, and the cluster's etcd snapshots. None when they were not read."""
    found = prox.get("backups")
    if found is None:
        return None
    jobs = [j | {"next_in": j["next_run"] - now if j["next_run"] else None} for j in found["jobs"]]
    by_id = {j["id"]: j for j in jobs}
    unknown = any(j["on_host"] is None for j in jobs)
    vms = []
    for vm in found["vms"]:
        failure = vm["failure"]
        if failure and vm["newest"] is not None and vm["newest"] >= failure["time"]:
            failure = None  # a backup made since
        vm = vm | {"failure": failure}
        state = _backup_state(vm, by_id.get(vm["job"]), unknown, found["running"], now)
        vms.append(
            vm
            | {
                "state": state,
                "age": now - vm["newest"] if vm["newest"] is not None else None,
                "failed_ago": now - failure["time"] if failure else None,
                "due_ago": now - _due(by_id.get(vm["job"]), now) if state == "missed" else None,
            }
        )
    etcd = None
    if snapshots is not None:
        times = []
        for name in snapshots.get("files") or []:
            match = ETCD_SNAPSHOT.search(str(name))
            if match:
                times.append(int(datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).timestamp()))
        etcd = {
            "dir": snapshots.get("dir", ""),
            "count": len(times),
            "age": now - max(times) if times else None,
            "command": commands.get("etcd_snapshot", ""),
        }
    running = found["running"]
    return {"jobs": jobs, "vms": vms, "running": now - running if running is not None else None, "etcd": etcd}


def _labels(vms):
    return and_list(f"{vm['vmid']} {vm['name']}".strip() for vm in vms)


def _backup_attention(model, commands):
    out = []
    jobs, vms = model["jobs"], [vm for vm in model["vms"] if vm["state"] != "missing"]
    if not jobs:
        if vms:
            text = f"nothing is backed up: no backup job covers {_labels(vms)}"
            out.append(_item("todo", "backup", text, commands.get("backup_target", "")))
        return out
    for job in jobs:
        if job["on_host"] is None:
            continue
        if not job["on_host"]:
            text = f"the backup job {job['id']} is not on the host"
        elif not job["enabled"]:
            text = f"the backup job {job['id']} is disabled"
        elif job["storage"] != job["wanted_storage"]:
            text = f"the backup job {job['id']} writes to {job['storage']}, not {job['wanted_storage']}"
        else:
            left = [vm for vm in vms if vm["state"] == "left out" and vm["vmid"] in job["wanted_vmids"]]
            text = f"the backup job {job['id']} leaves out {_labels(left)}" if left else ""
        if text:
            out.append(_item("todo", "backup", text, commands.get("backup", "")))
    failed = {}
    for vm in vms:
        if vm["state"] == "failed":
            failed.setdefault((vm["failure"]["reason"], vm["failed_ago"]), []).append(vm)
    for (reason, ago), group in failed.items():
        text = f"the backup{'s' if len(group) > 1 else ''} of {_labels(group)} failed {_ago(ago)} ago: {reason}"
        if len(group) == 1 and group[0]["age"] is not None:
            text += f"; the last good one is {_ago(group[0]['age'])} old"
        elif len(group) == 1:
            text += "; it has none"
        out.append(_item("problem", "backup", text))
    for job in jobs:
        missed = [vm for vm in vms if vm["state"] == "missed" and vm["job"] == job["id"]]
        if missed:
            text = f"{job['id']}'s run due {_ago(missed[0]['due_ago'])} ago made no backup of {_labels(missed)}"
            out.append(_item("problem", "backup", text))
        none = [vm for vm in vms if vm["state"] == "none" and vm["job"] == job["id"]]
        if none:
            text = f"{_labels(none)} {'has' if len(none) == 1 else 'have'} no backup yet"
            if job["next_in"] is not None and job["next_in"] > 0:
                text += f": {job['id']} runs next in {_uptime(job['next_in'])}"
            out.append(_item("todo", "backup", text))
    return out


def unknown_types(types):
    """The names in `types` that are no section of the report."""
    return [t for t in types or [] if t not in TYPES]


def types_shown(types):
    """The sections `types` asks for, in the report's order; none asked for means every one."""
    return [t for t in TYPES if not types or t in types]


# What the report is worked out from: the Proxmox host's findings (proxmox, and tailscale, its Tailscale), the
# cluster's (cluster, etcd_snapshots, the snapshot files on this machine, and tailnet_dns, this machine's own
# Tailscale's view of the tailnet's DNS, read with the cluster since only the cluster's apps need it), the NAS's (nas),
# the router's (router), and from this machine the apps' probes. Each host reads only the sources the sections shown
# need, so just status nas reads neither the Proxmox host nor the cluster.
SOURCES = ("proxmox", "tailscale", "tailnet_dns", "cluster", "etcd_snapshots", "probes", "nas", "router")
HOST_SOURCES = {
    "proxmox": ("proxmox", "tailscale"),
    "cluster": ("cluster", "etcd_snapshots", "tailnet_dns"),
    "nas": ("nas",),
    "router": ("router",),
}


def section_sources(section, types=()):
    """The sources a section of the report is worked out from, when `types` are the sections shown. The apps list Home
    Assistant's VM and say when the cluster's VMs are stopped, as the cluster does; the VMs and the storage show what
    the cluster says of its nodes; the cluster's TLS line comes from the probes, which ask only when the apps are
    shown; the apps say how they answer from the tailnet when Tailscale is shown too; the router's leases say which
    reserved machine without one is a stopped VM."""
    shown = types_shown(types)
    tailscale = ("tailscale", "tailnet_dns")
    probes = ("probes",) if "apps" in shown else ()
    return {
        "apps": ("proxmox", "cluster", "probes", *(tailscale if "tailscale" in shown else ())),
        "admin": ("tailscale",),
        "tailscale": (*tailscale, "cluster"),
        "vms": ("proxmox", "cluster"),
        "storage": ("proxmox", "cluster"),
        "backups": ("proxmox", "etcd_snapshots"),
        "cluster": ("proxmox", "cluster", *probes),
        "nas": ("nas",),
        "router": ("router", "proxmox"),
    }[section]


def sources(types=()):
    """The sources the sections `types` asks for are worked out from, in SOURCES' order."""
    needed = {s for t in types_shown(types) for s in section_sources(t, types)}
    return [s for s in SOURCES if s in needed]


def host_reads(source, types=()):
    """What the host whose status_source is `source` reads for the sections `types` asks for: none, some or all of
    the sources it has."""
    needed = sources(types)
    return [s for s in HOST_SOURCES.get(source, ()) if s in needed]


# Whose findings say each source, by the label just status gives each host (proxmox, cluster, nas, router): the Proxmox
# host's say its Tailscale (in status_early, before its own reads), the cluster's this machine's view of the tailnet's
# DNS with its own reads, and the probes come from the cluster's (its apps) and the Proxmox host's (Home Assistant's
# VM), both asked from this machine.
SOURCE_HOSTS = {
    "proxmox": ("proxmox",),
    "tailscale": ("proxmox",),
    "tailnet_dns": ("cluster",),
    "cluster": ("cluster",),
    "etcd_snapshots": ("cluster",),
    "probes": ("cluster", "proxmox"),
    "nas": ("nas",),
    "router": ("router",),
}


def merge(found):
    """What the hosts found (each one's status_found, in a list), as one {source: findings} for status_report, every
    host's probes together."""
    out, probes = {}, []
    for each in found or []:
        for key, value in (each or {}).items():
            if key == "probes":
                probes += value or []
            else:
                out[key] = value
    return out | {"probes": probes}


def sections_expected(setup, types=()):
    """The sections shown that this setup can have: the NAS's only with a NAS, the router's only with a router, the
    cluster's only with a cluster, the apps only with a cluster or Home Assistant."""
    setup = setup or {}
    can = {
        "nas": setup.get("nas"),
        "router": setup.get("router"),
        "cluster": setup.get("cluster"),
        "apps": setup.get("cluster") or setup.get("home_assistant"),
    }
    return [t for t in types_shown(types) if can.get(t, True)]


def _host_of(url):
    return url.split("://", 1)[-1].split("/", 1)[0].rsplit("@", 1)[-1].split(":", 1)[0]


def _app_rows(clu, prox, probes):
    """Each app's row: its state and version, and its URLs with what they answered here. An https URL's http twin is
    listed too when it answers by itself rather than redirecting to https (Jellyfin's, for TV apps)."""
    by_url = {p.get("url"): p for p in probes or []}
    rows = []
    for app in clu.get("apps") or []:
        urls = []
        for url in app["urls"]:
            probe = by_url.get(url["url"]) or {}
            urls.append({"url": url["url"], "http": probe.get("status"), "error": probe.get("error", "")})
            plain = by_url.get(_plain(url["url"])) or {}
            code = plain.get("status")
            redirected = code in REDIRECTS and str(plain.get("location", "")).startswith("https://")
            if code and code < 400 and not redirected:
                urls.append({"url": _plain(url["url"]), "http": code, "error": ""})
        urls += [{"url": stream, "http": None, "error": ""} for stream in app.get("streams") or []]
        keep = ("name", "group", "deployment", "state", "detail", "version", "wanted", "ready", "restarts", "since")
        rows.append({k: app.get(k) for k in keep} | {"urls": urls, "databases": app.get("databases") or []})
    for vm in prox.get("vms") or []:
        app = vm.get("app")
        if not app:
            continue
        probe = by_url.get(app["url"]) or {}
        release = re.search(r"\d+(?:\.\d+)+", vm.get("os") or "")
        rows.append(
            {
                "name": app["name"],
                "group": f"VM {vm['vmid']}",
                "deployment": "",
                "state": vm["status"] if vm["status"] in ("running", "missing") else "stopped",
                "detail": "",
                "version": release.group(0) if release else "",
                "wanted": 1,
                "ready": 1 if vm["status"] == "running" else 0,
                "restarts": 0,
                "since": "",
                "urls": [{"url": app["url"], "http": probe.get("status"), "error": probe.get("error", "")}]
                if app["url"]
                else [],
                "databases": [],
            }
        )
    return rows


def _dns(clu, probes):
    """Whether this machine resolves each app's host name to the address Traefik answers on."""
    expected = {}
    for app in clu.get("apps") or []:
        for url in app["urls"]:
            if url.get("address"):
                expected.setdefault(url["host"], url["address"])
    if not expected:
        return None
    resolved = {}
    for probe in probes or []:
        resolved.setdefault(_host_of(probe.get("url", "")), probe)
    missing, wrong = [], {}
    for host, address in sorted(expected.items()):
        probe = resolved.get(host)
        if probe is None:
            continue
        if not probe.get("resolved"):
            missing.append(host)
        elif address not in probe["resolved"]:
            wrong[host] = probe["resolved"]
    addresses = sorted(set(expected.values()))
    asked = [h for h in expected if h in resolved]
    if not asked:
        return None
    state = "ok" if not missing and not wrong else "missing" if len(missing) == len(asked) else "partly"
    return {"state": state, "address": addresses[0], "asked": len(asked), "missing": missing, "wrong": wrong}


def _traefik(clu):
    """The address the apps' Ingresses say Traefik answers on, the most common if they differ."""
    addresses = [u["address"] for a in clu.get("apps") or [] for u in a["urls"] if u.get("address")]
    return max(sorted(set(addresses)), key=addresses.count) if addresses else ""


def _closed(allowlist):
    """Whether an allowed range lets in nobody but this machine itself (Traefik's start, 127.0.0.1/32)."""
    ranges = [part.strip() for part in str(allowlist or "").split(",") if part.strip()]
    return bool(ranges) and all(r.startswith("127.") or r == "::1/128" for r in ranges)


def _tls(clu, probes, now):
    """The certificate Traefik serves, and which Certificate it is, matched by its expiry."""
    served = next((p["certificate"] for p in probes or [] if p.get("certificate")), None)
    if served is None:
        return None
    expiry = _when(served.get("not_after"))
    match = next(
        (
            c
            for c in clu.get("certificates") or []
            if expiry and _when(c.get("not_after")) and abs(_when(c["not_after"]) - expiry) < 2
        ),
        None,
    )
    return {
        "issuer": served.get("issuer", ""),
        "not_after": served.get("not_after", ""),
        "days_left": _days_left(served.get("not_after"), now),
        "certificate": match["name"] if match else "",
        "renewal": match["renewal"] if match else "",
    }


def _apps_attention(rows, dns, clu, tls, commands, kubeconfig):
    out, suspended = [], []
    kubectl = f"kubectl --kubeconfig {kubeconfig}" if kubeconfig else "kubectl"
    for row in rows:
        for part in [row, *({**db, "group": row["group"], "name": f"{row['name']} db"} for db in row["databases"])]:
            if part["state"] == "failing":
                crashed = "CrashLoopBackOff" in part["detail"] or "RunContainerError" in part["detail"]
                command = (
                    f"{kubectl} -n {part['group']} logs deploy/{part['deployment']} --previous"
                    if crashed
                    else f"{kubectl} -n {part['group']} get events --sort-by=.lastTimestamp"
                )
                out.append(_item("problem", part["name"], part["detail"], command))
            elif part["state"] == "not applied":
                out.append(_item("problem", part["name"], f"Flux did not apply it: {part['detail']}"))
            elif part["state"] == "waiting":
                out.append(_item("todo", part["name"], part["detail"], commands.get("secrets", "")))
            elif part["state"] == "stopped" and part.get("deployment"):
                out.append(_item("todo", part["name"], "is scaled to zero, though not by just suspend"))
        if row["state"] == "suspended":
            suspended.append(row)
        elif row["state"] == "running" and row.get("deployment"):
            failed = [u for u in row["urls"] if u["url"].startswith("https://") and (u["http"] or 0) >= 500]
            if failed:
                text = f"answers {failed[0]['http']} through Traefik, though its pods are ready"
                out.append(_item("problem", row["name"], text))
    if suspended:
        names = [r["name"] for r in suspended]
        dates = sorted(r["since"][:10] for r in suspended if r.get("since"))
        text = f"{and_list(names)} {'is' if len(names) == 1 else 'are'} suspended"
        text += f" since {dates[0]}" if dates else ""
        command = commands.get("resume", "").replace("{names}", ",".join(names))
        out.append(_item("todo", "suspended", text, command))
    https = [u for r in rows if r.get("deployment") for u in r["urls"] if u["url"].startswith("https://")]
    if https and all(u["error"] for u in https) and dns:
        out.append(_item("problem", "traefik", f"{dns['address']} did not answer from here: {https[0]['error']}"))
    elif _closed(clu.get("allowlist")):
        text = f"Traefik lets in {clu['allowlist']} alone, so every app answers 403 until first visits are done"
        out.append(_item("todo", "allowlist", text, commands.get("allowlist", "")))
    if dns and dns["missing"]:
        count, total = len(dns["missing"]), dns["asked"]
        names = (
            "the apps' names do not"
            if dns["state"] == "missing"
            else f"{and_list(dns['missing'])} {'does' if count == 1 else 'do'} not"
            if count <= 2
            else f"{count} of the apps' {total} names do not"
        )
        out.append(
            _item(
                "todo",
                "dns",
                f"{names} resolve on this machine",
                f"a wildcard record for {dns['address']} in the router's DNS, or the /etc/hosts lines under APPS",
            )
        )
    for host, found in sorted((dns or {}).get("wrong", {}).items()):
        out.append(_item("todo", "dns", f"{host} resolves to {', '.join(found)} here, not Traefik's {dns['address']}"))
    if tls and clu.get("certificates") and not tls["certificate"]:
        text = f"Traefik serves a certificate from {tls['issuer'] or 'an unknown issuer'}, not the cluster's own"
        out.append(_item("todo", "tls", text))
    return out


def _nas_model(found, now):
    """The NAS's findings with the ages the report shows: each pool's last scrub and each snapshot task's last run,
    seconds before `now`."""

    def age(when):
        seconds = _when(when)
        return None if seconds is None or not now else max(int(now - seconds), 0)

    pools = []
    for pool in found.get("pools") or []:
        scan = pool.get("scan") or {}
        pools.append(pool | {"scanned_ago": age(scan.get("end_time")) if scan.get("state") == "FINISHED" else None})
    snapshots = [t | {"ago": age(t["last_run"])} for t in found.get("snapshots") or []]
    backups = {key: [b | {"ago": age(b["last_backup"])} for b in found.get(key) or []] for key in BACKUP_WORDS}
    return found | {"pools": pools, "snapshots": snapshots, **backups}


def _nas_attention(found, commands):
    out = []
    if not found["ready"]:
        out.append(_item("problem", "nas", "TrueNAS is not ready: its middleware is still starting"))
    if found.get("bootstrap"):
        text = "the NAS answered on its bootstrap address, not its static one"
        out.append(_item("todo", "nas", text, commands.get("nas", "")))
    release, version = found.get("release"), found.get("version", "")
    if release and version and ".".join(version.split(".")[:2]) != release:
        text = f"the NAS runs TrueNAS {version}, and its configuration is written for {release}"
        out.append(_item("todo", "nas", text, commands.get("nas_release", "")))
    if found.get("pending_network"):
        text = "TrueNAS holds interface changes that were never committed"
        out.append(_item("todo", "nas", text, commands.get("nas_network", "")))
    drift = found.get("clock_drift")
    if drift is not None and abs(drift) >= CLOCK_DRIFT:
        text = f"the NAS's clock is {_drift_text(abs(drift))} {'behind' if drift < 0 else 'ahead of'} this machine's"
        out.append(_item("todo", "nas", text, commands.get("nas_clock", "")))
    disks = {}
    for disk in found.get("disks") or []:
        disks.setdefault(disk["pool"], []).append(disk)
    for pool in found.get("pools") or []:
        name = pool["name"]
        if not pool["healthy"] or pool["status"] != "ONLINE":
            faulty = any(_error_counts(disk) for disk in disks.get(name, []))
            command = commands.get("nas_disk_errors", "") if faulty else ""
            out.append(_item("problem", name, _pool_problem(pool, disks.get(name, [])), command))
        fraction = pool["used"] / pool["total"] if pool["total"] else 0
        if fraction >= STORAGE_TODO:
            text = f"the pool is {fraction:.0%} full: {_sizes(pool['used'], pool['total'])}"
            out.append(_item("problem" if fraction >= STORAGE_PROBLEM else "todo", name, text))
        scan, scrub = pool.get("scan") or {}, pool.get("scrub") or {}
        if scan.get("function") == "SCRUB" and scan.get("state") == "FINISHED" and scan.get("errors"):
            errors = scan["errors"]
            text = f"its last scrub found {errors} error{'s' if errors != 1 else ''}"
            out.append(_item("problem", name, text))
        if not scrub.get("enabled"):
            out.append(_item("todo", name, "no scrub task scrubs it", commands.get("nas", "")))
        elif pool.get("scanned_ago") is not None and scrub.get("threshold"):
            days = pool["scanned_ago"] // DAY
            if days > scrub["threshold"] + SCRUB_GRACE_DAYS:
                text = f"its last scrub was {days} d ago, though its task scrubs every {scrub['threshold']} d"
                out.append(_item("todo", name, text))
    for disk in found.get("disks") or []:
        name, temp, critical = disk["name"], disk.get("temp"), disk.get("critical")
        # At or above its critical temperature, TrueNAS's own alert says so among the alerts. A disk's errors are its
        # pool's problem, above: ZFS calls a pool with any of them not healthy.
        if _hot(disk) and temp < critical:
            text = f"the disk is at {temp} °C, within {DISK_HOT_MARGIN} °C of its critical temperature"
            out.append(_item("todo", name, f"{text} of {critical} °C", commands.get("nas_disk_heat", "")))
    for task in found.get("snapshots") or []:
        if task["enabled"] and task["state"] == "ERROR":
            text = f"the {task['every']} snapshots of {task['dataset']} failed: {task['error'] or 'no reason given'}"
            out.append(_item("problem", "snapshots", text))
    for alert in found.get("alerts") or []:
        if alert["level"] in NAS_ALERT_PROBLEM + NAS_ALERT_TODO:
            level = "problem" if alert["level"] in NAS_ALERT_PROBLEM else "todo"
            out.append(_item(level, "nas", f"TrueNAS alerts ({alert['level'].lower()}): {alert['text']}"))
    nfs = found.get("nfs") or {}
    if nfs.get("shares") and nfs.get("state") != "RUNNING":
        count = nfs["shares"]
        text = f"the NFS service is {nfs.get('state', '').lower() or 'not running'}, so its {count} share"
        text += f"{'s are' if count != 1 else ' is'} not served"
        out.append(_item("problem", "nfs", text, commands.get("nas", "")))
    for address in found.get("unexpected_clients") or []:
        text = f"an NFS share is mounted from {address}, which is no machine of this setup"
        out.append(_item("problem", "nfs", text, commands.get("nas_clients", "")))
    smb = found.get("smb") or {}
    if smb.get("shares") and smb.get("state") != "RUNNING":
        count = smb["shares"]
        text = f"the SMB service is {smb.get('state', '').lower() or 'not running'}, so its {count} share"
        text += f"{'s are' if count != 1 else ' is'} not served"
        out.append(_item("problem", "smb", text, commands.get("nas", "")))
    for service in found.get("unexpected_services") or []:
        text = f"{SERVICE_NAMES.get(service, service)} is running, though the configuration keeps it stopped"
        out.append(_item("problem", "nas", text, commands.get("nas", "")))
    for key, words in BACKUP_WORDS.items():
        out += _machine_backup_attention(found.get(key) or [], words, commands)
    return out


def _machine_backup_attention(backups, words, commands):
    """What needs doing about the Macs' or the PCs' backups, in BACKUP_WORDS' `words`. A machine the configuration
    does not name is only listed, and so is a retired one, unless its share is still enabled, which the NAS play
    disables. A PC's backup files that were not read (`read` false, its share enabled on its dataset) are among the
    reads that failed, and its backup is then neither late nor never written."""
    out = []
    machine, share = words["machine"], words["share"]
    for backup in backups:
        name, deploy = backup["name"], commands.get("nas", "")
        if backup["configured"] and backup["retired"] and backup["share_found"] and backup["enabled"]:
            out.append(_item("todo", name, f"{machine} is retired, but its {share} is still enabled", deploy))
        if not backup["configured"] or backup["retired"]:
            continue
        if not backup["share_found"]:
            out.append(_item("todo", name, f"the NAS has no {share} of this name yet", deploy))
            continue
        if not backup["enabled"]:
            out.append(_item("problem", name, f"its {share} is disabled, so {machine} cannot back up", deploy))
        if not backup["dataset_found"]:
            text = f"its dataset {backup['dataset']} is missing, so {machine} cannot back up"
            out.append(_item("problem", name, text, deploy))
            continue
        fraction = backup["used"] / backup["quota"] if backup["quota"] else 0
        if fraction >= STORAGE_TODO:
            text = (
                f"its {words['backup']} is {fraction:.0%} of its quota: {_sizes(backup['used'], backup['quota'])}, "
                f"its snapshots {_sizes(backup['snapshots_used'])}"
            )
            level = "problem" if fraction >= STORAGE_PROBLEM else "todo"
            out.append(_item(level, name, text, commands.get(words["quota"], "")))
        if not backup["enabled"] or not backup.get("read", True):
            # Its backups stopped with its share, which is said above, and a disabled share's time is never read; a PC's
            # files that could not be read are among the reads that failed.
            continue
        if not backup["last_backup"]:
            out.append(_item("todo", name, words["none"], commands.get(words["command"], "")))
        elif _late(backup):
            text = words["late"].format(days=backup["ago"] // DAY)
            out.append(_item("todo", name, text, commands.get(words["command"], "")))
    return out


def _router_model(found, prox, now):
    """The router's findings with what the report works out: when its last update check was and its newest backup was
    made, seconds before `now`; whether that backup is its running revision; whether its leases are judged (the LAN's
    DHCP is Dnsmasq's and it runs); and each reserved machine's VM state, from the Proxmox host's VMs by name."""

    def age(seconds):
        return None if seconds is None or not now else max(int(now - seconds), 0)

    updates = found.get("updates")
    if updates and updates.get("checked"):
        updates = updates | {"checked_ago": age(_when(updates.get("last_check")))}
    backup = found.get("backup")
    if backup:
        stored, running = backup.get("stored") or {}, backup.get("router") or {}
        in_sync = bool(stored) and stored.get("id") == running.get("id")
        # The role's backup stage refuses such a router (library/opnsense_backup.py's decide(): diverged).
        backup = backup | {"in_sync": in_sync, "diverged": not in_sync and stored.get("in_history") is False}
        backup |= {"stored_ago": age(stored.get("time")) if stored else None}
    vms = {vm.get("name"): vm.get("status") or "" for vm in (prox or {}).get("vms") or [] if vm.get("name")}
    leases = found.get("leases")
    if leases is not None:
        leases = [m | {"vm": vms.get(m.get("name"), "")} for m in leases]
    judged = leases is not None and found.get("dhcp") and found.get("isc") is not True and found["dnsmasq"] == "running"
    return found | {"updates": updates, "backup": backup, "leases": leases, "leases_judged": bool(judged)}


def _fraction(disk):
    size = (disk.get("used") or 0) + (disk.get("available") or 0)
    return disk["used"] / size if size else 0


def _router_attention(found, commands):
    out = []
    version, series, tested = found.get("version"), found.get("series"), found.get("tested")
    untested = bool(version and series and tested and series not in tested)
    if untested:
        text = (
            f"the router runs OPNsense {version}, of a series roles/opnsense was not tested on ({', '.join(tested)}), "
        )
        text += "so just deploy router changes neither its DNS records nor its DHCP"
        out.append(_item("todo", "router", text, commands.get("router_release", "")))
    for refused in found.get("refused") or []:
        parts = refused["parts"]
        text = f"the router's API key lacks {refused['privilege']}, so its {and_list(parts)} "
        text += f"{'is' if len(parts) == 1 else 'are'} not read"
        if untested:
            # roles/opnsense's privilege stage refuses a grant on such a series, so the release's item says what to do.
            out.append(
                _item("todo", "router", text + ", and just deploy router grants it only once the series is tested")
            )
            continue
        out.append(_item("todo", "router", text, commands.get("router_privileges", "")))
    updates = found.get("updates") or {}
    if updates.get("checked") and updates.get("connection") not in ("", "ok"):
        text = f"the router's last update check failed: its mirror is {updates['connection']}"
        out.append(_item("todo", "router", text, commands.get("router_update", "")))
    elif updates.get("checked") and (updates.get("packages") or updates.get("sets")):
        count = updates.get("packages") or updates.get("sets")
        text = f"{count} update{'s' if count != 1 else ''} wait{'s' if count == 1 else ''} on the router"
        if updates.get("checked_ago") is not None:
            text += f", found {_ago(updates['checked_ago'])} ago"
        out.append(_item("todo", "router", text, commands.get("router_update", "")))
    drift = found.get("clock_drift")
    if drift is not None and abs(drift) >= CLOCK_DRIFT:
        text = f"the router's clock is {_drift_text(abs(drift))} {'behind' if drift < 0 else 'ahead of'} this machine's"
        out.append(_item("todo", "router", text))
    for disk in found.get("disks") or []:
        fraction = _fraction(disk)
        if fraction >= STORAGE_TODO:
            size = (disk.get("used") or 0) + (disk.get("available") or 0)
            text = f"the router's {disk['mountpoint']} is {fraction:.0%} full: {_sizes(disk['used'], size)}"
            out.append(_item("problem" if fraction >= STORAGE_PROBLEM else "todo", "router", text))
    unbound = found.get("unbound")
    if unbound is not None and unbound != "running":
        text = f"Unbound is {unbound or 'not running'} on the router, so the LAN's names do not resolve"
        out.append(_item("problem", "router", text, commands.get("router", "")))
    if found.get("dhcp") and found.get("isc"):
        text = "ISC's DHCP still serves the LAN: its takeover by Dnsmasq is not done"
        out.append(_item("todo", "router", text, commands.get("router_dhcp", "")))
    elif found.get("dhcp") and found.get("isc") is False and found.get("dnsmasq") not in (None, "running"):
        text = f"Dnsmasq is {found['dnsmasq'] or 'not running'} on the router, so the LAN's DHCP leases nothing"
        out.append(_item("problem", "router", text, commands.get("router", "")))
    for machine in (found.get("leases") or []) if found.get("leases_judged") else []:
        name, reserved = machine["name"], machine.get("address") or ""
        addresses = [lease["address"] for lease in machine.get("leased") or []]
        if reserved and addresses and reserved not in addresses:
            text = f"the router leases it {and_list(addresses)}, not its reserved {reserved}"
            out.append(_item("problem", name, text, commands.get("router", "")))
        if machine.get("taken"):
            out.append(_item("problem", name, f"its reserved address {reserved} is leased to another machine"))
        if not addresses and machine.get("vm") == "running":
            out.append(_item("todo", name, "its VM runs, but the router has leased it no address"))
    backup = found.get("backup")
    if backup and not backup.get("stored"):
        out.append(_item("todo", "router", "the router's configuration has no backup yet", commands.get("router", "")))
    elif backup and backup.get("diverged"):
        text = "the router's history no longer holds its newest backup: it was restored or reinstalled since, or it "
        text += "has made more revisions than it keeps, and just deploy router refuses to back it up"
        out.append(_item("todo", "router", text, commands.get("router_backup", "")))
    elif backup and not backup.get("in_sync"):
        text = "the router's configuration changed since its newest backup"
        out.append(_item("todo", "router", text, commands.get("router", "")))
    return out


def _late(backup):
    """Whether a Mac's or a PC's backup's newest is BACKUP_LATE_DAYS old or more."""
    return backup.get("ago") is not None and backup["ago"] // DAY >= BACKUP_LATE_DAYS


def _hot(disk):
    """Whether a disk reads DISK_HOT_MARGIN degrees below its own critical temperature or nearer, or above it, in the
    whole degrees the report shows; never without a critical temperature above 0."""
    temp, critical = disk.get("temp"), disk.get("critical")
    return temp is not None and critical is not None and critical > 0 and temp >= critical - DISK_HOT_MARGIN


def _error_counts(disk):
    """A disk's errors as the report words them: 1 read, 2 write, 3 checksum; none that are 0."""
    return [f"{disk[key]} {key.split('_')[0]}" for key in ERROR_COUNTS if disk.get(key)]


def _faults(disk):
    """What is wrong with a disk, as its line and its pool's problem word it: gone, a state other than ONLINE, then
    ZFS's error counts (faulted, 1 checksum; gone, unavail)."""
    status = disk.get("status") or ""
    gone = ["gone"] if disk.get("gone") else []
    return gone + ([status.lower()] if status and status != "ONLINE" else []) + _error_counts(disk)


def _pool_problem(pool, disks):
    """Why a pool that is not healthy is a problem: its state, the disks of it that ZFS counts errors on, and
    TrueNAS's own words. Any count on a disk that is not a spare makes ZFS call its pool not healthy (FAILING_DEV), so
    a disk's errors are said here, never as an item of their own."""
    text = f"the pool is {pool['status'] or 'not healthy'}"
    faulty = [d for d in disks if _error_counts(d)]
    if faulty:
        text += ", with errors on " + and_list(f"{d['name']} ({', '.join(_faults(d))})" for d in faulty)
    return text + (f": {pool['detail']}" if pool["detail"] else "")


def _drift_text(seconds):
    """How far apart two clocks are: in seconds under ten minutes, as an age above."""
    return f"{seconds} s" if seconds < 600 else _ago(seconds)


def _network_of(address, networks):
    """The network of `networks` (CIDR strings) that holds `address`, or "": also for a name, which none holds."""
    try:
        ip = ipaddress.ip_address(str(address))
    except ValueError:
        return ""
    for network in networks:
        try:
            if ip in ipaddress.ip_network(str(network).strip(), strict=False):
                return network
        except ValueError:
            continue
    return ""


def _forwarded(tail, advertised):
    """The prefixes the host's guard forwards tailnet clients to: its table's routes as loaded, else as configured.
    The host may advertise them wider (proxmox_tailscale_advertise_wider), and the rest of the wider prefix it drops,
    so an address there is outside the routes, though an advertised route holds it."""
    return list((tail.get("guard") or {}).get("routes") or tail.get("guard_routes") or advertised)


def _tailnet_dns(read, suffix, domain):
    """Where the tailnet's split DNS sends the apps' domain (or a parent of it), as this machine's Tailscale has it
    from the coordination server: a list of resolvers, empty for none, or None when this machine runs no Tailscale
    on the node's tailnet, so that nothing can be said."""
    if not domain or not suffix or not isinstance(read, dict) or read.get("rc") != 0:
        return None
    try:
        data = json.loads(read.get("stdout") or "{}")
    except ValueError:
        return None
    if not isinstance(data, dict) or (data.get("CurrentTailnet") or {}).get("MagicDNSSuffix") != suffix:
        return None
    routes = data.get("SplitDNSRoutes") or {}
    labels = domain.strip(".").split(".")
    for i in range(len(labels)):
        resolvers = routes.get(".".join(labels[i:]) + ".")
        if resolvers:
            return [r.get("Addr", "") for r in resolvers if isinstance(r, dict)]
    return []


def _tailscale_model(state, admin, traefik, domain, allowlist, workstation):
    """The Proxmox host's Tailscale as roles/proxmox_tailscale's status entry point read it, with how the apps answer
    from the tailnet: through a route this host serves that holds Traefik's address, tailnet clients arriving as the
    host's own address (which admin's tailscale_node page gives) when it masquerades them, which Traefik's allowed
    range must let in; and where the tailnet's split DNS sends the apps' domain, from this machine's Tailscale."""
    if not state:
        return None
    model = dict(state)
    if state.get("unread") or not state.get("running"):
        return model
    advertised = [r["route"] for r in state.get("routes") or [] if r["advertised"]]
    served = [r["route"] for r in state.get("routes") or [] if r["served"]]
    node = next((a for a in admin or [] if a.get("tailscale_node")), None)
    model["node_address"] = _host_of(node["url"]) if node else ""
    reach = None
    if traefik:
        route = _network_of(traefik, advertised) if _network_of(traefik, _forwarded(state, advertised)) else ""
        if not advertised:
            reach = {"state": "no route"}
        elif not route:
            reach = {"state": "outside", "address": traefik}
        elif route not in served:
            reach = {"state": "not served", "route": route}
        else:
            snat = state.get("snat", True) is not False
            source = model["node_address"] if snat else ""
            reach = {
                "state": "served",
                "route": route,
                "source": source,
                "allowed": bool(_network_of(source, str(allowlist or "").split(","))) if source else None,
            }
        if advertised:
            reach["split_dns"] = _tailnet_dns(workstation, state.get("suffix"), domain)
            reach["domain"] = domain
    model["reach"] = reach
    return model


def _admin_pages(admin, tail):
    """The admin pages, each with how it answers from the tailnet when the host runs Tailscale: the page the node
    serves itself at its tailnet name, every other through a route this host serves, on the ports its guard allows."""
    pages = [dict(a) for a in admin or []]
    if not tail or not tail.get("running") or tail.get("backend") != "Running":
        return pages
    advertised = [r["route"] for r in tail.get("routes") or [] if r["advertised"]]
    served = [r["route"] for r in tail.get("routes") or [] if r["served"]]
    guard = tail.get("guard") or {}
    for page in pages:
        host = _host_of(page.get("url", ""))
        if page.get("tailscale_node"):
            page["tailnet"] = page["url"].replace(host, tail["dns_name"], 1) if tail.get("dns_name") else ""
            continue
        route = _network_of(host, advertised) if _network_of(host, _forwarded(tail, advertised)) else ""
        if not advertised:
            page["tailnet"] = "not without a route"
        elif not route:
            page["tailnet"] = "outside the routes"
        elif route not in served:
            page["tailnet"] = "route not served by this host"
        elif host in (guard.get("allow") or {}):
            page["tailnet"] = f"through the route, {', '.join(guard['allow'][host])} only"
        elif host in (guard.get("guarded") or []):
            page["tailnet"] = "through the route, nothing: guarded"
        else:
            page["tailnet"] = "through the route"
    return pages


def _tailscale_attention(tail, commands):
    """Problems and things to do about the Proxmox host's Tailscale. What only the admin console can fix comes from
    roles/proxmox_tailscale's own judgment, word for word as just deploy reports it; Tailscale's health warnings are
    only shown."""
    out = []
    deploy = commands.get("tailscale", "")
    if tail.get("unread"):
        return out
    if not tail.get("installed"):
        return [_item("todo", "tailscale", "Tailscale is not on the Proxmox host yet", deploy)]
    if not tail.get("running"):
        return [_item("problem", "tailscale", f"tailscaled does not answer on the Proxmox host: {tail['why']}", deploy)]
    backend = tail.get("backend")
    if backend == "NeedsLogin":
        out.append(
            _item(
                "todo",
                "tailscale",
                "the Proxmox host is not logged in to the tailnet",
                commands.get("tailscale_login", ""),
            )
        )
    elif backend == "Stopped":
        out.append(_item("problem", "tailscale", "Tailscale is stopped on the Proxmox host (tailscale down)", deploy))
    elif backend != "Running":
        out.append(
            _item("problem", "tailscale", f"Tailscale's backend on the Proxmox host is {backend or 'unknown'}", deploy)
        )
    guard = tail.get("guard") or {}
    if not guard.get("loaded"):
        out.append(
            _item(
                "problem", "tailscale", "the tailnet guard's table is not loaded, so tailscaled runs unguarded", deploy
            )
        )
    elif (
        sorted(guard.get("routes") or []) != sorted(tail.get("guard_routes") or [])
        or sorted(guard.get("guarded") or []) != sorted(set(tail.get("guard_hosts") or []))
        or {host: sorted(words) for host, words in (guard.get("allow_from") or {}).items()}
        != (tail.get("guard_allow_from") or {})
    ):
        out.append(
            _item(
                "todo", "tailscale", "the tailnet guard on the host is not the one this configuration describes", deploy
            )
        )
    advertised = [r["route"] for r in tail.get("routes") or [] if r["advertised"]]
    if advertised and tail.get("forwarding") is False:
        out.append(
            _item(
                "problem",
                "tailscale",
                f"the host forwards no IPv4, so {and_list(advertised)} "
                f"lead{'s' if len(advertised) == 1 else ''} nowhere",
                deploy,
            )
        )
    if tail.get("differ"):
        out.append(
            _item("todo", "tailscale", f"the host's Tailscale preferences differ: {', '.join(tail['differ'])}", deploy)
        )
    if backend == "Running":
        for item in tail.get("console") or []:
            if item["kind"] != "health":
                out.append(_item("todo", "tailscale", item["text"]))
    reach = tail.get("reach") or {}
    if reach.get("split_dns") == []:
        text = (
            f"the tailnet has no split DNS for {reach['domain']}: away from home, its clients do not resolve the apps"
        )
        out.append(_item("todo", "tailscale", text, commands.get("split_dns", "")))
    return out


def _written(policy):
    """When this setup last wrote the tailnet's policy, as a phrase ("on 2026-12-30 10:15 UTC"), "" when unknown."""
    written = str(policy.get("written") or "")
    return f"on {written[:10]} {written[11:16]} UTC" if written else ""


def _policy_attention(policy, commands):
    """Things to do about the tailnet's policy, as roles/tailscale_policy's status entry point read it: a change to
    write, or a policy the next run refuses, which just check tailnet shows the differences of."""
    state, check = policy.get("state"), commands.get("tailnet_policy_check", "")
    stays = "until tailscale_policy_extra in group_vars/all/local.yml holds what is meant to stay"
    if state == "pending":
        n = policy.get("changes") or 0
        text = f"the tailnet's policy differs from local.yml's: the next run writes {n} change{'s' if n != 1 else ''}"
        return [_item("todo", "tailscale", text, commands.get("tailnet_policy", ""))]
    if state == "invalid":
        return [_item("problem", "tailscale", f"the tailnet's policy does not render: {policy.get('why')}", check)]
    if state != "refused":
        return []
    kind = policy.get("kind")
    if kind == "edited":
        since = f" {_written(policy)}" if _written(policy) else ""
        text = f"the tailnet's policy was saved in the console since this setup wrote it{since}"
    elif kind == "another":
        text = f"the tailnet's policy was written by another setup, {policy.get('setup')}"
    else:
        text = "the tailnet's policy was written by hand, not by this project"
    return [_item("todo", "tailscale", f"{text}: the next run refuses it {stays}", check)]


def _version(text):
    return str(text or "").removeprefix("v")


def _cluster_attention(clu, commands):
    out = []
    for node in clu.get("nodes") or []:
        if not node["ready"]:
            out.append(_item("problem", node["name"], "the node is not Ready"))
        for pressure in node["pressure"]:
            out.append(_item("problem", node["name"], f"the node reports {pressure}"))
    etcd = clu.get("etcd")
    if etcd and (etcd["state"] != "Running" or etcd["health"] != "OK"):
        out.append(
            _item("problem", "etcd", f"etcd is {etcd['state'] or 'unknown'}, its health {etcd['health'] or '?'}")
        )
    flux = clu.get("flux")
    if flux and not flux["ready"]:
        out.append(_item("problem", "flux", f"the FluxInstance is not ready: {flux['message'] or 'no reason given'}"))
    for kind in ("kustomizations", "helmreleases"):
        for failing in (clu.get(kind) or {}).get("failing") or []:
            out.append(_item("problem", "flux", f"{failing['name']} is not ready: {failing['message']}"))
    pins, nodes = clu.get("pins") or {}, clu.get("nodes") or []
    talos = sorted({n["talos"] for n in nodes if n["talos"]})
    kubelet = sorted({_version(n["kubelet"]) for n in nodes if n["kubelet"]})
    behind = []
    if pins.get("talos") and talos and talos != [pins["talos"]]:
        behind.append(f"Talos {', '.join(talos)} where the pins say {pins['talos']}")
    if pins.get("kubernetes") and kubelet and kubelet != [_version(pins["kubernetes"])]:
        behind.append(f"Kubernetes {', '.join(kubelet)} where the pins say {_version(pins['kubernetes'])}")
    if behind:
        out.append(_item("todo", "talos", f"the nodes run {' and '.join(behind)}", commands.get("talos_upgrade", "")))
    for balancer in clu.get("balancers") or []:
        if not balancer["address"]:
            name = f"{balancer['namespace']}/{balancer['name']}"
            out.append(
                _item("problem", balancer["name"], f"the LoadBalancer {name} has no address: MetalLB gave it none")
            )
    for cert in clu.get("certificates") or []:
        if not cert["ready"]:
            out.append(_item("problem", "tls", f"{cert['name']} is not ready: {cert['message'] or 'no reason given'}"))
        elif cert["days_left"] is not None and cert["days_left"] < CERT_PROBLEM_DAYS:
            out.append(_item("problem", "tls", f"{cert['name']} expires in {cert['days_left']} d and was not renewed"))
    access = clu.get("access") or {}
    for which in ("talosconfig", "kubeconfig"):
        days = access.get(f"{which}_days")
        if days is None:
            continue
        if days < 0:
            out.append(
                _item(
                    "problem",
                    "access",
                    f"the {which}'s client certificate has expired",
                    commands.get("credentials", ""),
                )
            )
        elif days < RENEW_DAYS:
            text = f"the {which}'s client certificate expires in {days} d"
            out.append(_item("todo", "access", text, commands.get("credentials", "")))
    alerts = {}
    for alert in clu.get("alerts") or []:
        alerts.setdefault((alert["name"], alert["severity"]), []).append(alert)
    for (name, severity), group in alerts.items():
        subjects = and_list(sorted({a["subject"] for a in group if a["subject"]})) or "the cluster"
        level = "problem" if severity == "critical" else "todo"
        out.append(_item(level, "alert", f"{name} ({severity}) fires for {subjects}"))
    return out


def _with_guest_view(prox, clu):
    """The cluster's nodes with the guest's own memory and filesystems, from kubelet, in place of Proxmox's view."""
    if not prox or prox.get("unread") or not clu or clu.get("unread"):
        return prox
    nodes = {n["name"]: n for n in clu.get("nodes") or []}
    vms = []
    for vm in prox.get("vms") or []:
        node = nodes.get(vm.get("node"))
        if node and vm["status"] == "running":
            vm = dict(vm)
            if node.get("memory"):
                vm["memory"] = node["memory"] | {"view": "guest"}
            if node.get("filesystems"):
                vm["filesystems"] = [{k: f[k] for k in ("mount", "used", "total")} for f in node["filesystems"]]
        vms.append(vm)
    return prox | {"vms": vms}


def _volumes(clu):
    """The nodes' own volumes (Talos user volumes), as storages: every filesystem kubelet reports but /var."""
    out = []
    for node in (clu or {}).get("nodes") or []:
        for fs in node.get("filesystems") or []:
            if fs["mount"] != "/var":
                out.append(
                    {
                        "id": f"{node['name']} {fs['mount']}",
                        "type": "talos",
                        "status": "available",
                        "used": fs["used"],
                        "total": fs["total"],
                        "budget": None,
                        "claims": fs.get("claims") or [],
                    }
                )
    return out


def report(
    found, setup=None, types=(), read_at="", probes=None, admin=(), commands=None, now=0, tailnet_dns=None, hosts=None
):
    """The report: every source's findings, the attention list ranked (sources not read, problems, things to do),
    how many problems and things to do each section has, and the exit code. `found` is {source: findings}, as
    status_merge puts the hosts' together; a source without findings was never read. `types` narrows the sections;
    empty means every one. `probes` is what status_probe saw, `found`'s own probes when not given, `admin` the admin
    pages ({name, url, and tailscale_node for the page the Proxmox host serves itself}) to list, `commands` the
    commands to suggest by purpose (upgrade, proxmox_token, pveproxy, reboot, resume with {names}, talos_upgrade,
    credentials, allowlist, secrets, nas, nas_release, nas_network, nas_clock, nas_disk_heat, nas_disk_errors,
    nas_clients, time_machine, time_machine_quota, router, router_privileges, router_update, router_release,
    router_dhcp, router_backup, backup, backup_target, etcd_snapshot, tailscale, tailscale_login, split_dns,
    tailnet_policy, tailnet_policy_check, inventory), `now` seconds since the epoch, `tailnet_dns` what tailscale dns
    status --json said on this machine, if it runs Tailscale, `found`'s own when not given, and `hosts` the reading
    play's hosts by source, which says why a source the setup has was not read when the inventory has no host for it."""
    shown, setup, commands = types_shown(types), dict(setup or {}), dict(commands or {})
    needed = sources(types)
    found = found or {}
    probes = found.get("probes") if probes is None else probes
    tailnet_dns = found.get("tailnet_dns") if tailnet_dns is None else tailnet_dns
    attention, unread = {t: [] for t in TYPES}, []

    def not_read(source, what):
        if hosts is not None and source in hosts and not hosts[source]:
            text = f"{what} was not read: the inventory has no host for it"
            return _item("unread", source, text, commands.get("inventory", ""))
        return _item("unread", source, f"{what} was not read")

    prox = found.get("proxmox")
    if "proxmox" in needed and prox is None:
        unread.append(not_read("proxmox", "the Proxmox host"))
    elif "proxmox" in needed and prox.get("unread"):
        command = (
            commands.get("proxmox_token", "")
            if prox.get("token")
            else commands.get("pveproxy", "")
            if prox.get("unanswered")
            else ""
        )
        unread.append(_item("unread", "proxmox", f"the Proxmox host could not be read: {prox['unread']}", command))
    prox = prox or {}
    clu = found.get("cluster")
    if setup.get("cluster") and "cluster" in needed:
        stopped = [
            f"{vm['vmid']} {vm['name']}" for vm in prox.get("vms") or [] if vm.get("node") and vm["status"] != "running"
        ]
        if clu is None:
            unread.append(not_read("cluster", "the cluster"))
        elif clu.get("unread") and stopped:
            # Its VMs being stopped says why, and that is a thing to do already.
            clu = {"unread": clu["unread"], "stopped": stopped}
        elif clu.get("unread"):
            unread.append(_item("unread", "cluster", f"the cluster could not be read: {clu['unread']}"))
    clu = clu or {}
    readable = clu and not clu.get("unread")
    nas_found = found.get("nas")
    if setup.get("nas") and "nas" in needed:
        if nas_found is None:
            unread.append(not_read("nas", "the NAS"))
        elif nas_found.get("unread"):
            unread.append(_item("unread", "nas", f"the NAS could not be read: {nas_found['unread']}"))
    nas_found = nas_found or {}
    nas_read = nas_found and not nas_found.get("unread")
    if nas_read:
        nas_found = _nas_model(nas_found, now)
    router_found = found.get("router")
    if setup.get("router") and "router" in needed:
        if router_found is None:
            unread.append(not_read("router", "the router"))
        elif router_found.get("unread"):
            unread.append(_item("unread", "router", f"the router could not be read: {router_found['unread']}"))
    router_found = router_found or {}
    router_read = router_found and not router_found.get("unread")
    rows = _app_rows(clu if readable else {}, prox, probes)
    dns = _dns(clu, probes) if readable else None
    tls = _tls(clu, probes, now) if readable else None
    prox_read = prox and not prox.get("unread")
    if router_read:
        router_found = _router_model(router_found, prox if prox_read else {}, now)
    if "apps" in shown and readable:
        attention["apps"] += _apps_attention(rows, dns, clu, tls, commands, clu.get("kubeconfig", ""))
    if "vms" in shown and prox_read:
        attention["vms"] += _host_attention(prox, commands) + _vm_attention(prox)
    volumes = _volumes(clu) if readable else []
    if "storage" in shown:
        attention["storage"] += _storage_attention((prox.get("storages") or []) if prox_read else [])
        attention["storage"] += _storage_attention(volumes)
        for node in (clu.get("nodes") or []) if readable else []:
            for fs in node.get("filesystems") or []:
                if fs["mount"] == "/var":
                    attention["storage"] += _fill_attention(f"{node['name']} /var", fs["used"], fs["total"])
    backed_up = None
    if "backups" in shown and prox_read:
        backed_up = _backups_model(prox, found.get("etcd_snapshots"), now, commands)
        attention["backups"] += _backup_attention(backed_up, commands) if backed_up else []
    if "cluster" in shown and readable:
        attention["cluster"] += _cluster_attention(clu, commands)
    if "nas" in shown and nas_read:
        attention["nas"] += _nas_attention(nas_found, commands)
    if "router" in shown and router_read:
        attention["router"] += _router_attention(router_found, commands)
    tail = _tailscale_model(
        found.get("tailscale"),
        admin,
        _traefik(clu) if readable else "",
        _domain(rows),
        clu.get("allowlist") if readable else "",
        tailnet_dns,
    )
    if "tailscale" in shown and tail:
        attention["tailscale"] += _tailscale_attention(tail, commands)
        policy = tail.get("policy") or {}
        if policy.get("state") == "unread":
            unread.append(_item("unread", "tailscale", f"the tailnet's policy could not be read: {policy['why']}"))
        attention["tailscale"] += _policy_attention(policy, commands)
    # In the sections' order.
    flat = [a for t in TYPES for a in attention[t]]
    ranked = unread + [a for a in flat if a["level"] == "problem"] + [a for a in flat if a["level"] == "todo"]
    problems = sum(1 for a in ranked if a["level"] == "problem")
    return {
        "read_at": read_at,
        "setup": setup,
        "types": shown,
        "exit": 2 if unread else 1 if problems else 0,
        "attention": ranked,
        "counts": {
            t: {level: sum(1 for a in attention[t] if a["level"] == level) for level in ("problem", "todo")}
            for t in shown
        },
        "apps": rows,
        "traefik": _traefik(clu) if readable else "",
        "dns": dns,
        "tls": tls,
        "admin": _admin_pages(admin, tail),
        "proxmox": _with_guest_view({k: v for k, v in prox.items() if k != "backups"}, clu if readable else None) or {},
        "volumes": volumes,
        "backups": backed_up,
        "cluster": clu,
        "nas": nas_found,
        "router": router_found,
        "tailscale": tail,
    }


# -------------------------------------------------------------------------------------------- the text ---

WIDTH = 100
# What just status --mask puts in place of an address: four dotted numbers, and a run of hex digits with two colons or
# more, each an address only when ipaddress takes it for one, so that a version (25.10.7) or a time (10:00:00) stays.
ADDRESS_MASK = "<addr>"
IPV4 = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?!\w|\.\d)")
IPV6 = re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])")
# The dots of a VM this setup does not make, running or not, and the most a VM's name takes of a row.
OTHER_DOTS = {"running": ("◆", "g"), "": ("◇", "d")}
NAME_ROOM = 25
# How each app state is drawn: its dot, and the style of the dot and the word.
STATE_STYLES = {
    "running": ("●", "g"),
    "starting": ("●", "y"),
    "waiting": ("●", "y"),
    "failing": ("●", "r"),
    "not applied": ("●", "r"),
    "missing": ("○", "r"),
    "suspended": ("○", "d"),
    "stopped": ("○", "d"),
}


def _setup_text(setup):
    parts = ["NAS" if setup.get("nas") else "Proxmox only"]
    if setup.get("cluster"):
        parts.append("cluster")
    if setup.get("home_assistant"):
        parts.append("Home Assistant")
    if setup.get("router"):
        parts.append("router")
    return " + ".join(parts)


def _uptime(seconds):
    days, rest = divmod(int(seconds or 0), 86400)
    hours, minutes = rest // 3600, rest % 3600 // 60
    if days >= 7:
        return f"{days} d"
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes} m"
    return f"{minutes} m"


def _phrases(key, phrases, indent=1, width=11, head=None):
    """A key and its phrases (each a list of (text, style)), joined by " · " and wrapped between phrases, and between
    a phrase's parts where it alone is wider than the line, the comma or space a part begins with left out. `head`, a
    line begun elsewhere, takes the key's place, and the lines after it are indented as far as it reaches."""
    lines = [head if head is not None else Line().add(" " * indent).cell(key, width, "k")]
    hang = len(head) if head is not None else indent + width
    for i, phrase in enumerate(p for p in phrases if p):
        size = sum(len(t) for t, _ in phrase)
        if i and len(lines[-1]) + 3 + size > WIDTH:
            lines.append(Line().add(" " * hang))
        elif i:
            lines[-1].add(" · ", "d")
        for j, (text, style) in enumerate(phrase):
            if j and len(lines[-1]) + len(text) > WIDTH and len(lines[-1]) > hang:
                lines.append(Line().add(" " * hang))
                text = text.lstrip(", ")
            lines[-1].add(text, style)
    return lines


def _attention_lines(model):
    lines = []
    problems = sum(1 for a in model["attention"] if a["level"] in ("problem", "unread"))
    todos = sum(1 for a in model["attention"] if a["level"] == "todo")
    head = Line().add("ATTENTION", "h").add("  ")
    head.add(f"{problems} problem{'s' if problems != 1 else ''}", "r" if problems else "d")
    head.add(" · ", "d").add(f"{todos} to do", "y" if todos else "d")
    lines.append(head)
    return lines + screen.attention_items(model["attention"], WIDTH)


def _http_style(code):
    if code is None:
        return "d"
    if code >= 500:
        return "r"
    if code in (403, 404):
        return "y"
    return "g"


def _domain(rows):
    """The domain the apps' names share, for the section's first line."""
    hosts = [_host_of(u["url"]) for r in rows if r.get("deployment") for u in r["urls"] if u["url"].startswith("https")]
    if not hosts:
        return ""
    split = [h.split(".") for h in hosts]
    common = []
    for labels in zip(*(list(reversed(s)) for s in split), strict=False):
        if len(set(labels)) != 1:
            break
        common.insert(0, labels[0])
    return ".".join(common)


def _apps_lines(model):
    rows, dns, clu = model["apps"], model.get("dns"), model.get("cluster") or {}
    head = Line().add("APPS", "h")
    facts = []
    domain, traefik = _domain(rows), model.get("traefik")
    if domain:
        facts.append([(f"https://<app>.{domain}" + (f" → Traefik {traefik}" if traefik else ""), "d")])
    if dns:
        facts.append([("DNS ", "d"), (dns["state"], "g" if dns["state"] == "ok" else "y")])
    if clu.get("allowlist"):
        facts.append([("allowlist ", "d"), (clu["allowlist"], "y" if _closed(clu["allowlist"]) else "d")])
    if clu.get("stopped"):
        facts = [[(f"not read: {and_list(clu['stopped'])} {'is' if len(clu['stopped']) == 1 else 'are'} stopped", "d")]]
    elif clu.get("unread"):
        facts = [[("the cluster could not be read", "d")]]
    for i, fact in enumerate(facts):
        head.add("  " if i == 0 else " · ", "d")
        for text, style in fact:
            head.add(text, style)
    lines = [head]
    if not rows:
        return lines
    name_width = max([len(r["name"]) for r in rows] + [13]) + 2
    group_width = max([len(r["group"]) for r in rows] + [6]) + 2
    url_width = max([len(u["url"]) for r in rows for u in r["urls"]] + [20]) + 2
    columns = [("APP", name_width), ("GROUP", group_width), ("STATE", 14), ("VERSION", 10), ("URL", url_width)]
    header = Line().add(" ")
    for title, width in columns:
        header.cell(title, width, "k")
    lines.append(header.add("HTTP", "k"))
    url_column = 1 + sum(width for _, width in columns[:4])

    def state_cells(line, state, version):
        dot, style = STATE_STYLES.get(state, ("●", "y"))
        line.add(dot, style).add(" ").cell(state, 12, "" if state == "running" else style).cell(version or "", 10)

    def url_cells(line, url):
        line.to(url_column).cell(url["url"], url_width, "u")
        if url["http"] is not None:
            line.add(url["http"], _http_style(url["http"]))
        elif url["error"]:
            line.add("no answer", "r")
        else:
            line.add("—", "d")

    for row in rows:
        line = Line().add(" ").cell(row["name"], name_width, "b").cell(row["group"], group_width, "d")
        state_cells(line, row["state"], row["version"])
        if row["urls"]:
            url_cells(line, row["urls"][0])
        elif row["state"] == "not applied":
            line.to(url_column).add(screen.fill(row["detail"], WIDTH - url_column)[0], "d")
        lines.append(line)
        for url in row["urls"][1:]:
            line = Line()
            url_cells(line, url)
            lines.append(line)
        for db in row["databases"]:
            line = Line().add("   ").cell("database", name_width - 2, "d").cell("", group_width)
            state_cells(line, db["state"], db["version"])
            lines.append(line)
    if "tailscale" in model["types"]:
        lines += _reach_line(model)
    if dns and dns["missing"]:
        lines.append(Line())
        lines.append(Line().add(" Until DNS has them, these lines in /etc/hosts reach the apps from here:", "d"))
        prefix = f"   {dns['address']}  "
        for part in screen.fill(" ".join(dns["missing"]), WIDTH - len(prefix)):
            lines.append(Line().add(prefix + part, "c"))
    return lines


def _admin_lines(model):
    pages = model["admin"]
    width = max([len(a.get("name", "")) for a in pages] + [14]) + 3
    tailnet = any("tailnet" in a for a in pages)
    url_width = max([len(a.get("url", "")) for a in pages] + [3]) + 3
    head = Line().add("ADMIN", "h")
    if tailnet:
        head.to(width + 1).cell("LAN", url_width, "k").add("TAILNET", "k")
    lines = [head]
    for page in pages:
        line = Line().add(" ").cell(page.get("name", ""), width, "b")
        if not tailnet:
            lines.append(line.add(page.get("url", ""), "u"))
            continue
        there = page.get("tailnet", "")
        line.cell(page.get("url", ""), url_width, "u").add(there, "u" if "://" in there else "d")
        lines.append(line)
    return lines


TAILSCALE_BACKENDS = {"Running": ("running", "g"), "NeedsLogin": ("needs login", "y"), "Stopped": ("stopped", "r")}


def _on_off(value):
    return "on" if value is True else "off" if value is False else str(value)


def _path_phrases(path, port):
    """How the host reaches its peers, as information: a relayed path is a working path, only slower. The peers with a
    session, direct or relayed and through which DERP region; those online without one; the host's own DERP region;
    and the port it listens on, against the one the router's rule names. Nothing of the NAT in front, which nothing
    measures from that port (roles/proxmox_tailscale's path)."""
    phrases = []
    if path.get("direct"):
        phrases.append([(f"{path['direct']} direct", "g")])
    for region, count in sorted((path.get("relayed") or {}).items()):
        phrases.append([(f"{count} relayed", ""), (f" through DERP {region}", "d")])
    if path.get("peer_relay"):
        phrases.append([(f"{path['peer_relay']} through a peer relay", "")])
    if not phrases:
        phrases.append([("no peer connected", "d")])
    if path.get("idle"):
        phrases.append([(f"{path['idle']} idle", "d")])
    if path.get("home"):
        phrases.append([(f"home DERP {path['home']}", "d")])
    listens, wanted = port.get("listens"), port.get("wanted")
    if listens is not None:
        where = f"port {listens}" if listens else "a random port"
        if wanted and listens != wanted:
            phrases.append([(f"{where}, not the router rule's {wanted}", "y")])
        else:
            phrases.append([(where, "d")])
    return phrases


def _tailscale_lines(model):
    """The Tailscale section: the Proxmox host's node, then the tailnet's policy, which is read from this machine."""
    tail = model["tailscale"]
    return _tailscale_node_lines(tail) + _policy_lines(tail.get("policy"))


def _policy_lines(policy):
    if not policy:
        return []
    state = policy.get("state")
    if state == "render":
        phrases = [[("rendered only, to paste: ", "d"), (policy.get("path") or "", "b")]]
    elif state == "unread":
        phrases = [[("not read", "y")]]
    elif state == "invalid":
        phrases = [[("does not render from local.yml", "r")]]
    elif state == "pending":
        n = policy.get("changes") or 0
        phrases = [[(f"{n} change{'s' if n != 1 else ''} to write", "y")]]
    elif state == "refused":
        kind = policy.get("kind")
        said = {"edited": "saved in the console since", "another": f"another setup's ({policy.get('setup')})"}
        phrases = [[(said.get(kind, "written by hand"), "y"), (", the next run refuses it", "d")]]
    else:
        phrases = [[("matches this configuration", "g")]]
    if state in ("matches", "pending") and _written(policy):
        phrases.append([(f"written {_written(policy)}", "d")])
    if policy.get("lock") is not None:
        phrases.append([("console locked", "d")] if policy["lock"] else [("console not locked", "y")])
    return _phrases("Policy", phrases)


def _tailscale_node_lines(tail):
    head = Line().add("TAILSCALE", "h").add("  ")
    if tail.get("unread"):
        return [head.add("not read: the Proxmox host did not answer", "d")]
    role = (
        "subnet router on the Proxmox host" if tail.get("wanted_routes") else "a device of its own on the Proxmox host"
    )
    head.add(role, "d")
    if not tail.get("installed"):
        return [head.add(" · ", "d").add("not installed", "y")]
    if not tail.get("running"):
        return [head.add(" · ", "d").add("● ", "r").add("not running", "r"), *_phrases("Why", [[(tail["why"], "d")]])]
    word, style = TAILSCALE_BACKENDS.get(tail.get("backend"), (str(tail.get("backend") or "unknown").lower(), "r"))
    head.add(f" · {tail.get('version') or '?'} · ", "d").add("● ", style).add(word, style)
    lines = [head]
    ipv4 = [a for a in tail.get("addresses") or [] if ":" not in a]
    expiry = f"key expires {tail['key_expiry']}" if tail.get("key_expiry") else "key expiry off"
    node = [[(tail.get("dns_name") or "no name yet", "b")], [(", ".join(ipv4[:1]), "")]]
    node += [[(", ".join(tail.get("tags") or []) or "no tags", "" if tail.get("tags") else "y")], [(expiry, "d")]]
    lines += _phrases("Node", node)
    routes = []
    for r in tail.get("routes") or []:
        if r["served"]:
            routes.append([(r["route"], "b"), (" advertised, served by this host", "g")])
        elif r["advertised"] and r["wanted"]:
            routes.append([(r["route"], "b"), (" advertised, not served by this host", "y")])
        elif r["advertised"]:
            routes.append([(r["route"], "b"), (" advertised, not in this configuration", "y")])
        else:
            routes.append([(r["route"], "b"), (" not advertised", "y")])
    lines += _phrases("Routes", routes or [[("none, so nothing is forwarded from the tailnet", "d")]])
    guard = tail.get("guard") or {}
    if not guard.get("loaded"):
        phrases = [[("not loaded", "r")]]
    else:
        phrases = [[("loaded", "g")]]
        allow = guard.get("allow") or {}
        allow_from = guard.get("allow_from") or {}
        for host in guard.get("guarded") or []:
            allowed = (allow.get(host) or []) + (allow_from.get(host) or [])
            phrases.append([(f"guards {host} ", ""), (f"({', '.join(allowed)} only)" if allowed else "(all)", "d")])
    if tail.get("forwarding") is not None:
        phrases.append([("forwarding ", "d"), (_on_off(tail["forwarding"]), "")])
    lines += _phrases("Guard", phrases)
    if tail.get("prefs_read"):
        prefs = [[(f"{k} {_on_off(v)}", "")] for k, v in (tail.get("settings") or {}).items()]
        differ = tail.get("differ") or []
        prefs.append([(f"differs: {', '.join(differ)}", "y")] if differ else [("as configured", "d")])
        lines += _phrases("Prefs", prefs)
    if tail.get("path"):
        lines += _phrases("Path", _path_phrases(tail["path"], tail.get("port") or {}))
    if tail.get("serve"):
        lines += _phrases("Serve", [[("configured: it connects from the host itself, past the guard", "y")]])
    health = tail.get("health") or []
    for i, warning in enumerate(health or ["no warnings"]):
        for j, part in enumerate(screen.fill(warning, WIDTH - 12)):
            key = "Health" if i == 0 and j == 0 else ""
            lines.append(Line().add(" ").cell(key, 11, "k").add(part, "y" if health else "d"))
    return lines


def _reach_line(model):
    """How the apps answer from the tailnet, under the apps."""
    tail = model.get("tailscale") or {}
    reach = tail.get("reach")
    if not reach:
        return []
    state = reach["state"]
    if state == "no route":
        phrases = [[("no route is advertised, so from the tailnet only the Proxmox host answers", "d")]]
    elif state == "outside":
        phrases = [[(f"Traefik's address {reach['address']} is in no advertised route", "y")]]
    elif state == "not served":
        phrases = [[(f"through {reach['route']}, which this host does not serve", "y")]]
    else:
        phrases = [[(f"the same URLs, through {reach['route']}", "")]]
        if reach.get("source"):
            allowed = reach.get("allowed")
            inside = [(", inside the allowlist", "d")] if allowed else [(", outside the allowlist", "y")]
            phrases.append([(f"clients arrive as {reach['source']}", "d"), *(inside if allowed is not None else [])])
        else:
            phrases.append([("clients keep their tailnet addresses", "d")])
    dns = reach.get("split_dns")
    if dns:
        phrases.append([(f"split DNS sends {reach['domain']} to {', '.join(dns)}", "d")])
    elif dns == []:
        phrases.append([(f"no split DNS for {reach['domain']}", "y")])
    return _phrases("Tailnet", phrases)


def _cut(text, room):
    """text in at most `room` characters, ending in "…" when cut."""
    return text if len(text) <= room else text[: room - 1] + "…"


def _vm_lines(found):
    lines = []
    host = found["host"]
    # The address it was reached at beside the release, as just check truenas's connect line says the NAS's.
    at = f" at {found['address']}" if found.get("address") else ""
    facts = [
        found["node"],
        f"Proxmox VE {found['version']}{at}" if found["version"] else found.get("address", ""),
        f"kernel {found['kernel']}" if found["kernel"] else "",
        f"up {_uptime(host['uptime'])}",
    ]
    lines.append(Line().add("VMS", "h").add("  ").add(" · ".join(p for p in facts if p), "d"))
    vms, others = found.get("vms") or [], found.get("others") or []
    # Another project's VMs, or ones made by hand, follow this setup's, each with a diamond for its dot and its name in
    # another colour; a name too long for the column is cut, so that the row still fits.
    name_width = min(max([len(vm["name"]) for vm in vms + others] + [16]), NAME_ROOM) + 2
    columns = [("VMID", 6), ("NAME", name_width + 2), ("UP", 9)]
    header = Line().add(" ")
    for title, width in columns:
        header.cell(title, width, "k")
    header.cell("CPU", 4, "k", right=True).add("  ").cell("LAST 24 H", 14, "k").cell("MEM GiB", 13, "k")
    lines.append(header.add("DISKS GiB, used / size", "k"))
    disks_column = 1 + 6 + name_width + 2 + 9 + 4 + 2 + 14 + 13

    def row(vmid, name, state, up, cpu, spark, memory, disks, other=False):
        line = Line().add(" ").cell(vmid, 4, "d", right=True).add("  ")
        dots = OTHER_DOTS if other else {"running": ("●", "g"), "missing": ("○", "r"), "": ("○", "d")}
        line.add(*dots.get(state, dots[""])).add(" ").cell(_cut(name, NAME_ROOM), name_width, "c" if other else "b")
        if state != "running":
            return [line.add(state, "y" if state == "missing" else "d")]
        line.cell(up, 9).cell(cpu, 4, right=True).add("  ")
        for char, style in spark:
            line.add(char, style)
        line.add(" " * (14 - len(spark)))
        line.cell(memory, 13)
        out = [line]
        # Disks that do not fit go on lines of their own, under the column.
        for disk in disks:
            if len(out[-1]) > disks_column and len(out[-1]) + 3 + len(disk) > WIDTH:
                out.append(Line().to(disks_column))
            elif len(out[-1]) > disks_column:
                out[-1].add(" · ", "d")
            out[-1].add(disk)
        return out

    memory = host["memory"]
    lines += row(
        "",
        "host",
        "running",
        _uptime(host["uptime"]),
        f"{host['cpu']:.0%}",
        screen.spark(host["cpu_24h"]),
        f"{_gib(memory['used'], 1):>4} / {_gib(memory['total'], 1)}",
        [f"root {_gib(host['root']['used'])} / {_gib(host['root']['total'])}"] if host["root"]["total"] else [],
    )
    host_view = False
    for vm in vms:
        mem = vm.get("memory") or {}
        marked = mem.get("view") == "host"
        host_view = host_view or (marked and vm["status"] == "running")
        disks = [f"{fs['mount']} {_gib(fs['used'])} / {_gib(fs['total'])}" for fs in vm.get("filesystems", [])]
        if not disks:
            disks = [f"guest agent: {vm['agent']}" if vm.get("agent") else "—"]
        lines += row(
            vm["vmid"],
            vm["name"],
            vm["status"],
            _uptime(vm.get("uptime")),
            f"{vm.get('cpu', 0):.0%}",
            screen.spark(vm.get("cpu_24h")),
            f"{_gib(mem.get('used', 0), 1):>4} / {_gib(mem.get('total', 0), 1)}{'*' if marked else ''}",
            disks,
        )
        if vm.get("os"):
            lines.append(Line().add(" " * (7 + name_width + 2)).add(vm["os"], "d"))
    for vm in others:
        mem = vm.get("memory") or {}
        lines += row(
            vm["vmid"],
            vm["name"],
            vm["status"],
            _uptime(vm.get("uptime")),
            f"{vm.get('cpu', 0):.0%}",
            screen.spark(vm.get("cpu_24h")),
            f"{_gib(mem.get('used', 0), 1):>4} / {_gib(mem.get('total', 0), 1)}",
            [f"boot disk — / {_gib(vm['boot_disk'])}"] if vm.get("boot_disk") else ["—"],
            other=True,
        )
    if others:
        lines.append(
            Line().add(
                " ◆ ◇ not this repo's: another project's, or made by hand; shown, never a problem or a thing to do", "d"
            )
        )
    if host_view:
        lines.append(
            Line().add(
                " * the host's view: ballooning is off, so Proxmox counts all the memory the VM has touched", "d"
            )
        )
    return lines


def _storage_lines(storages):
    lines = [Line().add("STORAGE", "h")]
    width = max([len(s["id"]) for s in storages] + [12]) + 2
    for s in storages:
        line = Line().add(" ").cell(s["id"], width, "b").cell(SHORT_TYPES.get(s["type"], s["type"]), 8, "d")
        if s["status"] != "available":
            lines.append(line.add(s["status"] or "not available", "r"))
            continue
        fraction = s["used"] / s["total"] if s["total"] else 0
        line.add(screen.bar(fraction), screen.fullness(fraction, STORAGE_TODO, STORAGE_PROBLEM)).add(" ").cell(
            f"{fraction:.0%}", 4, right=True
        ).add("  ")
        line.add(f"{_gib(s['used'])} / {_gib(s['total'])} GiB")
        budget = s.get("budget")
        if budget:
            over = budget["provisioned"] > budget["limit"]
            line.add(" · ", "d").add(
                f"disks {_gib(budget['provisioned'])} of {_gib(budget['limit'])} GiB budgeted", "y" if over else ""
            )
        elif s.get("claims"):
            count = len(s["claims"])
            line.add(" · ", "d").add(f"{count} volume{'s' if count != 1 else ''} in use", "d")
        lines.append(line)
    return lines


def _keep_text(keep):
    if keep.get("all"):
        return "keeps all"
    return "keeps " + ", ".join(f"{keep[k]} {k}" for k in KEEP_KINDS if keep.get(k)) if keep else ""


# How each backup state is drawn, and the words for it.
BACKUP_STATES = {
    "ok": ("ok", "g"),
    "failed": ("failed", "r"),
    "missed": ("missed", "r"),
    "none": ("none yet", "y"),
    "left out": ("left out", "y"),
    "missing": ("no VM", "d"),
    "unknown": ("not read", "d"),
}


def _backup_lines(model):
    found = model.get("backups") or {}
    jobs, vms = found.get("jobs") or [], found.get("vms") or []
    lines = []
    for i, job in enumerate(jobs):
        line = Line().add("BACKUPS", "h").add("  ") if i == 0 else Line().add(" " * 9)
        line.add(job["id"], "b").add(f" → {job['storage'] or job['wanted_storage']}", "d")
        if job["on_host"] is False:
            line.add(" · ", "d").add("not on the host", "y")
        elif job["on_host"] and not job["enabled"]:
            line.add(" · ", "d").add("disabled", "y")
        else:
            facts = [job["schedule"], _keep_text(job["keep"])]
            if found.get("running") is not None:
                facts.append(f"running for {_uptime(found['running'])}")
            elif job["next_in"] is not None:
                facts.append(f"next in {_uptime(job['next_in'])}" if job["next_in"] > 0 else "due now")
            line.add("".join(f" · {f}" for f in facts if f), "d")
        lines.append(line)
    if not jobs:
        names = and_list(str(vm["vmid"]) for vm in vms)
        line = Line().add("BACKUPS", "h").add("  ").add("no backup job: ", "y")
        lines.append(line.add(f"{names} {'is' if len(vms) == 1 else 'are'} not backed up", "d"))
    name_width = max([len(vm["name"]) for vm in vms] + [16]) + 2

    def row(vmid, name, ago, state, detail, detail_style=""):
        line = Line().add(" ").cell(vmid, 4, "d", right=True).add("  ").cell(name, name_width, "b")
        line.cell(ago, 9, right=True).add("  ")
        word, style = BACKUP_STATES.get(state, (state, "d"))
        line.cell(word, 10, style)
        parts = screen.fill(detail, WIDTH - len(line)) if detail else [""]
        out = [line.add(parts[0], detail_style)]
        out += [Line().to(len(line) - len(parts[0])).add(part, detail_style) for part in parts[1:]]
        return out

    def kept(vm):
        return f"{_gib(vm['size'], 1)} GiB · {vm['kept']} kept" if vm["size"] is not None else ""

    for vm in vms if jobs else []:
        age = f"{_ago(vm['age'])} ago" if vm["age"] is not None else "—"
        state = vm["state"]
        if state == "failed":
            lines += row(vm["vmid"], vm["name"], f"{_ago(vm['failed_ago'])} ago", state, vm["failure"]["reason"], "r")
            if vm["age"] is not None:
                lines += row("", "", age, "ok", kept(vm))
        elif state == "missed":
            lines += row(vm["vmid"], vm["name"], age, state, f"none since the run due {_ago(vm['due_ago'])} ago")
        elif state == "missing":
            lines += row(vm["vmid"], vm["name"], age, state, "the VM is not on this host")
        else:
            lines += row(vm["vmid"], vm["name"], age, state, kept(vm))
    etcd = found.get("etcd")
    if etcd is not None:
        line = Line().add(" " * 7).cell("etcd snapshot", name_width, "b")
        if etcd["count"]:
            line.cell(f"{_ago(etcd['age'])} ago", 9, right=True).add("  ").cell("", 10)
            line.add(f"{etcd['count']} in {etcd['dir']}", "d")
        else:
            line.cell("—", 9, right=True).add("  ").cell("none yet", 10, "y").add(f"in {etcd['dir']}", "d")
            if etcd["command"]:
                line.add("  → ", "d").add(etcd["command"], "c")
        lines.append(line)
    return lines


def _days(days):
    return "?" if days is None else f"{days} d"


def _cluster_lines(model):
    clu = model.get("cluster") or {}
    if clu.get("stopped"):
        text = f"not read: {and_list(clu['stopped'])} {'is' if len(clu['stopped']) == 1 else 'are'} stopped"
        return [Line().add("CLUSTER", "h").add("  ").add(text, "d")]
    if clu.get("unread"):
        return [Line().add("CLUSTER", "h").add("  ").add("not read", "d")]
    nodes, flux = clu.get("nodes") or [], clu.get("flux")
    talos = sorted({n["talos"] for n in nodes if n["talos"]})
    kubelet = sorted({n["kubelet"] for n in nodes if n["kubelet"]})
    facts = [f"Talos {', '.join(talos)}" if talos else "", f"Kubernetes {', '.join(kubelet)}" if kubelet else ""]
    facts.append(f"Flux {flux['version']}" if flux and flux["version"] else "")
    lines = [Line().add("CLUSTER", "h").add("  ").add(" · ".join(f for f in facts if f), "d")]

    phrases = [
        [
            ("●" if n["ready"] else "○", "g" if n["ready"] else "r"),
            (f" {n['name']} ", ""),
            ("Ready" if n["ready"] else "not Ready", "" if n["ready"] else "r"),
        ]
        for n in nodes
    ]
    etcd = clu.get("etcd")
    if etcd:
        healthy = etcd["state"] == "Running" and etcd["health"] == "OK"
        phrases.append(
            [("etcd ", ""), ("healthy" if healthy else f"{etcd['state']}, {etcd['health']}", "" if healthy else "r")]
        )
    lines += _phrases("Nodes", phrases)

    pins = clu.get("pins") or {}
    pin_phrases = []
    if pins.get("talos"):
        same = talos == [pins["talos"]]
        pin_phrases.append([(f"Talos {pins['talos']}", ""), (" as pinned" if same else " waits", "d" if same else "y")])
    if pins.get("kubernetes"):
        same = sorted({_version(k) for k in kubelet}) == [_version(pins["kubernetes"])]
        pin_phrases.append(
            [
                (f"Kubernetes {_version(pins['kubernetes'])}", ""),
                (" as pinned" if same else " waits", "d" if same else "y"),
            ]
        )
    if pin_phrases:
        lines += _phrases("Pins", pin_phrases)

    flux_phrases = []
    if flux:
        branch = flux["ref"].removeprefix("refs/heads/")
        applied = f"{branch}@{flux['applied'][:7]}" if flux["applied"] else branch
        if flux["remote"] is None:
            flux_phrases.append([(f"{applied} applied", "")])
        elif flux["remote"] == flux["applied"]:
            flux_phrases.append([(f"{applied}, the same as the branch", "")])
        else:
            flux_phrases.append([(f"{applied} applied; the branch is at {flux['remote'][:7]}", "y")])
    for kind in ("kustomizations", "helmreleases"):
        counts = clu.get(kind)
        if counts and counts["total"]:
            good = not counts["failing"]
            text = f"{counts['ready']} of {counts['total'] - len(counts['suspended'])} {counts['kind']} ready"
            phrase = [(text, "g" if good else "r")]
            if counts["suspended"]:
                phrase.append((f", {len(counts['suspended'])} suspended", "d"))
            flux_phrases.append(phrase)
    if flux_phrases:
        lines += _phrases("Flux", flux_phrases)

    balancers = clu.get("balancers") or []
    if balancers:
        lines += _phrases(
            "Addresses",
            [[(f"{b['name']} ", ""), (b["address"] or "none", "" if b["address"] else "r")] for b in balancers],
        )
    gpus = [(n["name"], g) for n in nodes for g in n.get("gpus") or []]
    for name, gpu in gpus:
        users = f" ({', '.join(gpu['used_by'])})" if gpu["used_by"] else ""
        text = f"{gpu['resource']} on {name}: {len(gpu['used_by'])} of {gpu['count']} in use{users}"
        lines += _phrases("GPU", [[(text, "")]])
    tls = model.get("tls")
    if tls:
        what = tls["certificate"] or f"a certificate from {tls['issuer']}"
        phrase = [(f"Traefik serves {what}, until {tls['not_after'][:10]} ({_days(tls['days_left'])})", "")]
        lines += _phrases(
            "TLS",
            [phrase] + ([[(f"cert-manager renews it from {tls['renewal'][:10]}", "d")]] if tls["renewal"] else []),
        )
    access = clu.get("access") or {}
    access_phrases = [
        [
            (
                f"{which} valid for {_days(access.get(which + '_days'))}",
                "y" if (access.get(which + "_days") or 99) < RENEW_DAYS else "",
            )
        ]
        for which in ("talosconfig", "kubeconfig")
        if access.get(which)
    ]
    if access_phrases:
        lines += _phrases("Access", access_phrases)
    alerts = clu.get("alerts")
    if alerts is not None:
        if not alerts:
            lines += _phrases("Alerts", [[("none firing", "d")]])
        else:
            lines += _phrases(
                "Alerts",
                [
                    [(a["name"], "r" if a["severity"] == "critical" else "y"), (f" {a['subject']}".rstrip(), "")]
                    for a in alerts
                ],
            )
    return lines


def _since(seconds):
    return "?" if seconds is None else f"{_ago(seconds)} ago"


def _sizes(used, total=None):
    """Used and total bytes as "2.2 / 7.1 TiB", or in GiB below a TiB; without a total, used alone, as "1.2 TiB"."""
    values = [used] if total is None else [used, total]
    if values[-1] >= 2**40:
        return " / ".join(f"{value / 2**40:.1f}" for value in values) + " TiB"
    return " / ".join(_gib(value) for value in values) + " GiB"


def _scan_text(pool):
    scan = pool.get("scan") or {}
    doing = {"SCRUB": "scrubbing", "RESILVER": "resilvering"}.get(scan.get("function"), "scanning")
    if scan.get("state") == "SCANNING":
        return f"{doing} {scan.get('percentage') or 0:.0f}%", "y"
    if not scan or scan.get("function") != "SCRUB" or scan.get("state") != "FINISHED":
        return "never scrubbed", "d"
    errors = scan.get("errors") or 0
    text = f"scrub {_since(pool.get('scanned_ago'))}, {errors} error{'s' if errors != 1 else ''}"
    return text, "r" if errors else "d"


def _disk_phrase(disk, temperatures):
    """A disk on its pool's Disks line: its name, its temperature when they were read (yellow within DISK_HOT_MARGIN
    of its critical one, red at or above it, — for no reading, none for a disk that is gone), and, in brackets, gone
    and a state other than ONLINE (red) and ZFS's errors (yellow): nvme3n1 33 (3 checksum), nvme2n1 (gone, unavail)."""
    phrase = [(disk["name"], "")]
    temp, critical = disk.get("temp"), disk.get("critical")
    if temperatures and not disk.get("gone"):
        phrase.append(
            (" —", "d") if temp is None else (f" {temp}", ("r" if temp >= critical else "y") if _hot(disk) else "")
        )
    status, faults = disk.get("status") or "", _faults(disk)
    if faults:
        broken = disk.get("gone") or (status and status != "ONLINE")
        phrase.append((f" ({', '.join(faults)})", "r" if broken else "y"))
    return phrase


def _mounted_by(clients, unexpected):
    """Who has the NFS shares mounted, as phrases of the NFS line, a client each, so that the line wraps between them:
    a machine of this setup by its name and any other by its address, in red when it is `unexpected`, and how many
    clients it is when more than one (the Proxmox host (2 clients)); none when they were not read."""
    if clients is None:
        return []
    if not clients:
        return [[("mounted by nothing", "d")]]
    phrases = []
    for client in clients:
        many = [(f" ({client['clients']} clients)", "")] if client.get("clients", 1) > 1 else []
        phrases.append([(client["name"] or client["address"], "r" if client["address"] in unexpected else ""), *many])
    return [[("mounted by ", ""), *phrases[0]], *phrases[1:]]


def _machine_backup_phrases(backups, words):
    """The Macs' or the PCs' line, a phrase per backup, in BACKUP_WORDS' `words`: its age, or why it has none, its use
    against its quota and what its snapshots hold. A PC whose files were not read says so, never that it has no
    backup."""
    out = []
    for backup in backups:
        name = backup["name"]
        if not backup["configured"]:
            out.append([(name, "c"), (" not configured", "d")])
            continue
        if backup["retired"]:
            enabled = [(", share enabled", "y")] if backup["share_found"] and backup["enabled"] else []
            out.append([(name, "b"), (" retired", "d"), *enabled])
            continue
        if not backup["share_found"] or not backup["dataset_found"]:
            fault = (" no share yet", "y") if not backup["share_found"] else (" dataset missing", "r")
            out.append([(name, "b"), fault])
            continue
        if not backup["enabled"]:
            when = (" share disabled", "r")
        elif not backup.get("read", True):
            when = (" age not read", "y")
        elif backup["last_backup"]:
            when = (f" {words['when']} {_since(backup.get('ago'))}", "y" if _late(backup) else "d")
        else:
            when = (" no backup yet", "y")
        # Its use coloured as a pool's bar is once nearly full: yellow from 80% of its quota, red from 90%.
        fraction = backup["used"] / backup["quota"] if backup["quota"] else 0
        full = screen.fullness(fraction, STORAGE_TODO, STORAGE_PROBLEM) if fraction >= STORAGE_TODO else ""
        size = (_sizes(backup["used"], backup["quota"] or None), full)
        out.append([(name, "b"), when, (", ", ""), size, (f", snapshots {_sizes(backup['snapshots_used'])}", "")])
    return out


def _nas_lines(model):
    found = model.get("nas") or {}
    if not found or found.get("unread"):
        return [Line().add("NAS", "h").add("  ").add("not read", "d")]
    # The address that answered, of the ones the NAS is tried at, beside the release, and whether it was not the static
    # one but the bootstrap lease, the NAS having lost its static address.
    where = found.get("address", "") + (" (bootstrap)" if found.get("address") and found.get("bootstrap") else "")
    at = f" at {where}" if where else ""
    facts = [found["name"], f"TrueNAS {found['version']}{at}" if found["version"] else where]
    facts.append(f"up {_uptime(found['uptime'])}" if found.get("uptime") is not None else "")
    lines = [Line().add("NAS", "h").add("  ").add(" · ".join(f for f in facts if f), "d")]
    link = found.get("link") or {}
    if link.get("ports"):
        phrases = [[(speed, "")] for speed in link.get("speeds") or []]
        if link.get("mtu") not in (None, 1500):
            phrases.append([(f"MTU {link['mtu']}", "")])
        ports = f"{link['up']} of {link['ports']} port{'s' if link['ports'] != 1 else ''} up"
        lines += _phrases("Network", [*phrases, [(ports, "d" if link["up"] else "r")]])
    pools = found.get("pools") or []
    disks = {}
    for disk in found.get("disks") or []:
        disks.setdefault(disk["pool"], []).append(disk)
    # The pools' names and the disks' groups line up in one column: the boot pool's, and "no pool".
    width = max([len(p["name"]) for p in pools] + [len(group or "no pool") for group in disks] + [10]) + 2
    for i, pool in enumerate(pools):
        line = Line().add(" ").cell("Pools" if i == 0 else "", 11, "k").cell(pool["name"], width, "b")
        line.cell(pool["layout"], 8, "d")
        good = pool["healthy"] and pool["status"] == "ONLINE"
        line.cell((pool["status"] or "unknown").lower(), 9, "g" if good else "r")
        if pool["total"]:
            fraction = pool["used"] / pool["total"]
            line.add(screen.bar(fraction), screen.fullness(fraction, STORAGE_TODO, STORAGE_PROBLEM)).add(" ").cell(
                f"{fraction:.0%}", 4, right=True
            ).add("  ")
            line.cell(_sizes(pool["used"], pool["total"]), 15)
        line.add(*_scan_text(pool))
        lines.append(line)
    # The readings' unit in the key, once: they are whole degrees Celsius.
    label = "Disks °C" if found.get("temperatures_read") else "Disks"
    for i, (group, members) in enumerate(disks.items()):
        head = Line().add(" ").cell(label if i == 0 else "", 11, "k")
        head.cell(group or "no pool", width, "b" if group else "d")
        lines += _phrases("", [_disk_phrase(d, found.get("temperatures_read")) for d in members], head=head)
    datasets = {}
    for task in found.get("snapshots") or []:
        datasets.setdefault(task["dataset"], []).append(task)
    phrases = []
    for dataset, tasks in datasets.items():
        short = dataset.split("/", 1)[1] if "/" in dataset else dataset
        kinds = ", ".join(t["every"] + ("" if t["enabled"] else " (off)") for t in tasks)
        failed = [t for t in tasks if t["enabled"] and t["state"] == "ERROR"]
        ages = [t["ago"] for t in tasks if t["enabled"] and t.get("ago") is not None]
        if failed:
            outcome = (" failed", "r")
        elif ages:
            outcome = (f" {_since(min(ages))}", "d")
        else:
            outcome = (" not run yet", "d")
        phrases.append([(short, "b"), (f" {kinds}", ""), outcome])
    if phrases:
        lines += _phrases("Snapshots", phrases)
    nfs = found.get("nfs") or {}
    running = nfs.get("state") == "RUNNING"
    count = nfs.get("shares") or 0
    lines += _phrases(
        "NFS",
        [
            [((nfs.get("state") or "unknown").lower(), "g" if running else "r" if count else "d")],
            [(f"{count} share{'s' if count != 1 else ''}", "")],
            *_mounted_by(nfs.get("clients"), found.get("unexpected_clients") or []),
        ],
    )
    smb = found.get("smb") or {}
    if smb.get("shares") or smb.get("state") == "RUNNING":
        running, count = smb.get("state") == "RUNNING", smb.get("shares") or 0
        lines += _phrases(
            "SMB",
            [
                [((smb.get("state") or "unknown").lower(), "g" if running else "r" if count else "d")],
                [(f"{count} share{'s' if count != 1 else ''}", "")],
            ],
        )
    for key, words in BACKUP_WORDS.items():
        backups = _machine_backup_phrases(found.get(key) or [], words)
        if backups:
            lines += _phrases(words["line"], backups)
    unexpected = found.get("unexpected_services") or []
    if unexpected:
        services = [
            [(SERVICE_NAMES.get(service, service), "b"), (" running", "r"), (", configured stopped", "d")]
            for service in unexpected
        ]
        lines += _phrases("Services", services)
    alerts = found.get("alerts") or []
    if not alerts:
        lines += _phrases("Alerts", [[("none", "d")]])
    for i, alert in enumerate(alerts):
        style = "r" if alert["level"] in NAS_ALERT_PROBLEM else "y" if alert["level"] in NAS_ALERT_TODO else "d"
        text = alert["text"]
        if style == "d" and (first := FIRST_SENTENCE.match(text)):
            text = first.group(1)
        for j, part in enumerate(screen.fill(text, WIDTH - 22)):
            line = Line().add(" ").cell("Alerts" if i == 0 and j == 0 else "", 11, "k")
            lines.append(line.cell(alert["level"].lower() if j == 0 else "", 10, style).add(part))
    return lines


# How a router's service status is drawn.
SERVICE_STYLES = {"running": "g", "stopped": "r", "disabled": "d"}


def _lease_phrase(machine, judged):
    """A reserved machine's lease as the router's section shows it: its name, the addresses leased it, red where it
    is not the reserved one, and none when it has none: yellow for a running VM, dim for a stopped one and for a
    machine that is no VM of this setup's, which keeps a static address (the NAS, the Proxmox host)."""
    name, reserved = machine["name"], machine.get("address") or ""
    addresses = [lease["address"] for lease in machine.get("leased") or []]
    phrase = [(name, "b")]
    if addresses:
        wrong = judged and reserved and reserved not in addresses
        phrase.append((f" {', '.join(addresses)}", "r" if wrong else ""))
        if wrong:
            phrase.append((f", not {reserved}", "r"))
    elif machine.get("vm") not in ("", "running"):
        phrase.append((f" no lease, VM {machine['vm']}", "d"))
    else:
        phrase.append((" no lease", "y" if judged and machine.get("vm") == "running" else "d"))
    if judged and machine.get("taken"):
        wrong = addresses and reserved not in addresses
        phrase.append((", which another machine holds" if wrong else f", {reserved} leased to another machine", "r"))
    return phrase


def _router_lines(model):
    found = model.get("router") or {}
    if not found or found.get("unread"):
        return [Line().add("ROUTER", "h").add("  ").add("not read", "d")]
    version, address = found.get("version"), found.get("address", "")
    facts = [f"OPNsense {version} at {address}" if version else address]
    facts.append(f"up {_uptime(found['uptime'])}" if found.get("uptime") is not None else "")
    lines = [Line().add("ROUTER", "h").add("  ").add(" · ".join(f for f in facts if f), "d")]
    updates = found.get("updates")
    if updates is not None and not updates.get("checked"):
        lines += _phrases("Updates", [[("not checked since it booted", "d")]])
    elif updates is not None:
        count = updates.get("packages") or updates.get("sets") or 0
        phrases = []
        if updates.get("connection") not in ("", "ok"):
            phrases.append([(f"check failed: mirror {updates['connection']}", "y")])
        else:
            phrases.append([(f"{count} waiting" if count else "none", "y" if count else "g")])
        if updates.get("major"):
            phrases.append([(f"OPNsense {updates['major']} offered", "")])
        if updates.get("checked_ago") is not None:
            phrases.append([(f"checked {_since(updates['checked_ago'])}", "d")])
        lines += _phrases("Updates", phrases)
    phrases = []
    if found.get("load"):
        phrases.append([("load " + " ".join(f"{value:.2f}" for value in found["load"]), "")])
    memory = found.get("memory")
    if memory:
        phrases.append([(f"memory {memory['used'] / memory['total']:.0%} of {_gib(memory['total'])} GiB", "")])
    for disk in found.get("disks") or []:
        fraction = _fraction(disk)
        style = screen.fullness(fraction, STORAGE_TODO, STORAGE_PROBLEM)
        phrases.append([(disk["mountpoint"], "b"), (" ", ""), (screen.bar(fraction), style), (f" {fraction:.0%}", "")])
    drift = found.get("clock_drift")
    if drift is not None and abs(drift) >= CLOCK_DRIFT:
        phrases.append([(f"clock {_drift_text(abs(drift))} {'behind' if drift < 0 else 'ahead'}", "y")])
    if phrases:
        lines += _phrases("System", phrases)
    services = []
    if found.get("unbound") is not None:
        services.append([("Unbound ", ""), (found["unbound"] or "unknown", SERVICE_STYLES.get(found["unbound"], "r"))])
    if found.get("dhcp") and found.get("isc"):
        services.append([("ISC's DHCP ", ""), ("serves the LAN", "y")])
    elif found.get("dhcp") and found.get("dnsmasq") is not None:
        dnsmasq = found["dnsmasq"] or "unknown"
        services.append([("Dnsmasq ", ""), (dnsmasq, "g" if dnsmasq == "running" else "r")])
    if services:
        lines += _phrases("Services", services)
    if found.get("dhcp") and found.get("isc"):
        lines += _phrases("Leases", [[("none yet, until the DHCP takeover", "d")]])
    elif found.get("leases") is not None:
        judged = found.get("leases_judged")
        leases = [_lease_phrase(m, judged) for m in found["leases"]]
        lines += _phrases("Leases", leases or [[("no machine reserved", "d")]])
    backup = found.get("backup")
    if backup and not backup.get("stored"):
        lines += _phrases("Backup", [[("none yet", "y")]])
    elif backup:
        state = (
            ("the running revision", "g")
            if backup.get("in_sync")
            else ("not in the router's history", "y")
            if backup.get("diverged")
            else ("older than the running revision", "y")
        )
        lines += _phrases("Backup", [[state], [(f"made {_since(backup.get('stored_ago'))}", "d")]])
    for refused in found.get("refused") or []:
        why = [(and_list(refused["parts"]), ""), (f": its key lacks {refused['privilege']}", "d")]
        lines += _phrases("Not read", [why])
    return lines


def _error_lines(errors):
    lines = []
    for error in errors:
        for i, part in enumerate(screen.fill(f"not read: {error}", WIDTH - 3)):
            lines.append(Line().add(" " if i == 0 else "   ").add(part, "d"))
    return [*lines, Line()] if lines else []


def mask_addresses(text):
    """`text` with every IPv4 and IPv6 address in it as <addr>, a port, a prefix length or brackets around it kept:
    what just status --mask shows, for a report pasted where others read it."""

    def masked(found):
        try:
            ipaddress.ip_address(found.group(0))
        except ValueError:
            return found.group(0)
        return ADDRESS_MASK

    return IPV6.sub(masked, IPV4.sub(masked, text))


def blocks(model, color=False, mask=False):
    """The report's text in blocks, in order, each (name, lines), with ANSI colours when `color`: the head, each section
    shown that has anything to show, in TYPES' order, then the reads that failed (errors), what needs attention, last,
    where a terminal leaves it in view, and the exit line, below a line naming the sections. just status's callback
    prints them one by one, each section as soon as the sources it is worked out from are read (section_sources), and
    text() joins them. With `mask`, every address reads <addr> (mask_addresses), each piece of a line masked before its
    colour, and the model keeps them."""
    out = []
    head = Line().add("homeserver", "b")
    if model.get("read_at"):
        head.add(f"  {model['read_at']}", "d")
    out.append(("head", [head.add(f" · {_setup_text(model.get('setup') or {})}", "d"), Line()]))
    types = model["types"]
    prox = model.get("proxmox") or {}
    clu = model.get("cluster") or {}
    prox_read = prox and not prox.get("unread")
    storages = ((prox.get("storages") or []) if prox_read else []) + (model.get("volumes") or [])
    backed_up = model.get("backups") or {}
    sections = {
        "apps": (model.get("apps") or clu) and _apps_lines,
        "admin": model.get("admin") and _admin_lines,
        "tailscale": model.get("tailscale") and _tailscale_lines,
        "vms": prox_read and (lambda m: _vm_lines(prox)),
        "storage": storages and (lambda m: _storage_lines(storages)),
        "backups": (backed_up.get("jobs") or backed_up.get("vms")) and _backup_lines,
        "cluster": clu and _cluster_lines,
        "nas": (model.get("setup") or {}).get("nas") and _nas_lines,
        "router": (model.get("setup") or {}).get("router") and _router_lines,
    }
    for name in TYPES:
        if name in types and sections[name]:
            out.append((name, [*sections[name](model), Line()]))
    nas_errors = ((model.get("nas") or {}).get("errors") or []) if "nas" in types else []
    router_errors = ((model.get("router") or {}).get("errors") or []) if "router" in types else []
    errors = _error_lines((prox.get("errors") or []) + (clu.get("errors") or []) + nas_errors + router_errors)
    if errors:
        out.append(("errors", errors))
    if model["attention"]:
        out.append(("attention", [*_attention_lines(model), Line()]))
    problems = sum(1 for a in model["attention"] if a["level"] == "problem")
    unread = sum(1 for a in model["attention"] if a["level"] == "unread")
    summary = (
        f"{unread} source{'s' if unread != 1 else ''} not read"
        if unread
        else f"{problems} problem{'s' if problems != 1 else ''}"
        if problems
        else "nothing is wrong"
    )
    # The sections and --json on a line of their own, which would not fit beside the exit code; that ends the report.
    hint = Line().add(f"sections: {' '.join(TYPES)} · --json", "d")
    foot = Line().add(f"exit {model['exit']}", "r" if model["exit"] else "g")
    out.append(("exit", [hint, foot.add(f" · {summary}", "d")]))
    if mask:
        return [
            (name, [screen.render([(mask_addresses(t), s) for t, s in line.parts], color) for line in lines])
            for name, lines in out
        ]
    return [(name, [line.text(color) for line in lines]) for name, lines in out]


def text(model, color=False, mask=False):
    """The report as the terminal shows it, with ANSI colours when `color`, and every address as <addr> when `mask`:
    its blocks, joined."""
    return "\n".join(line for _, lines in blocks(model, color, mask) for line in lines) + "\n"


class FilterModule:
    def filters(self):
        return {
            "status_proxmox": proxmox,
            "status_running_vms": running_vms,
            "status_upgrades_kept": upgrades_kept,
            "status_upgrades_to_keep": upgrades_to_keep,
            "status_backup_failed_runs": backup_failed_runs,
            "status_cluster": cluster,
            "status_nas": nas,
            "status_router": router,
            "status_credentials": credentials,
            "status_probe_targets": probe_targets,
            "status_unknown_types": unknown_types,
            "status_types_shown": types_shown,
            "status_sources": sources,
            "status_host_reads": host_reads,
            "status_merge": merge,
            "status_report": report,
            "status_text": text,
        }
