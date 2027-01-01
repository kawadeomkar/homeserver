"""The role against a real OPNsense: the lab router in QEMU on the testing VM (router_lab.py), the live tests L1-L15
of the DHCP plan, each run's output what PR descriptions quote.

They run in file order against one router, each starting from the state the one before left, as the home router would
go through them: the seed restored onto a fresh install (L1), the privileges (L2), the takeover with leased clients and
its record (L3), what Dnsmasq and Unbound then serve (L4, L5), a run that changes nothing (L6), os-isc-dhcp gone after
a reboot (L7), the fallback, which deletes the record (L8), the refusals (L9), the firmware job's timing and the resume
from the record (L11), the apps' domain (L12), a real put-back (L13), a takeover killed after ISC stopped (L14) and a
reboot after a failed removal (L15). L13 to L15 start from ISC's DHCP, restored from the last record's backup.
L16, the NAT plan's lab test, keeps the rule for direct tailnet connections under its own tag, whatever the DHCP is:
added, a second run, drift set back, turned off; after L1 alone it runs too (-k 'l1_ or l16'). L17, after L16, has
tailscaled's traffic on the router's pf: the states made before the rule dropped by the next run, and those each of
the role's changes makes stale (-k 'l1_ or l16 or l17').

Run, on the testing VM only: just test lab, or this lab alone, pytest tests/integration/test_router_lab.py --lab -x
Without --lab every test here is skipped (conftest.py), so just test and CI never boot the lab.
"""

import contextlib
import csv
import io
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lab_vm  # noqa: E402
import router_lab  # noqa: E402
from test_idempotence import PLAYBOOK as ANSIBLE_PLAYBOOK  # noqa: E402
from test_idempotence import SMALL_SIZES, run  # noqa: E402
from test_opnsense import process_tree  # noqa: E402

dnsmasq = router_lab._load(
    "ansible.module_utils.opnsense_dnsmasq", router_lab.ROLE / "module_utils" / "opnsense_dnsmasq.py"
)

pytestmark = pytest.mark.lab

PLAYBOOK = "router.yml"


@dataclass
class Lab:
    work: Path
    router: router_lab.Router
    version: str
    key: str = field(repr=False)
    secret: str = field(repr=False)
    seed: str
    backups: Path
    backup_password: str = field(repr=False)
    clients: dict = field(default_factory=dict)
    talos_mac: str = field(default_factory=lab_vm.random_mac)
    fallback: str = ""
    machines: list = field(default_factory=list)

    @property
    def network(self):
        return self.router.lan.network

    def host(self, n):
        return str(self.network[n])

    def client(self, name):
        if name not in self.clients:
            self.clients[name] = router_lab.Client(self.work, name).up()
        return self.clients[name]

    def secrets(self):
        """What must never reach Ansible's output. Not root's factory password, which is public, and the word the
        inventory names the router by."""
        return (self.secret, self.backup_password)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    work = tmp_path_factory.mktemp("lab")
    lab_vm.prepare_host(router_lab.PACKAGES)
    base, version = router_lab.updated_disk(work)
    print(f"lab router: OPNsense {version}, from {router_lab.IMAGE} updated within its series")
    backups, backup_password = work / "backups", secrets.token_urlsafe(24)
    seeding = router_lab.Router(work, router_lab.overlay(base, work / "seeding.qcow2"))
    try:
        seeding.boot()
        key, secret, seed = router_lab.make_seed(seeding, backups, backup_password, version)
    finally:
        seeding.stop()
    # A router booted from the updated disk again, which holds neither the lab's user nor its key: a fresh install.
    router = router_lab.Router(work, router_lab.overlay(base, work / "router.qcow2"))
    router.boot()
    lab = Lab(work, router, version, key, secret, seed, backups, backup_password)
    yield lab
    for client in lab.clients.values():
        client.down()
    for machine in lab.machines:
        machine.kill()
    router.stop()


def lab_vars(lab, **more):
    """router.yml's settings for the lab router, as local.yml and the vault give them at home."""
    return {
        "opnsense_address": lab.router.host,
        "opnsense_api_port": 443,
        "opnsense_api_cert_sha256": lab.router.fingerprint,
        "vault_opnsense_api_key": lab.key,
        "vault_opnsense_api_secret": lab.secret,
        "vault_opnsense_backup_password": lab.backup_password,
        "vault_opnsense_root_password": router_lab.FACTORY_ROOT_PASSWORD,
        "router_backup_dir": str(lab.backups),
        **more,
    }


def play(lab, check=False, args=(), **more):
    """Run router.yml against the lab router; (return code, output), the output printed for the run's log and checked
    for the lab's secrets."""
    rc, _, out = run(PLAYBOOK, lab_vars(lab, **more), check=check, args=args)
    print(out)
    for secret in lab.secrets():
        assert secret not in out
    return rc, out


def test_l1_the_role_restores_the_seed_onto_a_fresh_router_and_isc_serves(lab):
    rc, out = play(lab, opnsense_restore=lab.seed)
    assert rc != 0
    assert "so it is taken for a fresh install" in out
    assert "Nothing was sent to it" in out
    rc, out = play(lab, opnsense_restore=lab.seed, opnsense_bootstrap_cert_sha256=lab.router.fingerprint)
    assert rc == 0, out
    # The restore installs os-isc-dhcp, whose ISC starts only once the router has booted with it (its chroot).
    assert "and started ISC's DHCP, which it enables, after rebooting the router" in out, out
    info = key_api(lab).get("/api/core/firmware/info")
    print(
        f"L1: firmware/info lists {len(info.get('plugin') or [])} plugins; os-isc-dhcp: "
        f"{[p for p in info.get('plugin') or [] if p.get('name') == router_lab.ISC_PLUGIN]}"
    )
    assert router_lab.ISC_PLUGIN in installed_plugins(info)
    lease = lab.client("before").lease()
    assert lease is not None, "no DHCP server answered on the lab LAN"
    first, last = router_lab.lab_hosts(lab.network)["isc_range"]
    assert ipaddress.ip_address(first) <= ipaddress.ip_address(lease["ip"]) <= ipaddress.ip_address(last)
    print(f"L1: a client leased {lease['ip']} from ISC (server {lease['serverid']})")


