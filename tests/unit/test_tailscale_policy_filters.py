"""Unit tests for roles/tailscale_policy's filters: the policy each of scripts/runbooks/tailscale.md's variants renders
to, the user's extras merged into it, and every refusal.

The runbook's section 1 was the policy written by hand, and the base is that policy as code: each variant here is the
runbook's, with the tests D7 adds (the owner's login reaches the host's SSH and UI at its tag) and Tailscale's own SSH
rule, which D8 keeps. Addresses are RFC 5737's; the Mac's tailnet address is built at run time, since the leak checks
refuse a CGNAT address written in the repository.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tp = load("tailscale_policy_filters", ROOT / "roles/tailscale_policy/filter_plugins/tailscale_policy.py")
pt = load("proxmox_tailscale_filters_for_policy", ROOT / "roles/proxmox_tailscale/filter_plugins/proxmox_tailscale.py")

TAG = "tag:homeserver"
LAN = "192.0.2.0/24"
NAS = "192.0.2.10"
PVE = "192.0.2.20"
LOGIN = "you@example.com"
MAC_IPV4 = ".".join(["100", "64", "0", "30"])
MEMBER = "autogroup:member"
SSH = {"action": "check", "src": [MEMBER], "dst": ["autogroup:self"], "users": ["autogroup:nonroot", "root"]}
HOST_GRANT = {"src": [MEMBER], "dst": [TAG], "ip": ["*"]}
SELF_GRANT = {"src": [MEMBER], "dst": ["autogroup:self"], "ip": ["*"]}
NAS_DENIED = [f"{NAS}:2049", f"{NAS}:111", f"{NAS}:22", f"{NAS}:445"]
# Routes in no form roles/proxmox_tailscale takes: a bare address, a netmask (built, since gitleaks takes one written
# out for an address), a blank, a trailing newline, a leading zero in the prefix length, host bits set, and IPv6.
NOT_CIDR = [
    "192.0.2.20",
    "192.0.2.0/" + ".".join(["255"] * 3 + ["0"]),
    " 192.0.2.0/24",
    "192.0.2.0/24\n",
    "192.0.2.0/024",
    "192.0.2.5/24",
    "2001:db8::/32",
]


def inputs(**given):
    """The role's inputs for the runbook's first variant, routes and a NAS, changed by given."""
    base = {
        "tag": TAG,
        "routes": [LAN],
        "wider": 1,
        "nas": [NAS],
        "proxmox_address": PVE,
        "macs": [],
        "login": LOGIN,
        "extra": {},
    }
    return {**base, **given}


def hujson(text):
    """Our own HuJSON as JSON: each comment is a line of its own, a trailing comma before a closing bracket."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("//")]
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", "\n".join(lines)))


def rendered(given):
    """The policy the inputs render to, as data, after checking the text says the same."""
    policy, errors = tp.render(given)
    assert errors == []
    data = policy.data()
    assert hujson(tp.policy_text(given)) == data
    return data


ROUTES_AND_NAS = {
    "tagOwners": {TAG: ["autogroup:admin"]},
    "autoApprovers": {"routes": {"192.0.2.0/23": [TAG]}},
    "ipsets": {"ipset:lan-but-nas": [f"add {LAN}", f"remove {NAS}"]},
    "grants": [
        {"src": [MEMBER], "dst": ["ipset:lan-but-nas"], "ip": ["*"]},
        {"src": [MEMBER], "dst": [NAS], "ip": ["tcp:443"]},
        HOST_GRANT,
        SELF_GRANT,
    ],
    "ssh": [SSH],
    "tests": [
        {
            "src": LOGIN,
            "accept": [f"{NAS}:443", f"{PVE}:8006", f"{TAG}:22", f"{TAG}:8006"],
            "deny": NAS_DENIED,
        }
    ],
}

WITHOUT_NAS = {
    "tagOwners": {TAG: ["autogroup:admin"]},
    "autoApprovers": {"routes": {"192.0.2.0/23": [TAG]}},
    "grants": [{"src": [MEMBER], "dst": [LAN], "ip": ["*"]}, HOST_GRANT, SELF_GRANT],
    "ssh": [SSH],
    "tests": [{"src": LOGIN, "accept": [f"{PVE}:8006", f"{TAG}:22", f"{TAG}:8006"]}],
}

