"""Runs roles/proxmox_tailscale repeatedly against the fakes in fake_tailscale_bin/ and checks that it is idempotent.

From a fresh Proxmox host: a dry run changes nothing and says what it would do; the first run installs Tailscale,
loads the guard, turns on forwarding and logs the node in, in that order; a second run and a dry run after it change
nothing; drift is corrected by one run and left alone by the next. Also: a node stopped by hand is brought back up
without a key, a stopped tailscaled is started again after the guard, a logged-out node without a key is refused,
the key never reaches an argument list or Ansible's output, a signing key that is not the pinned one is refused, an
upgrade is installed only when asked for (this repo leaves it to proxmox_apt), the guard protects every address the
NAS is given with a NAS and nothing without one, is
reloaded and never restarted, conflicts with Debian's nftables service and refuses it enabled or running, and a
tailscaled without the interface the guard filters is refused before it logs in, and a Mac that backs up over the
tailnet reaches the NAS's SMB alone, until it is retired. The node advertises the LAN one bit wider than local.yml
gives it, and its guard keeps to the LAN's own prefix. With tailscale_enabled and no
routes, the node joins the tailnet alone, its guard loaded with no routes and forwarding left as it is; routes taken
out are withdrawn. The role runs with this repo's own configuration (group_vars/proxmox/tailscale.yml) and RFC 5737
addresses.

Run: just test idempotence
"""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_tailscale  # noqa: E402
from test_idempotence import changed_tasks, expect, next_steps, read, run, write  # noqa: E402

PLAYBOOK = "proxmox_tailscale.yml"
ROLE = HERE.parents[1] / "roles" / "proxmox_tailscale"
ROUTE = "192.0.2.0/24"
# ROUTE as the node advertises it, one bit wider (group_vars/proxmox/tailscale.yml).
WIDE = "192.0.2.0/23"
NAS = "192.0.2.10"
BOOTSTRAP = "192.0.2.50"
# A Mac's tailnet address, built: the leak checks refuse a CGNAT address written out.
MAC_TAILNET = ".".join(["100", "64", "0", "30"])
# Built from pieces so this file holds nothing gitleaks would take for a key.
AUTH_KEY = "-".join(["tskey", "auth", "kTEST" + "CNTRL", "notarealkeynotarealkey"])
# What the fake repository serves as Tailscale's signing key.
SIGNING_KEY = b"not a real key\n"


def tailscale_vars(tmp_path, nas=True, **more):
    """Variables for the fake host: its state file, scratch paths for everything the role writes, and a file://
    repository serving a fake signing key. With a NAS, the NAS's static address, which the guard then protects."""
    repository = tmp_path / "repository"
    for name in ["repository", "keyrings", "sources", "sysctl.d", "nftables.d", "systemd", "default"]:
        (tmp_path / name).mkdir()
    (repository / "trixie.noarmor.gpg").write_bytes(SIGNING_KEY)
    state = tmp_path / "tailscale.json"
    fresh = fake_tailscale.fresh_state()
    fresh["auth_key"] = AUTH_KEY
    write(state, fresh)
    extra = {
        "fake_tailscale_state": str(state),
        "tailscale_advertise_routes": [ROUTE],
        "vault_tailscale_auth_key": AUTH_KEY,
        "proxmox_tailscale_suite": "trixie",
        "proxmox_tailscale_repository": repository.as_uri(),
        "proxmox_tailscale_keyring": str(tmp_path / "keyrings" / "tailscale-archive-keyring.gpg"),
        "proxmox_tailscale_keyring_sha256": hashlib.sha256(SIGNING_KEY).hexdigest(),
        "proxmox_tailscale_sources_dir": str(tmp_path / "sources"),
        "proxmox_tailscale_sysctl_file": str(tmp_path / "sysctl.d" / "99-tailscale.conf"),
        "proxmox_tailscale_guard_file": str(tmp_path / "nftables.d" / "tailnet-guard.nft"),
        "proxmox_tailscale_systemd_dir": str(tmp_path / "systemd"),
        "proxmox_tailscale_defaults_file": str(tmp_path / "default" / "tailscaled"),
    }
    if nas:
        extra["truenas_static_address"] = NAS + "/24"
    return extra | more