def cluster(lab):
    """The home setup's cluster, host and pool, on the lab's prefix: the host at 20, the nodes at 30 and 31 (the
    control plane the Talos VM of L5, the worker a client of the lab), MetalLB's 40-49, the pool ISC's 100-199."""
    return {
        "proxmox_address": lab.host(20),
        "proxmox_mac": lab.client("pve").mac,
        "kubernetes_node_addresses": {"homeserver-cp-1": lab.host(30), "homeserver-worker-1": lab.host(31)},
        "kubernetes_node_macs": {"homeserver-cp-1": lab.talos_mac, "homeserver-worker-1": lab.client("worker").mac},
        "kubernetes_node_sizes": SMALL_SIZES,
        "kubernetes_lb_range": f"{lab.host(40)}-{lab.host(49)}",
        "kubernetes_lb_traefik_ip": lab.host(40),
        "kubernetes_lb_frigate_ip": lab.host(41),
        "flux_sync_url": "https://github.com/example/homeserver.git",
        "router_dhcp_range": f"{lab.host(100)}-{lab.host(199)}",
    }


def changed(out):
    """The router's changed count in the play's recap."""
    return int(re.search(r"^\S+\s*: ok=\d+\s+changed=(\d+)", out, re.M)[1])


def key_api(lab):
    """The role's key, as the role uses it."""
    return router_lab.api.OPNsenseClient(lab.router.host, lab.key, lab.secret, cert_sha256=lab.router.fingerprint)


DNSMASQ = ("page-services-dnsforwarder", "Services: Dnsmasq DNS/DHCP: Settings")
GRANT = ("--tags", "opnsense_privileges")


def holders(web, privilege):
    users = web.get(f"/api/auth/priv/get_item/{privilege}").get("priv", {}).get("users") or {}
    return sorted(o.get("value") for o in users.values() if isinstance(o, dict) and o.get("selected") in (1, "1"))


def test_l2_the_grant_gives_the_key_the_dhcp_privilege_once_and_keeps_another_users(lab):
    with pytest.raises(router_lab.api.OPNsenseAuthError) as refused:
        key_api(lab).get("/api/dnsmasq/settings/get")
    print(f"L2: before the grant, the key: {refused.value}")
    web = lab.router.root()
    answer = web.post("/api/auth/user/add", {"user": {"name": "other", "password": secrets.token_urlsafe(32)}})
    assert answer.get("result") == "saved", answer
    router_lab.grant(web, DNSMASQ[0], "other")
    rc, out = play(lab, **cluster(lab))
    assert rc != 0
    assert DNSMASQ[1] in out
    rc, out = play(lab, check=True, args=GRANT, opnsense_grant_privileges=True, **cluster(lab))
    assert rc == 0
    rc, out = play(lab, args=GRANT, opnsense_grant_privileges=True, **cluster(lab))
    assert rc == 0 and changed(out) >= 1
    rc, out = play(lab, args=GRANT, opnsense_grant_privileges=True, **cluster(lab))
    assert rc == 0 and changed(out) == 0
    assert key_api(lab).get("/api/dnsmasq/settings/get")
    assert holders(lab.router.root(), DNSMASQ[0]) == sorted(["other", router_lab.LAB_USER])


def test_l3_the_takeover_moves_a_reserved_client_at_renewal_and_keeps_an_unreserved_ones_address(lab):
    leased = {name: lab.client(name).start() for name in ("worker", "pve", "plain")}
    print(f"L3: before the takeover, ISC leased: {leased}")
    assert all(leased.values()), leased
    rc, out = play(lab, check=True, opnsense_dhcp_takeover=True, **cluster(lab))
    assert rc == 0
    assert record(lab) is None, "the dry run wrote the takeover's record"
    before = found(lab)
    rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
    assert rc == 0
    lab.fallback = re.search(r"opnsense_restore=(config-[0-9._]+\.xml)", out)[1]
    taken = record(lab)
    print(f"L3: the record: phases {taken['phases']}; before {json.dumps(taken['before'], sort_keys=True)}")
    print(f"L3: read as root before the takeover: {json.dumps(before, sort_keys=True)}")
    assert taken["phase"] == "removed" and taken["backup"] == lab.fallback
    assert taken["before"]["runs"] == before["runs"]
    assert taken["before"]["objects"] == before["objects"]
    renewed = {name: lab.client(name).renew(timeout=120) for name in leased}
    for name, events in renewed.items():
        print(f"L3: {name} at renewal: {[(e['event'], e.get('ip'), e.get('message')) for e in events]}")
    after = {name: lab.client(name).address() for name in leased}
    print(f"L3: after the takeover: {after}")
    assert after["worker"] == lab.host(31)
    assert after["pve"] == lab.host(20)
    assert after["plain"] == leased["plain"]


DOMAIN = "lan.internal"
POOL = (100, 199)
STATUS = {
    "ISC": "/api/dhcpv4/service/status",
    "Dnsmasq": "/api/dnsmasq/service/status",
    "Unbound": "/api/unbound/service/status",
}


