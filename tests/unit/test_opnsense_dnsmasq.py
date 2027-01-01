"""Unit tests for roles/opnsense's module_utils/opnsense_dnsmasq.py: what the DHCP stage writes, adds, corrects and
deletes, what it refuses before writing, a run without the takeover's switch among them, and how it reads ISC's DHCP
from a configuration file, all without a router. Then three decisions of the stage's modules, in process: what a
resumed takeover finds changed since the run it resumes (library/opnsense_dhcp.py's not_as_t4_left_it), what the record
of a cut-off run's restarts names (read_restarts), and ISC's status once the router has rebooted after a restore
(library/opnsense_plugins.py's after_reboot). The integration tests (tests/integration/test_opnsense.py) run the stage
against fake_opnsense.py.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

ROLE = Path(__file__).resolve().parents[2] / "roles" / "opnsense"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
import fake_opnsense  # noqa: E402

spec = importlib.util.spec_from_file_location("opnsense_dnsmasq", ROLE / "module_utils" / "opnsense_dnsmasq.py")
dnsmasq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dnsmasq)


def mac(number):
    """A locally administered MAC, built here because gitleaks flags a MAC written out in any tracked file."""
    return ":".join(["02", "00", "00", "00", "00", f"{number:02x}"])


DHCP = {
    "interface": "lan",
    "range_start": "192.0.2.100",
    "range_end": "192.0.2.199",
    "domain": "LAN.internal.",
    "lease_time": 86400,
    "host_lease_time": 604800,
    "hosts": [
        {"name": "homeserver-cp-1", "mac": mac(1).upper(), "address": "192.0.2.30", "description": "the control plane"},
        {"name": "homeassistant", "mac": mac(3), "address": "", "description": ""},
    ],
}
GOAL = dnsmasq.wanted(DHCP, "homeserver")


def row(uuid, entry):
    return {"uuid": uuid} | entry


def test_the_wanted_objects_are_marked_and_spelt_as_the_model_wants():
    assert GOAL["settings"]["port"] == "53053" and GOAL["settings"]["dhcp.domain"] == "lan.internal"
    assert GOAL["range"] == {
        "interface": "lan",
        "start_addr": "192.0.2.100",
        "end_addr": "192.0.2.199",
        "lease_time": "86400",
        "domain_type": "interface",
        "domain": "lan.internal",
        "description": "homeserver: the LAN's pool",
    }
    assert GOAL["hosts"][0] == {
        "host": "homeserver-cp-1",
        "domain": "lan.internal",
        "ip": "192.0.2.30",
        "hwaddr": mac(1),
        "lease_time": "604800",
        "descr": "homeserver: the control plane",
    }
    assert GOAL["hosts"][1]["descr"] == "homeserver: homeassistant" and GOAL["hosts"][1]["ip"] == ""
    assert [(f["domain"], f["server"], f["port"]) for f in GOAL["forwards"]] == [
        ("lan.internal", "127.0.0.1", "53053"),
        ("2.0.192.in-addr.arpa", "127.0.0.1", "53053"),
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"range_end": "198.51.100.10"}, "spans more than one /24"),
        ({"range_end": "192.0.2.100"}, "starts at or after its end"),
        ({"range_start": "nope"}, "must be two IPv4 addresses"),
        ({"domain": " "}, "needs a domain and an interface"),
        ({"hosts": [{"name": "a", "mac": mac(1)}, {"name": "b", "mac": mac(1)}]}, "b and a have the same MAC"),
        ({"hosts": [{"name": "a", "mac": mac(1), "address": "192.0.2.300"}]}, "is no IPv4 address, for a"),
        ({"hosts": [{"name": "", "mac": mac(1)}]}, "needs a name and a MAC"),
    ],
)
def test_wanted_refuses_what_cannot_be_served(change, message):
    with pytest.raises(dnsmasq.DHCPError, match=message):
        dnsmasq.wanted(DHCP | change, "homeserver")


def test_settings_are_flattened_and_nested_back_and_the_interface_compares_as_a_set():
    answer = {
        "enable": "1",
        "interface": {"lan": {"value": "LAN", "selected": 1}, "opt1": {"value": "IOT", "selected": 1}},
        "dhcp": {"domain": "lan.internal", "%domain": "home.arpa"},
        "%port": "ignored",
    }
    flat = dnsmasq.flatten(answer)
    assert flat == {"enable": "1", "interface": "lan,opt1", "dhcp.domain": "lan.internal"}
    assert dnsmasq.nest({"dhcp.domain": "x", "port": "1"}) == {"dhcp": {"domain": "x"}, "port": "1"}
    assert dnsmasq.setting_changes({"interface": "opt1,lan"}, {"interface": "lan,opt1"}, None) == {}
    assert dnsmasq.setting_changes({"enable": "0"}, {}, "1") == {"enable": ("0", "1")}


def test_only_the_roles_own_hosts_are_added_corrected_and_deleted():
    corrected = GOAL["hosts"][0] | {"ip": "192.0.2.29"}
    rows = [
        row("a", corrected),
        row("b", GOAL["hosts"][0] | {"host": "gone", "descr": "homeserver: gone"}),
        row("c", {"host": "printer", "hwaddr": mac(20), "ip": "192.0.2.60", "descr": "the printer"}),
    ]
    add, update, delete = dnsmasq.plan_hosts(rows, GOAL["hosts"], "homeserver")
    assert add == [GOAL["hosts"][1]]
    assert [(uuid, after["ip"]) for uuid, _, after in update] == [("a", "192.0.2.30")]
    assert [uuid for uuid, _ in delete] == ["b"]


def test_a_host_the_router_made_that_shares_a_name_mac_or_address_clashes():
    rows = [
        row("a", {"host": "old", "hwaddr": mac(1).upper(), "ip": "", "descr": ""}),
        row("b", {"host": "Homeassistant", "hwaddr": mac(9), "ip": "", "descr": "by hand"}),
        row("c", {"host": "nas", "hwaddr": mac(8), "ip": "192.0.2.30,192.0.2.31", "descr": ""}),
        row("d", {"host": "printer", "hwaddr": mac(20), "ip": "192.0.2.60", "descr": ""}),
        row("e", GOAL["hosts"][0]),
    ]
    found = {uuid: why for uuid, _, why in dnsmasq.clashing_hosts(rows, GOAL["hosts"], "homeserver")}
    assert found == {
        "a": ["the MAC of homeserver-cp-1"],
        "b": ["the name of homeassistant"],
        "c": ["the address of homeserver-cp-1"],
    }
    problems = dnsmasq.conflicts(rows, [], [], GOAL, "homeserver")
    assert len(problems) == 3 and "outside the takeover" in problems[0]
    assert dnsmasq.conflicts(rows, [], [], GOAL, "homeserver", replace=True) == []


def test_a_range_or_forward_the_router_made_for_the_lan_is_refused():
    ranges = [
        row("r", {"interface": "lan", "start_addr": "192.0.2.10", "end_addr": "192.0.2.19", "description": ""}),
        row("s", {"interface": "opt1", "start_addr": "198.51.100.10", "end_addr": "198.51.100.19"}),
    ]
    forwards = [
        row("f", {"type": "forward", "domain": "LAN.internal.", "server": "192.0.2.53", "description": "old"}),
        row("g", {"type": "forward", "domain": "example.org", "server": "192.0.2.53", "description": ""}),
    ]
    problems = dnsmasq.conflicts([], ranges, forwards, GOAL, "homeserver")
    assert len(problems) == 2
    assert "Dnsmasq already has a range on lan, 192.0.2.10-192.0.2.19 on lan (no description)" in problems[0]
    assert "Unbound already forwards LAN.internal. to 192.0.2.53 (old)" in problems[1]


def test_the_role_keeps_one_range_and_its_two_forwards():
    mine = row("r", GOAL["range"] | {"start_addr": "192.0.2.110"})
    old = row("o", GOAL["range"] | {"interface": "opt1"})
    add, update, delete = dnsmasq.plan_ranges([mine, old], GOAL["range"], "homeserver")
    assert add == [] and [u for u, _, _ in update] == ["r"] and [u for u, _ in delete] == ["o"]
    dot = row("d", GOAL["forwards"][0] | {"type": "dot"})
    add, update, delete = dnsmasq.plan_forwards([dot], GOAL["forwards"], "homeserver")
    assert add == GOAL["forwards"] and update == [] and delete == []


def test_isc_is_read_from_the_configuration_the_router_runs():
    state = fake_opnsense.initial_state()
    assert dnsmasq.isc(fake_opnsense.running(state)["content"]) == {
        "serves": {},
        "kea": False,
        "plugins": ["os-isc-dhcp"],
    }
    fake_opnsense.isc_serves(state)
    state["kea"] = True
    fake_opnsense.save_revision(state, "Kea on")
    got = dnsmasq.isc(fake_opnsense.running(state)["content"])
    assert got["serves"] == {"lan": ("192.0.2.100", "192.0.2.199")} and got["kea"]
    with pytest.raises(dnsmasq.DHCPError, match="does not parse"):
        dnsmasq.isc("<opnsense>")


def test_a_snapshot_ignores_uuids_and_order_but_no_field():
    """A put-back compares the router with the snapshot taken before the run: an object added back has a new uuid and
    comes last, which is no difference, but any field changed, a host's aliases or comments too, is one."""
    host = fake_opnsense.DNSMASQ_HOST | {"uuid": "h0", "host": "pve", "cnames": "proxmox", "descr": "by hand"}
    other = fake_opnsense.DNSMASQ_HOST | {"uuid": "h1", "host": "printer", "descr": "the printer"}
    dot = fake_opnsense.DOT | {"uuid": "d0", "domain": "lan.internal"}
    settings = {"enable": "0", "port": "53053", "dhcp.domain": "lan.internal"}
    before = dnsmasq.snapshot(settings, [host, other], [], [dot])
    moved = dnsmasq.snapshot(dict(settings), [other, host | {"uuid": "h9"}], [], [dot])
    assert dnsmasq.differences(before, moved) == []
    changed = dnsmasq.snapshot(settings | {"enable": "1"}, [other, host | {"cnames": ""}], [], [])
    assert dnsmasq.differences(before, changed) == [
        "Dnsmasq's general settings differ from before the run",
        "Dnsmasq's hosts differ from before the run",
        "Unbound's forwards differ from before the run",
    ]
    rng = fake_opnsense.DNSMASQ_RANGE | {"uuid": "r0", "interface": "lan"}
    assert dnsmasq.differences(before, dnsmasq.snapshot(settings, [host, other], [rng], [dot])) == [
        "Dnsmasq's ranges differ from before the run"
    ]


