"""Unit tests for roles/opnsense's library/opnsense_source_nat.py: what the NAT stage decides from the router's source
NAT rules and outbound mode, without a router. The role's rule found by its description, two carrying it refused;
Manual and Disabled refused while the rule is on; the router's own enabled manual rules that Hybrid would start
loading, each described, and refused unless asked for; and the plan, what happens to the rule and the mode. Each rule
comes through fake_opnsense.py's export and the module's own reading of it. The integration tests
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