def record(lab):
    """The takeover's record, as the role left it beside the lab's backups; None when there is none."""
    path = lab.backups / "takeover.json"
    return json.loads(path.read_text()) if path.exists() else None


def found(lab):
    """What the takeover's record keeps of a router, read as root: whether ISC, Dnsmasq and Unbound run, and Dnsmasq's
    settings, hosts and ranges and Unbound's forwards, as the role's own snapshot() keeps them."""
    web = lab.router.root()

    def runs(path):
        try:
            return web.get(path).get("status") == "running"
        except router_lab.api.OPNsenseError:
            # ISC's API is gone with its plugin.
            return False

    def rows(path):
        return [row for row in web.get(path).get("rows") or [] if isinstance(row, dict) and row.get("uuid")]

    settings = dnsmasq.flatten(web.get("/api/dnsmasq/settings/get").get("dnsmasq") or {})
    objects = dnsmasq.snapshot(
        settings,
        rows("/api/dnsmasq/settings/search_host"),
        rows("/api/dnsmasq/settings/search_range"),
        rows("/api/unbound/settings/search_forward"),
    )
    return {"runs": {name: runs(path) for name, path in STATUS.items()}, "objects": objects}


def in_pool(lab, address):
    return lab.host(POOL[0]) <= address <= lab.host(POOL[1]) if address else False


def installed_plugins(info):
    return [p.get("name") for p in info.get("plugin") or [] if str(p.get("installed")) == "1"]


def installed(lab):
    """The plugins the router has installed, read through the key as the role reads them."""
    return installed_plugins(key_api(lab).get("/api/core/firmware/info"))


def test_l4_dnsmasq_and_unbound_render_the_roles_settings(lab):
    conf = lab.router.shell("cat /usr/local/etc/dnsmasq.conf; ls -d /usr/local/etc/dnsmasq*")
    print("L4: /usr/local/etc/dnsmasq.conf\n" + conf)
    unbound = lab.router.shell(
        f"grep -rn -B2 -A4 '{DOMAIN}\\|in-addr.arpa' /var/unbound/*.conf /var/unbound/etc/ 2>/dev/null"
    )
    print("L4: Unbound's forwards\n" + unbound)
    for name, n in (("worker", 31), ("pve", 20)):
        assert lab.client(name).mac in conf.lower()
        assert lab.host(n) in conf
    assert lab.host(POOL[0]) in conf and lab.host(POOL[1]) in conf
    assert DOMAIN in conf
    assert DOMAIN in unbound and "53053" in unbound


def test_l5_the_node_gets_its_address_and_name_and_another_client_does_not_get_its_name(lab, request):
    accepted = request.config.getoption("talos_iso_sha256")
    iso = lab_vm.talos_iso(accepted)
    pinned = lab_vm.pin("kubernetes_iso_sha256")
    given = f"given in place of the pin {pinned}" if accepted else "the pin"
    print(f"L5: the Talos ISO {iso.name}, SHA-256 {accepted or pinned}: {given}")
    talos = lab_vm.Machine(
        lab.work, "talos", None, memory=2048, mac=lab.talos_mac, extra=["-cdrom", str(iso), "-boot", "d"]
    )
    lab.machines.append(talos)
    talos.start()
    web, row, deadline = lab.router.root(), None, router_lab.time.monotonic() + 600
    while row is None and router_lab.time.monotonic() < deadline:
        rows = web.get("/api/dnsmasq/leases/search").get("rows") or []
        row = next((r for r in rows if lab.talos_mac in json.dumps(r).lower()), None)
        router_lab.time.sleep(5)
    print(f"L5: Dnsmasq's lease of the Talos VM in maintenance mode: {row}")
    assert row is not None
    assert lab.host(30) in json.dumps(row)
    name = f"homeserver-cp-1.{DOMAIN}"
    forward, reverse = router_lab.dig(lab.router.host, name), router_lab.dig(lab.router.host, "-x", lab.host(30))
    print(f"L5: {name} -> {forward}; {lab.host(30)} -> {reverse}")
    assert forward == [lab.host(30)]
    assert reverse == [name + "."]
    imposter = lab.client("imposter").lease(hostname="homeserver-cp-1")
    after = router_lab.dig(lab.router.host, name)
    print(f"L5: a client asking for the node's name leased {imposter and imposter['ip']}; {name} -> {after}")
    assert after == [lab.host(30)]
    talos.kill()


def test_l6_a_second_run_changes_nothing(lab):
    rc, out = play(lab, **cluster(lab))
    assert rc == 0
    assert changed(out) == 0


def test_l7_isc_is_gone_and_after_a_reboot_only_dnsmasq_serves(lab):
    assert router_lab.ISC_PLUGIN not in installed(lab)
    offset = len(lab.router.console())
    lab.router.root().post("/api/core/system/reboot")
    lab.router.wait_booted(offset)
    web = lab.router.root()
    with pytest.raises(router_lab.api.OPNsenseError) as gone:
        web.get("/api/dhcpv4/service/status")
    status = web.get("/api/dnsmasq/service/status")
    lease = lab.client("after-reboot").lease()
    print(f"L7: after the reboot, ISC: {gone.value}; Dnsmasq: {status}; a new client leased {lease and lease['ip']}")
    assert status.get("status") == "running"
    assert in_pool(lab, lease and lease["ip"])


