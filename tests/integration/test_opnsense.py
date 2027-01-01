"""Runs router.yml's play against fake_opnsense.py: the read, the backups and the restores.

The read: each run reads the router's release and plugins and refuses one below the role's floor (or a development
one), in a dry run too. The key pair goes only to a server presenting the pinned certificate: another certificate is
refused before any request is sent; a wrong pair is refused with the router's 401; without opnsense_address the play
ends before the role runs.

The backups: the first run backs the router's configuration up, encrypted so that openssl itself opens it with the
password, mode 0600 in a 0700 directory; a run with nothing changed changes nothing; a revision made on the router is
backed up by the next real run and announced by a dry run, which writes nothing; a router whose history lacks the
newest backup (restored or reinstalled by hand) is refused, unless told to accept it. Nothing ever writes to the
router.

The DNS record and the LAN's DHCP: below, each in its section.

The restores, only when asked: onto the router as it is known, its configuration backed up first and nothing done
when it already runs the backup; onto a fresh install at another address, whose certificate is only read and printed
until it is pinned, then logged in to as root, restored, waited for at the router's own address and backed up. A dry
run proves the login and the password and restores nothing; a wrong root password and an interface mismatch stop the
run. No password, key or secret the configuration holds reaches Ansible's output.

The play runs with this repo's own group_vars for the router and addresses on loopback. Run: just test idempotence
"""

import contextlib
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_opnsense  # noqa: E402
from test_idempotence import NODE_MACS, SMALL_SIZES, expect, free_port, mac, read, run, write  # noqa: E402
from test_idempotence import PLAYBOOK as ANSIBLE_PLAYBOOK  # noqa: E402

PLAYBOOK = "router.yml"
ROUTER = "127.0.0.1"
BACKUP_PASSWORD = "backup-password-sentinel-5d0e"
SECRETS = (fake_opnsense.API_SECRET, fake_opnsense.ROOT_PASSWORD, fake_opnsense.CONFIG_SECRET, BACKUP_PASSWORD)


def certificate(work, name):
    """A self-signed certificate and key in `work`, and the certificate's SHA-256 fingerprint as openssl prints it."""
    cert, key = work / f"{name}.pem", work / f"{name}.key"
    subprocess.run(
        [
            *("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "1"),
            *("-subj", "/CN=localhost"),
        ],
        check=True,
        capture_output=True,
    )
    out = subprocess.run(
        ["openssl", "x509", "-in", cert, "-noout", "-fingerprint", "-sha256"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return cert, key, out.strip().split("=", 1)[1]


def wait_for(port):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


@pytest.fixture
def router(tmp_path):
    cert, key, fingerprint = certificate(tmp_path, "router")
    fresh_cert, fresh_key, fresh = certificate(tmp_path, "fresh")
    _, _, other = certificate(tmp_path, "other")
    state, calls = tmp_path / "state.json", tmp_path / "calls.jsonl"
    write(state, fake_opnsense.initial_state())
    calls.touch()
    port, bootstrap = free_port(), free_port()
    log = (tmp_path / "fake.log").open("w")
    proc = subprocess.Popen(
        [
            *(sys.executable, HERE / "fake_opnsense.py", "--port", str(port), "--cert", cert, "--key", key),
            *("--state", state, "--call-log", calls),
            *("--bootstrap-port", str(bootstrap), "--bootstrap-cert", fresh_cert, "--bootstrap-key", fresh_key),
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    if not (wait_for(port) and wait_for(bootstrap)):
        proc.kill()
        pytest.fail("fake OPNsense did not start")
    calls.write_text("")
    yield {
        "port": port,
        "bootstrap": bootstrap,
        "state": state,
        "calls": calls,
        "fingerprint": fingerprint,
        "fresh": fresh,
        "other": other,
        "backups": tmp_path / "backups",
    }
    proc.terminate()
    proc.wait(timeout=10)
    log.close()


def router_vars(router, **more):
    return {
        "opnsense_address": ROUTER,
        "opnsense_api_port": router["port"],
        "opnsense_api_cert_sha256": router["fingerprint"],
        "vault_opnsense_api_key": fake_opnsense.API_KEY,
        "vault_opnsense_api_secret": fake_opnsense.API_SECRET,
        "vault_opnsense_backup_password": BACKUP_PASSWORD,
        "vault_opnsense_root_password": fake_opnsense.ROOT_PASSWORD,
        "router_backup_dir": str(router["backups"]),
        "opnsense_bootstrap_port": router["bootstrap"],
        "opnsense_restore_poll": 1,
        "opnsense_restore_wait": 30,
        "opnsense_service_wait": 1,
        # group_vars/router/dns.yml reads the cluster's switch from group_vars/all/kubernetes.yml: without node
        # addresses, as here, there is no cluster and the role keeps no DNS record of its own.
        **more,
    }


def calls_of(router):
    return [json.loads(line) for line in router["calls"].read_text().splitlines()]


def requests(router):
    """(address, method, path) of each request that reached a fake, dropped ones aside."""
    return [(c["address"], c["method"], c["path"]) for c in calls_of(router) if not c.get("dropped")]


def stored(router):
    return sorted(p.name for p in router["backups"].glob("config-*.xml"))


def opened(path):
    """A backup's configuration, decrypted by openssl as the router decrypts it."""
    return fake_opnsense.openssl_decrypt(path.read_text(), BACKUP_PASSWORD)


def no_secret(out):
    for secret in SECRETS:
        assert secret not in out, "a secret reached Ansible output"


# --------------------------------------------------------------------------------------------------- the read ---
def test_router_play_reads_and_backs_up_what_changed(router):
    before = read(router["state"])["history"]
    dry = run(PLAYBOOK, router_vars(router), check=True)
    expect(dry, "opnsense", changed=1, note="first dry run")
    assert f"OPNsense {fake_opnsense.RELEASE} at {ROUTER}" in dry[2], dry[2][-3000:]
    assert "plugins: os-isc-dhcp" in dry[2] and "os-tailscale" not in dry[2], dry[2][-3000:]
    assert "Would back up config-" in dry[2] and not router["backups"].exists(), dry[2][-3000:]

    first = run(PLAYBOOK, router_vars(router))
    expect(first, "opnsense", changed=1, note="first run")
    newest = fake_opnsense.running(read(router["state"]))
    assert stored(router) == [newest["id"]]
    backup = router["backups"] / newest["id"]
    assert stat.S_IMODE(router["backups"].stat().st_mode) == 0o700 and stat.S_IMODE(backup.stat().st_mode) == 0o600
    text = backup.read_text()
    assert text.startswith("---- BEGIN config.xml ----\n") and fake_opnsense.CONFIG_SECRET not in text
    assert f"Version: OPNsense {fake_opnsense.RELEASE}" in text
    assert opened(backup) == newest["content"], "openssl does not open the backup to the router's configuration"

    for check in (False, True):
        again = run(PLAYBOOK, router_vars(router), check=check)
        expect(again, "opnsense", changed=0, note=f"{'dry ' if check else ''}run with nothing changed")
        assert "The newest backup is the revision the router runs" in again[2], again[2][-3000:]

    write(router["state"], fake_opnsense.save_revision(read(router["state"]), "/firewall_rules.php made changes"))
    dry = run(PLAYBOOK, router_vars(router), check=True)
    expect(dry, "opnsense", changed=1, note="dry run after a change on the router")
    assert len(stored(router)) == 1 and "/firewall_rules.php made changes" in dry[2], dry[2][-3000:]
    changed = run(PLAYBOOK, router_vars(router))
    expect(changed, "opnsense", changed=1, note="run after a change on the router")
    assert len(stored(router)) == 2
    assert opened(router["backups"] / stored(router)[-1]) == fake_opnsense.running(read(router["state"]))["content"]
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=0, note="run after the change was backed up")

    for result in (dry, first, again, changed):
        no_secret(result[2])
    assert {method for _, method, _ in requests(router)} == {"GET"}, "a run wrote to the router"
    assert read(router["state"])["history"][: len(before)] == before


def test_router_play_refuses_a_router_that_does_not_descend_from_the_newest_backup(router):
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first run")
    state = read(router["state"])
    state["history"] = [fake_opnsense.revision("router", time.time(), "System restore flushed local history")]
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router))
    assert rc != 0 and "whose history lacks the newest backup" in out, out[-3000:]
    assert "-e opnsense_restore=latest" in out and "-e opnsense_backup_accept=true" in out, out[-3000:]
    assert len(stored(router)) == 1
    accepted = run(PLAYBOOK, router_vars(router, opnsense_backup_accept=True))
    expect(accepted, "opnsense", changed=1, note="accepted")
    assert "as asked, though it does not descend from" in accepted[2] and len(stored(router)) == 2, accepted[2][-3000:]


def test_router_play_sends_nothing_to_another_certificate(router):
    rc, _, out = run(PLAYBOOK, router_vars(router, opnsense_api_cert_sha256=router["other"]), check=True)
    assert rc != 0, out[-3000:]
    assert "not the pinned one; the API key was not sent" in out, out[-3000:]
    assert calls_of(router) == [], "a request reached a server whose certificate is not the pinned one"


def test_router_play_refuses_an_unpinned_certificate(router):
    rc, _, out = run(PLAYBOOK, router_vars(router, opnsense_api_cert_sha256=""), check=True)
    assert rc != 0, out[-3000:]
    assert "nothing would prove that what answers is the router" in out, out[-3000:]
    assert calls_of(router) == []


def test_router_play_reports_a_refused_key(router):
    rc, _, out = run(PLAYBOOK, router_vars(router, vault_opnsense_api_secret="not-the-secret"), check=True)
    assert rc != 0, out[-3000:]
    assert "refused the API key and secret" in out and "scripts/runbooks/opnsense.md" in out, out[-3000:]
    assert "not-the-secret" not in out


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("26.1.2", False),
        ("26.1.11_10", False),
        ("26.7", False),
        ("26.7.1_3", False),
        ("26.7.a_17", False),
        ("26.7.2", True),
        ("26.7.9_1", True),
    ],
)
def test_router_play_needs_a_supported_release(router, version, supported):
    write(router["state"], fake_opnsense.initial_state(version))
    result = run(PLAYBOOK, router_vars(router), check=True)
    if supported:
        expect(result, "opnsense", changed=1, note=version)
    else:
        rc, _, out = result
        assert rc != 0, out[-3000:]
        assert f"The router runs OPNsense {version}; this role needs 26.7.2 or later" in out, out[-3000:]


def test_router_play_changes_nothing_on_an_untested_series(router):
    """A newer series passes the release check, but the stages that write refuse it; the backups still run. The DNS
    stage runs first, without a cluster too, so the DHCP stage's own refusal is reached through its tag alone."""
    write(router["state"], fake_opnsense.initial_state("27.1.2"))
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER), check=True)
    assert rc != 0 and "of the 27.1 series, and the role changes the router's DNS records only on" in out, out[-3000:]
    dhcp = router_vars(router, **CLUSTER, router_dhcp_range=POOL, proxmox_mac=mac(9))
    rc, _, out = run(PLAYBOOK, dhcp, args=("--tags", "opnsense_dhcp"))
    assert rc != 0 and "the role changes the LAN's DHCP only on a series it was tested on" in out, out[-3000:]
    assert ours(router) == [] and dnsmasq_hosts(router) == {}, out[-3000:]
    backup = run(PLAYBOOK, router_vars(router, **CLUSTER), args=("--tags", "opnsense_backup"))
    expect(backup, "opnsense", changed=1, note="the backups alone on an untested series")
    assert len(stored(router)) == 1


