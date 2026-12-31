"""Unit tests for roles/opnsense's library/opnsense_source_nat.py: what the NAT stage decides from the router's source
NAT rules and outbound mode, without a router. The role's rule found by its description, two carrying it refused;
Manual and Disabled refused while the rule is on; the router's own enabled manual rules that Hybrid would start
loading, each described, and refused unless asked for; the plan, what happens to the rule and the mode; and the states
of the rule's source: which they are (UDP, translated from its address and port, out its interface, which a floating
state names only by its route), why they are dropped, how they are read page by page and dropped by their ids, and the
interface's device, read from the configuration. Each rule comes through fake_opnsense.py's export and the module's own
reading of it, each state as fake_opnsense.py lists it, in the lab router's shape. The integration tests
(tests/integration/test_opnsense_nat.py) run the stage against fake_opnsense.py.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

ROLE = Path(__file__).resolve().parents[2] / "roles" / "opnsense"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
import fake_opnsense  # noqa: E402


def load(name, path):
    module_spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[name] = module
    module_spec.loader.exec_module(module)
    return module


# The module imports its helpers as ansible.module_utils.*, as Ansible ships them.
for _helper in ("opnsense_api", "opnsense_record"):
    load(f"ansible.module_utils.{_helper}", ROLE / "module_utils" / f"{_helper}.py")
nat = load("opnsense_source_nat", ROLE / "library" / "opnsense_source_nat.py")

MARKER = nat.marker("homeserver")
WANT = nat.wanted("192.0.2.10", 41641, "wan", "homeserver")


def exported(*rules):
    """The rules as the module reads them: the router's CSV export, each a dict of its columns, the uuid under @uuid."""
    return nat.rules(fake_opnsense.snat_csv([fake_opnsense.snat_rule(**rule) for rule in rules]))


def test_the_roles_rule_is_found_by_its_description_and_two_are_refused():
    # Only the description itself counts: not a rule without one, nor one that begins with it.
    found = exported(
        {"source_net": "192.0.2.50", "description": "made by hand"},
        WANT,
        {"source_net": "192.0.2.52", "description": ""},
        {"source_net": "192.0.2.53", "description": MARKER + " (old)"},
    )
    mine, refused = nat.own_rule(found, MARKER)
    assert refused == "" and mine is found[1] and mine["source_net"] == "192.0.2.10"
    assert nat.own_rule(found[:1], MARKER) == (None, "")
    assert nat.own_rule([], MARKER) == (None, "")

    found = exported(WANT, WANT | {"source_net": "192.0.2.11"}, {"description": "made by hand"})
    mine, refused = nat.own_rule(found, MARKER)
    uuids = f"{found[0]['@uuid']}, {found[1]['@uuid']}"
    said = (
        f"2 source NAT rules carry the role's description, {MARKER!r} ({uuids}), so the role cannot tell which is its "
    )
    assert mine is None and refused.startswith(said + "own, and nothing was written to the router."), refused
    assert refused.endswith("(just deploy router -e opnsense_restore=<backup>); the role never deletes a rule itself.")


@pytest.mark.parametrize(
    ("mode", "named"), [("automatic", ""), ("hybrid", ""), ("advanced", "Manual"), ("disabled", "Disabled")]
)
def test_manual_or_disabled_outbound_nat_is_refused_while_the_rule_is_on(mode, named):
    refused = nat.mode_refusal(mode, enabled=True)
    if named:
        assert refused.startswith(f"The router's outbound NAT is in {named} mode, which someone chose"), refused
        assert "Nothing was written to the router." in refused and "opnsense_tailscale_direct: false" in refused
    else:
        assert refused == ""
    # Turned off, the rule is turned off in whatever mode someone chose.
    assert nat.mode_refusal(mode, enabled=False) == ""


def test_hybrid_would_load_every_enabled_manual_rule_but_the_roles_each_described():
    """Automatic loads no manual rule and Hybrid every enabled one, so each the router holds is named, by description,
    interface, source and translation, whatever it translates to; a rule turned off stays off in Hybrid."""
    found = exported(
        WANT,
        {"interface": "wan", "source_net": "192.0.2.50", "description": "made by hand"},
        {"interface": "wan", "source_net": "192.0.2.51", "enabled": "0", "description": "turned off by hand"},
        {"interface": "wan", "source_net": "192.0.2.0/24", "nonat": "1", "description": "no NAT for the LAN"},
        {"interface": "wan", "source_net": "192.0.2.0/24", "source_not": "1", "target": "192.0.2.99"},
        {"interface": "", "source_net": "", "source_port": "500", "target": "192.0.2.98", "target_port": "600"},
    )
    others = nat.loaded_beside(found, MARKER, "automatic", enabled=True)
    assert others == [
        '"made by hand" (on wan, from 192.0.2.50, to the interface\'s address)',
        '"no NAT for the LAN" (on wan, from 192.0.2.0/24, no NAT)',
        "a rule without a description (on wan, from not 192.0.2.0/24, to 192.0.2.99)",
        "a rule without a description (on no interface, from any port 500, to 192.0.2.98 port 600)",
    ], others
    # Hybrid already loads them, and a rule turned off sets no mode: nothing is named.
    assert nat.loaded_beside(found, MARKER, "hybrid", enabled=True) == []
    assert nat.loaded_beside(found, MARKER, "automatic", enabled=False) == []