def settled(tmp_path, nas=True, **more):
    """A host this repo's configuration has already been applied to. test_tailscale_role_is_idempotent proves that
    one run settles a host with a NAS and the default variables; any other setup gets a second run here that proves
    the same for it."""
    extra = tailscale_vars(tmp_path, nas, **more)
    expect(run(PLAYBOOK, extra), "homeserver", changed=True, note="first run")
    if not nas or more:
        expect(run(PLAYBOOK, extra), "homeserver", changed=0, note="second run")
    return extra, Path(extra["fake_tailscale_state"])


def change(path, edit):
    """Change the fake's state behind the role's back."""
    state = read(path)
    edit(state)
    write(path, state)


def position(calls, prefix):
    """Where the first call starting with `prefix` is."""
    return next(i for i, call in enumerate(calls) if call[: len(prefix)] == prefix)


def routes_set(table):
    """The body of the guard's set of advertised routes."""
    return table.split("set routes {", 1)[1].split("}", 1)[0]


def test_tailscale_role_is_idempotent(tmp_path):
    """A fresh host: the dry run changes nothing and says what it would do; the first run does it, the guard loaded
    before forwarding and both before the login; the runs after it change nothing."""
    extra = tailscale_vars(tmp_path)
    path = Path(extra["fake_tailscale_state"])
    outputs = []

    result = run(PLAYBOOK, extra, check=True)
    outputs.append(result[2])
    expect(result, "homeserver", changed=True, note="dry run on a fresh host")
    assert read(path)["mutations"] == 0, "the dry run changed the fake host"
    for text in [
        "Tailscale is not in the package lists yet",
        "Would enable the guard at boot and load the guard",
        "IPv4 forwarding is off on the node",
        "Would log the node in with the auth key",
    ]:
        assert text in result[2], f"{text!r} missing\n{result[2][-3000:]}"

    result = run(PLAYBOOK, extra)
    outputs.append(result[2])
    expect(result, "homeserver", changed=True, note="first run")
    s = read(path)
    assert {
        name: s["packages"]["installed"].get(name) for name in fake_tailscale.REPOSITORY
    } == fake_tailscale.REPOSITORY
    assert s["node"]["backend"] == "Running" and s["node"]["tags"] == ["tag:homeserver"]
    prefs = s["node"]["prefs"]
    assert prefs["advertise-routes"] == WIDE
    assert routes_set(s["table"]).split("elements = {", 1)[1].strip() == ROUTE, "the guard forwards past the LAN"
    assert (prefs["accept-routes"], prefs["accept-dns"], prefs["ssh"], prefs["auto-update"]) == (
        False,
        False,
        False,
        False,
    )
    assert s["sysctl"]["net.ipv4.ip_forward"] == "1"
    assert s["units"]["tailnet-guard.service"] == {"enabled": True, "active": True}
    assert s["loads"] == ["start tailnet-guard.service"] and s["restarts"] == 0
    assert NAS + " . tcp . 443" in s["table"] and "ip daddr @guarded jump tailnet_to_guarded" in s["table"]
    unit = (Path(extra["proxmox_tailscale_systemd_dir"]) / "tailnet-guard.service").read_text()
    assert "Conflicts=nftables.service" in unit and "nftables.service" in unit.split("Before=")[1].splitlines()[0]
    dropin = Path(extra["proxmox_tailscale_systemd_dir"]) / "tailscaled.service.d" / "10-tailnet-guard.conf"
    assert (
        "Requires=tailnet-guard.service" in dropin.read_text() and "After=tailnet-guard.service" in dropin.read_text()
    )
    sources = (Path(extra["proxmox_tailscale_sources_dir"]) / "tailscale.sources").read_text()
    assert "Suites: trixie\n" in sources and f"Signed-By: {extra['proxmox_tailscale_keyring']}\n" in sources

    calls = s["calls"]
    guard = position(calls, ["systemctl", "reload-or-restart", "tailnet-guard.service"])
    forwarding = position(calls, ["sysctl", "-p"])
    login = position(calls, ["tailscale", "up"])
    assert guard < forwarding < login, "the guard must load before forwarding, and both before the login"
    assert position(calls, ["ip", "-o", "link", "show", "dev", "tailscale0"]) < login, "the login came before the check"
    assert position(calls, ["nft", "-c", "-f"]) < guard, "the guard's file was not checked before it was installed"
    key_file = next(arg for arg in calls[login] if arg.startswith("--auth-key=file:")).split(":", 1)[1]
    assert not Path(key_file).exists(), "the auth key's file was left on the host"
    assert "Nothing for the admin console to fix." in result[2], result[2][-3000:]

    for check in (False, True):
        result = run(PLAYBOOK, extra, check=check)
        outputs.append(result[2])
        expect(
            result,
            "homeserver",
            changed=0,
            note=f"{'dry run' if check else 'run'} once applied ({changed_tasks(result[2])})",
        )

    s = read(path)
    assert all(AUTH_KEY not in " ".join(call) for call in s["calls"]), "the auth key reached an argument list"
    for out in outputs:
        assert AUTH_KEY not in out, "the auth key reached Ansible's output"