def test_router_play_ends_without_an_address(router):
    given = {k: v for k, v in router_vars(router).items() if k not in ("opnsense_address", "opnsense_api_cert_sha256")}
    given.pop("router_backup_dir")
    result = run(PLAYBOOK, given, check=True)
    expect(result, "opnsense", changed=0, note="no address")
    assert "so this setup leaves the router alone" in result[2], result[2][-3000:]
    assert calls_of(router) == []


def test_router_play_refuses_a_pin_without_an_address(router):
    """A pin left without its address is what a misspelt opnsense_address looks like."""
    given = {k: v for k, v in router_vars(router).items() if k not in ("opnsense_address", "router_backup_dir")}
    rc, _, out = run(PLAYBOOK, given, check=True)
    assert rc != 0, out[-3000:]
    assert "sets opnsense_api_cert_sha256 but no opnsense_address" in out, out[-3000:]
    assert calls_of(router) == []


@pytest.mark.parametrize(
    ("more", "message"),
    [
        pytest.param({"vault_opnsense_backup_password": ""}, "put a long random one in the vault", id="no-password"),
        pytest.param(
            {"router_backup_dir": str(HERE / ".router-backups")},
            "opnsense_backup_dir must be outside the repository",
            id="inside-the-repository",
        ),
        pytest.param({"opnsense_restore": "yesterday"}, "opnsense_restore takes latest", id="restore-what"),
        pytest.param(
            {"opnsense_restore": "latest", "vault_opnsense_root_password": ""},
            "opnsense_restore needs opnsense_gui_password",
            id="restore-without-root-password",
        ),
        pytest.param(
            {"opnsense_grant_privileges": True, "opnsense_dhcp_takeover": True, "vault_opnsense_root_password": ""},
            "opnsense_grant_privileges and opnsense_dhcp_takeover need opnsense_gui_password",
            id="root-without-its-password",
        ),
        pytest.param(
            {"opnsense_dhcp_takeover": True},
            "opnsense_dhcp_takeover hands the LAN's DHCP to Dnsmasq, but opnsense_dhcp is not set",
            id="takeover-without-a-range",
        ),
    ],
)
def test_router_play_refuses_backup_settings_that_cannot_work(router, more, message):
    rc, _, out = run(PLAYBOOK, router_vars(router, **more), check=True)
    assert rc != 0 and message in out, out[-3000:]
    assert calls_of(router) == []


# ----------------------------------------------------------------------------------------------- the restores ---
def test_restore_onto_the_router_as_it_is_known(router):
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup")
    (backup,) = stored(router)
    kept = opened(router["backups"] / backup)
    write(router["state"], fake_opnsense.save_revision(read(router["state"]), "a change to roll back", "unwanted"))
    # A DNS run cut off before it restarted Unbound owes the restart, which the reboot into the backup makes: the
    # restore deletes its record, so the run after it restarts nothing (the DNS stage runs without a cluster too).
    owed = router["backups"] / "dns-restart.json"
    owed.write_text(json.dumps({"restart": ["Unbound"], "phase": "writing", "phases": []}))

    dry = run(PLAYBOOK, router_vars(router, opnsense_restore="latest"), check=True)
    expect(dry, "opnsense", note="dry run of a restore")
    assert f"Would restore {backup}" in dry[2] and "nothing was uploaded" in dry[2], dry[2][-3000:]
    assert read(router["state"])["restores"] == [] and stored(router) == [backup]

    restored = run(PLAYBOOK, router_vars(router, opnsense_restore="latest"))
    expect(restored, "opnsense", changed=True, note="restore")
    (made,) = read(router["state"])["restores"]
    assert made["address"] == "router" and made["content"] == kept
    assert made["reboot"] and made["flush_history"] and made["keepconsole"]
    state = read(router["state"])
    assert fake_opnsense.running(state)["description"] == "System restore flushed local history"
    # The change it rolled back was backed up first, and what the restore left is the newest backup now.
    assert len(stored(router)) == 3
    assert "unwanted" in opened(router["backups"] / stored(router)[1])
    assert stored(router)[-1] == fake_opnsense.running(state)["id"]
    assert not owed.exists()
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=0, note="run after the restore")
    for result in (dry, restored):
        no_secret(result[2])


def test_restore_does_nothing_when_the_router_runs_the_backup(router):
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup")
    result = run(PLAYBOOK, router_vars(router, opnsense_restore="latest"))
    expect(result, "opnsense", changed=0, note="restore of what runs")
    assert "already, so nothing is restored" in result[2], result[2][-3000:]
    assert read(router["state"])["restores"] == []


def test_restore_onto_a_fresh_router(router):
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup")
    (backup,) = stored(router)
    kept = opened(router["backups"] / backup)
    write(router["state"], fake_opnsense.fresh_state())
    router["calls"].write_text("")

    rc, _, out = run(PLAYBOOK, router_vars(router, opnsense_restore="latest"))
    assert rc != 0 and f"presents certificate SHA-256 {router['fresh']}" in out, out[-3000:]
    assert f"-e opnsense_bootstrap_cert_sha256={router['fresh']}" in out, out[-3000:]
    assert [r for r in requests(router) if r[0] == "bootstrap"] == [], "something was sent to an unpinned router"
    assert read(router["state"])["restores"] == []

    pinned = router_vars(router, opnsense_restore="latest", opnsense_bootstrap_cert_sha256=router["fresh"])
    dry = run(PLAYBOOK, pinned, check=True)
    expect(dry, "opnsense", note="dry run onto the fresh router")
    assert f"Would restore {backup}" in dry[2] and read(router["state"])["restores"] == [], dry[2][-3000:]

    restored = run(PLAYBOOK, pinned)
    expect(restored, "opnsense", changed=True, note="restore onto the fresh router")
    (made,) = read(router["state"])["restores"]
    assert made["address"] == "bootstrap" and made["content"] == kept
    state = read(router["state"])
    assert not state["fresh"] and stored(router)[-1] == fake_opnsense.running(state)["id"]
    # The backup lists os-isc-dhcp, which a fresh install lacks, and enables ISC nowhere: no start, so no reboot.
    assert "Installed os-isc-dhcp, which the restored configuration lists." in restored[2], restored[2][-3000:]
    assert "os-isc-dhcp" in state["plugins"] and not state["isc"]["running"] and state["reboots"] == 0
    assert f"OPNsense {fake_opnsense.RELEASE} at {ROUTER}" in restored[2], restored[2][-3000:]
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=0, note="run after the restore")
    for result in (dry, restored):
        no_secret(result[2])


def fresh_router_from_isc_backup(router, **more):
    """A backup of a router whose ISC serves the LAN, then the router fresh; `more` changes its state. Returns the
    variables of a run that restores the backup onto it."""
    isc_serving(router)
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup")
    state = fake_opnsense.fresh_state()
    for key, value in more.items():
        state[key] = value
    write(router["state"], state)
    return router_vars(router, opnsense_restore="latest", opnsense_bootstrap_cert_sha256=router["fresh"])


MAY_REBOOT = (
    "and install the plugins it lists that the router lacks (os-isc-dhcp), then start ISC's DHCP, which it enables on "
    "lan, and reboot the router once more if ISC does not start then, since ISC's DHCP starts only once the router has "
    "booted with its plugin installed: the web UI login"
)


def test_restore_dry_run_says_it_may_reboot_once_more_to_start_isc(router):
    """The third review's #6: a restore onto a fresh install, from a backup whose ISC serves the LAN, installs
    os-isc-dhcp and may reboot the router once more through the API to start ISC, which the dry run cannot know: it
    says it may. The restore then does, as the lab router showed on 2026-12-29: once os-isc-dhcp is installed, ISC's
    start finds no chroot and dhcpd exits, so the role reboots the router, whose boot makes the chroot and starts ISC.
    Onto a router that has the plugin, nothing is installed and nothing started, so the dry run does not say it."""
    pinned = fresh_router_from_isc_backup(router)
    dry = run(PLAYBOOK, pinned, check=True)
    expect(dry, "opnsense", note="dry run onto the fresh router")
    assert MAY_REBOOT in dry[2], dry[2][-3000:]
    state = read(router["state"])
    assert state["reboots"] == 0 and state["restores"] == []
    restored = run(PLAYBOOK, pinned)
    expect(restored, "opnsense", changed=True, note="restore onto the fresh router")
    assert (
        "Installed os-isc-dhcp, which the restored configuration lists, and started ISC's DHCP, which it enables, "
        "after rebooting the router, since ISC's DHCP starts only once the router has booted with its plugin installed."
    ) in restored[2], restored[2][-3000:]
    state = read(router["state"])
    assert state["reboots"] == 1 and state["isc"]["running"] and state["isc"]["prepared"]
    no_secret(restored[2])
    # The router has os-isc-dhcp now: a restore installs nothing, starts nothing and reboots once.
    write(router["state"], fake_opnsense.save_revision(read(router["state"]), "a change to roll back", "unwanted"))
    again = run(PLAYBOOK, router_vars(router, opnsense_restore=stored(router)[0]), check=True)
    expect(again, "opnsense", note="dry run onto the router with the plugin")
    assert "Would restore" in again[2] and "reboot the router once more" not in again[2], again[2][-3000:]


def test_restore_refuses_a_wrong_root_password(router):
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup")
    write(router["state"], fake_opnsense.fresh_state())
    given = router_vars(
        router,
        opnsense_restore="latest",
        opnsense_bootstrap_cert_sha256=router["fresh"],
        vault_opnsense_root_password="not-the-root-password",
    )
    rc, _, out = run(PLAYBOOK, given)
    assert rc != 0 and "refused the web UI login of root" in out, out[-3000:]
    assert "not-the-root-password" not in out and read(router["state"])["restores"] == []


def test_restore_stops_for_the_console_when_the_interfaces_do_not_match(router):
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup")
    state = fake_opnsense.save_revision(read(router["state"]), "a change to roll back")
    state["interface_mismatch"] = True
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, opnsense_restore="latest"))
    assert rc != 0 and "1) Assign interfaces" in out, out[-3000:]
    (made,) = read(router["state"])["restores"]
    assert made["reboot"] and read(router["state"])["down_until"] == 0, "the router rebooted despite the mismatch"


# ---------------------------------------------------------------------------------------------- the DNS record ---
# A cluster without a NAS that passes kubernetes_settings_error, which router.yml asserts.
CLUSTER = {
    "proxmox_address": "192.0.2.20",
    "kubernetes_node_addresses": {"homeserver-cp-1": "192.0.2.30", "homeserver-worker-1": "192.0.2.31"},
    "kubernetes_node_macs": NODE_MACS,
    "kubernetes_node_sizes": SMALL_SIZES,
    "kubernetes_lb_range": "192.0.2.40-192.0.2.49",
    "kubernetes_lb_traefik_ip": "192.0.2.40",
    "kubernetes_lb_frigate_ip": "192.0.2.41",
    "flux_sync_url": "https://github.com/example/homeserver.git",
}
WILDCARD = "*.homeserver.internal → 192.0.2.40"


def unbound(router):
    return read(router["state"])["unbound"]


