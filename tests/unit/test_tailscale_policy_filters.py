"""Unit tests for roles/tailscale_policy's filters: the policy each of scripts/runbooks/tailscale.md's variants renders
to, the user's extras merged into it, every refusal, and the write's decisions: the marker, HuJSON read back, what
differs, when a live policy is refused, and what each of the API's answers means.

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
        pytest.param(inputs(routes=[], nas=[NAS]), HOST_ALONE, id="host-alone"),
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


LONG_S = "\u017f"


@pytest.mark.parametrize(
    ("extra", "spelt", "canonical", "where"),
    [
        pytest.param({f"te{LONG_S}ts": []}, f"te{LONG_S}ts", "tests", "", id="tests"),
        pytest.param({f"grant{LONG_S}": []}, f"grant{LONG_S}", "grants", "", id="grants"),
        pytest.param(
            {f"tagOwner{LONG_S}": {"tag:vms": ["autogroup:admin"]}},
            f"tagOwner{LONG_S}",
            "tagOwners",
            "",
            id="tag-owners",
        ),
        pytest.param(
            {"autoApprovers": {f"route{LONG_S}": {LAN: ["tag:other"]}}},
            f"route{LONG_S}",
            "routes",
            "'s autoApprovers",
            id="approver-routes",
        ),
    ],
)
def test_a_section_spelt_as_go_folds_case_is_refused(extra, spelt, canonical, where):
    """Go's encoding/json matches keys by Unicode's simple case folding, in which the long s (U+017F) is an s, though
    str.lower() leaves it as it is: tagOwners spelt with one, folded, is tagOwners, and is refused, naming the spelling
    to use."""
    assert spelt.casefold() == canonical.casefold() and spelt.lower() != canonical.lower(), "the case in point"
    (error,) = tp.errors(inputs(extra=extra))
    assert error.startswith(f"tailscale_policy_extra{where} names {spelt}, which Tailscale may read as {canonical}"), (
        error
    )
    assert error.endswith(f"write it {canonical}."), error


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
    names = [e.split(" ")[0] for e in errors]
    assert names == ["tailscale_policy_tag", "tailscale_policy_proxmox_address", "tailscale_policy_login"]
    with pytest.raises(ValueError, match="tailscale_policy_tag"):
        tp.policy_text(defaults)


# ------------------------------------------------------------------------------------------------------ The write ---


def test_the_marker_names_the_setup_and_hashes_what_was_written():
    text = tp.policy_text(inputs())
    data = hujson(text)
    assert tp.read_marker(text) == (PVE, tp.digest(data))
    lines = text.splitlines()
    assert lines[lines.index("{") - 1] == tp.marker(PVE, data), "the marker's line closes the header"
    # The hash is of the policy as parsed: neither spacing, comments nor key order changes it.
    reordered = {key: data[key] for key in reversed(list(data))}
    assert tp.digest(reordered) == tp.digest(data)
    assert tp.read_marker("// homeserver marker: setup=x sha256=abc\n{}") is None, "a marker needs a full SHA-256"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param('{"a": 1}', {"a": 1}, id="json"),
        pytest.param('// c\n{\n  "a": [1, 2,], // d\n}\n', {"a": [1, 2]}, id="comments-and-trailing-commas"),
        pytest.param(
            '{"a": "// not a comment, ]", /* b */ "b": "\\"q\\","}',
            {"a": "// not a comment, ]", "b": '"q",'},
            id="strings",
        ),
        pytest.param('{"a": [1, /* gone */\n],}', {"a": [1]}, id="a-comment-before-the-bracket"),
    ],
)
def test_hujson_reads_back_as_json(text, expected):
    assert tp.hujson(text) == expected


def test_hujson_refuses_what_does_not_parse():
    with pytest.raises(ValueError):
        tp.hujson('{"grants": [')


def test_the_changes_name_each_section_and_entry():
    old = {"tagOwners": {TAG: ["autogroup:admin"], "tag:old": []}, "grants": [HOST_GRANT], "randomizeClientPort": True}
    new = {"tagOwners": {TAG: ["you@example.com"], "tag:vms": []}, "grants": [SELF_GRANT, HOST_GRANT], "ssh": [SSH]}
    assert tp.changes(old, new) == [
        f'tagOwners: {TAG} ["autogroup:admin"] becomes ["you@example.com"]',
        "tagOwners: + tag:vms []",
        "tagOwners: - tag:old []",
        f"grants: + {json.dumps(SELF_GRANT, separators=(', ', ': '))}",
        f"ssh: added, [{json.dumps(SSH, separators=(', ', ': '))}]",
        "randomizeClientPort: removed, true",
    ]
    assert tp.changes({"grants": [HOST_GRANT, SELF_GRANT]}, {"grants": [SELF_GRANT, HOST_GRANT]}) == [
        "grants: the same entries in another order"
    ]
    routes = {"autoApprovers": {"routes": {"192.0.2.0/23": [TAG]}, "exitNode": ["tag:a"]}}
    wider = {"autoApprovers": {"routes": {"192.0.2.0/23": [TAG], "198.51.100.0/24": [TAG]}, "exitNode": []}}
    assert tp.changes(routes, wider) == [
        f'autoApprovers.routes: + 198.51.100.0/24 ["{TAG}"]',
        'autoApprovers.exitNode: - "tag:a"',
    ]


def live(given=None, **change):
    """(the live policy's HuJSON text, as parsed) as the role last wrote it for inputs(**given), changed by change."""
    text = tp.policy_text(inputs(**(given or {})))
    return text, {**hujson(text), **change}


def test_a_policy_the_role_wrote_is_left_alone_or_rewritten():
    text, data = live()
    plan = tp.plan(text, data, inputs())
    assert plan["action"] == "none" and plan["changes"] == [] and plan["text"] == text
    # local.yml changed since: the live policy is still the one this setup wrote, so the run writes the new one.
    extra = {"tagOwners": {"tag:vms": ["autogroup:admin"]}}
    plan = tp.plan(text, data, inputs(extra=extra))
    assert plan["action"] == "write" and plan["changes"] == ['tagOwners: + tag:vms ["autogroup:admin"]']
    assert hujson(plan["text"]) == plan["data"] and tp.read_marker(plan["text"]) == (PVE, tp.digest(plan["data"]))


@pytest.mark.parametrize(
    ("live_text", "live_data", "why"),
    [
        pytest.param("{}", {"acls": []}, "carries no marker of this project's: it was written by hand", id="no-marker"),
        pytest.param(
            tp.policy_text(inputs(proxmox_address="192.0.2.30")),
            {"acls": []},
            "was written by another setup, a0c2b533f88e, not this one, 2d459f9e8eb3 (each named by a hash of its "
            "Proxmox host's address, the name of its default directory under ~/.tailscale/homeserver)",
            id="another-setup",
        ),
        pytest.param(live()[0], live(randomizeClientPort=True)[1], "was saved elsewhere since", id="saved-elsewhere"),
    ],
)
def test_a_policy_saved_elsewhere_is_refused_unless_overwritten_or_restored(live_text, live_data, why):
    plan = tp.plan(live_text, live_data, inputs())
    assert plan["action"] == "refuse" and plan["why"].startswith(f"The tailnet's policy {why}"), plan["why"]
    assert "just deploy tailnet -e tailscale_policy_overwrite=true" in plan["why"]
    assert "192.0.2" not in plan["why"] + plan["setup"], "a refusal names no address"
    assert tp.plan(live_text, live_data, inputs(), overwrite=True)["action"] == "write"
    backup = '// An old backup.\n{"grants": [],}\n'
    restore = tp.plan(live_text, live_data, inputs(), restore=backup)
    assert restore["action"] == "write" and restore["text"] == backup and restore["data"] == {"grants": []}
    assert restore["ours"] is False, "no marker: the next run refuses what was restored"
    ours = tp.plan(live_text, live_data, inputs(), restore=live()[0])
    assert ours["action"] == "write" and ours["ours"] is True, "this setup's own write: the next run writes anew"


def test_a_setup_is_named_as_its_directory_is():
    """defaults/main.yml names the directory with Ansible's hash filter, (address | trim | hash('sha256'))[:12]; these
    are what that gave for the two addresses on a testing VM."""
    assert tp.setup_name("192.0.2.20") == "2d459f9e8eb3" and tp.setup_name(" 192.0.2.30\n") == "a0c2b533f88e"


@pytest.mark.parametrize(
    ("backup", "why"),
    [
        pytest.param('{"grants": [', "Expecting value", id="cut-short"),
        pytest.param("[]", "it holds a list, not an object of the policy's sections", id="a-list"),
        pytest.param("null", "it holds null, not an object of the policy's sections", id="null"),
        pytest.param('"a policy"', "it holds a string, not an object of the policy's sections", id="a-string"),
        pytest.param("0", "it holds a number, not an object of the policy's sections", id="a-number"),
    ],
)
def test_a_backup_that_is_no_policy_is_refused(backup, why):
    """A policy is an object: a backup cut short, or one that parses to anything else, ends on the role's refusal."""
    plan = tp.plan("{}", {}, inputs(), restore=backup)
    assert (plan["changes"], plan["kind"], plan["text"]) == ([], "", ""), "every key the tasks read"
    assert plan["action"] == "refuse" and plan["why"].startswith(
        "The backup to restore is not a policy Tailscale reads"
    )
    assert why in plan["why"] and plan["why"].endswith("Nothing was written."), plan["why"]


@pytest.mark.parametrize(
    ("result", "call", "expected"),
    [
        pytest.param({"status": 200, "json": {"access_token": "t"}}, "token", "", id="token"),
        pytest.param({"status": 200, "json": {}}, "token", "Tailscale's API answered a token for", id="no-token"),
        pytest.param({"status": 200, "content": ""}, "validate", "", id="valid-empty"),
        pytest.param({"status": 200, "content": "{}", "json": {}}, "validate", "", id="valid"),
        pytest.param(
            {
                "status": 200,
                "content": "x",
                "json": {"message": "test(s) failed", "data": [{"user": LOGIN, "errors": ["want: Drop, got: Accept"]}]},
            },
            "validate",
            f"Tailscale refused the policy: test(s) failed ({LOGIN}: want: Drop, got: Accept). Nothing was written.",
            id="failing-test",
        ),
        pytest.param(
            {"status": 200, "content": "x", "json": {"message": "line 1, column 13: parsing value: unexpected EOF"}},
            "validate",
            "Tailscale refused the policy: line 1, column 13: parsing value: unexpected EOF. Nothing was written.",
            id="unparsable",
        ),
        pytest.param({"status": -1, "msg": "Connection refused"}, "read", "Tailscale's API did not answer", id="down"),
        pytest.param(
            {"status": 401, "json": {"message": "x"}}, "token", "Tailscale refused the policy client (401)", id="401"
        ),
        pytest.param(
            {"status": 404, "json": {"message": "not found"}},
            "read",
            "Tailscale refused the tailnet's policy (404",
            id="404",
        ),
        pytest.param({"status": 412, "json": {}}, "write", "The tailnet's policy changed between", id="412"),
        pytest.param({"status": 429, "json": {}}, "read", "Tailscale is limiting this client's calls (429)", id="429"),
        pytest.param(
            {"status": 400, "json": {"message": "test(s) failed"}},
            "write",
            "Tailscale refused the policy's write (400): test(s) failed. The tailnet keeps the policy it had.",
            id="write-refused",
        ),
        pytest.param(
            {"status": 500, "json": {}}, "settings", "Tailscale's API answered 500 for the tailnet's", id="500"
        ),
    ],
)
def test_each_answer_of_the_api_means_one_thing(result, call, expected):
    said = tp.api_error(result, call)
    assert said.startswith(expected) if expected else said == "", said


def test_an_answer_never_carries_the_token():
    result = {"status": 403, "json": {"access_token": "token-sentinel", "message": "forbidden"}}
    assert "token-sentinel" not in tp.api_error(result, "token")


# ------------------------------------------------------------------------------------------ just status ---


def answered(content="", status=200, **more):
    return {"status": status, "content": content, "json": more.pop("json", None), **more}


TOKEN = answered(json={"access_token": "token-sentinel", "scope": "policy_file:read"})
LOCKED = answered(json={"aclsExternallyManagedOn": True})
# This setup's backups: two writes, a file that is no backup, and a failed write's, newer than both, ending .pending.
BACKUPS = [
    "/home/you/.tailscale/homeserver/2d459f9e8eb3/backups/20261229T080000Z.hujson",
    "/home/you/.tailscale/homeserver/2d459f9e8eb3/backups/20261230T101500Z.hujson",
    "/home/you/.tailscale/homeserver/2d459f9e8eb3/backups/notes.txt",
    "/home/you/.tailscale/homeserver/2d459f9e8eb3/backups/20261231T090000Z.hujson.pending",
]


def test_status_says_a_policy_that_matches_and_when_it_was_written():
    """The time of the last write is the newest backup's, of a write that happened: a failed write's .pending backup,
    though newer, is no write's (tasks/status.yml's glob leaves it out too)."""
    live = tp.policy_text(inputs())
    found = tp.status(TOKEN, answered(live), LOCKED, inputs(), BACKUPS)
    assert found == {
        "state": "matches",
        "why": "",
        "changes": 0,
        "kind": "",
        "setup": "",
        "written": "2026-12-30T10:15:00Z",
        "lock": True,
    }
    assert "token-sentinel" not in json.dumps(found) and "you@example.com" not in json.dumps(found)


def test_status_says_what_the_next_run_would_do():
    live = tp.policy_text(inputs())
    pending = tp.status(TOKEN, answered(live), answered(json={}), inputs(extra={"groups": {"group:a": []}}), [])
    assert (pending["state"], pending["changes"], pending["lock"], pending["written"]) == ("pending", 1, False, "")
    edited = live.replace('"tests": [', '"randomizeClientPort": true,\n  "tests": [', 1)
    assert tp.status(TOKEN, answered(edited), LOCKED, inputs())["kind"] == "edited"
    another = tp.status(TOKEN, answered(live), LOCKED, inputs(proxmox_address="192.0.2.30"))
    assert (another["state"], another["kind"], another["setup"]) == ("refused", "another", "2d459f9e8eb3")
    assert "192.0.2" not in json.dumps(another), "another setup is named by its hash, never its address"
    hand = tp.status(TOKEN, answered('{"grants": []}'), LOCKED, inputs())
    assert (hand["state"], hand["kind"]) == ("refused", "unmarked")


def test_status_says_what_could_not_be_read():
    refused = tp.status(answered(status=401, json={"message": "invalid client"}), {"skipped": True}, {}, inputs())
    assert refused["state"] == "unread" and refused["why"].startswith("Tailscale refused the policy client (401)")
    broken = tp.status(TOKEN, answered("{"), LOCKED, inputs())
    assert broken["state"] == "unread" and broken["why"].startswith("Tailscale served a policy that does not parse")
    unlocked = tp.status(TOKEN, answered('{"grants": []}'), answered(status=403, json={"message": "no"}), inputs())
    assert unlocked["lock"] is None
    unasked = tp.status(TOKEN, answered('{"grants": []}'), {"skipped": True}, inputs(), lock=False)
    assert unasked["lock"] is None
    invalid = tp.status(TOKEN, answered('{"grants": []}'), LOCKED, inputs(login="not a login"))
    assert invalid["state"] == "invalid" and "tailscale_policy_login" in invalid["why"]