def test_the_rules_hybrid_would_load_are_refused_unless_asked_for():
    one = ['"made by hand" (on wan, from 192.0.2.50, to the interface\'s address)']
    refused = nat.others_refusal(one, load_manual=False)
    assert f"1 rule the router holds would start translating too: {one[0]}. Nothing was written" in refused, refused
    assert "run again with -e opnsense_nat_load_manual_rules=true" in refused, refused
    # Every way out is a run of the role's: it changes no rule it did not make, and nobody changes the router by hand.
    assert "the role changes no rule it did not make" in refused and "(Firewall: NAT" not in refused, refused
    two = [*one, '"no NAT for the LAN" (on wan, from 192.0.2.0/24, no NAT)']
    assert f"2 rules the router holds would start translating too: {one[0]}; {two[1]}." in nat.others_refusal(
        two, False
    )
    assert nat.others_refusal(two, load_manual=True) == ""
    assert nat.others_refusal([], load_manual=False) == ""


@pytest.mark.parametrize(
    ("mine", "mode", "enabled", "action", "differ", "mode_wanted"),
    [
        (None, "automatic", True, "added", [], "hybrid"),
        (WANT, "hybrid", True, "unchanged", [], "hybrid"),
        (WANT | {"enabled": "0"}, "hybrid", True, "enabled", ["enabled: 0 → 1"], "hybrid"),
        (
            WANT | {"source_port": "41642", "endpoint-independent": "0"},
            "hybrid",
            True,
            "corrected",
            ["source_port: 41642 → 41641", "endpoint-independent: 0 → 1"],
            "hybrid",
        ),
        (None, "automatic", False, "absent", [], "automatic"),
        (WANT, "hybrid", False, "disabled", [], "hybrid"),
        (WANT, "automatic", False, "disabled", [], "automatic"),
        (WANT | {"enabled": "0"}, "hybrid", False, "unchanged", [], "hybrid"),
    ],
    ids=["added", "kept", "turned-on", "set-back", "off-absent", "turned-off", "turned-off-automatic", "off-already"],
)
def test_the_plan_from_the_rule_and_the_mode(mine, mode, enabled, action, differ, mode_wanted):
    """Added, kept, turned on again or set back field by field while on, from Automatic to Hybrid; turned off, never
    deleted, the mode left as it is, while off."""
    mine = exported(mine)[0] if mine is not None else None
    got, set_back, wanted_mode, after = nat.plan(mine, mode, WANT, enabled)
    assert (got, set_back, wanted_mode) == (action, differ, mode_wanted)
    if action == "disabled":
        assert after == mine | {"enabled": "0"}
    elif enabled:
        assert {field: after[field] for field in nat.KEPT} == {field: WANT[field] for field in nat.KEPT}
        assert after.get("@uuid") == (mine or {}).get("@uuid")


HOST = "192.0.2.10"
INSIDE = f"{HOST}:41641"
WAN = f"{fake_opnsense.WAN_GATEWAY}@vtnet1"


def outbound(inside, outside_port, peer, route=WAN, **more):
    """An outbound UDP state translated from `inside` to the WAN's address and `outside_port`."""
    outside = f"{fake_opnsense.WAN_ADDRESS}:{outside_port}"
    return fake_opnsense.pf_state("udp", "out", inside, outside, peer, route=route, **more)