WITH_A_MAC = {
    "tagOwners": {TAG: ["autogroup:admin"]},
    "autoApprovers": {"routes": {"192.0.2.0/23": [TAG]}},
    "hosts": {"mac-laptop": MAC_IPV4},
    "ipsets": {"ipset:lan-but-nas": [f"add {LAN}", f"remove {NAS}"]},
    "grants": [
        {"src": [MEMBER], "dst": ["ipset:lan-but-nas"], "ip": ["*"]},
        {"src": [MEMBER], "dst": [NAS], "ip": ["tcp:443"]},
        {"src": [MAC_IPV4], "dst": [NAS], "ip": ["tcp:445"]},
        HOST_GRANT,
        SELF_GRANT,
    ],
    "ssh": [SSH],
    "tests": [
        {
            "src": LOGIN,
            "accept": [f"{NAS}:443", f"{PVE}:8006", f"{TAG}:22", f"{TAG}:8006"],
            "deny": NAS_DENIED,
        },
        {"src": "mac-laptop", "accept": [f"{NAS}:445"], "deny": [f"{NAS}:2049"]},
    ],
}

HOST_ALONE = {
    "tagOwners": {TAG: ["autogroup:admin"]},
    "grants": [HOST_GRANT, SELF_GRANT],
    "ssh": [SSH],
    "tests": [{"src": LOGIN, "accept": [f"{TAG}:22", f"{TAG}:8006"]}],
}


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        pytest.param(inputs(), ROUTES_AND_NAS, id="routes-and-nas"),
        pytest.param(inputs(nas=[]), WITHOUT_NAS, id="without-nas"),
        pytest.param(inputs(macs=[{"name": "laptop", "address": MAC_IPV4}]), WITH_A_MAC, id="mac-over-the-tailnet"),
        # The host alone has no routes, so neither the NAS nor the Proxmox UI's LAN address is the tailnet's.
        pytest.param(inputs(routes=[], nas=[NAS], proxmox_address=""), HOST_ALONE, id="host-alone"),
    ],
)
def test_each_variant_of_the_runbook_renders_to_its_policy(given, expected):
    data = rendered(given)
    assert data == expected
    assert list(data) == list(expected), "the sections in the runbook's order"


def test_the_nas_is_named_once_and_each_route_added():
    """The home setup's fresh-install address is its static one: twice, an ipset step and a grant would repeat. A
    second NAS address and a second route each get their own entries."""
    data = rendered(inputs(nas=[NAS, NAS]))
    assert data["ipsets"]["ipset:lan-but-nas"] == [f"add {LAN}", f"remove {NAS}"]
    other = "192.0.2.50"
    data = rendered(inputs(routes=[LAN, "198.51.100.0/24"], nas=[NAS, other]))
    assert data["ipsets"]["ipset:lan-but-nas"] == [
        f"add {LAN}",
        "add 198.51.100.0/24",
        f"remove {NAS}",
        f"remove {other}",
    ]
    assert data["autoApprovers"]["routes"] == {"192.0.2.0/23": [TAG], "198.51.100.0/23": [TAG]}
    assert data["grants"][1]["dst"] == [NAS, other]
    assert data["tests"][0]["deny"] == NAS_DENIED + [f"{other}:{port}" for port in (2049, 111, 22, 445)]


@pytest.mark.parametrize(
    ("routes", "bits"),
    [([LAN], 1), ([LAN], 0), ([LAN, "192.0.2.0/25"], 1), (["198.51.100.0/24", "203.0.113.0/24"], 2)],
)
def test_the_approver_names_what_the_host_advertises(routes, bits):
    """proxmox_tailscale advertises each route bits wider (its proxmox_tailscale_wider): the auto-approver names those
    prefixes exactly, or the route stays pending."""
    data = rendered(inputs(routes=routes, wider=bits, nas=[]))
    assert list(data["autoApprovers"]["routes"]) == pt.wider(routes, bits)


