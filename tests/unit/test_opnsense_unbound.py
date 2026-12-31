"""What roles/opnsense keeps among Unbound's host overrides (roles/opnsense/module_utils/opnsense_unbound.py): its own
records found by their mark, the plan of adds, corrections and deletions, and the records that would stop Unbound. And
two decisions of the module itself (library/opnsense_unbound_hosts.py), in process: the domains it reads from the
router's newest revision, and whether the record of an earlier run owes Unbound a restart."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles" / "opnsense"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


unbound = load("test_opnsense_unbound_module", ROLE / "module_utils" / "opnsense_unbound.py")
# The module imports its helpers as ansible.module_utils.*, as Ansible ships them.
for _helper in ("opnsense_api", "opnsense_record", "opnsense_unbound"):
    load(f"ansible.module_utils.{_helper}", ROLE / "module_utils" / f"{_helper}.py")
hosts = load("opnsense_unbound_hosts", ROLE / "library" / "opnsense_unbound_hosts.py")

WILDCARD = {"hostname": "*", "domain": "homeserver.internal", "address": "192.0.2.40", "description": "the apps"}


def row(uuid, **given):
    """A search row as search_host_override lists it: raw values, the option's text beside them."""
    base = {"uuid": uuid, "enabled": "1", "hostname": "", "domain": "", "rr": "A", "%rr": "A (IPv4 address)"}
    base |= {"server": "", "addptr": "1", "description": "", "ttl": "", "isAlias": False}
    return base | given


def alias(domain, enabled="1"):
    """An alias as search_host_override lists it under its override's _children: no hostname takes the override's."""
    return {"uuid": "a", "enabled": enabled, "hostname": "", "domain": domain, "description": "", "isAlias": True}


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

    # Another domain is the same override corrected, which keeps any alias bound to it.
    moved = [unbound.record({**WILDCARD, "domain": "apps.example"}, "homeserver")]
    add, update, delete = unbound.plan([ours("o")], moved, "homeserver")
    assert add == [] and delete == [] and update == [("o", unbound.fields(ours("o")), moved[0])]
    # Another name, or another type, is another record: the old one goes.
    named = [unbound.record({**WILDCARD, "hostname": "apps"}, "homeserver")]
    add, update, delete = unbound.plan([ours("o")], named, "homeserver")
    assert add == named and update == [] and [uuid for uuid, _ in delete] == ["o"]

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
        ([row("h", hostname="nas", domain="lan.example", _children=[alias("homeserver.internal")])], [], ["alias"]),
        ([row("h", hostname="nas", domain="homeserver.internal", enabled="0", _children=[alias("")])], [], []),
        ([row("h", hostname="nas", domain="lan.example", _children=[alias("homeserver.internal", "0")])], [], []),
        ([row("h", hostname="nas", domain="lan.example", _children=[alias("")])], [], []),
        ([ours("o", _children=[alias("")])], [], ["alias *.homeserver.internal"]),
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


def test_a_correction_says_every_field_that_changes():
    entry = unbound.record(WILDCARD, "homeserver")
    before = entry | {"addptr": "1", "description": ""}
    assert unbound.change(before, entry) == (
        "*.homeserver.internal → 192.0.2.40 (addptr 1 → 0, description (empty) → homeserver: the apps)"
    )
    assert unbound.line(before) == "*.homeserver.internal → 192.0.2.40 (A, enabled, PTR) "
    disabled = unbound.line(entry | {"enabled": "0"})
    assert disabled == "*.homeserver.internal → 192.0.2.40 (A, disabled) homeserver: the apps"


def test_a_record_carrying_aliases_is_not_deleted():
    """del_host_override deletes the aliases bound to the override with it, so a record of the role's own that holds
    any is not deleted."""
    bound = ours("o", _children=[alias("") | {"hostname": "files"}])
    _, _, delete = unbound.plan([bound], [], "homeserver")
    (problem,) = unbound.bound_aliases([bound], delete)
    assert "*.homeserver.internal → 192.0.2.40" in problem and "(files.homeserver.internal)" in problem
    assert unbound.bound_aliases([ours("o")], unbound.plan([ours("o")], [], "homeserver")[2]) == []


