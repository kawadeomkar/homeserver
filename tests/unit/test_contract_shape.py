"""An answer's shape and how two differ (roles/contracts/module_utils/contract_shape.py), and the report just contracts
prints of them (roles/contracts/filter_plugins/contracts.py)."""

import importlib.util
from pathlib import Path

import pytest

ROLE = Path(__file__).resolve().parents[2] / "roles" / "contracts"


def load(path):
    spec = importlib.util.spec_from_file_location(f"_test_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shapes = load(ROLE / "module_utils" / "contract_shape.py")
report = load(ROLE / "filter_plugins" / "contracts.py")


def types(answer, **more):
    return {path: found["types"] for path, found in shapes.shape(answer, **more).items()}


def differ(fake, machine, optional=(), nullable=(), **more):
    found = shapes.differences(shapes.shape(fake, **more), shapes.shape(machine, **more), optional, nullable)
    return [(one["path"], one["fake"], one["machine"]) for one in found]


def test_a_shape_is_every_path_with_its_types():
    answer = [{"id": 1, "on": True, "note": None, "size": {"used": 1.5}}, {"id": "2", "on": False, "tags": []}]
    assert types(answer) == {
        "$": ["list"],
        "[]": ["object"],
        "[].id": ["number", "string"],
        "[].on": ["boolean"],
        "[].note": ["null"],
        "[].size": ["object"],
        "[].size.used": ["number"],
        "[].tags": ["empty"],
    }


def test_the_same_shape_with_other_values_is_no_difference():
    assert differ([{"id": 1, "name": "a"}], [{"id": 7, "name": "b"}, {"id": 8, "name": "c"}]) == []


def test_a_field_gone_a_type_changed_and_a_null_the_fake_never_gives():
    fake = {"gone": {"below": 1}, "changed": 1, "nullable": "x", "kept": "x"}
    machine = {"changed": "1", "nullable": None, "kept": "y", "of_the_machines_own": 1}
    assert differ(fake, machine) == [
        ("gone", "object", "missing"),
        ("changed", "number", "string"),
        ("nullable", "string", "null"),
    ]


@pytest.mark.parametrize(
    ("fake", "machine"),
    [
        pytest.param([{"a": 1}], [], id="the machine's list is empty"),
        pytest.param({"a": {"b": 1}}, {"a": []}, id="PHP's empty mapping"),
        pytest.param({"a": None}, {"a": "x"}, id="the fake only ever answers null"),
        pytest.param({"a": []}, {"a": [{"b": 1}]}, id="the fake's list is empty"),
        pytest.param([{"a": 1}, {"a": None}], [{"a": None}], id="the fake answers both"),
        pytest.param({"eno1": {"mtu": 1}}, {"ens18": {"mtu": 2}}, id="another machine's interface"),
    ],
)
def test_nothing_is_said_where_nothing_can_be_told(fake, machine):
    assert differ(fake, machine) == []


def test_a_type_only_one_of_the_machines_elements_has_is_a_difference():
    assert differ([{"a": 1}], [{"a": 1}, {"a": None}]) == [("[].a", "number", "null or number")]


def test_optional_paths_may_be_missing_and_still_have_their_type():
    assert differ({"a": 1, "b": 1}, {"b": 1}, optional=["a"]) == []
    assert differ({"a": 1, "b": 1}, {"b": "1"}, optional=["*"]) == [("b", "number", "string")]


def test_nullable_paths_may_be_null_but_no_other_type_the_fake_never_gives():
    """interface.checkin_waiting: the seconds left while a change waits, null otherwise."""
    assert differ(60, None, nullable=["$"]) == []
    assert differ({"a": 1, "b": 1}, {"a": None, "b": None}, nullable=["a"]) == [("b", "number", "null")]
    assert differ({"a": 1}, {"a": "1"}, nullable=["a"]) == [("a", "number", "string")]


def test_an_optional_path_answered_null_is_still_a_difference():
    """A role that tests for the key ("pending" in entry) would take a null for a change: optional is missing alone."""
    assert differ([{"pending": 1}], [{"pending": None}], optional=["[].pending"]) == [("[].pending", "number", "null")]
    assert differ({"a": 1}, {"a": None}, optional=["*"]) == [("a", "number", "null")]


def test_an_enumerations_new_value_is_said_when_it_is_a_word_alone():
    known = {"status": ["ONLINE"]}
    assert differ({"status": "ONLINE"}, {"status": "ONLINE"}, enums=known) == []
    assert differ({"status": "ONLINE"}, {"status": "SUSPENDED"}, enums=known) == [
        ("status", "string", "string or the value SUSPENDED")
    ]
    assert differ({"status": "ONLINE"}, {"status": "at 192.0.2.9"}, enums=known) == [
        ("status", "string", "a value of another form or string")
    ]


def test_opnsense_choices_are_data():
    choice = {"value": "LAN", "selected": 1}
    assert "interface.<key>.selected" in types({"interface": {"lan": choice, "opt1": choice}})


def read(name, **more):
    return {"name": name, "by": ["truenas"], **more}


def test_the_report_names_each_difference_and_masks_an_address():
    found = {
        "nas": [
            read("pool.query", differences=[{"path": "[].healthy", "fake": "boolean", "machine": "missing"}]),
            read("smb.config", differences=[]),
            read("nfs.config", unread="no answer from 192.0.2.10"),
        ],
        "router": [read("/api/x", differences=[])],
        "cluster": [read("extensions", unread="timed out")],
    }
    assert report.contracts_report(found) == [
        "1 difference in 3 reads, 2 not read",
        "the NAS and fake_truenas.py: 1 difference in 2 reads",
        "  pool.query (roles: truenas): [].healthy: boolean in the fake, missing on the machine",
        "  nfs.config (roles: truenas): not read: no answer from <addr>",
        "the router and fake_opnsense.py: the same in 1 read",
        "the cluster's nodes and fake_talos.py: not compared: timed out",
    ]
    assert report.contracts_next(found, "look") == {
        "contracts": {
            "nas": {"text": "1 answer differs from fake_truenas.py's; 1 read had no answer", "command": "look"},
            "router": "",
            "cluster": {"text": "1 read had no answer", "command": "look"},
        }
    }
    assert report.contracts_report({}) == ["No machine was read."]


def test_two_answers_that_share_no_path_are_said_to_have_nothing_to_compare():
    listed = shapes.shape([{"vmid": 1, "status": "running"}])
    assert shapes.shared(listed, shapes.shape([])) == []
    assert shapes.shared(shapes.shape([]), listed) == []
    assert shapes.shared(listed, shapes.merged([])) == []
    assert shapes.shared(listed, shapes.shape([{"vmid": "1"}])) == ["$", "[]", "[].vmid"]
    assert shapes.shared({"$": {"types": ["boolean"], "within": None, "entry": False}}, shapes.shape(True)) == ["$"]


def test_a_read_with_nothing_to_compare_is_counted_apart_and_named():
    found = {
        "proxmox": [
            read("/nodes/{node}/qemu", differences=[]),
            read("/nodes/{node}/lxc", differences=[], nothing="the machine answered nothing"),
        ],
        "tailnet": [read("/tailnet/-/acl", differences=[], nothing="the fake answers nothing")],
    }
    assert report.contracts_counts(found) == {"compared": 1, "nothing": 2, "differences": 0, "unread": 0}
    assert report.contracts_report(found) == [
        "0 differences in 1 read, 2 with nothing to compare",
        "the Proxmox host and fake_pve.py: the same in 1 read, 1 with nothing to compare",
        "  /nodes/{node}/lxc (roles: truenas): nothing to compare: the machine answered nothing",
        "Tailscale's API and fake_tailscale_api.py: the same in 0 reads, 1 with nothing to compare",
        "  /tailnet/-/acl (roles: truenas): nothing to compare: the fake answers nothing",
    ]
    assert report.contracts_next(found, "look") == {"contracts": {"proxmox": "", "tailnet": ""}}