def test_every_entry_of_the_base_is_under_a_comment_and_every_comment_fits():
    text = tp.policy_text(inputs(macs=[{"name": "laptop", "address": MAC_IPV4}]))
    lines = text.splitlines()
    assert lines[0].startswith("// The tailnet's policy, written by roles/tailscale_policy")
    for i, line in enumerate(lines):
        assert len(line) <= 120 or not line.lstrip().startswith("//"), line
        entry = line.lstrip().startswith("{") and line.rstrip().endswith("},") and line.startswith("    ")
        if entry and '"action"' not in line:
            assert lines[i - 1].lstrip().startswith("//"), f"no comment above {line}"
    assert "From tailscale_policy_extra" not in text, "no extras, no word of them"


EXTRA_TAG = "tag:vms"
EXTRA_GRANT = {"src": [MEMBER], "dst": [EXTRA_TAG], "ip": ["tcp:22"]}


def test_the_extras_add_to_each_section_after_the_base():
    extra = {
        "tagOwners": {EXTRA_TAG: ["autogroup:admin"], TAG: ["autogroup:admin"]},
        "groups": {"group:dev": [LOGIN]},
        "grants": [EXTRA_GRANT],
        "ssh": [{"action": "accept", "src": [MEMBER], "dst": [EXTRA_TAG], "users": ["dev"]}],
        "tests": [{"src": LOGIN, "accept": [f"{EXTRA_TAG}:22"]}],
        "autoApprovers": {"routes": {"198.51.100.0/24": [EXTRA_TAG]}, "exitNode": [EXTRA_TAG]},
        "randomizeClientPort": True,
    }
    data = rendered(inputs(extra=extra))
    assert data["tagOwners"] == {TAG: ["autogroup:admin"], EXTRA_TAG: ["autogroup:admin"]}, (
        "an equal key is no conflict"
    )
    assert data["grants"] == ROUTES_AND_NAS["grants"] + [EXTRA_GRANT]
    assert data["ssh"] == [SSH, extra["ssh"][0]]
    assert data["tests"] == ROUTES_AND_NAS["tests"] + extra["tests"]
    assert data["autoApprovers"] == {
        "routes": {"192.0.2.0/23": [TAG], "198.51.100.0/24": [EXTRA_TAG]},
        "exitNode": [EXTRA_TAG],
    }
    assert data["groups"] == extra["groups"] and data["randomizeClientPort"] is True
    assert list(data) == [*ROUTES_AND_NAS, "groups", "randomizeClientPort"], "new sections after the base's"