def test_tailscale_role_never_fetches_the_signing_key_again(tmp_path):
    """Once the key is on the node the keyring package owns it: a new key in the repository is never fetched, by a run
    or a dry run, since asking the repository on every run made each dry run report a change."""
    extra, _ = settled(tmp_path)
    keyring = Path(extra["proxmox_tailscale_keyring"])
    first = keyring.read_bytes()
    (tmp_path / "repository" / "trixie.noarmor.gpg").write_bytes(b"another key\n")
    for check in (True, False):
        expect(run(PLAYBOOK, extra, check=check), "homeserver", changed=0, note="a new key in the repository")
    assert keyring.read_bytes() == first, "the signing key was fetched again"


def test_tailscale_role_refuses_another_signing_key(tmp_path):
    """A key that is not the pinned one stops the run before it is written, and before apt is given the repository."""
    extra = tailscale_vars(tmp_path)
    (tmp_path / "repository" / "trixie.noarmor.gpg").write_bytes(b"another key\n")
    rc, _, out = run(PLAYBOOK, extra)
    assert rc != 0 and "did not match" in out, out[-3000:]
    assert list((tmp_path / "keyrings").iterdir()) == [] and list((tmp_path / "sources").iterdir()) == []


def test_tailscale_role_corrects_drift(tmp_path):
    """Preferences, routes, forwarding and the guard's table changed by hand: one run puts them back, reloading the
    guard, and the next changes nothing."""
    extra, path = settled(tmp_path)

    def drift(state):
        state["node"]["prefs"].update({"accept-dns": True, "advertise-routes": "", "auto-update": True})
        state["sysctl"]["net.ipv4.ip_forward"] = "0"
        state["table"] = None

    change(path, drift)
    before = read(path)["mutations"]
    result = run(PLAYBOOK, extra, check=True)
    expect(result, "homeserver", changed=True, note="dry run after drift")
    assert read(path)["mutations"] == before, "the dry run changed the fake host"
    assert "Would set advertise-routes, accept-dns, auto-update with tailscale set." in result[2], result[2][-3000:]
    assert "its table is not loaded" in result[2], result[2][-3000:]

    expect(run(PLAYBOOK, extra), "homeserver", changed=True, note="run after drift")
    s = read(path)
    assert s["node"]["prefs"]["accept-dns"] is False and s["node"]["prefs"]["advertise-routes"] == WIDE
    assert s["node"]["prefs"]["auto-update"] is False
    assert s["sysctl"]["net.ipv4.ip_forward"] == "1" and s["table"]
    assert s["loads"][-1] == "reload tailnet-guard.service"
    expect(run(PLAYBOOK, extra), "homeserver", changed=0, note="run after the correction")