def test_the_takeover_is_refused_when_it_would_leave_a_client_without_dhcp_or_with_two_answers():
    state = {"serves": {"lan": ("192.0.2.100", "192.0.2.199"), "opt1": ("198.51.100.10", "198.51.100.20")}}
    state["kea"] = True
    leases = [
        {"address": "192.0.2.30", "mac": mac(7), "hostname": "a phone"},
        {"address": "192.0.2.30", "mac": mac(1).upper(), "hostname": "talos"},
    ]
    problems = dnsmasq.takeover_refusals(state, GOAL, DHCP, leases)
    assert len(problems) == 3
    assert problems[0].startswith("ISC's DHCP serves opt1 too, not only lan")
    assert problems[1].startswith("Kea's DHCPv4 is on")
    assert (
        f"ISC has leased 192.0.2.30, which the takeover reserves for homeserver-cp-1, to another device ({mac(7)}"
        in (problems[2])
    )
    other = {"serves": {"lan": ("192.0.2.50", "192.0.2.150")}, "kea": False}
    (problem,) = dnsmasq.takeover_refusals(other, GOAL, DHCP, [])
    assert "ISC's range on lan is 192.0.2.50-192.0.2.150, but router_dhcp_range" in problem
    alone = {"serves": {"opt1": ("198.51.100.10", "198.51.100.20")}, "kea": False}
    (problem,) = dnsmasq.takeover_refusals(alone, GOAL, DHCP, [])
    assert problem.startswith("ISC's DHCP serves opt1, not lan: the takeover would leave it without DHCP")