def test_l8_the_fallback_brings_isc_back_with_dnsmasq_off(lab):
    assert lab.fallback, "L3 named no fallback"
    rc, out = play(lab, opnsense_restore=lab.fallback)
    assert rc == 0
    assert router_lab.ISC_PLUGIN in installed(lab)
    web = lab.router.root()
    settings = web.get("/api/dnsmasq/settings/get").get("dnsmasq") or {}
    isc = web.get("/api/dhcpv4/service/status")
    lease = lab.client("after-fallback").lease()
    print(
        f"L8: after {lab.fallback}: Dnsmasq enable={settings.get('enable')}; ISC: {isc}; a new client leased "
        f"{lease and lease['ip']}"
    )
    assert settings.get("enable") == "0"
    assert isc.get("status") == "running"
    assert in_pool(lab, lease and lease["ip"])
    assert record(lab) is None, "the restore of the record's backup left the record"
    rc, out = play(lab, check=True, opnsense_dhcp_takeover=True, **cluster(lab))
    assert rc == 0 and "Would take the LAN's DHCP over from ISC's" in out


def test_l9_the_role_refuses_against_the_real_api(lab):
    settings = cluster(lab)
    rc, out = play(lab, **settings)
    assert rc != 0 and "ISC's DHCP serves" in out
    other = settings | {"router_dhcp_range": f"{lab.host(110)}-{lab.host(190)}"}
    rc, out = play(lab, check=True, opnsense_dhcp_takeover=True, **other)
    assert rc != 0 and lab.host(110) in out and lab.host(POOL[0]) in out
    web = lab.router.root()
    added = web.post(
        "/api/dnsmasq/settings/add_host",
        {"host": {"host": "byhand", "ip": lab.host(60), "hwaddr": lab.client("worker").mac}},
    )
    assert added.get("result") == "saved", added
    # A host made by hand with one of the role's MACs is one the takeover replaces (the plan's decision D), as it
    # will the home router's; outside the takeover it is refused (the fake's test).
    rc, out = play(lab, check=True, opnsense_dhcp_takeover=True, **settings)
    assert rc == 0 and "replaced the router's own byhand" in out
    # A forward by hand for the LAN's domain the takeover refuses.
    forward = web.post(
        "/api/unbound/settings/add_forward",
        {
            # Unbound's forwards are its "dot" items, as the role posts them.
            "dot": {
                "enabled": "1",
                "type": "forward",
                "domain": DOMAIN,
                "server": "127.0.0.1",
                "port": "53054",
                "description": "by hand",
            }
        },
    )
    assert forward.get("result") == "saved", forward
    rc, out = play(lab, check=True, opnsense_dhcp_takeover=True, **settings)
    refused = re.search(r"Unbound already forwards [^\"]*", out)
    print(f"L9: {refused and refused[0]}")
    assert rc != 0 and refused is not None
    assert web.post(f"/api/unbound/settings/del_forward/{forward['uuid']}").get("result") == "deleted"
    assert web.post(f"/api/dnsmasq/settings/del_host/{added['uuid']}").get("result") == "deleted"
    router_lab.revoke(web, DNSMASQ[0], router_lab.LAB_USER)
    rc, out = play(lab, **settings)
    assert rc != 0 and DNSMASQ[1] in out
    rc, out = play(lab, args=GRANT, opnsense_grant_privileges=True, **settings)
    assert rc == 0


def services(lab):
    """Dnsmasq's and Unbound's process ids, read on the console: a restart changes them."""
    return lab.router.shell("pgrep -x dnsmasq; pgrep -x unbound").split()


class Watch(threading.Thread):
    """firmware/upgradestatus polled as root every half second while the role runs: each change of the log's first
    and last lines, with its time."""

    def __init__(self, router):
        super().__init__(daemon=True)
        self.router, self.seen, self.stop = router, [], threading.Event()

    def run(self):
        web, start, last = self.router.root(), router_lab.time.monotonic(), None
        while not self.stop.is_set():
            try:
                log = str(web.get("/api/core/firmware/upgradestatus").get("log") or "").strip().splitlines()
            except router_lab.api.OPNsenseError:
                log = None
            shown = (log[0], log[-1]) if log else None
            if shown != last:
                self.seen.append((round(router_lab.time.monotonic() - start, 1), shown))
                last = shown
            router_lab.time.sleep(0.5)


def test_l11_the_takeover_waits_for_its_own_removal_after_one_that_failed(lab):
    web = lab.router.root()
    web.post(f"/api/core/firmware/lock/{router_lab.ISC_PLUGIN}")
    for attempt in (1, 2):
        timing = router_lab.removal_timing(web, router_lab.ISC_PLUGIN)
        print(f"L11: a locked removal ({attempt}), seconds after the POST: {timing}")
    rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
    assert rc != 0
    assert router_lab.ISC_PLUGIN in installed(lab)
    first = record(lab)
    assert first["phase"] == "serving", first["phase"]
    lab.router.root().post(f"/api/core/firmware/unlock/{router_lab.ISC_PLUGIN}")
    backups, pids = sorted(lab.backups.glob("config-*.xml")), services(lab)
    watch = Watch(lab.router)
    watch.start()
    rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
    watch.stop.set()
    watch.join(timeout=10)
    print(f"L11: the resumed takeover's firmware log, as polled: {watch.seen}")
    print(f"L11: Dnsmasq's and Unbound's processes before and after the resumed run: {pids}, {services(lab)}")
    assert rc == 0
    assert router_lab.ISC_PLUGIN not in installed(lab)
    assert "as an earlier takeover run left them; then remove os-isc-dhcp" in out
    assert f"before the first takeover run: just deploy router -e opnsense_restore={first['backup']}" in out
    # No backup before the removal, only the backup stage's of what the run left; no restart.
    after = sorted(lab.backups.glob("config-*.xml"))
    assert after[: len(backups)] == backups and len(after) == len(backups) + 1
    assert services(lab) == pids
    assert record(lab)["phase"] == "removed" and record(lab)["backup"] == first["backup"]