def test_tailscale_role_brings_a_stopped_node_up(tmp_path):
    """`tailscale down` by hand: the next run brings the node back up, naming every managed flag, without a key."""
    extra, path = settled(tmp_path)
    change(path, lambda state: state["node"].update(backend="Stopped"))
    expect(run(PLAYBOOK, extra), "homeserver", changed=True, note="run on a stopped node")
    s = read(path)
    assert s["node"]["backend"] == "Running"
    up = s["calls"][[i for i, call in enumerate(s["calls"]) if call[:2] == ["tailscale", "up"]][-1]]
    assert not any(arg.startswith("--auth-key") for arg in up), up
    expect(run(PLAYBOOK, extra), "homeserver", changed=0, note="run after bringing it up")


def test_tailscale_role_starts_tailscaled_again(tmp_path):
    """`systemctl stop tailnet-guard` by hand, which stops tailscaled through its drop-in, and tailscaled disabled too:
    the dry run says it would load the guard and start and enable tailscaled, without asking for a key; the run does
    it, the guard first, and the node comes back logged in, without a login; the next run changes nothing."""
    extra, path = settled(tmp_path)

    def stopped(state):
        state["units"]["tailnet-guard.service"]["active"] = False
        state["units"]["tailscaled.service"] = {"enabled": False, "active": False}

    change(path, stopped)
    before = read(path)["mutations"]
    result = run(PLAYBOOK, extra | {"vault_tailscale_auth_key": ""}, check=True)
    expect(result, "homeserver", changed=True, note="dry run with tailscaled stopped")
    assert read(path)["mutations"] == before, "the dry run changed the fake host"
    for text in ["load the guard (it is not running)", "Would enable tailscaled at boot and start tailscaled"]:
        assert text in result[2], f"{text!r} missing\n{result[2][-3000:]}"
    assert "Would log the node in" not in result[2], result[2][-3000:]

    calls = len(read(path)["calls"])
    expect(run(PLAYBOOK, extra), "homeserver", changed=True, note="run with tailscaled stopped")
    s = read(path)
    assert s["units"]["tailscaled.service"] == {"enabled": True, "active": True}
    assert s["units"]["tailnet-guard.service"]["active"] and s["node"]["backend"] == "Running"
    run_calls = s["calls"][calls:]
    guard = position(run_calls, ["systemctl", "reload-or-restart", "tailnet-guard.service"])
    assert guard < position(run_calls, ["systemctl", "start", "tailscaled.service"])
    assert not any(call[:2] == ["tailscale", "up"] for call in run_calls)
    expect(run(PLAYBOOK, extra), "homeserver", changed=0, note="run after starting tailscaled")


def test_tailscale_role_needs_an_auth_key(tmp_path):
    """A host that is not logged in, and no key in the vault: the dry run and the run both stop, naming the vault's
    variable, before any login is tried."""
    extra = tailscale_vars(tmp_path, vault_tailscale_auth_key="")
    for check in (True, False):
        rc, _, out = run(PLAYBOOK, extra, check=check)
        assert rc != 0 and "vault_tailscale_auth_key" in out, out[-3000:]
    assert not any(call[:2] == ["tailscale", "up"] for call in read(Path(extra["fake_tailscale_state"]))["calls"])


def test_tailscale_role_without_the_flag_or_routes_does_nothing(tmp_path):
    """Without tailscale_enabled or tailscale_advertise_routes in local.yml, the role runs no command, dry or real."""
    extra = tailscale_vars(tmp_path, tailscale_advertise_routes=[])
    for check in (True, False):
        expect(run(PLAYBOOK, extra, check=check), "homeserver", changed=0, note="run without routes")
    assert read(Path(extra["fake_tailscale_state"]))["calls"] == []
    assert list((tmp_path / "sources").iterdir()) == []