@pytest.mark.parametrize(
    ("serves", "said", "way", "keep"),
    [
        pytest.param(
            ["lan"],
            "ISC's DHCP serves lan: os-isc-dhcp is installed and its configuration enables it there, so Dnsmasq cannot "
            "serve the LAN beside it.",
            "The first run takes it over: just deploy router -e opnsense_dhcp_takeover=true",
            "To keep ISC's",
            id="lan",
        ),
        pytest.param(
            [],
            "os-isc-dhcp, the plugin of ISC's DHCP, is installed, though its configuration enables it on no interface. "
            "Dnsmasq takes the LAN's DHCP only through the takeover, which removes the plugin",
            "The first run takes it over: just deploy router -e opnsense_dhcp_takeover=true",
            "To leave the router's DHCP as it is",
            id="nowhere",
        ),
        pytest.param(
            ["opt1"],
            "os-isc-dhcp, the plugin of ISC's DHCP, is installed, though its configuration enables it on opt1, not "
            "lan.",
            "The takeover refuses too: removing the plugin would leave opt1 without DHCP",
            "To leave the router's DHCP as it is",
            id="opt1",
        ),
        pytest.param(
            ["lan", "opt1"],
            "ISC's DHCP serves lan and opt1: os-isc-dhcp is installed and its configuration enables it there",
            "The takeover refuses too: removing the plugin would leave opt1 without DHCP",
            "To keep ISC's",
            id="lan-and-opt1",
        ),
    ],
)
def test_a_run_without_the_switch_names_only_a_way_on_that_runs(serves, said, way, keep):
    """The fourth review's #3: os-isc-dhcp installed and ISC enabled on another interface, with or without the LAN. The
    run without the switch refused, and named the takeover, which refuses too, since the role serves one interface
    only. It names the takeover only where it runs, and otherwise only deleting router_dhcp_range."""
    state = {"serves": {name: ("192.0.2.100", "192.0.2.199") for name in serves}, "kea": False}
    message = dnsmasq.without_takeover(state, "lan")
    assert message.startswith(said) and "The DHCP was left as it is." in message and way in message, message
    assert message.endswith(
        f"{keep}, delete router_dhcp_range, truenas_mac and proxmox_mac from group_vars/all/local.yml."
    )
    assert ("opnsense_dhcp_takeover=true" in message) is ("opt1" not in serves), message