def test_l12_the_apps_wildcard_answers_for_a_dhcp_domain_under_it(lab):
    apps = lab_vm.pin("kubernetes_domain_default")
    domain = f"lan.{apps}"
    lab.client("worker").renew()
    rc, _ = play(lab, router_settings_error="", router_dhcp_domain=domain, **cluster(lab))
    assert rc == 0
    name = f"homeserver-worker-1.{domain}"
    answer = router_lab.dig(lab.router.host, name)
    print(
        f"L12: with the DHCP domain {domain} under the apps' {apps}: {name} -> {answer} (Traefik's {lab.host(40)}, "
        f"the worker's {lab.host(31)})"
    )
    rc, _ = play(lab, **cluster(lab))
    assert rc == 0
    assert answer == [lab.host(40)]


def restore_isc(lab):
    """ISC's DHCP back, from the backup the last takeover's record names, which the restore deletes."""
    rc, _ = play(lab, opnsense_restore=record(lab)["backup"])
    assert rc == 0
    assert record(lab) is None and router_lab.ISC_PLUGIN in installed(lab)


def unbound_port(lab, port):
    """The fixture of L13, through the root API: Unbound moved to `port` and restarted."""
    web = lab.router.root()
    answer = web.post("/api/unbound/settings/set", {"unbound": {"general": {"port": port}}})
    assert answer.get("result") == "saved", answer
    # Read back: a set under the wrong key answers saved and changes nothing.
    general = (web.get("/api/unbound/settings/get").get("unbound") or {}).get("general") or {}
    assert general.get("port") == port, general
    web.post("/api/unbound/service/reconfigure")


def test_l13_a_failed_takeover_puts_the_router_back_as_its_record_has_it(lab):
    """Unbound moved onto Dnsmasq's port, through the root API, makes the takeover fail: Dnsmasq.php refuses a port
    another service's dns_ports hold once Dnsmasq is on and its enable or port changes, or Dnsmasq cannot bind it.
    From Dnsmasq off, then from Dnsmasq serving DNS alone (S1's case), the put-back leaves every service and object
    as the record has it, dnsmasq.conf too, and ISC leases again. With the fixture undone, the takeover finishes."""
    restore_isc(lab)
    unbound_port(lab, "53053")
    for start in ("dnsmasq-off", "dnsmasq-dns-only"):
        if start == "dnsmasq-dns-only":
            web = lab.router.root()
            answer = web.post("/api/dnsmasq/settings/set", {"dnsmasq": {"enable": "1", "port": "53054"}})
            assert answer.get("result") == "saved", answer
            web.post("/api/dnsmasq/service/reconfigure")
        before, conf = found(lab), lab.router.shell("cat /usr/local/etc/dnsmasq.conf")
        print(f"L13 ({start}): before the takeover: {json.dumps(before['runs'])}")
        assert before["runs"]["ISC"] and before["runs"]["Dnsmasq"] == (start == "dnsmasq-dns-only")
        rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
        failure = re.search(r"The takeover stopped: [^\"]*", out)
        print(f"L13 ({start}): {failure and failure[0]}")
        assert rc != 0 and failure is not None
        assert "The role put the router back as it was before the run" in out
        after = found(lab)
        assert after == before, json.dumps({"before": before, "after": after}, sort_keys=True)
        assert lab.router.shell("cat /usr/local/etc/dnsmasq.conf") == conf
        taken = record(lab)
        print(f"L13 ({start}): the record's phases: {taken['phases']}")
        assert taken["phase"] == "put back"
        # A client's name makes its interfaces' names, which Linux cuts at 15 characters.
        lease = lab.client(f"pb-{start[8:11]}").lease()
        print(f"L13 ({start}): a new client leased {lease and lease['ip']}")
        assert in_pool(lab, lease and lease["ip"])
    unbound_port(lab, "53")
    rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
    assert rc == 0 and router_lab.ISC_PLUGIN not in installed(lab)
    assert record(lab)["phase"] == "removed"


def names_restore(out, backup):
    """Whether a module's message names the restore of `backup`. The takeover passes root's password, the lab's the
    factory "opnsense", to the module as a secret, so Ansible masks that word in the module's own messages:
    "-e ********_restore=". The report's tasks, which hold no secret, print it as it is."""
    return re.search(rf"just deploy router -e (?:opnsense|\*+)_restore={re.escape(backup)}", out) is not None