def ours(router):
    return [h for h in unbound(router)["hosts"] if h["description"].startswith("homeserver:")]


def by_hand(router, **host):
    """An override made in the web UI, which the role must leave alone."""
    state = read(router["state"])
    state["unbound"]["hosts"].append(fake_opnsense.host_override(**host))
    write(router["state"], fake_opnsense.save_revision(state, "/ui/unbound/overrides made changes"))


def alias_by_hand(router, of, **given):
    """An alias made in the web UI on the override of that hostname, which the role must leave alone."""
    state = read(router["state"])
    host = next(h for h in state["unbound"]["hosts"] if h["hostname"] == of)
    state["unbound"]["aliases"].append(fake_opnsense.alias(host, **given))
    write(router["state"], fake_opnsense.save_revision(state, "/ui/unbound/overrides made changes"))


def test_dns_record_follows_the_cluster(router):
    by_hand(router, hostname="nas", domain="lan.example", server="192.0.2.20", description="the NAS, by hand")
    before = unbound(router)["hosts"]

    dry = run(PLAYBOOK, router_vars(router, **CLUSTER), check=True)
    expect(dry, "opnsense", note="dry run")
    assert f"Would change the router's DNS records: added {WILDCARD}." in dry[2], dry[2][-3000:]
    assert unbound(router)["hosts"] == before and unbound(router)["applies"] == 0

    first = run(PLAYBOOK, router_vars(router, **CLUSTER))
    expect(first, "opnsense", changed=True, note="the record added")
    assert f"Changed the router's DNS records: added {WILDCARD}; Unbound restarted with them." in first[2]
    (record,) = ours(router)
    assert {k: record[k] for k in ("hostname", "domain", "rr", "server", "addptr", "enabled")} == {
        "hostname": "*",
        "domain": "homeserver.internal",
        "rr": "A",
        "server": "192.0.2.40",
        "addptr": "0",
        "enabled": "1",
    }
    assert record["description"] == "homeserver: the apps' domain, to Traefik"
    assert unbound(router)["applies"] == 1 and record in unbound(router)["running"]
    # The backup that follows holds it, the change being the router's newest revision.
    assert "homeserver.internal" in opened(router["backups"] / stored(router)[-1])

    again = run(PLAYBOOK, router_vars(router, **CLUSTER))
    expect(again, "opnsense", changed=0, note="nothing to change")
    assert f"The router's DNS records are as configured: {WILDCARD}." in again[2] and unbound(router)["applies"] == 1

    # A drift is corrected in place, keeping an alias made on the record by hand (a record moved to another domain is
    # the same correction: tests/unit/test_opnsense_unbound.py's plan).
    alias_by_hand(router, "*", hostname="", domain="apps.example.net")
    uuid = ours(router)[0]["uuid"]
    state = read(router["state"])
    next(h for h in state["unbound"]["hosts"] if h["hostname"] == "*")["server"] = "192.0.2.41"
    write(router["state"], fake_opnsense.save_revision(state, "/ui/unbound/overrides made changes"))
    drifted = run(PLAYBOOK, router_vars(router, **CLUSTER))
    expect(drifted, "opnsense", changed=True, note="drift corrected")
    assert f"corrected {WILDCARD} (server 192.0.2.41 → 192.0.2.40)" in drifted[2], drifted[2][-3000:]
    assert [(h["uuid"], h["server"]) for h in ours(router)] == [(uuid, "192.0.2.40")]
    assert [a["domain"] for a in unbound(router)["aliases"]] == ["apps.example.net"]

    # Deleting the record would delete that alias too: refused, nothing written.
    before_gone = read(router["state"])
    rc, _, out = run(PLAYBOOK, router_vars(router))
    assert rc != 0 and "Nothing was written to the router." in out, out[-3000:]
    assert "aliases bound to it (*.apps.example.net)" in out, out[-3000:]
    assert read(router["state"])["unbound"] == before_gone["unbound"]
    state = read(router["state"])
    state["unbound"]["aliases"] = []
    write(router["state"], fake_opnsense.save_revision(state, "/ui/unbound/overrides made changes"))

    gone = run(PLAYBOOK, router_vars(router))
    expect(gone, "opnsense", changed=True, note="no cluster any more")
    assert f"deleted {WILDCARD}" in gone[2] and ours(router) == []
    # The override made by hand was never touched.
    assert [h for h in unbound(router)["hosts"]] == before
    for result in (dry, first, again, drifted, gone):
        no_secret(result[2])


def test_dns_record_that_would_stop_unbound_is_refused(router):
    """A record for a domain the router already answers for would stop Unbound: refused before anything is written,
    the domain read from the router's newest revision (here a DHCP domain). Every other conflict, the router's own
    domain and an override or an alias inside the record's domain among them, is decided by the same conflicts(),
    which tests/unit/test_opnsense_unbound.py covers case by case, router_domains() too."""
    state = read(router["state"])
    state["dhcp_domains"] = ["homeserver.internal"]
    write(router["state"], fake_opnsense.save_revision(state, "/services_dhcp.php made changes"))
    before = read(router["state"])
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER))
    assert rc != 0 and "Nothing was written to the router." in out, out[-3000:]
    assert "homeserver.internal is the router's own domain or a DHCP domain" in out, out[-3000:]
    after = read(router["state"])
    assert after["unbound"] == before["unbound"] and after["history"] == before["history"]


@pytest.mark.parametrize(
    ("failures", "said", "owed"),
    [(1, "and Unbound started again with them.", False), (2, "the LAN has no DNS", True)],
)
def test_dns_record_is_put_back_when_unbound_does_not_start(router, failures, said, owed):
    """The restart answers ok whether Unbound starts or not, as 26.7's does: its status says it is stopped. Put back,
    Unbound either starts again with the overrides it had, and the run forgets the restart it owed, or does not, and
    the record of that restart stays, so the next run restarts it again."""
    state = read(router["state"])
    state["unbound"]["fail_starts"] = failures
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER))
    assert rc != 0 and "Unbound did not start with the changed overrides" in out and said in out, out[-3000:]
    assert "(Unbound is stopped after the restart)" in out, out[-3000:]
    assert ours(router) == [] and unbound(router)["applies"] == 2
    assert (router["backups"] / "dns-restart.json").exists() is owed


def served_wildcards(hosts):
    return [host["server"] for host in hosts or [] if host["hostname"] == "*"]


def test_dns_record_saved_but_cut_off_before_unbound_restarted_is_applied_next(router):
    """The fourth review's #7: the router stops answering right after the override is saved, before Unbound's restart.
    Unbound kept serving the old record while every later run said "as configured", since the API cannot tell what
    Unbound runs from what is saved. The run keeps a record of the restart it owes: the next one, with nothing to
    change, restarts Unbound with what is saved and says why, its dry run says it would, and the run after changes
    nothing."""
    expect(run(PLAYBOOK, router_vars(router, **CLUSTER)), "opnsense", changed=True, note="the record added")
    record = router["backups"] / "dns-restart.json"
    assert not record.exists()
    moved = CLUSTER | {"kubernetes_lb_traefik_ip": "192.0.2.42"}
    state = read(router["state"])
    state["drop_after"] = "/api/unbound/settings/set_host_override/"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **moved))
    assert rc != 0 and "The overrides were saved, but restarting Unbound with them failed" in out, out[-3000:]
    assert "says Unbound is owed the restart, so the same command run again restarts it with what is saved" in out
    state = read(router["state"])
    state["drop_after"], state["dropping"] = "", False
    write(router["state"], state)
    assert json.loads(record.read_text())["restart"] == ["Unbound"] and stat.S_IMODE(record.stat().st_mode) == 0o600
    assert served_wildcards(unbound(router)["hosts"]) == ["192.0.2.42"]
    assert served_wildcards(unbound(router)["running"]) == ["192.0.2.40"]

    said = (
        "Unbound with the router's DNS records as saved (*.homeserver.internal → 192.0.2.42): an earlier run saved "
        "them and was cut off before it restarted Unbound with them."
    )
    dry = run(PLAYBOOK, router_vars(router, **moved), check=True)
    expect(dry, "opnsense", changed=True, note="dry run")
    assert f"Would restart {said}" in dry[2] and record.exists(), dry[2][-3000:]
    assert served_wildcards(unbound(router)["running"]) == ["192.0.2.40"]
    again = run(PLAYBOOK, router_vars(router, **moved))
    expect(again, "opnsense", changed=True, note="the same command again")
    assert f"Restarted {said}" in again[2] and not record.exists(), again[2][-3000:]
    assert served_wildcards(unbound(router)["running"]) == ["192.0.2.42"]
    expect(run(PLAYBOOK, router_vars(router, **moved)), "opnsense", changed=0, note="the run after")


# ---------------------------------------------------------------------------------------------- the LAN's DHCP ---
# The takeover from ISC's DHCP, every later run, what is refused before anything is written, the put-backs, the
# privileges and the fallback restore. ISC serves the LAN with 192.0.2.100-199 until the takeover; the cluster's nodes
# and the Proxmox host get reserved addresses, and the fake's Dnsmasq leases each MAC it knows once it serves.
POOL = "192.0.2.100-192.0.2.199"
DHCP = CLUSTER | {"router_dhcp_range": POOL, "proxmox_mac": mac(9)}
TAKEOVER = {"opnsense_dhcp_takeover": True}
HOSTS = {
    "homeserver-cp-1": (mac(1), "192.0.2.30"),
    "homeserver-worker-1": (mac(2), "192.0.2.31"),
    "pve": (mac(9), "192.0.2.20"),
}
STEPS = (
    "the takeover: write Dnsmasq's DHCP with Dnsmasq off and Unbound's forwards; then stop ISC's DHCP; then start "
    "Dnsmasq and restart Unbound; then remove os-isc-dhcp"
)


def isc_serving(router, leases=(), **more):
    """ISC's DHCP serving the LAN, the nodes and the host among its clients; `more` changes the state after."""
    state = read(router["state"])
    fake_opnsense.isc_serves(state)
    state["isc"]["leases"] = [
        {"address": a, "mac": m, "state": "active", "hostname": n, "if": "lan"} for a, m, n in leases
    ]
    state["dnsmasq"]["clients"] = [mac(1), mac(2), mac(9)]
    for key, value in more.items():
        state[key] = value
    write(router["state"], fake_opnsense.save_revision(state, "/services_dhcp.php made changes"))


def no_isc(router):
    """A router without os-isc-dhcp, its Dnsmasq off: the role's DHCP needs no takeover."""
    state = read(router["state"])
    state["plugins"].pop("os-isc-dhcp")
    state["configured"] = []
    state["dnsmasq"]["clients"] = [mac(1), mac(2), mac(9)]
    write(router["state"], fake_opnsense.save_revision(state, "/ui/core/firmware made changes"))


def dnsmasq_hosts(router):
    return {
        h["host"]: (h["hwaddr"], h["ip"])
        for h in read(router["state"])["dnsmasq"]["hosts"]
        if h["descr"].startswith("homeserver:")
    }


def written(router):
    """What the role writes, to compare before and after a refusal."""
    state = read(router["state"])
    return state["dnsmasq"]["settings"], state["dnsmasq"]["hosts"], state["dnsmasq"]["ranges"], state["unbound"]["dots"]