# ------------------------------------------------------------------------------------- the stage's modules ---
def load(name, path):
    module_spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[name] = module
    module_spec.loader.exec_module(module)
    return module


# The modules import their helpers as ansible.module_utils.*, as Ansible ships them.
for _helper in ("opnsense_api", "opnsense_record", "opnsense_dnsmasq"):
    load(f"ansible.module_utils.{_helper}", ROLE / "module_utils" / f"{_helper}.py")
dhcp_module = load("opnsense_dhcp", ROLE / "library" / "opnsense_dhcp.py")
plugins = load("opnsense_plugins", ROLE / "library" / "opnsense_plugins.py")

RUNS = {"Dnsmasq": True, "Unbound": True}
ON = {"enable": "1"}


def took_over(*serves):
    """A takeover's record, its T0 saying where ISC's configuration enabled it."""
    return {"phase": "serving", "before": {"isc": {"installed": True, "serves": list(serves)}}}


@pytest.mark.parametrize(
    ("isc_now", "current", "runs", "record", "found"),
    [
        pytest.param("stopped", ON, RUNS, took_over("lan"), [], id="as-left-serving"),
        pytest.param("disabled", ON, RUNS, took_over(), [], id="as-left-idle"),
        pytest.param("stopped", ON, RUNS, {"phase": "serving"}, [], id="no-t0-counts-enabled"),
        pytest.param(
            "stopped",
            ON,
            RUNS,
            took_over(),
            [
                "ISC's configuration enables it on an interface, which it did not when the takeover began (its status "
                "reads stopped, where that run left it disabled)"
            ],
            id="enabled-since",
        ),
        pytest.param(
            "disabled",
            ON,
            RUNS,
            took_over("lan"),
            [
                "ISC's configuration enables it on no interface, which it did when the takeover began (its status "
                "reads disabled, where that run left it stopped)"
            ],
            id="disabled-since",
        ),
        pytest.param(
            "running",
            ON,
            {"Dnsmasq": False, "Unbound": True},
            took_over("lan"),
            ["ISC's DHCP is running", "Dnsmasq does not run"],
            id="booted",
        ),
        pytest.param(
            "unknown",
            {"enable": "0"},
            {"Dnsmasq": True, "Unbound": False},
            took_over("lan"),
            [
                "ISC's status reads unknown, where that run left it stopped",
                "Dnsmasq does not run",
                "Unbound does not run",
            ],
            id="others",
        ),
    ],
)
def test_a_resumed_takeover_finds_what_changed_since_the_run_it_resumes(isc_now, current, runs, record, found):
    """The fourth review's #5: after a failed removal, ISC's configuration changed on the router, ISC not started: an
    idle ISC's enabled on the LAN, or a serving one's enabled nowhere. Its status then reads stopped where the run
    left it disabled, or the other way round. The refusal said "ISC's DHCP stopped, but now ISC's DHCP is stopped"; it
    says what changed. S2's reboot, ISC running and Dnsmasq not, is found too."""
    assert dhcp_module.not_as_t4_left_it(isc_now, current, runs, record) == found