def test_tailscale_role_without_routes_joins_the_node_alone(tmp_path):
    """tailscale_enabled without routes: the dry run says what it would do and changes nothing; the run installs
    Tailscale, loads the guard with an empty routes set, and logs the node in advertising none, leaving forwarding
    off and its file unwritten; the runs after it change nothing."""
    extra = tailscale_vars(tmp_path, tailscale_advertise_routes=[], tailscale_enabled=True)
    path = Path(extra["fake_tailscale_state"])

    result = run(PLAYBOOK, extra, check=True)
    expect(result, "homeserver", changed=True, note="dry run on a fresh host")
    assert read(path)["mutations"] == 0, "the dry run changed the fake host"
    assert "Would log the node in with the auth key" in result[2], result[2][-3000:]
    assert "IPv4 forwarding is off" not in result[2], result[2][-3000:]

    result = run(PLAYBOOK, extra)
    expect(result, "homeserver", changed=True, note="first run")
    s = read(path)
    assert s["node"]["backend"] == "Running" and s["node"]["tags"] == ["tag:homeserver"]
    assert s["node"]["prefs"]["advertise-routes"] == ""
    assert s["units"]["tailnet-guard.service"] == {"enabled": True, "active": True}
    assert "elements" not in routes_set(s["table"]) and "ip daddr != @routes" in s["table"]
    assert s["sysctl"]["net.ipv4.ip_forward"] == "0" and not Path(extra["proxmox_tailscale_sysctl_file"]).exists()
    assert not any(call[:2] == ["sysctl", "-p"] for call in s["calls"]), "forwarding was turned on without routes"
    assert "Nothing for the admin console to fix." in result[2], result[2][-3000:]

    for check in (False, True):
        result = run(PLAYBOOK, extra, check=check)
        expect(result, "homeserver", changed=0, note=f"{'dry run' if check else 'run'} once applied")


def test_tailscale_role_withdraws_routes_taken_out(tmp_path):
    """A subnet router whose routes local.yml takes out, keeping tailscale_enabled: one run withdraws them and reloads
    the guard with none, leaving forwarding as it was; the next run changes nothing."""
    extra, path = settled(tmp_path)
    alone = extra | {"tailscale_advertise_routes": [], "tailscale_enabled": True}
    expect(run(PLAYBOOK, alone), "homeserver", changed=True, note="run without the routes")
    s = read(path)
    assert s["node"]["prefs"]["advertise-routes"] == ""
    assert "elements" not in routes_set(s["table"]) and s["loads"][-1] == "reload tailnet-guard.service"
    assert s["sysctl"]["net.ipv4.ip_forward"] == "1" and Path(extra["proxmox_tailscale_sysctl_file"]).exists()
    expect(run(PLAYBOOK, alone), "homeserver", changed=0, note="run after withdrawing them")