def dnsmasq_by_hand(router, kind, **fields):
    """A Dnsmasq host or range made in the web UI, which the role leaves alone outside the takeover."""
    state = read(router["state"])
    base = fake_opnsense.DNSMASQ_HOST if kind == "hosts" else fake_opnsense.DNSMASQ_RANGE
    state["dnsmasq"][kind].append({"uuid": fake_opnsense.uuid.uuid4().hex} | base | fields)
    write(router["state"], fake_opnsense.save_revision(state, f"/ui/dnsmasq/{kind} made changes"))


def test_dhcp_takes_the_lan_over_from_isc_once(router):
    isc_serving(router, leases=[("192.0.2.105", mac(1), "talos-abc")])
    dnsmasq_by_hand(router, "hosts", host="pve", hwaddr=mac(9), ip="192.0.2.20", descr="by hand")
    dnsmasq_by_hand(router, "hosts", host="printer", hwaddr=mac(20), ip="192.0.2.60", descr="the printer")
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP))
    assert rc != 0 and "ISC's DHCP serves lan" in out and "-e opnsense_dhcp_takeover=true" in out, out[-3000:]
    assert "To keep ISC's, delete router_dhcp_range, truenas_mac and proxmox_mac" in out, out[-3000:]
    assert dnsmasq_hosts(router) == {} and read(router["state"])["isc"]["running"]

    dry = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER), check=True)
    expect(dry, "opnsense", changed=True, note="dry run of the takeover")
    assert "Would take the LAN's DHCP over from ISC's" in dry[2] and STEPS in dry[2], dry[2][-3000:]
    state = read(router["state"])
    assert dnsmasq_hosts(router) == {} and state["isc"]["running"] and "os-isc-dhcp" in state["plugins"]
    assert [c for c in calls_of(router) if c.get("login")] != [], "the dry run did not prove root's password"
    assert record(router) is None, "the dry run wrote the takeover's record"

    took = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    expect(took, "opnsense", changed=True, note="the takeover")
    state = read(router["state"])
    assert not state["isc"]["running"] and "os-isc-dhcp" not in state["plugins"]
    assert "os-isc-dhcp" not in state["configured"]
    assert state["dnsmasq"]["running"] and state["dnsmasq"]["settings"]["enable"] == "1"
    assert (
        state["dnsmasq"]["settings"]["port"] == "53053"
        and state["dnsmasq"]["settings"]["dhcp"]["domain"] == "lan.internal"
    )
    assert dnsmasq_hosts(router) == HOSTS
    # The router's own entry for the host is replaced; one for another machine stays.
    assert [h["host"] for h in state["dnsmasq"]["hosts"] if not h["descr"].startswith("homeserver:")] == ["printer"]
    assert [(r["start_addr"], r["end_addr"], r["interface"]) for r in state["dnsmasq"]["ranges"]] == [
        ("192.0.2.100", "192.0.2.199", "lan")
    ]
    assert sorted((d["domain"], d["port"]) for d in state["unbound"]["dots"]) == [
        ("2.0.192.in-addr.arpa", "53053"),
        ("lan.internal", "53053"),
    ]
    first_backup = stored(router)[0]
    assert f"the fallback, ISC's DHCP as it was: just deploy router -e opnsense_restore={first_backup}" in took[2]
    assert "<enable>1</enable>" in opened(router["backups"] / first_backup), "the fallback lacks ISC's LAN"
    assert f"replaced the router's own pve ({mac(9)}) → 192.0.2.20 (by hand)" in took[2], took[2][-3000:]
    assert "homeserver-cp-1: 192.0.2.30" in took[2] and "pve: 192.0.2.20" in took[2], took[2][-3000:]
    assert stored(router)[-1] == fake_opnsense.running(state)["id"], "the run did not back up what it left"
    # The record: the fallback, what ran and was saved before the run, and each step as it finished.
    taken = record(router)
    assert taken["backup"] == first_backup and taken["phase"] == "removed"
    assert [phase for phase, _ in taken["phases"]] == ["writing", "isc stopped", "serving", "removed"]
    assert taken["before"]["runs"] == {"Dnsmasq": False, "Unbound": True, "ISC": True}
    assert taken["before"]["isc"] == {"installed": True, "serves": ["lan"]}
    objects = taken["before"]["objects"]
    assert objects["settings"]["enable"] == "0" and objects["ranges"] == [] and objects["forwards"] == []
    assert sorted((h["host"], h["descr"]) for h in objects["hosts"]) == [("printer", "the printer"), ("pve", "by hand")]
    assert stat.S_IMODE((router["backups"] / "takeover.json").stat().st_mode) == 0o600

    again = run(PLAYBOOK, router_vars(router, **DHCP))
    expect(again, "opnsense", changed=0, note="the run after the takeover")
    assert "The LAN's DHCP on Dnsmasq is as configured." in again[2], again[2][-3000:]
    twice = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    expect(twice, "opnsense", changed=0, note="a second takeover")
    assert "ISC is gone already, so there was nothing to take over" in twice[2], twice[2][-3000:]
    assert record(router) == taken
    for result in (dry, took):
        no_secret(result[2])


def test_dhcp_follows_the_settings_without_isc(router):
    """The steady state without ISC: a dry run, the first run, one with nothing to change, a host moved and deleted. A
    run with nothing to write reads whether Dnsmasq and Unbound run: one a failed restart left stopped is started, in a
    dry run said. Without a range, the role's objects are refused, whatever is left of them: a forward alone counts
    (F7: a takeover put back leaves none, so deleting router_dhcp_range keeps ISC's DHCP)."""
    no_isc(router)
    dry = run(PLAYBOOK, router_vars(router, **DHCP), check=True)
    expect(dry, "opnsense", changed=True, note="dry run")
    assert "Would change the LAN's DHCP on Dnsmasq." in dry[2] and dnsmasq_hosts(router) == {}, dry[2][-3000:]
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=True, note="first run")
    assert dnsmasq_hosts(router) == HOSTS and read(router["state"])["dnsmasq"]["running"]
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=0, note="second run")

    state = read(router["state"])
    state["dnsmasq"]["running"] = False
    write(router["state"], state)
    stopped = run(PLAYBOOK, router_vars(router, **DHCP), check=True)
    expect(stopped, "opnsense", changed=True, note="dry run with Dnsmasq stopped")
    assert "would start Dnsmasq, which did not run" in stopped[2] and not read(router["state"])["dnsmasq"]["running"]
    started = run(PLAYBOOK, router_vars(router, **DHCP))
    expect(started, "opnsense", changed=True, note="Dnsmasq stopped")
    assert "started Dnsmasq, which did not run" in started[2] and read(router["state"])["dnsmasq"]["running"]

    applies = read(router["state"])["unbound"]["applies"]
    moved = run(PLAYBOOK, router_vars(router, **(DHCP | {"proxmox_address": "192.0.2.21"})))
    expect(moved, "opnsense", changed=True, note="the host's address changed")
    assert dnsmasq_hosts(router)["pve"] == (mac(9), "192.0.2.21") and "started Dnsmasq" not in moved[2]
    assert read(router["state"])["unbound"]["applies"] == applies, "Unbound restarted for a host's change"
    gone = run(PLAYBOOK, router_vars(router, **{k: v for k, v in DHCP.items() if k != "proxmox_mac"}))
    expect(gone, "opnsense", changed=True, note="the host's MAC removed")
    assert "pve" not in dnsmasq_hosts(router) and "deleted host pve" in gone[2], gone[2][-3000:]

    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER))
    assert rc != 0 and "gives no router_dhcp_range, but the router's Dnsmasq and Unbound hold the role's" in out, out[
        -3000:
    ]
    # No takeover ran, so no record names a backup, and the refusal names no restore (the fourth review's #1).
    assert "Put router_dhcp_range back. The role hands the LAN's DHCP to nothing else, and no takeover's record" in out
    assert "opnsense_restore=" not in out, out[-3000:]
    state = read(router["state"])
    state["dnsmasq"]["hosts"], state["dnsmasq"]["ranges"] = [], []
    state["unbound"]["dots"] = [d for d in state["unbound"]["dots"] if d["domain"] == "lan.internal"]
    write(router["state"], fake_opnsense.save_revision(state, "/ui/dnsmasq made changes"))
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER))
    assert rc != 0 and "hold the role's 1 objects (forward lan.internal" in out, out[-3000:]


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        pytest.param(
            "leased",
            "ISC has leased 192.0.2.30, which the takeover reserves for homeserver-cp-1",
            id="leased-to-another",
        ),
        pytest.param("host", "has the MAC of homeserver-cp-1", id="host-by-hand"),
    ],
)
def test_dhcp_refuses_before_writing(router, setup, message):
    """Every refusal goes through one list before the first write: ISC's leases, read through root's login with ISC
    left serving, and a host made by hand stand for it here. tests/unit/test_opnsense_dnsmasq.py covers each case of
    takeover_refusals and conflicts: a range that is not ISC's, ISC on another interface, Kea, a range or a forward
    made by hand."""
    if setup == "leased":
        isc_serving(router, leases=[("192.0.2.30", mac(7), "a phone")])
    else:
        no_isc(router)
        dnsmasq_by_hand(router, "hosts", host="old-node", hwaddr=mac(1), ip="192.0.2.70")
    before = written(router)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **(TAKEOVER if setup == "leased" else {})))
    assert rc != 0 and message in out and "Nothing was written to the router's DHCP." in out, out[-3000:]
    assert written(router) == before
    if setup == "leased":
        assert read(router["state"])["isc"]["running"] and "os-isc-dhcp" in read(router["state"])["plugins"]


def record(router):
    """The takeover's record, as the role left it beside the backups; None when there is none."""
    path = router["backups"] / "takeover.json"
    return json.loads(path.read_text()) if path.exists() else None


def api_posts(router):
    """The API's writes, starts and stops that reached the router since the call log was emptied."""
    return [path for _, method, path in requests(router) if method == "POST" and path.startswith("/api/")]


def process_tree(pid):
    """A process and every one it started, its descendants found through their parents: ansible's workers run in
    sessions of their own (setsid), so its process group does not hold them."""
    table = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True).stdout
    children = {}
    for line in table.splitlines():
        child, parent = (int(field) for field in line.split())
        children.setdefault(parent, []).append(child)
    found, queue = [], [pid]
    while queue:
        found.append(queue.pop())
        queue += children.get(found[-1], [])
    return found