BOTH, FOREIGN = ["Dnsmasq", "Unbound"], "is not one the role wrote"


class Module:
    """What the modules ask of AnsibleModule here: its warnings and its parameters."""

    def __init__(self, **params):
        self.params, self.warnings = params, []

    def warn(self, text):
        self.warnings.append(text)


@pytest.mark.parametrize(
    ("content", "names", "warned"),
    [
        pytest.param(None, [], "", id="none"),
        pytest.param('{"restart": ["Unbound", "Dnsmasq"], "phase": "writing"}', BOTH, "", id="both"),
        pytest.param('{"restart": ["Unbound"], "phase": "writing"}', ["Unbound"], "", id="unbound"),
        pytest.param("", BOTH, "cannot be read", id="empty"),
        pytest.param('{"restart": [{}], "phase": "writing"}', BOTH, FOREIGN, id="unhashable"),
        pytest.param('{"restart": ["Dnsmasq"], "phase": "removed"}', BOTH, FOREIGN, id="phase"),
        pytest.param('{"restart": ["Kea"], "phase": "writing"}', BOTH, FOREIGN, id="kea"),
        pytest.param('["Dnsmasq"]', BOTH, FOREIGN, id="a-list"),
    ],
)
def test_a_restart_record_the_run_cannot_read_names_both_services(tmp_path, content, names, warned):
    """The fourth review's #6: restart.json empty (a write cut short by a power loss, before the record was synced
    ahead of its rename), holding what the role never writes, or one that crashed the module ("unhashable type:
    'dict'") stopped every run, naming no way on or with Python's error. It counts as naming both services, with a
    warning: a needless restart costs seconds, a missed one leaves a service running what is not saved."""
    path = tmp_path / "restart.json"
    if content is not None:
        path.write_text(content)
    module = Module()
    assert dhcp_module.read_restarts(module, str(path)) == names
    assert len(module.warnings) == bool(warned) and all(warned in w for w in module.warnings), module.warnings
    assert dhcp_module.read_restarts(Module(), "") == []


class Rebooting:
    """The web UI's session as after_reboot polls it: each status read takes the next answer, the last one repeated;
    an exception is a router that does not answer while it is down. The clock moves only when the caller sleeps."""

    def __init__(self, *answers):
        self.answers, self.asked, self.now = list(answers), 0, 0.0

    def get(self, path):
        assert path == "/api/dhcpv4/service/status"
        answer = self.answers[min(self.asked, len(self.answers) - 1)]
        self.asked += 1
        if isinstance(answer, Exception):
            raise answer
        return {"status": answer}

    def sleep(self, seconds):
        self.now += seconds


DOWN = plugins.OPNsenseError("cannot connect to 192.0.2.1:443: refused")


@pytest.mark.parametrize(
    ("answers", "status", "asked"),
    [
        pytest.param(["stopped", DOWN, DOWN, "running"], "running", 4, id="up-again"),
        pytest.param(["stopped", DOWN, "stopped"], "stopped", 4, id="never-runs"),
        pytest.param([DOWN], "unread (cannot connect to 192.0.2.1:443: refused)", 4, id="never-answers"),
        pytest.param([None], "unknown", 4, id="no-status"),
    ],
)
def test_isc_is_waited_for_after_the_reboot_until_the_deadline(monkeypatch, answers, status, asked):
    """Once a restore onto a fresh install has installed os-isc-dhcp, ISC's start finds no chroot (as the lab router
    showed on 2026-12-29) and the router is rebooted. Until it goes down it still says stopped, and while it is down
    nothing answers: ISC's status is read every reboot_poll seconds until it runs or reboot_wait has passed, and the
    last answer, or why there was none, is what the restore says."""
    web = Rebooting(*answers)
    monkeypatch.setattr(plugins, "open_web", lambda module: web)
    module = Module(reboot_wait=60, reboot_poll=15)
    assert plugins.after_reboot(module, sleep=web.sleep, clock=lambda: web.now) == status
    assert web.asked == asked