def killed_at(lab, phase, until=None, **more):
    """Run router.yml against the lab router and kill it, with every process it started, once the takeover's record
    says `phase` and `until()`, if given, is true, as a controller that loses power would. Returns what the play
    printed until then."""
    environment = {k: v for k, v in os.environ.items() if k != "ANSIBLE_FORCE_COLOR"}
    environment |= {"ANSIBLE_CONFIG": str(HERE / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"}
    variables = json.dumps({"ansible_python_interpreter": sys.executable, **lab_vars(lab, **more)})
    log = lab.work / f"killed-at-{phase.replace(' ', '-')}.log"
    with log.open("w") as out:
        proc = subprocess.Popen(
            [ANSIBLE_PLAYBOOK, str(HERE / PLAYBOOK), "-e", variables],
            env=environment,
            cwd=HERE,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 1800
        while (record(lab) or {}).get("phase") != phase or (until is not None and not until()):
            if proc.poll() is not None or time.monotonic() > deadline:
                proc.kill()
                pytest.fail(f"the play ended or stalled before its record said {phase}:\n{log.read_text()[-3000:]}")
            time.sleep(0.05)
        if record(lab)["phase"] != phase:
            proc.kill()
            pytest.fail(f"the takeover went past {phase} before it could be killed: {record(lab)['phases']}")
        for pid in process_tree(proc.pid):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        proc.wait(timeout=30)
    return log.read_text()


def test_l14_a_takeover_killed_after_isc_stopped_stops_the_next_run_until_restored(lab):
    """The play killed as soon as the record says isc stopped: the next takeover run, its dry run too, changes nothing,
    names the record's backup and says the LAN may have no DHCP server; restoring that backup brings ISC back and
    deletes the record, and the takeover then finishes."""
    restore_isc(lab)
    web = lab.router.root()

    def isc_stopped():
        return web.get(STATUS["ISC"]).get("status") != "running"

    out = killed_at(lab, "isc stopped", until=isc_stopped, opnsense_dhcp_takeover=True, **cluster(lab))
    print(out[-2000:])
    taken = record(lab)
    left = found(lab)
    print(f"L14: killed at {taken['phases']}; then {json.dumps(left['runs'])}")
    assert taken["phase"] == "isc stopped"
    for check in (True, False):
        rc, out = play(lab, check=check, opnsense_dhcp_takeover=True, **cluster(lab))
        assert rc != 0 and "may have no DHCP server now" in out
        assert names_restore(out, taken["backup"]), out[-3000:]
        assert found(lab)["objects"] == left["objects"]
    rc, out = play(lab, opnsense_restore=taken["backup"])
    assert rc == 0 and record(lab) is None
    lease = lab.client("after-killed").lease()
    print(f"L14: after the restore a new client leased {lease and lease['ip']}")
    assert in_pool(lab, lease and lease["ip"]) and found(lab)["runs"]["ISC"]
    rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
    assert rc == 0 and router_lab.ISC_PLUGIN not in installed(lab)


def test_l15_a_reboot_after_a_failed_removal(lab):
    """With the plugin locked the removal fails and the record says serving; then the router reboots. What holds the
    DHCP port after the boot is recorded. The next takeover either resumes at the removal, the router as the record
    says, or stops naming the record's backup, whose restore lets the takeover finish."""
    restore_isc(lab)
    web = lab.router.root()
    web.post(f"/api/core/firmware/lock/{router_lab.ISC_PLUGIN}")
    rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
    assert rc != 0 and "removing os-isc-dhcp failed" in out
    taken = record(lab)
    assert taken["phase"] == "serving"
    offset = len(lab.router.console())
    lab.router.root().post("/api/core/system/reboot")
    lab.router.wait_booted(offset)
    booted = found(lab)
    port = lab.router.shell("sockstat -4l | grep -w 67")
    print(f"L15: after the reboot: {json.dumps(booted['runs'])}; the DHCP port:\n{port}")
    lab.router.root().post(f"/api/core/firmware/unlock/{router_lab.ISC_PLUGIN}")
    rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
    if rc == 0:
        print("L15: the next takeover resumed at the removal")
        assert "as an earlier takeover run left them; then remove os-isc-dhcp" in out
    else:
        print("L15: the next takeover stopped, naming the record's backup")
        assert names_restore(out, taken["backup"]), out[-3000:]
        rc, out = play(lab, opnsense_restore=taken["backup"])
        assert rc == 0 and record(lab) is None
        rc, out = play(lab, opnsense_dhcp_takeover=True, **cluster(lab))
        assert rc == 0
    assert router_lab.ISC_PLUGIN not in installed(lab) and record(lab)["phase"] == "removed"


# The NAT plan's lab test (docs/OPNSENSE-NAT-PLAN.md): the stage alone, by its tag, with the privileges it reaches.
NAT = ("--tags", "opnsense_nat")
SNAT = ("page-filter-snat-api", "Firewall: NAT: Source NAT")
STATES = ("page-diagnostics-showstates", "Diagnostics: Show States")
MARKER = "homeserver: tailnet direct connections (roles/opnsense)"


def direct(lab):
    """Tailscale on the Proxmox host, at its address on the lab's prefix: the router keeps the rule."""
    return {"proxmox_address": lab.host(20), "tailscale_enabled": True}


def snat_rules(lab):
    """Every source NAT rule, through the export the stage reads, as the role's key reads it."""
    text = key_api(lab).download("/api/firewall/source_nat/download_rules").decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text), delimiter=";"))


def ours(lab):
    return [r for r in snat_rules(lab) if r["description"] == MARKER]


def snat_mode(lab):
    general = key_api(lab).get("/api/firewall/source_nat/get")["filter"]["general"]["snat_mode"]
    return next(k for k, v in general.items() if isinstance(v, dict) and v.get("selected") in (1, "1"))


def pf_nat(lab):
    """The NAT rules pf runs, which a rule saved and not applied, or applied in Automatic mode, is not among."""
    return lab.router.shell("pfctl -s nat")


def loaded(lab):
    host = lab.host(20)
    return [line for line in pf_nat(lab).splitlines() if f"from {host} port = 41641" in line]