def killed(router, extra, path):
    """Run the play and kill it, with every process it started, once a request for `path` reached the router, as a
    controller that loses power would. The play's own put-back never runs."""
    router["calls"].write_text("")
    environment = {k: v for k, v in os.environ.items() if k != "ANSIBLE_FORCE_COLOR"}
    environment |= {"ANSIBLE_CONFIG": str(HERE / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"}
    variables = json.dumps({"ansible_python_interpreter": sys.executable, **extra})
    proc = subprocess.Popen(
        [ANSIBLE_PLAYBOOK, str(HERE / PLAYBOOK), "-e", variables],
        env=environment,
        cwd=HERE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 180
    while not any(p.startswith(path) for _, _, p in requests(router)):
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            pytest.fail(f"the play ended or stalled before it reached {path}")
        time.sleep(0.1)
    for pid in process_tree(proc.pid):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    proc.wait(timeout=30)
    # A request sent just before the kill may reach the router's log after it.
    time.sleep(1)
    seen = len(requests(router))
    time.sleep(3)
    assert len(requests(router)) == seen, "a process the play started outlived it"


def dnsmasq_dns_only(router):
    """Dnsmasq on and running as a DNS server alone, on its own port, with no DHCP range: S1's case."""
    state = read(router["state"])
    state["dnsmasq"]["settings"] |= {"enable": "1", "port": "53053"}
    state["dnsmasq"]["running"] = True
    write(router["state"], fake_opnsense.save_revision(state, "/api/dnsmasq/settings/set made changes"))


DNSMASQ_FAILS = ({"dnsmasq_fails": 1}, "The takeover stopped: Dnsmasq did not start (it is stopped after the restart)")
UNBOUND_FAILS = (
    {"unbound_fails": 1},
    "The takeover stopped: Unbound did not start with the forwards (it is stopped after the restart)",
)
ISC_STUCK = ({"isc_stuck": True}, "The takeover stopped: ISC's DHCP did not stop (it is running)")


@pytest.mark.parametrize(
    ("failure", "message", "start"),
    [
        pytest.param(*DNSMASQ_FAILS, "dnsmasq-off", id="dnsmasq-dnsmasq-off"),
        pytest.param(*DNSMASQ_FAILS, "dnsmasq-dns-only", id="dnsmasq-dnsmasq-dns-only"),
        pytest.param(*UNBOUND_FAILS, "dnsmasq-off", id="unbound-dnsmasq-off"),
        pytest.param(*UNBOUND_FAILS, "dnsmasq-dns-only", id="unbound-dnsmasq-dns-only"),
        pytest.param(*ISC_STUCK, "dnsmasq-off", id="isc-dnsmasq-off"),
    ],
)
def test_dhcp_takeover_puts_the_router_back_as_its_record_has_it(router, failure, message, start):
    """A step of the takeover fails: the put-back restores what the record says ran and was saved before the run, and
    reads both again. Dnsmasq serving DNS alone runs again without the range, beside ISC (S1); Unbound runs the
    forwards it ran before, none to a stopped Dnsmasq (S4). ISC that does not stop fails before Dnsmasq is touched, so
    it runs from Dnsmasq off alone. The record says put back, so the next run is a first attempt, with a backup of its
    own, and finishes: run once, after ISC's failure, since the record is the same after each."""
    isc_serving(router)
    if start == "dnsmasq-dns-only":
        dnsmasq_dns_only(router)
    # The DNS record's stage restarts Unbound on the first run: the failures are for the takeover's own restarts.
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP))
    assert rc != 0 and "ISC's DHCP serves lan" in out, out[-3000:]
    state = read(router["state"])
    state["dnsmasq"]["fail_starts"] = failure.get("dnsmasq_fails", 0)
    state["unbound"]["fail_starts"] = failure.get("unbound_fails", 0)
    state["isc"]["fail_stop"] = failure.get("isc_stuck", False)
    write(router["state"], state)
    before, forwards = as_put_back(router), forwards_run(router)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    runs = start == "dnsmasq-dns-only"
    said = (
        "The role put the router back as it was before the run: every change undone; ISC's DHCP runs, Dnsmasq "
        f"{'runs' if runs else 'does not run'}, Unbound runs. The next takeover run starts again from the beginning."
    )
    assert rc != 0 and message in out and said in out, out[-3000:]
    state = read(router["state"])
    assert state["isc"]["running"] and "os-isc-dhcp" in state["plugins"]
    assert as_put_back(router) == before
    assert state["dnsmasq"]["running"] == runs and state["dnsmasq"]["ranges"] == []
    assert state["unbound"]["running"] is not None and forwards_run(router) == forwards
    first = stored(router)[0]
    assert record(router)["phase"] == "put back" and record(router)["backup"] == first
    if not failure.get("isc_stuck"):
        return

    state["isc"]["fail_stop"] = False
    write(router["state"], state)
    took = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    expect(took, "opnsense", changed=True, note="the takeover again, a first attempt")
    state = read(router["state"])
    assert not state["isc"]["running"] and state["dnsmasq"]["running"] and "os-isc-dhcp" not in state["plugins"]
    again = stored(router)[1]
    assert again != first and record(router)["phase"] == "removed" and record(router)["backup"] == again
    assert f"the fallback, ISC's DHCP as it was: just deploy router -e opnsense_restore={again}" in took[2]


def test_dhcp_takeover_resumes_after_a_failed_removal(router):
    """After a failed removal the record says serving: a run that finds the router as that run left it only removes
    the plugin, with no backup, no write and no restart (F11's removal, its own log read). F1: its fallback is the
    backup its record names, the one the first run took before it wrote anything."""
    first = failed_removal(router)
    assert record(router)["phase"] == "serving"
    state = read(router["state"])
    applies = state["dnsmasq"]["applies"], state["unbound"]["applies"]
    backups = stored(router)
    router["calls"].write_text("")
    resumed = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    expect(resumed, "opnsense", changed=True, note="the removal again")
    assert (
        "the takeover: Dnsmasq serves the LAN and ISC's DHCP is stopped, as an earlier takeover run left them; then "
        "remove os-isc-dhcp"
    ) in resumed[2], resumed[2][-3000:]
    said = "the fallback, ISC's DHCP as it was before the first takeover run: just deploy router -e opnsense_restore="
    assert said + first in resumed[2], resumed[2][-3000:]
    state = read(router["state"])
    assert "os-isc-dhcp" not in state["plugins"] and record(router)["phase"] == "removed"
    # Neither service was restarted, nothing written: the LAN's DNS and DHCP went on undisturbed.
    assert (state["dnsmasq"]["applies"], state["unbound"]["applies"]) == applies
    assert api_posts(router) == ["/api/core/firmware/remove/os-isc-dhcp"], api_posts(router)
    # One backup more, the backup stage's of what the run left; none before the removal.
    assert stored(router)[: len(backups)] == backups and len(stored(router)) == len(backups) + 1
    assert record(router)["backup"] == first


def test_restore_refuses_a_backup_from_after_the_takeover_onto_a_router_with_isc_back(router):
    """The takeover's fallback: its dry run says it installs os-isc-dhcp and leaves the record; the restore reinstalls
    the plugin and starts ISC, with no reboot, since ISC's chroot outlived the plugin's removal, leaves the LAN's DHCP
    as the backup has it, and deletes the record. The third review's #4: then the backup the takeover's run took at its
    end, to go forward to Dnsmasq again. That backup lists no os-isc-dhcp but still enables ISC on the LAN, since the
    role never changes ISC's settings, and a restore never removes a plugin: ISC would serve the LAN after the reboot,
    with Dnsmasq not running. The restore, its dry run too, refuses before it uploads anything and names the takeover,
    which from the router as it is runs as a first attempt."""
    isc_serving(router)
    expect(run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER)), "opnsense", changed=True, note="the takeover")
    fallback, after = stored(router)
    kept = opened(router["backups"] / after)
    assert "<plugins></plugins>" in kept and "<dhcp_ranges" in kept, kept
    dry = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=fallback), check=True)
    expect(dry, "opnsense", note="dry run of the fallback")
    assert "and install the plugins it lists that the router lacks (os-isc-dhcp)" in dry[2], dry[2][-3000:]
    assert record(router)["phase"] == "removed", "a dry run of the restore deleted the record"
    back = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=fallback))
    expect(back, "opnsense", changed=True, note="the fallback")
    assert "Installed os-isc-dhcp, which the restored configuration lists, and started ISC's DHCP" in back[2]
    assert "This run restored the router, so it leaves the LAN's DHCP as the backup has it." in back[2]
    state = read(router["state"])
    assert state["isc"]["running"] and "os-isc-dhcp" in state["plugins"] and not state["dnsmasq"]["running"]
    # ISC's chroot outlived the plugin's removal, so its start needed no reboot.
    assert state["reboots"] == 0 and "after rebooting the router" not in back[2], back[2][-3000:]
    assert dnsmasq_hosts(router) == {} and state["unbound"]["dots"] == []
    assert record(router) is None, "the restore of the record's backup left the record"
    before, restores = written(router), len(read(router["state"])["restores"])
    said = (
        f"{after} is from a router without os-isc-dhcp, the plugin of ISC's DHCP, but its configuration still enables "
        "ISC on lan. This router has the plugin installed, and a restore installs the plugins a backup lists but never "
        "removes one"
    )
    for check in (True, False):
        rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=after), check=check)
        assert rc != 0 and said in out and "Nothing was restored." in out, out[-3000:]
        assert "To put the LAN's DHCP on Dnsmasq again, run the takeover on the router as it is" in out, out[-3000:]
        state = read(router["state"])
        assert len(state["restores"]) == restores and written(router) == before
        assert state["isc"]["running"] and not state["dnsmasq"]["running"] and "os-isc-dhcp" in state["plugins"]
    took = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    expect(took, "opnsense", changed=True, note="the takeover again, a first attempt")
    state = read(router["state"])
    assert not state["isc"]["running"] and state["dnsmasq"]["running"] and "os-isc-dhcp" not in state["plugins"]
    assert record(router)["phase"] == "removed" and record(router)["backup"] not in (fallback, after)


def forwards_run(router):
    """The forwards Unbound runs, as a put-back leaves them: uuids and order aside. None while Unbound is stopped."""
    running = read(router["state"])["unbound"]["running_dots"]
    if running is None:
        return None
    return sorted(json.dumps({k: v for k, v in d.items() if k != "uuid"}, sort_keys=True) for d in running)


def as_put_back(router):
    """What the role writes, as an undo puts it back: an object it deleted comes back with a new uuid, at the end."""
    settings, *kinds = written(router)
    strip = [[{k: v for k, v in o.items() if k != "uuid"} for o in rows] for rows in kinds]
    return settings, [sorted(json.dumps(o, sort_keys=True) for o in rows) for rows in strip]


def failed_removal(router):
    """A takeover whose removal of os-isc-dhcp failed: Dnsmasq serves the LAN with the role's objects, ISC is stopped
    and still installed. Returns the backup that run took before it wrote anything."""
    isc_serving(router)
    state = read(router["state"])
    state["firmware"]["fail"] = "REMOVE"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    assert rc != 0 and "removing os-isc-dhcp failed" in out and "Run the same command again" in out, out[-3000:]
    # What a reboot then does, as the lab router showed it (L15) and fake_opnsense.boot() has it.
    assert "a reboot would start ISC's DHCP again, and Dnsmasq, which cannot take the DHCP port beside it" in out
    state = read(router["state"])
    assert state["dnsmasq"]["running"] and not state["isc"]["running"]
    state["firmware"]["fail"] = ""
    write(router["state"], state)
    return stored(router)[0]


