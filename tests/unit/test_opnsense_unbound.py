"""What roles/opnsense keeps among Unbound's host overrides (roles/opnsense/module_utils/opnsense_unbound.py): its own
records found by their mark, the plan of adds, corrections and deletions, and the records that would stop Unbound."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "test_opnsense_unbound_module", ROOT / "roles" / "opnsense" / "module_utils" / "opnsense_unbound.py"
)
unbound = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(unbound)

WILDCARD = {"hostname": "*", "domain": "homeserver.internal", "address": "192.0.2.40", "description": "the apps"}


def row(uuid, **given):
    """A search row as search_host_override lists it: raw values, the option's text beside them."""
    base = {"uuid": uuid, "enabled": "1", "hostname": "", "domain": "", "rr": "A", "%rr": "A (IPv4 address)"}
    base |= {"server": "", "addptr": "1", "description": "", "ttl": "", "isAlias": False}
    return base | given


def ours(uuid, **given):
    entry = unbound.record(WILDCARD, "homeserver") | given
    return row(uuid, **entry)


def test_a_record_is_marked_lower_case_and_typed_by_its_address():
    entry = unbound.record({**WILDCARD, "domain": "Homeserver.Internal."}, "homeserver")
    assert entry == {
        "enabled": "1",
        "hostname": "*",
        "domain": "homeserver.internal",
        "rr": "A",
        "server": "192.0.2.40",
        "addptr": "0",
        "description": "homeserver: the apps",
    }
    assert unbound.record({**WILDCARD, "address": "2001:db8::40"}, "homeserver")["rr"] == "AAAA"
    assert unbound.record({**WILDCARD, "description": ""}, "homeserver")["description"] == "homeserver:"


@pytest.mark.parametrize("given", [{"address": "traefik"}, {"address": ""}, {"hostname": ""}, {"domain": " "}])
def test_a_record_that_cannot_be_written_is_refused(given):
    with pytest.raises(unbound.UnboundError):
        unbound.record({**WILDCARD, **given}, "homeserver")


def test_only_the_marked_overrides_are_the_roles():
    assert unbound.owned(row("a", description="homeserver: x"), "homeserver")
    assert unbound.owned(row("a", description="homeserver:"), "homeserver")
    assert not unbound.owned(row("a", description="homeservers: x"), "homeserver")
    assert not unbound.owned(row("a", description="by hand, homeserver: x"), "homeserver")
    assert not unbound.owned(row("a", description="homeserver: x", isAlias=True), "homeserver")
    assert not unbound.owned(row("a", description=None), "homeserver")


def test_the_plan_adds_corrects_and_deletes_only_its_own():
    wanted = [unbound.record(WILDCARD, "homeserver")]
    by_hand = row("h", hostname="nas", domain="lan.example", server="192.0.2.20", description="by hand")
    assert unbound.plan([by_hand], wanted, "homeserver") == (wanted, [], [])
    assert unbound.plan([by_hand, ours("o")], wanted, "homeserver") == ([], [], [])

    drifted = ours("o", server="192.0.2.41")
    add, update, delete = unbound.plan([drifted], wanted, "homeserver")
    assert (add, delete) == ([], []) and update == [("o", unbound.fields(drifted), wanted[0])]

    # Another domain is another record: the old one goes.
    moved = [unbound.record({**WILDCARD, "domain": "apps.example"}, "homeserver")]
    add, update, delete = unbound.plan([ours("o")], moved, "homeserver")
    assert add == moved and update == [] and [uuid for uuid, _ in delete] == ["o"]

    # Nothing wanted: its own go, the rest stay. A duplicate of its own goes too.
    assert [u for u, _ in unbound.plan([by_hand, ours("o")], [], "homeserver")[2]] == ["o"]
    assert [u for u, _ in unbound.plan([ours("o"), ours("p")], wanted, "homeserver")[2]] == ["p"]


@pytest.mark.parametrize(
    ("rows", "domains", "found"),
    [
        ([], ["localdomain"], []),
        ([], ["homeserver.internal"], ["is the router's own domain or a DHCP domain"]),
        ([], ["HomeServer.Internal."], ["is the router's own domain or a DHCP domain"]),
        ([row("h", hostname="*", domain="homeserver.internal", server="192.0.2.9")], [], ["is inside homeserver"]),
        ([row("h", hostname="ha", domain="lab.homeserver.internal", description="HA")], [], ["(HA) is inside"]),
        ([row("h", hostname="ha", domain="homeserver.internal", enabled="0")], [], []),
        ([row("h", hostname="ha", domain="otherhomeserver.internal")], [], []),
        ([ours("o", server="192.0.2.41")], [], []),
    ],
)
def test_records_that_would_stop_unbound_are_found(rows, domains, found):
    problems = unbound.conflicts(rows, [unbound.record(WILDCARD, "homeserver")], "homeserver", domains)
    assert len(problems) == len(found) and all(text in p for text, p in zip(found, problems, strict=True)), problems


def test_a_record_wanted_twice_is_found():
    wanted = [unbound.record(WILDCARD, "homeserver")] * 2
    assert unbound.conflicts([], wanted, "homeserver", []) == ["*.homeserver.internal (A) is wanted twice."]


def test_a_record_is_said_with_its_address():
    assert unbound.name(unbound.record(WILDCARD, "homeserver")) == "*.homeserver.internal → 192.0.2.40"