def test_l16_the_rule_for_direct_tailnet_connections_is_added_kept_set_back_and_turned_off(lab):
    # The privileges, granted as root by the role, the stage's alone: its rule's, and the states', which L17 uses.
    with pytest.raises(router_lab.api.OPNsenseAuthError):
        key_api(lab).get("/api/firewall/source_nat/get")
    rc, out = play(lab, args=NAT, **direct(lab))
    assert rc != 0 and f"lacks {SNAT[1]}, {STATES[1]}" in out, out[-3000:]
    rc, out = play(lab, args=GRANT, opnsense_grant_privileges=True, **direct(lab))
    assert rc == 0 and f"Granted {router_lab.LAB_USER} {SNAT[1]}, {STATES[1]}" in out, out[-3000:]
    mode, before = snat_mode(lab), snat_rules(lab)
    print(f"L16: outbound NAT {mode}, {len(before)} source NAT rules; pf runs:\n{pf_nat(lab)}")
    assert mode == "automatic" and ours(lab) == [] and loaded(lab) == []

    rc, out = play(lab, check=True, args=NAT, **direct(lab))
    assert rc == 0 and "Would add the rule for direct tailnet connections" in out, out[-3000:]
    assert snat_rules(lab) == before and snat_mode(lab) == "automatic"

    rc, out = play(lab, args=NAT, **direct(lab))
    assert rc == 0 and changed(out) >= 1 and "Added the rule for direct tailnet connections" in out, out[-3000:]
    (rule,) = ours(lab)
    print(f"L16: the role's rule as the router exports it: {json.dumps(rule)}")
    assert (rule["enabled"], rule["interface"], rule["protocol"], rule["source_net"], rule["source_port"]) == (
        "1",
        "wan",
        "UDP",
        lab.host(20),
        "41641",
    )
    assert rule["endpoint-independent"] == "1" and rule["staticnatport"] == "0"
    assert snat_mode(lab) == "hybrid"
    (line,) = loaded(lab)
    print(f"L16: pf runs: {line}")
    assert line.endswith("endpoint-independent")
    # The automatic rules stay, now beside the role's: Hybrid.
    assert len(pf_nat(lab).splitlines()) > 1
    undo = re.search(r"just deploy router -e opnsense_restore=(\S+)", out)
    assert undo, out[-3000:]

    rc, out = play(lab, args=NAT, **direct(lab))
    assert rc == 0 and changed(out) == 0, out[-3000:]
    assert "The router keeps the rule for direct tailnet connections" in out

    # Changed by hand, as root's session may: the port and Endpoint Independent, applied.
    web = lab.router.root()
    answer = web.post(
        f"/api/firewall/source_nat/set_rule/{rule['@uuid']}",
        {"rule": {"source_port": "41642", "endpoint-independent": "0"}},
    )
    assert answer.get("result") == "saved", answer
    assert web.post("/api/firewall/source_nat/apply").get("status", "").strip() == "OK"
    assert loaded(lab) == []
    rc, out = play(lab, args=NAT, **direct(lab))
    assert rc == 0 and "Set the rule for direct tailnet connections back" in out, out[-3000:]
    assert "set back source_port: 41642 → 41641, endpoint-independent: 0 → 1" in out
    assert [r["source_port"] for r in ours(lab)] == ["41641"] and loaded(lab)[0].endswith("endpoint-independent")
    rc, out = play(lab, args=NAT, **direct(lab))
    assert rc == 0 and changed(out) == 0, out[-3000:]

    # Turned off: the role's rule off, kept, the mode left Hybrid; the next run changes nothing.
    rc, out = play(lab, args=NAT, opnsense_tailscale_direct=False, **direct(lab))
    assert rc == 0 and "turned the role's rule off" in out, out[-3000:]
    assert [r["enabled"] for r in ours(lab)] == ["0"] and loaded(lab) == [] and snat_mode(lab) == "hybrid"
    rc, out = play(lab, args=NAT, opnsense_tailscale_direct=False, **direct(lab))
    assert rc == 0 and changed(out) == 0 and "the role's rule is off." in out, out[-3000:]
    print(f"L16: turned off, pf runs:\n{pf_nat(lab)}")


# L17: the states the rule's source made before it, on the real router's pf. tailscaled on the Proxmox host is a
# sender in the host's namespace on the lab's LAN, from its address and port 41641 to two peers every 2 s, which keeps
# its states alive as tailscaled's traffic does; the peers are echo servers on the testing VM, at RFC 5737 addresses on
# a dummy interface, which the router's WAN reaches through QEMU's user networking, so nothing leaves the testing VM.
PEERS = (("198.51.100.7", 3478), ("203.0.113.7", 41641))
OUTSIDE_DEV = "lab-peers"
SENDER = """# lab-tailscaled: the host's tailnet port, kept busy
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind((sys.argv[1], int(sys.argv[2])))
s.settimeout(0.2)
peers = [(a, int(p)) for a, p in (t.rsplit(":", 1) for t in sys.argv[3:])]
while True:
    for peer in peers:
        try:
            s.sendto(b"ping", peer)
        except OSError:
            pass
    end = time.monotonic() + 2
    while time.monotonic() < end:
        try:
            s.recvfrom(2048)
        except OSError:
            pass
"""