def test_restore_refused_beside_the_plugin_names_the_fallback_the_record_names(router):
    """The fourth review's #1: a backup that puts the role's objects beside os-isc-dhcp, after the fallback deleted the
    record. A failed removal and its fallback: the backup that restore took first, of the router as the failure left
    it, is refused before the restore logs in, naming the takeover on the router as it is (every run named
    "opnsense_restore=<backup>"). Then with a record: the takeover again, whose removal fails too, so its record names
    its own fallback, and the same backup is refused naming both ways on by their commands: the takeover, which
    resumes, and the record's fallback. A restore refusal's dry run is the third review's #4's test, and the backup a
    takeover of an idle ISC took at its end is refused in the idle ISC's test."""
    first = failed_removal(router)
    expect(run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=first)), "opnsense", changed=True, note="back")
    middle = stored(router)[1]  # what the fallback's restore backed up first
    state = read(router["state"])
    assert "os-isc-dhcp" in state["plugins"] and record(router) is None and len(state["restores"]) == 1
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=middle))
    assert rc != 0 and f"{middle} holds the role's DHCP objects (" in out, out[-3000:]
    assert "it was taken while a DHCP takeover had not finished" in out, out[-3000:]
    beside = "(this router has it and the backup lists it)"
    assert f"os-isc-dhcp, the plugin of ISC's DHCP, would be installed once it is restored {beside}" in out
    assert (
        "Nothing was restored. To put the LAN's DHCP on Dnsmasq, run the takeover on the router as it is: just "
        "deploy router -e opnsense_dhcp_takeover=true (scripts/runbooks/opnsense.md, section 8)."
    ) in out, out[-3000:]
    assert "<backup>" not in out and len(read(router["state"])["restores"]) == 1

    state = read(router["state"])
    state["firmware"]["fail"] = "REMOVE"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    assert rc != 0 and "removing os-isc-dhcp failed" in out, out[-3000:]
    again = record(router)["backup"]
    assert again not in (first, middle) and record(router)["phase"] == "serving"
    state = read(router["state"])
    state["firmware"]["fail"] = ""
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=middle))
    assert (
        rc != 0
        and (
            "Nothing was restored. To put the LAN's DHCP on Dnsmasq, run the takeover on the router as it is: just "
            "deploy router -e opnsense_dhcp_takeover=true. To go back to ISC's DHCP as it was before the takeover, "
            f"restore the backup its record names: just deploy router -e opnsense_restore={again} "
            "(scripts/runbooks/opnsense.md, section 8)."
        )
        in out
    ), out[-3000:]
    assert len(read(router["state"])["restores"]) == 1 and record(router)["backup"] == again


# A resume's refusal of objects that differ from the settings, after the list of what differs.
RESUME_CHANGED = (
    ". Either the DHCP settings in group_vars/all/local.yml changed since that run began, or the router's objects were "
    "changed since. Nothing was sent to the router but reads. If the settings changed, put them back as they were and "
    "run the same command again, then change them."
)


def test_dhcp_after_a_failed_removal_every_run_that_cannot_finish_it_sends_nothing(router):
    """A failed removal leaves the record serving, Dnsmasq serving the LAN and os-isc-dhcp installed. Every refusal
    below sends nothing but reads, so one such router serves them all, put back as it was after each:

    - F2: a resume with a setting changed since the first attempt writes nothing: it finishes only what that attempt
      began, and shows what the router holds beside what the settings give.
    - No record: the role's objects beside os-isc-dhcp, and nothing to say which backup is from before them, so the
      takeover does not start, and names no backup (the fourth review's #1: it named "opnsense_restore=<backup>").
    - The third review's #5: a host of the router's own added with a name and MAC of the role's, local.yml unchanged,
      in a dry run. The record holds no copy of what that run wrote, so the refusal names both causes, the settings or
      the router's objects (a host of the role's edited on the router takes F2's path).
    - A record whose phase is a step that did not finish, writing here (the kill's test leaves isc stopped, and the
      cut-off put-back's putting back): the takeover says from the phase what the LAN may have now.
    - The third review's #1: a run without the switch says what the record says and what it reads of the router, not
      that ISC's DHCP serves the LAN, and names the way on; without a range, the refusal of the role's objects names
      the record's backup, not a placeholder.
    - S2, last: a reboot starts ISC, whose configuration still enables it, and Dnsmasq cannot take the DHCP port beside
      it: the router is not as the serving record says, so the resume stops and names the record's backup."""
    first = failed_removal(router)
    path = router["backups"] / "takeover.json"
    kept = path.read_text()
    before = written(router)
    restore = f"just deploy router -e opnsense_restore={first}, then run the takeover again"

    def refused(given, check=False):
        router["calls"].write_text("")
        rc, _, out = run(PLAYBOOK, router_vars(router, **given), check=check)
        assert rc != 0, out[-3000:]
        return out

    out = refused(DHCP | {"proxmox_address": "192.0.2.21"} | TAKEOVER)
    said = "but the router does not hold what the DHCP settings give: host pve ({}) → 192.0.2.21: ip 192.0.2.20 on "
    said += "the router, 192.0.2.21 in the settings"
    assert said.format(mac(9)) + RESUME_CHANGED in out and restore in out, out[-3000:]
    assert written(router) == before and api_posts(router) == []
    state = read(router["state"])
    assert state["dnsmasq"]["running"] and not state["isc"]["running"] and "os-isc-dhcp" in state["plugins"]
    assert record(router)["phase"] == "serving"

    path.unlink()
    out = refused(DHCP | TAKEOVER)
    assert "and no record of an unfinished takeover" in out and "Nothing was written." in out, out[-3000:]
    said = "No record names a backup from before them, so this run names none: they got there outside the role"
    assert said in out and "opnsense_restore=" not in out, out[-3000:]
    assert written(router) == before and api_posts(router) == []
    path.write_text(kept)
    path.chmod(0o600)

    state = read(router["state"])
    hand = {"uuid": fake_opnsense.uuid.uuid4().hex} | fake_opnsense.DNSMASQ_HOST
    hand |= {"host": "pve", "hwaddr": mac(9), "descr": "by hand"}
    state["dnsmasq"]["hosts"].append(hand)
    write(router["state"], fake_opnsense.save_revision(state, "/ui/dnsmasq made changes"))
    out = refused(DHCP | TAKEOVER, check=True)
    shown = f"host pve ({mac(9)}) (by hand): on the router, not the role's, with the name of pve and the MAC of pve"
    assert shown in out and RESUME_CHANGED in out and restore in out, out[-3000:]
    assert "the DHCP settings in group_vars/all/local.yml changed since it began" not in out
    assert api_posts(router) == [] and record(router)["phase"] == "serving"
    state = read(router["state"])
    state["dnsmasq"]["hosts"] = [h for h in state["dnsmasq"]["hosts"] if h["uuid"] != hand["uuid"]]
    write(router["state"], fake_opnsense.save_revision(state, "/ui/dnsmasq made changes"))
    assert written(router) == before

    path.write_text(json.dumps(json.loads(kept) | {"phase": "writing"}))
    out = refused(DHCP | TAKEOVER)
    assert "before it touched ISC's DHCP, which should still serve the LAN" in out, out[-3000:]
    assert f"just deploy router -e opnsense_restore={first}" in out, out[-3000:]
    assert "Nothing was sent to the router but reads." in out and api_posts(router) == [], out[-3000:]
    path.write_text(kept)

    out = refused(DHCP)
    assert "ISC's DHCP serves lan" not in out and "The DHCP was left as it is" not in out, out[-3000:]
    said = (
        "its record says: it left Dnsmasq serving the LAN and ISC's DHCP stopped, and only the removal of "
        "os-isc-dhcp is left. As this run reads the router, Dnsmasq runs and Unbound runs; whether ISC's DHCP runs "
        "only the takeover's root login reads."
    )
    way = (
        "Finish it with the takeover's command, which reads that ISC's DHCP is still stopped and then only removes "
        "the plugin: just deploy router -e opnsense_dhcp_takeover=true. Or go back to ISC's DHCP: just deploy "
        f"router -e opnsense_restore={first} "
    )
    assert said in out and way in out and "Nothing was sent to the router but reads." in out, out[-3000:]
    assert written(router) == before and api_posts(router) == []
    out = refused(CLUSTER)
    assert f"just deploy router -e opnsense_restore={first}; scripts/runbooks" in out, out[-3000:]
    assert "opnsense_restore=<backup>" not in out and "It says an earlier takeover run did not finish" in out

    state = read(router["state"])
    fake_opnsense.boot(state)
    write(router["state"], state)
    assert state["isc"]["running"] and not state["dnsmasq"]["running"]
    before = written(router)
    out = refused(DHCP | TAKEOVER)
    assert "but now ISC's DHCP is running, Dnsmasq does not run" in out and restore in out, out[-3000:]
    assert written(router) == before and api_posts(router) == [] and record(router)["phase"] == "serving"


def test_dhcp_takeover_killed_after_isc_stopped_stops_the_next_run(router):
    """S3: the play killed while T4 waits for Dnsmasq, after ISC stopped: the record says isc stopped, written before
    ISC stopped and kept by the kill (S5, killed while T4 waits for Unbound with the forwards, leaves the same phase and
    the same refusal). The next takeover run sends nothing, names the record's backup and says the LAN may have no DHCP
    server. The third review's #1: a run without the switch does not say ISC's DHCP serves the LAN from the
    configuration alone, since nothing may, but what the record says and what it reads of the router, and names the
    restore; without a range, the refusal of the role's objects names the record's backup, not a placeholder."""
    isc_serving(router)
    # The DNS record's stage restarts Unbound on the first run: the failure is for the takeover's own start.
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP))
    assert rc != 0 and "ISC's DHCP serves lan" in out, out[-3000:]
    state = read(router["state"])
    state["dnsmasq"]["fail_starts"] = 1
    write(router["state"], state)
    waits = router_vars(router, **DHCP, **TAKEOVER, opnsense_service_wait=60)
    killed(router, waits, "/api/dnsmasq/service/reconfigure")
    first = stored(router)[0]
    assert record(router)["phase"] == "isc stopped" and record(router)["backup"] == first
    state = read(router["state"])
    assert not state["isc"]["running"] and not state["dnsmasq"]["running"]
    before = written(router)

    router["calls"].write_text("")
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    assert rc != 0 and "it stopped after it stopped ISC's DHCP and before Dnsmasq served the LAN" in out, out[-3000:]
    assert "may have no DHCP server now" in out and f"opnsense_restore={first}" in out, out[-3000:]
    assert written(router) == before and api_posts(router) == []
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP))
    said = (
        "before Dnsmasq served the LAN, which may have no DHCP server now. As this run reads the router, Dnsmasq "
        "does not run and Unbound runs"
    )
    way = (
        "Restore the backup that run took before it wrote anything now, just deploy router -e "
        f"opnsense_restore={first}, then run the takeover again"
    )
    assert rc != 0 and "ISC's DHCP serves lan" not in out and "The DHCP was left as it is" not in out, out[-3000:]
    assert said in out and way in out and "Nothing was sent to the router but reads." in out, out[-3000:]
    assert written(router) == before and api_posts(router) == []
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER))
    assert rc != 0 and f"just deploy router -e opnsense_restore={first}; scripts/runbooks" in out, out[-3000:]
    assert "opnsense_restore=<backup>" not in out and "It says an earlier takeover run did not finish" in out


def idle_isc(router, serves=None, **firmware):
    """os-isc-dhcp installed, as fake_opnsense.initial_state() has it, enabled on no interface or on `serves` alone."""
    state = read(router["state"])
    assert "os-isc-dhcp" in state["plugins"] and state["isc"]["serves"] == {} and not state["isc"]["running"]
    if serves:
        state = fake_opnsense.isc_serves(state, serves)
    state["dnsmasq"]["clients"] = [mac(1), mac(2), mac(9)]
    state["firmware"] |= firmware
    write(router["state"], state)