class Revisions:
    """The API as router_domains reads it: the configuration history, and each revision's file."""

    def __init__(self, files, times=None):
        self.files = files
        self.times = times or {revision: str(i) for i, revision in enumerate(files)}

    def get(self, path):
        assert path == "/api/core/backup/backups/this"
        return {"items": [{"id": revision, "time": self.times[revision]} for revision in self.files]}

    def download(self, path):
        assert path.startswith("/api/core/backup/download/this/")
        return self.files[path.rsplit("/", 1)[-1]]


CONFIG = (
    b"<opnsense><system><domain>{own}</domain></system>"
    b"<dhcpd><lan><domain>lan.example</domain></lan><opt1><enable>1</enable></opt1></dhcpd>"
    b"<dnsmasq><dhcp><domain>dnsmasq.example</domain></dhcp><dhcp_ranges><domain>range.example</domain></dhcp_ranges>"
    b"<dhcp_ranges><domain/></dhcp_ranges></dnsmasq></opnsense>"
)


def test_the_router_domains_are_its_own_and_its_dhcp_ones_from_its_newest_revision():
    """The router's own domain, ISC's domain of each interface that has one, and Dnsmasq's and its ranges', which
    Unbound forwards to Dnsmasq once the role keeps the LAN's DHCP, from the revision with the newest time, whatever
    the order the history lists them in."""
    api = Revisions(
        {"new": CONFIG.replace(b"{own}", b"example.internal"), "old": CONFIG.replace(b"{own}", b"old.internal")},
        times={"new": "1798540000.1", "old": "1798530000.1"},
    )
    assert hosts.router_domains(api) == ["example.internal", "lan.example", "dnsmasq.example", "range.example"]
    bare = Revisions({"only": b"<opnsense><system><hostname>r</hostname></system></opnsense>"})
    assert hosts.router_domains(bare) == []


@pytest.mark.parametrize(
    ("files", "said"),
    [({}, "lists no configuration revision"), ({"r": b"<opnsense>"}, "revision r is no configuration")],
)
def test_the_router_domains_need_a_revision_that_reads(files, said):
    with pytest.raises(hosts.OPNsenseError, match=said):
        hosts.router_domains(Revisions(files))


class Module:
    """What owed_restart asks of AnsibleModule: its warnings."""

    def __init__(self):
        self.warnings = []

    def warn(self, text):
        self.warnings.append(text)


@pytest.mark.parametrize(
    ("content", "owed", "warned"),
    [
        pytest.param(None, False, "", id="none"),
        pytest.param("own", True, "", id="the-roles"),
        pytest.param("", True, "cannot be read", id="empty"),
        pytest.param("{", True, "cannot be read", id="broken"),
        pytest.param('{"restart": [{}], "phase": "writing"}', True, "is not one the role wrote", id="not-the-roles"),
        pytest.param('{"restart": ["Unbound"], "phase": "done"}', True, "is not one the role wrote", id="other-phase"),
    ],
)
def test_a_record_of_an_earlier_run_owes_unbound_a_restart(tmp_path, content, owed, warned):
    """A record the run wrote says Unbound is owed the restart with what is saved; one the module cannot read, or did
    not write, counts as owed too, with a warning: a needless restart costs seconds, a missed one leaves Unbound
    serving what is not saved. No record owes nothing."""
    path = tmp_path / "dns-restart.json"
    if content == "own":
        hosts.write(str(path), dict(hosts.OWED), "writing")
    elif content is not None:
        path.write_text(content)
    module = Module()
    assert hosts.owed_restart(module, str(path)) is owed
    assert [w for w in module.warnings if warned and warned in w] == module.warnings and bool(module.warnings) == bool(
        warned
    ), module.warnings
    assert hosts.owed_restart(Module(), "") is False