def test_each_place_the_extras_begin_is_marked():
    text = tp.policy_text(
        inputs(extra={"grants": [EXTRA_GRANT], "groups": {"group:dev": [LOGIN]}, "disableIPv4": True})
    )
    lines = text.splitlines()
    marker = "// From tailscale_policy_extra in group_vars/all/local.yml."
    marked = [i for i, line in enumerate(lines) if line.strip() == marker]
    assert [lines[i + 1].strip() for i in marked] == [
        json.dumps(EXTRA_GRANT, separators=(", ", ": ")) + ",",
        '"groups": {',
    ]
    assert lines[marked[1] + 4].strip() == '"disableIPv4": true,', "one mark for every new section"


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        pytest.param(
            {"tagOwners": {TAG: []}},
            [
                "tailscale_policy_extra sets tagOwners tag:homeserver, which the project's entries set to "
                '["autogroup:admin"]'
            ],
            id="a-key-the-base-sets",
        ),
        pytest.param(
            {"ipsets": {"ipset:lan-but-nas": [f"add {LAN}"]}},
            ["tailscale_policy_extra sets ipsets ipset:lan-but-nas, which the project's entries set to"],
            id="the-ipset",
        ),
        pytest.param(
            {"autoApprovers": {"routes": {"192.0.2.0/23": [EXTRA_TAG]}}},
            ["tailscale_policy_extra sets autoApprovers.routes 192.0.2.0/23, which the project's entries set to"],
            id="the-approver",
        ),
        pytest.param(
            {"tagOwners": [EXTRA_TAG]},
            ["tailscale_policy_extra's tagOwners must be a mapping, not a list."],
            id="map-as-list",
        ),
        pytest.param(
            {"groups": "group:dev"}, ["tailscale_policy_extra's groups must be a mapping, not a value."], id="new-map"
        ),
        pytest.param(
            {"grants": {"src": "*"}},
            ["tailscale_policy_extra's grants must be a list, not a mapping."],
            id="list-as-map",
        ),
        pytest.param(
            {"nodeAttrs": {}}, ["tailscale_policy_extra's nodeAttrs must be a list, not a mapping."], id="new-list"
        ),
        pytest.param(
            {"autoApprovers": [EXTRA_TAG]},
            ["tailscale_policy_extra's autoApprovers must be a mapping, not a list."],
            id="approvers",
        ),
        pytest.param(
            {"autoApprovers": {"routes": [LAN]}},
            ["tailscale_policy_extra's autoApprovers.routes must be a mapping, not a list."],
            id="approver-routes",
        ),
        pytest.param(
            {"autoApprovers": {"exitNode": {EXTRA_TAG: True}}},
            ["tailscale_policy_extra's autoApprovers.exitNode must be a list, not a mapping."],
            id="exit-node",
        ),
        pytest.param(
            {"ssh": [], "tests": {}, "hosts": []},
            [
                "tailscale_policy_extra's tests must be a list, not a mapping.",
                "tailscale_policy_extra's hosts must be a mapping, not a list.",
            ],
            id="each-refused",
        ),
        pytest.param(
            ["grants"],
            ["tailscale_policy_extra must be a mapping of the policy's sections, not a list."],
            id="not-a-map",
        ),
    ],
)
def test_the_extras_never_replace_the_base_or_change_a_section_s_kind(extra, expected):
    errors = tp.errors(inputs(extra=extra))
    assert len(errors) == len(expected), errors
    for error, text in zip(errors, expected, strict=True):
        assert error.startswith(text), error


def test_a_route_is_taken_only_in_the_form_the_host_s_role_takes():
    """The policy's play runs first in proxmox.yml: a route it took and the host's play refused would have the
    policy written for it before the host's play stopped. Both roles refuse the same routes, each quoted."""
    (error,) = tp.errors(inputs(routes=[LAN, *NOT_CIDR]))
    assert error.startswith("tailscale_policy_routes takes the LAN's IPv4 networks in CIDR form"), error
    assert [route for route in [LAN, *NOT_CIDR] if json.dumps(route) in error] == NOT_CIDR, error
    ipv4 = [route for route in NOT_CIDR if ":" not in route]
    assert pt.malformed_routes([LAN, *NOT_CIDR]) == ipv4, "roles/proxmox_tailscale refuses the same, IPv6 apart"


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        pytest.param(
            {"TagOwners": {TAG: ["you@example.com"]}},
            ["tailscale_policy_extra names TagOwners, which Tailscale may read as tagOwners"],
            id="tag-owners",
        ),
        pytest.param(
            {"Tests": [], "GRANTS": []},
            [
                "tailscale_policy_extra names Tests, which Tailscale may read as tests",
                "tailscale_policy_extra names GRANTS, which Tailscale may read as grants",
            ],
            id="tests-and-grants",
        ),
        pytest.param(
            {"autoApprovers": {"Routes": {LAN: ["tag:other"]}}},
            ["tailscale_policy_extra's autoApprovers names Routes, which Tailscale may read as routes"],
            id="approver-routes",
        ),
        pytest.param(
            {"nodeAttrs": [], "NodeAttrs": []},
            ["tailscale_policy_extra names NodeAttrs, which Tailscale may read as nodeAttrs"],
            id="a-known-section-twice",
        ),
        pytest.param(
            {"randomizeClientPort": True, "RandomizeClientPort": False},
            ["tailscale_policy_extra names both randomizeClientPort and RandomizeClientPort"],
            id="two-spellings-of-a-setting",
        ),
    ],
)
def test_a_section_spelt_in_another_case_is_refused(extra, expected):
    """Tailscale may match the policy's keys without regard to case, as Go's encoding/json does: an extra section
    spelt TagOwners could then be read as tagOwners and replace the project's entries there, so it is refused, and so
    are two spellings of one section."""
    errors = tp.errors(inputs(extra=extra))
    assert len(errors) == len(expected), errors
    for error, text in zip(errors, expected, strict=True):
        assert error.startswith(text), error