def test_dhcp_record_moves_on_when_the_router_finished_the_removal_itself(router):
    """The fourth review's #4: the takeover asked for os-isc-dhcp's removal, then stopped, killed or its poll of the
    job failed, and the router finished the job by itself (the fake finishes one only when polled, so the test ends it
    as configd would). The record said serving for good: a run without a range said the removal was left, and after a
    restore of a backup older than the fallback, which leaves the record, the run and the takeover demanded the
    fallback. The next real run that finds the plugin gone moves the record to removed, its dry run only reads it so,
    and the takeover after that restore is a first attempt."""
    isc_serving(router)
    expect(run(PLAYBOOK, router_vars(router, **CLUSTER)), "opnsense", changed=True, note="a run before the DHCP")
    (older,) = stored(router)
    write(router["state"], fake_opnsense.save_revision(read(router["state"]), "/firewall_rules.php made changes"))
    # The poll of the job fails; a takeover killed once it asked for the removal leaves the router the same.
    state = read(router["state"])
    state["drop_after"] = "/api/core/firmware/remove/"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    assert rc != 0 and "Run the same command again now" in out, out[-3000:]
    state = read(router["state"])
    state["drop_after"], state["dropping"] = "", False
    write(router["state"], state)
    fallback = stored(router)[1]
    state = read(router["state"])
    assert state["firmware"]["job"]["request"] == "REMOVE" and record(router)["phase"] == "serving"
    # The job ends on the router without the play: pkg removes the plugin, register.php unlists it.
    state["plugins"].pop("os-isc-dhcp")
    state["configured"] = [p for p in state["configured"] if p != "os-isc-dhcp"]
    state["firmware"] |= {"job": None, "log": state["firmware"]["log"] + "***DONE***\n"}
    write(router["state"], fake_opnsense.save_revision(state, "Plugin os-isc-dhcp removed"))
    left = "only the removal of os-isc-dhcp is left"
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER), check=True)
    assert rc != 0 and "router_dhcp_range" in out and left not in out and record(router)["phase"] == "serving", out
    # The router's removal made a revision, which the backup stage backs up: the DHCP itself is as configured.
    for check in (True, False):
        done = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER), check=check)
        expect(done, "opnsense", changed=True, note="the same command" + (", dry run" if check else ""))
        assert "The LAN's DHCP on Dnsmasq is as configured" in done[2], done[2][-3000:]
        assert record(router)["phase"] == ("serving" if check else "removed")
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER))
    assert rc != 0 and "Put router_dhcp_range back" in out and left not in out, out[-3000:]
    expect(run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=older)), "opnsense", changed=True, note="restore")
    assert older != fallback and record(router)["phase"] == "removed"
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP))
    assert rc != 0 and "ISC's DHCP serves lan" in out and "did not finish" not in out, out[-3000:]
    took = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    expect(took, "opnsense", changed=True, note="the takeover after the restore")
    assert record(router)["phase"] == "removed" and record(router)["backup"] not in (older, fallback)


def test_dhcp_idle_isc_is_refused_then_taken_over_resumed_and_given_back(router):
    """os-isc-dhcp installed and enabled on no interface, as a fresh router has it, and running all the same (a change
    to its settings saved and not applied, found before the fourth review's panel). Its lifecycle on one router:

    - The third review's #2, its third case: a run without the switch put the LAN on Dnsmasq beside the plugin, after
      which the switch, given to have the plugin removed, named a backup from before a takeover that never ran. It
      refuses now, its dry run too, with nothing written, and names the takeover.
    - The takeover: stopped, ISC reads disabled, never stopped, so T3 waited for stopped and failed, and the put-back
      could not start ISC again, since nothing enables it: the LAN had no DHCP server. T3 waits for what the record's
      T0 says a stopped ISC reads. The third review's #2: its removal fails, so a reboot would start Dnsmasq and no
      ISC, and the message says so; the same command again resumes from the record's serving and only removes the
      plugin.
    - The fourth review's #1: its fallback restored, the plugin back and the record deleted, the backup the takeover
      took at its end lists no plugin and enables ISC nowhere, so it would put the role's objects beside the plugin,
      which a restore never removes: it is refused before the restore logs in, naming the takeover."""
    idle_isc(router, fail="REMOVE")
    state = read(router["state"])
    state["isc"]["running"] = True
    write(router["state"], state)
    expect(run(PLAYBOOK, router_vars(router, **CLUSTER)), "opnsense", changed=True, note="the DNS record")
    router["calls"].write_text("")
    before = written(router)
    said = (
        "os-isc-dhcp, the plugin of ISC's DHCP, is installed, though its configuration enables it on no interface. "
        "Dnsmasq takes the LAN's DHCP only through the takeover, which removes the plugin"
    )
    for check in (True, False):
        rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP), check=check)
        assert rc != 0 and said in out and "just deploy router -e opnsense_dhcp_takeover=true" in out, out[-3000:]
        assert "To leave the router's DHCP as it is, delete router_dhcp_range" in out, out[-3000:]
        assert written(router) == before and api_posts(router) == []
    state = read(router["state"])
    assert not state["dnsmasq"]["running"] and record(router) is None

    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    assert rc != 0 and "removing os-isc-dhcp failed" in out and "Run the same command again now" in out, out[-3000:]
    assert "Its configuration enables it on no interface, so a reboot starts Dnsmasq and no ISC" in out, out[-3000:]
    assert "a reboot would start ISC's DHCP again" not in out
    assert "Restore the backup taken before the first takeover" not in out
    state = read(router["state"])
    assert not state["isc"]["running"] and state["dnsmasq"]["running"]
    taken = record(router)
    assert taken["phase"] == "serving" and taken["before"]["isc"]["serves"] == [] and taken["before"]["runs"]["ISC"]
    booted = json.loads(json.dumps(state))
    fake_opnsense.boot(booted)
    assert booted["dnsmasq"]["running"] and not booted["isc"]["running"]
    state["firmware"]["fail"] = ""
    write(router["state"], state)
    router["calls"].write_text("")
    resumed = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    expect(resumed, "opnsense", changed=True, note="the same command again")
    assert "os-isc-dhcp" not in read(router["state"])["plugins"] and record(router)["phase"] == "removed"
    assert api_posts(router) == ["/api/core/firmware/remove/os-isc-dhcp"], api_posts(router)
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=0, note="the run after")

    fallback, after = taken["backup"], stored(router)[-1]
    assert after != fallback
    back = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=fallback))
    expect(back, "opnsense", changed=True, note="the fallback")
    state = read(router["state"])
    assert "os-isc-dhcp" in state["plugins"] and record(router) is None and len(state["restores"]) == 1
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=after))
    assert rc != 0 and f"{after} holds the role's DHCP objects (" in out, out[-3000:]
    assert "it is from after the DHCP takeover removed the plugin" in out, out[-3000:]
    assert "os-isc-dhcp, the plugin of ISC's DHCP, would be installed once it is restored (this router has it)" in out
    assert (
        "Nothing was restored. To put the LAN's DHCP on Dnsmasq, run the takeover on the router as it is: just "
        "deploy router -e opnsense_dhcp_takeover=true (scripts/runbooks/opnsense.md, section 8)."
    ) in out, out[-3000:]
    assert "<backup>" not in out and len(read(router["state"])["restores"]) == 1


def test_dhcp_takeover_cut_off_after_deleting_the_routers_host_names_the_backup_that_holds_it(router):
    """S6: the router stops answering right after the takeover deleted the router's own host for the Proxmox host's
    MAC, so the put-back cannot add it again. The run says so and names the record's backup; the next run stops on the
    record's putting back, naming it again; restoring it brings the host back whole and deletes the record."""
    isc_serving(router)
    dnsmasq_by_hand(router, "hosts", host="pve", hwaddr=mac(9), ip="192.0.2.20", descr="by hand", cnames="proxmox")
    hand = [{k: v for k, v in h.items() if k != "uuid"} for h in read(router["state"])["dnsmasq"]["hosts"]]
    state = read(router["state"])
    state["drop_after"] = "/api/dnsmasq/settings/del_host/"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    first = stored(router)[0]
    assert rc != 0 and "Putting the router back left it not as it was before the run" in out, out[-3000:]
    restore = f"The LAN may have no DHCP server: restore the router now: just deploy router -e opnsense_restore={first}"
    assert restore in out, out[-3000:]
    assert record(router)["phase"] == "putting back"
    state = read(router["state"])
    assert [h for h in state["dnsmasq"]["hosts"] if h["host"] == "pve"] == []
    state["drop_after"], state["dropping"] = "", False
    write(router["state"], state)
    router["calls"].write_text("")
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    assert rc != 0 and "it stopped while it put the router back" in out and f"opnsense_restore={first}" in out, out
    assert api_posts(router) == []
    expect(run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore=first)), "opnsense", changed=True, note="restore")
    assert [{k: v for k, v in h.items() if k != "uuid"} for h in read(router["state"])["dnsmasq"]["hosts"]] == hand
    assert record(router) is None


def test_dhcp_puts_the_router_back_when_a_service_does_not_start(router):
    """F5, with the one put-back: without ISC, a run that changes the LAN's domain and whose Unbound does not start
    puts back the forwards with Dnsmasq's objects, and each service as it ran: Dnsmasq serving the old domain, Unbound
    running its old forwards. The put-back done, the run's record of its restarts is gone, and the next run writes and
    restarts both. A Dnsmasq that does not start, or that was off before the run, takes the same put-back, which the
    takeover's put-back test runs from each start, none to a Dnsmasq that is stopped (S4) among them."""
    no_isc(router)
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=True, note="first run")
    more = {"router_dhcp_domain": "home.internal"}
    state = read(router["state"])
    state["unbound"]["fail_starts"] = 1
    write(router["state"], state)
    before, applies, forwards = as_put_back(router), state["unbound"]["applies"], forwards_run(router)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **more))
    said = "The role put the router back as it was before the run: every change undone; Dnsmasq runs, Unbound runs."
    assert rc != 0 and said in out, out[-3000:]
    assert as_put_back(router) == before
    state = read(router["state"])
    assert state["dnsmasq"]["running"]
    assert state["unbound"]["running"] is not None and forwards_run(router) == forwards
    # The put-back done, the run's record of its restarts is gone: nothing is left to restart.
    assert not (router["backups"] / "restart.json").exists()
    expect(run(PLAYBOOK, router_vars(router, **DHCP, **more)), "opnsense", changed=True, note="the run after")
    state = read(router["state"])
    assert state["dnsmasq"]["running"] and state["unbound"]["applies"] > applies
    assert state["unbound"]["running_dots"] == state["unbound"]["dots"]
    assert not (router["backups"] / "restart.json").exists()


def served(router):
    """The domains Unbound forwards as it runs, against what is saved."""
    return sorted(d["domain"] for d in read(router["state"])["unbound"]["running_dots"] or [])