def test_tailscale_role_reports_what_the_console_must_fix(tmp_path):
    """A route the policy does not approve, a Serve configuration and Tailscale's own warnings are reported, and the
    run still passes. With the router managed, it keeps a rule for direct tailnet connections on tailscale_port: an
    environment file that names no port, an empty one here as one without PORT, is reported and left to do in the
    words just status lists, read through tailscale_read and the status filter, and never changed. (Another port, the
    package's own and no router are console()'s unit tests, and no router's port of 0 a policy test.)"""
    extra = tailscale_vars(tmp_path) | {"opnsense_address": "192.0.2.1"}
    defaults = Path(extra["proxmox_tailscale_defaults_file"])
    # Written before the package is installed, which never writes over one that is there.
    defaults.write_text("")
    said = f"tailscaled on the node listens on a random port (no PORT in {defaults}), not 41641"

    def console(state):
        state.update(auto_approve=False, serve={"TCP": {"443": {"HTTPS": True}}})
        state["health"] = ["UDP GRO forwarding is suboptimally configured on vmbr0"]

    change(Path(extra["fake_tailscale_state"]), console)
    result = run(PLAYBOOK, extra)
    expect(result, "homeserver", changed=True, note="run with an unapproved route")
    for text in [
        f"Advertised but not approved, or served by another subnet router: {WIDE}",
        "Tailscale Serve or Funnel is configured on the node",
        "Tailscale reports: UDP GRO forwarding is suboptimally configured on vmbr0",
        said,
    ]:
        assert text in result[2], f"{text!r} missing\n{result[2][-3000:]}"
    # Left to do, as just status lists it: each but the health warning, which is shown only.
    left = next_steps(result[2])["tailscale"]
    assert any(WIDE in record["text"] for record in left.values()) and "health" not in left, left
    assert defaults.read_text() == ""

    def load(name, file):
        spec = importlib.util.spec_from_file_location(name, ROLE / file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    filters = load("proxmox_tailscale_filters", "filter_plugins/proxmox_tailscale.py")
    reads = load("tailscale_read", "library/tailscale_read.py")
    state = read(Path(extra["fake_tailscale_state"]))
    status = {"rc": 0, "stdout": json.dumps(fake_tailscale.status(state)), "stderr": "", "msg": ""}
    found = filters.status(
        status, defaults_read=reads.read_file(str(defaults)), port=41641, defaults_file=str(defaults)
    )
    in_status = [item["text"] for item in found["console"] if item["kind"] == "port"]
    assert len(in_status) == 1 and in_status[0].startswith(said), found["console"]
    assert left["port"]["text"] == in_status[0]


def test_tailscale_role_upgrades_tailscale(tmp_path):
    """A newer release in the repository: this repo's configuration, which leaves upgrades to proxmox_apt, upgrades
    nothing; with upgrades on, a dry run on lists that know it reports it, and the run installs it and reports the
    versions (the package restarting tailscaled)."""
    extra, path = settled(tmp_path)
    change(path, lambda state: state["packages"]["repository"].update(tailscale="1.104.2"))
    expect(run(PLAYBOOK, extra), "homeserver", changed=0, note="run with upgrades left to proxmox_apt")
    assert read(path)["packages"]["installed"]["tailscale"] == "1.104.1"

    extra |= {"proxmox_tailscale_upgrade": True}
    result = run(PLAYBOOK, extra, check=True)
    expect(result, "homeserver", changed=True, note="dry run with a newer release in the lists")
    assert "Would install or upgrade: tailscale 1.104.1 → 1.104.2" in result[2], result[2][-3000:]
    result = run(PLAYBOOK, extra)
    expect(result, "homeserver", changed=True, note="run that upgrades")
    assert "Installed or upgraded: tailscale 1.104.1 → 1.104.2" in result[2], result[2][-3000:]
    s = read(path)
    assert s["packages"]["installed"]["tailscale"] == "1.104.2" and s["restarts"] == 1
    expect(run(PLAYBOOK, extra), "homeserver", changed=0, note="run after the upgrade")


def test_tailscale_guard_follows_the_setup(tmp_path):
    """Without a NAS the guard has no guarded hosts and keeps its other rules. A NAS known only by its bootstrap
    address, whose shares are exported though no storage mounts them, is guarded at that address, and once it has its
    static address too, at both. Changing the allowed ports reloads the guard, never restarts it, and leaves
    tailscaled alone."""
    extra, path = settled(tmp_path, nas=False)
    table = read(path)["table"]
    assert "guarded" not in table and "ip daddr != @routes" in table and "ct state != { established, related }" in table

    bootstrap = extra | {"truenas_bootstrap_address": BOOTSTRAP}
    expect(run(PLAYBOOK, bootstrap), "homeserver", changed=True, note="run with only the NAS's bootstrap address")
    assert BOOTSTRAP + " . tcp . 443" in read(path)["table"]
    both = bootstrap | {"truenas_static_address": NAS + "/24"}
    expect(run(PLAYBOOK, both), "homeserver", changed=True, note="run with the NAS's static address too")
    table = read(path)["table"]
    assert NAS + " . tcp . 443" in table and BOOTSTRAP + " . tcp . 443" in table
    ports = both | {"proxmox_tailscale_guard_allow": ["tcp/443", "tcp/80"]}
    expect(run(PLAYBOOK, ports), "homeserver", changed=True, note="run with another allowed port")
    s = read(path)
    assert NAS + " . tcp . 80" in s["table"] and BOOTSTRAP + " . tcp . 80" in s["table"]
    assert s["loads"] == ["start tailnet-guard.service"] + ["reload tailnet-guard.service"] * 3
    assert s["restarts"] == 0 and not any(call[:2] == ["systemctl", "restart"] for call in s["calls"])
    expect(run(PLAYBOOK, ports), "homeserver", changed=0, note="run after the reload")


def test_tailscale_guard_lets_a_mac_through_to_the_nas(tmp_path):
    """A Mac that backs up to the NAS over the tailnet (timemachine_backups' tailnet_address): the guard lets its
    tailnet address alone through to the NAS's SMB, at every address the NAS is given, and once the Mac is retired, no
    longer. Each change is a reload, never a restart, and the run after it changes nothing."""
    extra, path = settled(tmp_path)
    mac = {"name": "laptop", "quota_gib": 2048, "uid": 3101, "tailnet_address": MAC_TAILNET}
    over = extra | {"truenas_bootstrap_address": BOOTSTRAP, "timemachine_backups": [mac]}
    expect(run(PLAYBOOK, over), "homeserver", changed=True, note="run with a Mac over the tailnet")
    table = read(path)["table"]
    assert f"{MAC_TAILNET} . {NAS} . tcp . 445" in table and f"{MAC_TAILNET} . {BOOTSTRAP} . tcp . 445" in table
    assert "ip saddr . ip daddr . meta l4proto . th dport @guarded_allow_from accept" in table
    allowed = table.split("set guarded_allow {", 1)[1].split("}", 1)[0]
    assert "445" not in allowed, "every tailnet client would reach the NAS's SMB"
    expect(run(PLAYBOOK, over), "homeserver", changed=0, note="run after it")

    retired = over | {"timemachine_backups": [mac | {"retired": True}]}
    expect(run(PLAYBOOK, retired), "homeserver", changed=True, note="run with the Mac retired")
    s = read(path)
    assert "guarded_allow_from" not in s["table"] and NAS + " . tcp . 443" in s["table"]
    assert s["loads"] == ["start tailnet-guard.service"] + ["reload tailnet-guard.service"] * 2
    assert s["restarts"] == 0
    expect(run(PLAYBOOK, retired), "homeserver", changed=0, note="run after the Mac retired")


@pytest.mark.parametrize(
    "nftables",
    [
        pytest.param({"enabled": True, "active": True}, id="enabled"),
        pytest.param({"enabled": False, "active": True}, id="running"),
    ],
)
def test_tailscale_guard_refuses_debians_nftables_service(tmp_path, nftables):
    """An enabled nftables.service would flush the guard at boot, and starting the guard while one runs would stop it,
    which flushes every table: the run stops before writing the guard."""
    extra = tailscale_vars(tmp_path)
    change(Path(extra["fake_tailscale_state"]), lambda state: state["units"].update({"nftables.service": nftables}))
    rc, _, out = run(PLAYBOOK, extra)
    assert rc != 0 and "flush ruleset" in out, out[-3000:]
    assert not Path(extra["proxmox_tailscale_guard_file"]).exists()


@pytest.mark.parametrize("tun", ["userspace-networking", "tailscale1"])
def test_tailscale_role_refuses_a_tailscaled_the_guard_cannot_see(tmp_path, tun):
    """tailscaled started with --tun naming another interface would forward past the guard, and with userspace
    networking connects from the node itself: the run stops before the node logs in, naming the interface, and so
    does a dry run once tailscaled is running."""
    extra = tailscale_vars(tmp_path)
    path = Path(extra["fake_tailscale_state"])
    change(path, lambda state: state.update(tun=tun))
    for check in (False, True):
        rc, _, out = run(PLAYBOOK, extra, check=check)
        assert rc != 0 and "without the interface tailscale0" in out, out[-3000:]
    assert not any(call[:2] == ["tailscale", "up"] for call in read(path)["calls"]), "the node logged in"


def test_tailscale_settings_take_flag_names():
    """The repo's settings are tailscale set flags, which the fake knows, so a typo fails the tests."""
    settings = yaml.safe_load((HERE.parents[1] / "group_vars" / "proxmox" / "tailscale.yml").read_text())
    unknown = set(settings["proxmox_tailscale_settings"]) - fake_tailscale.SET_FLAGS
    assert unknown == set(), json.dumps(sorted(unknown))