def test_the_states_of_the_rules_source_are_its_udp_states_translated_out_its_interface():
    """Floating, as OPNsense keeps states by default (iface "all"), a state names its interface only by the route its
    rule gives it, the firewall's own outbound rule's route-to <gateway>@<device> (the lab router's); bound, by its
    own. One that names none is set apart, never dropped; nothing else of the source's is touched."""
    mine = [
        outbound(INSIDE, 40001, "198.51.100.1:3478"),
        outbound(INSIDE, 40002, "198.51.100.2:41641", route="", iface="vtnet1"),
    ]
    floating = outbound(INSIDE, 40003, "198.51.100.3:41641", route="")
    others = [
        # The LAN's side of the same connection, which no translation holds.
        fake_opnsense.pf_state("udp", "in", INSIDE, "", "198.51.100.1:3478"),
        # The node's DERP and control connections, TCP: the owner's remote access.
        fake_opnsense.pf_state("tcp", "out", f"{HOST}:51000", f"{fake_opnsense.WAN_ADDRESS}:40004", "198.51.100.4:443"),
        # Another node's tailnet port, and another port of this node.
        outbound("192.0.2.11:41641", 40005, "198.51.100.1:3478"),
        outbound(f"{HOST}:41642", 40006, "198.51.100.1:3478"),
        # Out another interface, and not translated at all.
        outbound(INSIDE, 40007, "198.51.100.5:41641", route="192.0.2.199@wg0"),
        fake_opnsense.pf_state("udp", "out", INSIDE, "", "198.51.100.6:41641", nat=False, route=WAN),
    ]
    found, unplaced = nat.of_rule([*mine, floating, *others], HOST, "41641", "vtnet1")
    assert found == mine and unplaced == [floating]
    assert nat.outside([*mine, outbound(INSIDE, 40001, "198.51.100.9:3478")]) == ["40001", "40002"]
    # No device known for the interface: no state is the rule's.
    assert nat.of_rule(mine, HOST, "41641", "") == ([], [])


@pytest.mark.parametrize(
    ("ports", "change", "kept", "why"),
    [
        ([], True, False, ""),
        (["40001"], True, False, "change"),
        (["40001", "40002"], True, False, "change"),
        (["40001", "40002", "40003"], False, True, "before"),
        (["40001", "40001"], False, True, ""),
        (["40001"], False, True, ""),
        (["40001", "40002"], False, False, ""),
    ],
    ids=["none", "change", "change-many", "before", "one-port", "one-state", "off"],
)
def test_why_the_states_are_dropped(ports, change, kept, why):
    """Every one after a change to the rule or the mode, which each holds the mapping from before; with the rule kept as
    it is, every one when they map to more than one outside port, which Endpoint Independent never makes."""
    states = [outbound(INSIDE, port, f"198.51.100.{i}:3478") for i, port in enumerate(ports, 1)]
    assert nat.stale(states, change, kept) == why


class Router:
    """The state table's two endpoints, as fake_opnsense.py answers them, in process."""

    def __init__(self, states):
        self.states, self.posted = list(states), []

    def post(self, path, body=None):
        self.posted.append((path, body))
        if path == nat.STATES:
            found = [s for s in self.states if fake_opnsense.state_matches(s, body["searchPhrase"])]
            rows = found[(body["current"] - 1) * body["rowCount"] :][: body["rowCount"]]
            return {"rows": rows, "rowCount": len(rows), "total": len(found), "current": body["current"]}
        wanted = path[len(nat.DROP) :]
        kept = [s for s in self.states if s["id"] != wanted]
        killed, self.states = len(self.states) - len(kept), kept
        return {"result": f"killed {killed} states\n\n\n"}


def test_the_states_are_read_page_by_page_and_dropped_by_their_ids(monkeypatch):
    monkeypatch.setattr(nat, "PAGE", 2)
    states = [outbound(INSIDE, 40000 + i, f"198.51.100.{i}:3478") for i in range(5)]
    router = Router([*states, outbound("192.0.2.11:41641", 40009, "198.51.100.1:3478")])
    assert nat.read_states(router, HOST, "41641") == states
    assert [body["current"] for path, body in router.posted] == [1, 2, 3]
    assert {body["searchPhrase"] for path, body in router.posted} == {INSIDE}

    # One already gone counts none: the router says it killed 0.
    gone = outbound(INSIDE, 40008, "198.51.100.8:3478")
    assert nat.drop_states(router, [*states[:2], gone]) == 2
    assert router.posted[-1] == (nat.DROP + gone["id"], None) and states[0] not in router.states

    # The id goes into the path: anything but the router's own "<id>/<creatorid>" is refused before it is sent.
    sent = len(router.posted)
    with pytest.raises(nat.OPNsenseError, match="not a state's id"):
        nat.drop_states(router, [states[2] | {"id": "../../core/system/reboot"}])
    assert len(router.posted) == sent


def test_an_answer_that_names_no_drop_fails():
    class Odd(Router):
        def post(self, path, body=None):
            return {"result": "pfctl: Operation not permitted"}

    with pytest.raises(nat.OPNsenseError, match="did not drop the state"):
        nat.drop_states(Odd([]), [outbound(INSIDE, 40001, "198.51.100.1:3478")])


def test_the_interfaces_device_comes_from_the_configuration():
    content = fake_opnsense.config("router", "1.00", "a revision").encode()
    assert nat.device_of(content, "wan") == fake_opnsense.DEVICES["wan"] == "vtnet1"
    assert nat.device_of(content, "opt9") == ""
    with pytest.raises(nat.OPNsenseError, match="cannot be read"):
        nat.device_of(b"<opnsense", "wan")