def test_dhcp_run_cut_off_before_its_restarts_has_them_made_next(router):
    """The third review's #3: a run without ISC killed with its whole process tree, as L14 kills a takeover, after it
    saved Dnsmasq's objects and Unbound's forwards and while it waits for Dnsmasq's restart, before Unbound's. Nothing
    the API reads tells what Unbound serves from what is saved, so the run keeps restart.json beside the backups from
    before its first write, naming both. The next run, its dry run said, restarts both with what is saved and says why,
    and Unbound serves the saved forwards. (A restore deletes the record: the restore test without the DHCP
    privilege.)"""
    no_isc(router)
    expect(run(PLAYBOOK, router_vars(router, **CLUSTER)), "opnsense", changed=True, note="the DNS record")
    state = read(router["state"])
    state["dnsmasq"]["fail_starts"] = 1
    write(router["state"], state)
    killed(router, router_vars(router, **DHCP, opnsense_service_wait=60), "/api/dnsmasq/service/reconfigure")
    saved = sorted(d["domain"] for d in read(router["state"])["unbound"]["dots"])
    assert saved == ["2.0.192.in-addr.arpa", "lan.internal"] and served(router) == []
    path = router["backups"] / "restart.json"
    kept = json.loads(path.read_text()) if path.exists() else None
    assert kept is not None and kept["restart"] == ["Dnsmasq", "Unbound"] and kept["phase"] == "writing", kept
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    said = (
        "Dnsmasq and Unbound with what is saved: an earlier run saved its changes and was cut off before it restarted "
        "them"
    )
    dry = run(PLAYBOOK, router_vars(router, **DHCP), check=True)
    expect(dry, "opnsense", changed=True, note="dry run after the cut-off run")
    assert "would restart " + said in dry[2] and served(router) == [], dry[2][-3000:]
    again = run(PLAYBOOK, router_vars(router, **DHCP))
    expect(again, "opnsense", changed=True, note="the run after the cut-off run")
    assert "restarted " + said in again[2], again[2][-3000:]
    state = read(router["state"])
    assert served(router) == saved and state["dnsmasq"]["running"], f"saved {saved}, served {served(router)}"
    assert not path.exists()
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=0, note="the run after that")


def test_dhcp_run_without_a_backup_directory_keeps_no_record(router):
    """The fourth review's #2: opnsense_backup_dir empty, the role's default ("empty, none are made"), and a router
    without os-isc-dhcp, which needs no takeover and so no backup. The records live beside the backups: with no
    directory the run keeps none, and writes nothing at the filesystem's root."""
    no_isc(router)
    first = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_backup_dir=""))
    expect(first, "opnsense", changed=True, note="the DHCP, no backup directory")
    assert read(router["state"])["dnsmasq"]["running"] and len(dnsmasq_hosts(router)) == 3
    assert not any(Path("/", name).exists() for name in ("restart.json", "takeover.json"))
    assert not router["backups"].exists()


def test_dhcp_moves_reserved_addresses_between_machines(router):
    """Two addresses swapped, which the router refuses while another DHCP host holds one: each host giving one up is
    freed of it first. An address handed from one machine to another, or moved along a chain, frees one host the
    same way."""
    no_isc(router)
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=True, note="first run")
    swapped = {"homeserver-cp-1": "192.0.2.31", "homeserver-worker-1": "192.0.2.30"}
    moved = DHCP | {"kubernetes_node_addresses": CLUSTER["kubernetes_node_addresses"] | swapped}
    expect(run(PLAYBOOK, router_vars(router, **moved)), "opnsense", changed=True, note="the addresses swapped")
    macs = {"homeserver-cp-1": mac(1), "homeserver-worker-1": mac(2)}
    assert dnsmasq_hosts(router) == HOSTS | {name: (macs[name], address) for name, address in swapped.items()}
    expect(run(PLAYBOOK, router_vars(router, **moved)), "opnsense", changed=0, note="the run after")


def test_dhcp_undoes_a_swap_that_fails_half_way(router):
    """Two addresses swapped and a forward then refused: the undo frees each host of the address it took before it
    takes its own back, so both are as they were."""
    no_isc(router)
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=True, note="first run")
    state = read(router["state"])
    state["unbound"]["refuse_forward"] = "home.internal"
    write(router["state"], state)
    swapped = {"homeserver-cp-1": "192.0.2.31", "homeserver-worker-1": "192.0.2.30"}
    more = {"kubernetes_node_addresses": swapped, "router_dhcp_domain": "home.internal"}
    rc, _, out = run(PLAYBOOK, router_vars(router, **(DHCP | more)))
    assert rc != 0 and "A forward the test refuses. The role put the router back" in out, out[-3000:]
    assert "every change undone" in out
    assert dnsmasq_hosts(router) == HOSTS


def test_dhcp_undone_takeover_puts_the_routers_own_host_back_whole(router):
    """The takeover deletes the router's own host sharing the Proxmox host's MAC, then a later write is refused: the
    undo adds the host again with every field it had, its aliases, comments and local flag among them."""
    isc_serving(router)
    dnsmasq_by_hand(
        router,
        "hosts",
        host="pve",
        hwaddr=mac(9),
        ip="192.0.2.20",
        descr="by hand",
        cnames="proxmox",
        comments="kept by hand",
        local="1",
    )
    before = [{k: v for k, v in h.items() if k != "uuid"} for h in read(router["state"])["dnsmasq"]["hosts"]]
    state = read(router["state"])
    state["unbound"]["refuse_forward"] = "lan.internal"
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    said = "every change undone; ISC's DHCP runs, Dnsmasq does not run, Unbound runs."
    assert rc != 0 and said in out and record(router)["phase"] == "put back", out[-3000:]
    assert [{k: v for k, v in h.items() if k != "uuid"} for h in read(router["state"])["dnsmasq"]["hosts"]] == before


def test_dhcp_takeover_without_a_backup_names_a_command_that_backs_the_router_up(router):
    """A takeover on a router that does not descend from the newest backup is refused, naming the command to run
    first, which backs the router up though the DHCP stage, run first, refuses while ISC serves the LAN."""
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup")
    state = read(router["state"])
    state["history"] = [fake_opnsense.revision("router", time.time(), "System restore flushed history", state=state)]
    write(router["state"], state)
    isc_serving(router)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP, **TAKEOVER))
    advice = "just deploy router --tags opnsense_backup -e opnsense_backup_accept=true."
    assert rc != 0 and "so the takeover has no backup to fall back to" in out and advice in out, out[-3000:]
    assert read(router["state"])["isc"]["running"] and len(stored(router)) == 1
    accepted = run(
        PLAYBOOK, router_vars(router, **DHCP, opnsense_backup_accept=True), args=("--tags", "opnsense_backup")
    )
    expect(accepted, "opnsense", changed=1, note="the command the refusal names")
    assert len(stored(router)) == 2


def test_dhcp_privileges_are_proven_and_granted_keeping_their_holders(router):
    no_isc(router)
    state = read(router["state"])
    state["privileges"]["page-services-dnsforwarder"]["users"].remove(fake_opnsense.KEY_USER[1])
    # The status stage's, just status's read of the dashboard: no run asks for it but a grant, which grants it too.
    state["privileges"]["page-system-login-logout"]["users"].remove(fake_opnsense.KEY_USER[1])
    write(router["state"], state)
    rc, _, out = run(PLAYBOOK, router_vars(router, **DHCP))
    assert rc != 0 and "lacks Services: Dnsmasq DNS/DHCP: Settings, which this run needs" in out, out[-3000:]
    assert "-e opnsense_grant_privileges=true" in out and dnsmasq_hosts(router) == {}, out[-3000:]
    # A run whose tags reach only the DNS record needs no DHCP privilege.
    tagged = run(PLAYBOOK, router_vars(router, **DHCP), args=("--tags", "opnsense_dns"))
    expect(tagged, "opnsense", note="a run of the DNS record alone")

    state = read(router["state"])
    state["privileges"]["page-diagnostics-configurationhistory"]["users"].remove(fake_opnsense.KEY_USER[1])
    write(router["state"], state)
    grant = {"opnsense_grant_privileges": True}
    # A dry run cannot read what the user may not read until the grant: it says what it would grant, and ends.
    dry = run(PLAYBOOK, router_vars(router, **DHCP, **grant), check=True)
    expect(dry, "opnsense", changed=True, note="dry run of the grant")
    said = "Diagnostics: Configuration History, Services: Dnsmasq DNS/DHCP: Settings, Lobby: Dashboard, keeping every"
    assert "Would grant homeserver " + said in dry[2], dry[2][-3000:]
    assert "The dry run ends here" in dry[2] and "dhcp | " not in dry[2], dry[2][-3000:]
    assert not fake_opnsense.holds(read(router["state"]), "page-services-dnsforwarder")
    # The privileges' tag grants every stage's, and runs no stage.
    only = ("--tags", "opnsense_privileges")
    granted = run(PLAYBOOK, router_vars(router, **DHCP, **grant), args=only)
    expect(granted, "opnsense", changed=True, note="the grant")
    assert "Granted homeserver " + said in granted[2] and dnsmasq_hosts(router) == {}, granted[2][-3000:]
    assert fake_opnsense.holds(read(router["state"]), "page-services-dnsforwarder")
    assert fake_opnsense.holds(read(router["state"]), "page-system-login-logout")
    expect(run(PLAYBOOK, router_vars(router, **DHCP)), "opnsense", changed=True, note="the DHCP after the grant")
    assert dnsmasq_hosts(router) == HOSTS
    held = read(router["state"])["privileges"]["page-diagnostics-configurationhistory"]
    assert sorted(held["users"]) == sorted([fake_opnsense.KEY_USER[1], fake_opnsense.OTHER_USER[1]])
    assert held["groups"] == [fake_opnsense.ADMINS[1]]
    # Every POST of root's session carried its CSRF token.
    assert [c for c in calls_of(router) if c.get("csrf") is False] == []
    no_secret(granted[2])


def test_router_play_grants_nothing_on_an_untested_series(router):
    """A grant writes the auth model through the web UI, so on a series the role was not tested on it is refused before
    anything is written, and the stage that would refuse the series later never claims nothing was changed falsely."""
    state = fake_opnsense.initial_state("27.1.2")
    state["privileges"]["page-services-unbound"]["users"].remove(fake_opnsense.KEY_USER[1])
    write(router["state"], state)
    before = read(router["state"])
    rc, _, out = run(PLAYBOOK, router_vars(router, **CLUSTER, opnsense_grant_privileges=True))
    assert rc != 0 and "of the 27.1 series, and the role grants privileges only on a series" in out, out[-3000:]
    after = read(router["state"])
    assert after["privileges"] == before["privileges"] and len(after["history"]) == len(before["history"])


def test_restore_does_not_need_the_privilege_of_the_dhcp_stage_it_skips(router):
    """A run that restores leaves the LAN's DHCP as the backup has it, so it does not ask for the DHCP stage's
    privilege, and goes on to back up what the restore left. The third review's #3: the router reboots into the
    backup, which starts Dnsmasq and Unbound with what it saved, so the restore deletes the record of the restarts a
    cut-off DHCP run left."""
    state = read(router["state"])
    state["privileges"]["page-services-dnsforwarder"]["users"].remove(fake_opnsense.KEY_USER[1])
    write(router["state"], state)
    expect(run(PLAYBOOK, router_vars(router)), "opnsense", changed=1, note="first backup, before any DHCP setting")
    write(router["state"], fake_opnsense.save_revision(read(router["state"]), "a change to roll back", "unwanted"))
    owed = router["backups"] / "restart.json"
    owed.write_text(json.dumps({"restart": ["Dnsmasq", "Unbound"], "phase": "writing"}))
    restored = run(PLAYBOOK, router_vars(router, **DHCP, opnsense_restore="latest"))
    expect(restored, "opnsense", changed=True, note="the restore, without the DHCP privilege")
    assert len(read(router["state"])["restores"]) == 1 and not owed.exists()
    assert "This run restored the router, so it leaves the LAN's DHCP as the backup has it." in restored[2]