def test_a_section_the_base_has_in_another_setup_still_merges():
    """Without a NAS the base has no ipsets: the extras' then is the section, after the base's."""
    data = rendered(inputs(nas=[], extra={"ipsets": {"ipset:other": ["add 198.51.100.0/24"]}}))
    assert data["ipsets"] == {"ipset:other": ["add 198.51.100.0/24"]} and list(data)[-1] == "ipsets"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        pytest.param({"tag": "homeserver"}, ["tailscale_policy_tag is the tag the Proxmox host joins with"], id="tag"),
        pytest.param({"routes": LAN}, ["tailscale_policy_routes must be a list, not"], id="routes-string"),
        pytest.param(
            {"routes": ["192.0.2.5/24", "2001:db8::/64"]},
            [
                "tailscale_policy_routes takes the LAN's IPv4 networks in CIDR form, with no host bits set "
                '(192.0.2.0/24); these are not: "192.0.2.5/24", "2001:db8::/64".'
            ],
            id="routes",
        ),
        pytest.param(
            {"wider": "1"},
            ['tailscale_policy_routes_wider must be a whole number of bits, 0 or more, not "1".'],
            id="wider",
        ),
        pytest.param(
            {"wider": 25},
            ["tailscale_policy_routes_wider is 25 bits, more than the prefix length of 192.0.2.0/24"],
            id="too-wide",
        ),
        pytest.param(
            {"nas": ["nas.home.arpa"]},
            ["tailscale_policy_nas takes the NAS's IPv4 addresses; these are not: nas.home.arpa."],
            id="nas",
        ),
        pytest.param(
            {"proxmox_address": ""},
            ["tailscale_policy_proxmox_address must be the Proxmox host's IPv4 address"],
            id="proxmox",
        ),
        pytest.param(
            {"macs": [{"name": "Laptop", "address": MAC_IPV4}]},
            ["Each of tailscale_policy_macs is {name, address}"],
            id="mac-name",
        ),
        pytest.param(
            {"macs": [{"name": "laptop", "address": "x"}]},
            ["tailscale_policy_macs: laptop's address must be"],
            id="mac-address",
        ),
        pytest.param(
            {"macs": [{"name": "laptop", "address": MAC_IPV4}] * 2},
            ["tailscale_policy_macs names laptop twice."],
            id="mac-twice",
        ),
        pytest.param(
            {"macs": [{"name": "laptop", "address": MAC_IPV4}], "nas": []},
            ["tailscale_policy_macs lists Macs that back up to the NAS over the tailnet, which needs"],
            id="mac-without-nas",
        ),
        pytest.param({"login": ""}, ["tailscale_policy_login must be the owner's Tailscale login"], id="no-login"),
        pytest.param({"login": "you"}, ["tailscale_policy_login must be the owner's Tailscale login"], id="login"),
    ],
)
def test_each_input_is_refused_by_name(given, expected):
    errors = tp.errors(inputs(**given))
    assert len(errors) == len(expected), errors
    for error, text in zip(errors, expected, strict=True):
        assert error.startswith(text), error


def test_a_login_at_a_provider_renders():
    """A login through GitHub reads you@github on the console's Users page: no domain."""
    assert rendered(inputs(login="you@github"))["tests"][0]["src"] == "you@github"


def test_the_defaults_are_refused_and_the_text_never_renders_past_a_refusal():
    defaults = {
        "tag": "",
        "routes": [],
        "wider": 0,
        "nas": [],
        "proxmox_address": "",
        "macs": [],
        "login": "",
        "extra": {},
    }
    errors = tp.errors(defaults)
    assert [e.split(" ")[0] for e in errors] == ["tailscale_policy_tag", "tailscale_policy_login"]
    with pytest.raises(ValueError, match="tailscale_policy_tag"):
        tp.policy_text(defaults)