@contextlib.contextmanager
def tailscaled(lab):
    """The host at its address on the lab's prefix, sending from port 41641 to PEERS until the block ends."""
    sh, stop = router_lab.sh, threading.Event()
    if not Path(f"/sys/class/net/{OUTSIDE_DEV}").exists():
        sh("ip", "link", "add", OUTSIDE_DEV, "type", "dummy", sudo=True)
    for address, _ in PEERS:
        sh("ip", "addr", "replace", f"{address}/32", "dev", OUTSIDE_DEV, sudo=True)
    sh("ip", "link", "set", OUTSIDE_DEV, "up", sudo=True)

    def echo(address, port):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
            server.bind((address, port))
            server.settimeout(0.5)
            while not stop.is_set():
                with contextlib.suppress(OSError):
                    data, peer = server.recvfrom(2048)
                    server.sendto(data, peer)

    for peer in PEERS:
        threading.Thread(target=echo, args=peer, daemon=True).start()
    # The host's namespace, its DHCP client stopped: the host's address, fixed, as the home host's is.
    host = lab.client("pve")
    if host.pidfile.exists():
        sh("kill", host.pidfile.read_text().strip(), sudo=True, check=False)
        host.pidfile.unlink(missing_ok=True)
    sh("ip", "-n", host.ns, "addr", "flush", "dev", host.dev, sudo=True)
    sh("ip", "-n", host.ns, "addr", "add", f"{lab.host(20)}/{lab.network.prefixlen}", "dev", host.dev, sudo=True)
    sh("ip", "-n", host.ns, "route", "replace", "default", "via", lab.router.host, sudo=True)
    peers = [f"{address}:{port}" for address, port in PEERS]
    command = ["ip", "netns", "exec", host.ns, "timeout", "1800", "python3", "-c", SENDER, lab.host(20), "41641"]
    sender = subprocess.Popen(["sudo", "-n", *command, *peers], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield
    finally:
        stop.set()
        # A pattern its own command line does not hold, so pkill's sudo is not among what it stops.
        sh("pkill", "-f", "lab-tailscale[d]", sudo=True, check=False)
        sender.wait(timeout=30)
        sh("ip", "link", "del", OUTSIDE_DEV, sudo=True, check=False)


def tailnet_states(lab):
    """{id: outside port} of the router's outbound states from the host's tailnet port, as the role's key lists them."""
    phrase = {"searchPhrase": f"{lab.host(20)}:41641", "rowCount": 500, "current": 1}
    rows = key_api(lab).post("/api/diagnostics/firewall/query_states", phrase)["rows"]
    return {r["id"]: r["src_port"] for r in rows if r.get("direction") == "out" and r.get("nat_addr") == lab.host(20)}


def settled(lab, timeout=60):
    """The host's outbound states once there is one for each peer."""
    deadline = time.monotonic() + timeout
    while True:
        found = tailnet_states(lab)
        if len(found) == len(PEERS) or time.monotonic() > deadline:
            return found
        time.sleep(2)


def dropped_states(out):
    said = re.search(r"(would drop|dropped) (?:the )?(\d+) states? from \S+", out)
    return (said[1], int(said[2])) if said else None


def test_l17_states_made_before_the_rule_are_dropped_and_tailscaled_gets_one_outside_port(lab):
    """The home router after the NAT stage as merged: the rule loaded while tailscaled's states, made before it, kept a
    port each. A run with nothing else to change drops them, its dry run dropping none; the next states share one
    port; a rerun changes nothing. Then the role's own changes, the rule turned off and on: each drops the states that
    held the mapping from before it."""
    (rule,) = ours(lab)
    assert rule["enabled"] == "0" and loaded(lab) == [], "L17 runs after L16, which turns the rule off"
    with tailscaled(lab):
        before = settled(lab)
        print(f"L17: before the rule, the host's outbound states and their outside ports: {before}")
        assert len(before) == len(PEERS) and len(set(before.values())) == len(PEERS), before

        # Turned on and applied as the stage merged in #191 did: the states pf holds keep their ports.
        web = lab.router.root()
        assert web.post(f"/api/firewall/source_nat/toggle_rule/{rule['@uuid']}/1").get("result") == "Enabled"
        assert web.post("/api/firewall/source_nat/apply").get("status", "").strip() == "OK"
        (line,) = loaded(lab)
        assert line.endswith("endpoint-independent"), line
        time.sleep(6)
        assert tailnet_states(lab) == before, "pf translates a connection only when it makes its state"

        rc, out = play(lab, check=True, args=NAT, **direct(lab))
        assert rc == 0 and dropped_states(out) == ("would drop", 2), out[-3000:]
        assert f"made before the rule: they map to {len(PEERS)} outside ports" in out, out[-3000:]
        assert tailnet_states(lab) == before

        rc, out = play(lab, args=NAT, **direct(lab))
        assert rc == 0 and changed(out) >= 1 and dropped_states(out) == ("dropped", 2), out[-3000:]
        assert "The router keeps the rule for direct tailnet connections" in out, out[-3000:]
        after = settled(lab)
        print(f"L17: after the run, the host's outbound states and their outside ports: {after}")
        assert not set(after) & set(before) and len(after) == len(PEERS), after
        assert len(set(after.values())) == 1, f"Endpoint Independent maps the source to one port: {after}"

        rc, out = play(lab, args=NAT, **direct(lab))
        assert rc == 0 and changed(out) == 0 and dropped_states(out) is None, out[-3000:]
        assert tailnet_states(lab) == after

        # The role's own change, the rule turned off: the states held its mapping, and the next get a port each.
        rc, out = play(lab, args=NAT, opnsense_tailscale_direct=False, **direct(lab))
        assert rc == 0 and "turned the role's rule off" in out and dropped_states(out) == ("dropped", 2), out[-3000:]
        assert "which held the mapping from before the change" in out, out[-3000:]
        off = settled(lab)
        print(f"L17: the rule turned off, the host's outbound states and their outside ports: {off}")
        assert not set(off) & set(after) and len(set(off.values())) == len(PEERS), off

        # And on again: the states made while it was off are dropped, and the next share one port again.
        rc, out = play(lab, args=NAT, **direct(lab))
        assert rc == 0 and "Set the rule for direct tailnet connections back" in out, out[-3000:]
        assert dropped_states(out) == ("dropped", 2), out[-3000:]
        on = settled(lab)
        print(f"L17: the rule turned on, the host's outbound states and their outside ports: {on}")
        assert not set(on) & set(off) and len(set(on.values())) == 1, on
        rc, out = play(lab, args=NAT, **direct(lab))
        assert rc == 0 and changed(out) == 0 and dropped_states(out) is None, out[-3000:]
