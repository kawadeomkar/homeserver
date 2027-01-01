"""Unit tests for roles/proxmox_tailscale's filters: what node.yml reports for the admin console, which preferences
differ, and the node's state for just status, which keeps only the node's own entry of tailscale status --json.

The shapes are Tailscale 1.104.2's on a Proxmox host and nft 1.1.3's listing of the guard's table, captured on a real
host, with every address and name replaced: RFC 5737 for the LAN, built at run time for the tailnet's, since the leak
checks refuse a tailnet name or a CGNAT address written in the repository.
"""

import importlib.util
import json
from pathlib import Path

import jinja2
import pytest

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles" / "proxmox_tailscale"
_spec = importlib.util.spec_from_file_location(
    "proxmox_tailscale_filters", ROLE / "filter_plugins" / "proxmox_tailscale.py"
)
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)
_reads = importlib.util.spec_from_file_location("tailscale_read", ROLE / "library" / "tailscale_read.py")
reads = importlib.util.module_from_spec(_reads)
_reads.loader.exec_module(reads)

ROUTE = "192.0.2.0/24"
NAS = "192.0.2.10"
SUFFIX = "tail0example" + ".ts.net"
NODE_IPV4 = ".".join(["100", "64", "0", "20"])
PEER_IPV4 = ".".join(["100", "64", "0", "21"])
MAC_IPV4 = ".".join(["100", "64", "0", "30"])
LOGIN = "owner@example.com"
SETTINGS = {"accept-routes": False, "accept-dns": False, "ssh": False, "auto-update": False}


def tailscale_status(primary=(), tags=("tag:homeserver",), backend="Running", **self_more):
    """tailscale status --json as 1.104.2 prints it on the Proxmox host, with another device and its owner."""
    me = {
        "ID": "n1",
        "HostName": "pve",
        "DNSName": f"pve.{SUFFIX}.",
        "OS": "linux",
        "TailscaleIPs": [NODE_IPV4, ":".join(["fd7a", "115c", "a1e0", "", "14"])],
        "AllowedIPs": [f"{NODE_IPV4}/32"],
        "Online": True,
        "KeyExpiry": None,
        "PrimaryRoutes": list(primary) or None,
    }
    if tags:
        me["Tags"] = list(tags)
    me.update(self_more)
    return {
        "Version": "1.104.2-tc3430f0d2-g598b63867",
        "TUN": True,
        "BackendState": backend,
        "AuthURL": "",
        "TailscaleIPs": me["TailscaleIPs"],
        "Self": me,
        "Health": [],
        "MagicDNSSuffix": SUFFIX,
        "CurrentTailnet": {"Name": LOGIN, "StableID": "Texample", "MagicDNSSuffix": SUFFIX, "MagicDNSEnabled": True},
        "Peer": {"nodekey:peer": {"HostName": "laptop", "DNSName": f"laptop.{SUFFIX}.", "TailscaleIPs": [PEER_IPV4]}},
        "User": {"7": {"LoginName": LOGIN}},
        "CertDomains": None,
    }


PREFS = {
    "accept-dns": False,
    "accept-routes": False,
    "advertise-connector": False,
    "advertise-exit-node": False,
    "advertise-routes": ROUTE,
    "auto-update": False,
    "netfilter-mode": "on",
    "snat-subnet-routes": True,
    "ssh": False,
}

# nft list table inet tailnet_guard, as nft 1.1.3 lists it on the host (its counters and chains cut).
NFT_LISTING = f"""table inet tailnet_guard {{
\tcounter guarded_dropped {{
\t\tpackets 0 bytes 0
\t}}

\tset routes {{
\t\ttype ipv4_addr
\t\tflags interval
\t\tauto-merge
\t\telements = {{ {ROUTE} }}
\t}}

\tset guarded {{
\t\ttype ipv4_addr
\t\telements = {{ {NAS} }}
\t}}

\tset guarded_allow {{
\t\ttype ipv4_addr . inet_proto . inet_service
\t\telements = {{ {NAS} . tcp . 443 }}
\t}}
}}
"""


def ok(stdout):
    return {"rc": 0, "stdout": stdout if isinstance(stdout, str) else json.dumps(stdout), "stderr": ""}


def state(status=None, prefs=None, serve=None, table=NFT_LISTING, forwarding="1\n", routes=(ROUTE,), **more):
    return pt.status(
        ok(tailscale_status() if status is None else status),
        ok(PREFS if prefs is None else prefs),
        ok({} if serve is None else serve),
        ok(table) if table is not None else {"rc": 1, "stdout": "", "stderr": "Error: No such file or directory"},
        ok(forwarding),
        list(routes),
        ["tag:homeserver"],
        SETTINGS,
        [NAS],
        ["tcp/443"],
        **({"guard_routes": list(routes)} | more),
    )


def test_the_console_says_what_node_yml_always_said():
    """The same sentences node.yml's report wrote before they moved here, which just deploy prints."""
    found = pt.console(
        tailscale_status(tags=(), KeyExpiry="2027-04-15T00:00:00Z") | {"Health": ["UDP GRO is off"]},
        {"TCP": {"443": {}}},
        [ROUTE],
        ["tag:homeserver"],
        [NAS],
    )
    assert [c["text"] for c in found] == [
        f"Advertised but not approved, or served by another subnet router: {ROUTE}. Approve them in the admin "
        "console, or add the auto-approver from scripts/runbooks/tailscale.md.",
        "The node is tagged with nothing, not tag:homeserver. Tags change only by re-authenticating: edit them in the "
        "admin console (Machines, Edit ACL tags).",
        "The node key expires at 2027-04-15T00:00:00Z, and remote access with it: disable key expiry for the machine "
        "in the admin console.",
        "Tailscale Serve or Funnel is configured on the node. It connects from the node itself, with the address the "
        f"guarded hosts trust, which the guard cannot see: check that no target is one of {NAS}.",
        "Tailscale reports: UDP GRO is off",
    ]
    assert [c["kind"] for c in found] == ["routes", "tags", "expiry", "serve", "health"]


def test_the_console_is_quiet_for_a_node_as_configured():
    assert pt.console(json.dumps(tailscale_status(primary=[ROUTE])), "{}", [ROUTE], ["tag:homeserver"], [NAS]) == []


def test_the_console_judges_a_node_that_is_not_running_by_serve_and_health_alone():
    stopped = tailscale_status(tags=(), backend="Stopped") | {"Health": ["Tailscale is stopped."]}
    assert [c["kind"] for c in pt.console(stopped, "", [ROUTE], ["tag:homeserver"], [])] == ["health"]


@pytest.mark.parametrize(
    "prefs, differ",
    [
        (PREFS, []),
        (PREFS | {"advertise-routes": [ROUTE]}, []),
        (PREFS | {"advertise-routes": ""}, ["advertise-routes"]),
        (PREFS | {"accept-dns": True}, ["accept-dns"]),
        ({k: v for k, v in PREFS.items() if k != "ssh"}, ["ssh"]),
    ],
    ids=["same", "routes-as-a-list", "no-routes", "a-setting", "unknown-to-tailscale"],
)
def test_which_preferences_differ(prefs, differ):
    assert pt.differ(json.dumps(prefs), [ROUTE], SETTINGS) == differ


def test_the_node_as_make_status_reads_it():
    found = state()
    assert found == {
        "wanted_routes": [ROUTE],
        "wanted_tags": ["tag:homeserver"],
        "guard_hosts": [NAS],
        "guard_allow": ["tcp/443"],
        "guard_allow_from": {},
        "guard_routes": [ROUTE],
        "installed": True,
        "running": True,
        "backend": "Running",
        "version": "1.104.2",
        "suffix": SUFFIX,
        "dns_name": f"pve.{SUFFIX}",
        "addresses": [NODE_IPV4, ":".join(["fd7a", "115c", "a1e0", "", "14"])],
        "tags": ["tag:homeserver"],
        "key_expiry": "",
        "routes": [{"route": ROUTE, "wanted": True, "advertised": True, "served": False}],
        "prefs_read": True,
        "differ": [],
        "settings": SETTINGS,
        "snat": True,
        "serve": False,
        "health": [],
        "guard": {"loaded": True, "routes": [ROUTE], "guarded": [NAS], "allow": {NAS: ["tcp/443"]}, "allow_from": {}},
        "forwarding": True,
        "path": {"direct": 0, "relayed": {}, "peer_relay": 0, "idle": 0, "home": ""},
        "port": {"listens": None, "wanted": 0},
        "console": [pt.console(tailscale_status(), {}, [ROUTE], ["tag:homeserver"], [NAS])[0]],
    }


def test_no_other_device_login_or_tailnet_name_is_kept():
    text = json.dumps(state())
    for kept_out in (LOGIN, "laptop", PEER_IPV4, "Texample"):
        assert kept_out not in text


def test_the_guard_as_the_role_writes_it_reads_as_nft_lists_it():
    template = (ROLE / "templates" / "tailnet-guard.nft.j2").read_text()
    rendered = (
        jinja2.Environment(trim_blocks=True)
        .from_string(template)
        .render(
            proxmox_tailscale_advertise_routes=[ROUTE],
            proxmox_tailscale_guard_hosts=[NAS, "192.0.2.11"],
            proxmox_tailscale_guard_allow=["tcp/443"],
        )
    )
    assert state(table=rendered)["guard"] == {
        "loaded": True,
        "routes": [ROUTE],
        "guarded": [NAS, "192.0.2.11"],
        "allow": {NAS: ["tcp/443"], "192.0.2.11": ["tcp/443"]},
        "allow_from": {},
    }
    # A node without routes: an empty routes set, no elements line.
    empty = (
        jinja2.Environment(trim_blocks=True)
        .from_string(template)
        .render(
            proxmox_tailscale_advertise_routes=[], proxmox_tailscale_guard_hosts=[], proxmox_tailscale_guard_allow=[]
        )
    )
    assert state(table=empty, routes=())["guard"] == {
        "loaded": True,
        "routes": [],
        "guarded": [],
        "allow": {},
        "allow_from": {},
    }


def test_what_one_tailnet_client_may_reach_reads_as_configured():
    """A Mac that backs up over the tailnet: the guard lets its tailnet address alone through to the NAS's SMB at each
    of the NAS's addresses. Each element is written once, however often the configuration gives it, which nft would
    refuse otherwise, and the rule that matches them sits in the guarded hosts' chain, before its drop. nft's listing of
    the table, as the role wrote it, reads back as the configuration, so just status compares the two."""
    template = (ROLE / "templates" / "tailnet-guard.nft.j2").read_text()
    entries = [
        {"source": MAC_IPV4, "host": NAS, "port": "tcp/445"},
        {"source": MAC_IPV4, "host": "192.0.2.11", "port": "tcp/445"},
        {"source": MAC_IPV4, "host": NAS, "port": "tcp/445"},
    ]
    rendered = (
        jinja2.Environment(trim_blocks=True)
        .from_string(template)
        .render(
            proxmox_tailscale_advertise_routes=[ROUTE],
            proxmox_tailscale_guard_hosts=[NAS, "192.0.2.11"],
            proxmox_tailscale_guard_allow=["tcp/443"],
            proxmox_tailscale_guard_allow_from=entries,
        )
    )
    assert rendered.count(f"{MAC_IPV4} . {NAS} . tcp . 445,") == 1
    chain = rendered.split("chain tailnet_to_guarded {")[1]
    rule = "ip saddr . ip daddr . meta l4proto . th dport @guarded_allow_from accept"
    assert rule in chain and chain.index(rule) < chain.index('counter name "guarded_dropped" drop')
    found = state(table=rendered)["guard"]["allow_from"]
    assert found == {NAS: [f"tcp/445 from {MAC_IPV4}"], "192.0.2.11": [f"tcp/445 from {MAC_IPV4}"]}
    assert found == pt.allow_from(entries)
    # nft's own listing puts the elements on lines of their own.
    listed = (
        "\n\tset guarded_allow_from {\n"
        "\t\ttype ipv4_addr . ipv4_addr . inet_proto . inet_service\n"
        f"\t\telements = {{ {MAC_IPV4} . {NAS} . tcp . 445,\n"
        f"\t\t\t     {MAC_IPV4} . 192.0.2.11 . tcp . 445 }}\n"
        "\t}\n}\n"
    )
    listing = NFT_LISTING.replace("\n}\n", listed)
    assert state(table=listing)["guard"]["allow_from"] == found
    assert pt.allow_from([]) == {} and state(table=NFT_LISTING)["guard"]["allow_from"] == {}


def test_routes_advertised_wider_than_given():
    """The node advertises the LAN one bit wider, so a Mac on the LAN keeps its own, more specific route there; each
    wider route once, whichever half of it was given. What is no IPv4 network in CIDR form, or narrower than the bits
    allow, stays as given, for the role's input check to refuse."""
    other_half = ".".join(["192", "0", "3", "0"]) + "/24"
    everything = ".".join(["0", "0", "0", "0"]) + "/0"
    assert pt.wider([ROUTE], 1) == ["192.0.2.0/23"]
    assert pt.wider([other_half], 1) == ["192.0.2.0/23"]
    assert pt.wider([ROUTE, other_half], 1) == ["192.0.2.0/23"]
    assert pt.wider([ROUTE], 2) == [".".join(["192", "0", "0", "0"]) + "/22"]
    assert pt.wider([ROUTE, ROUTE], 0) == [ROUTE]
    assert pt.wider([everything, "192.0.2.1/24", "2001:db8::/32"], 1) == [everything, "192.0.2.1/24", "2001:db8::/32"]
    assert pt.wider([ROUTE], True) == pt.wider([ROUTE], "1") == pt.wider([ROUTE], -1) == [ROUTE]
    assert pt.wider(ROUTE, 1) == pt.wider(None, 1) == []


def test_a_route_is_taken_only_in_cidr_form_as_ipaddress_writes_it():
    """A bare address, a netmask, a blank, a trailing newline, a leading zero or host bits: tailscale set refuses a
    prefix with host bits, and the rest would reach the policy's auto-approver as some other network. IPv6 routes have
    a sentence of their own. roles/tailscale_policy refuses the same (test_tailscale_policy_filters.py)."""
    netmask = "192.0.2.0/" + ".".join(["255"] * 3 + ["0"])
    wrong = ["192.0.2.20", netmask, " 192.0.2.0/24", "192.0.2.0/24\n", "192.0.2.0/024", "192.0.2.5/24"]
    assert pt.malformed_routes([ROUTE, *wrong, "2001:db8::/32", "198.51.100.0/25"]) == wrong
    assert pt.malformed_routes(ROUTE) == pt.malformed_routes(None) == []


def test_a_node_that_advertises_wider_than_its_guard_forwards():
    """Advertised one bit wider, the node's routes are the wider prefix, which the guard's table never holds: it keeps
    to the LAN's own."""
    found = state(
        prefs=PREFS | {"advertise-routes": "192.0.2.0/23"},
        status=tailscale_status(primary=["192.0.2.0/23"]),
        routes=("192.0.2.0/23",),
        guard_routes=[ROUTE],
    )
    assert found["routes"] == [{"route": "192.0.2.0/23", "wanted": True, "advertised": True, "served": True}]
    assert found["guard"]["routes"] == found["guard_routes"] == [ROUTE]
    assert found["wanted_routes"] == ["192.0.2.0/23"] and found["differ"] == [] and found["console"] == []


def test_a_guard_that_is_not_loaded_and_forwarding_off():
    found = state(table=None, forwarding="0\n")
    assert found["guard"] == {"loaded": False} and found["forwarding"] is False


def test_routes_advertised_and_served_or_only_wanted():
    served = state(status=tailscale_status(primary=[ROUTE]))
    assert served["routes"] == [{"route": ROUTE, "wanted": True, "advertised": True, "served": True}]
    assert served["console"] == []
    unadvertised = state(prefs=PREFS | {"advertise-routes": ""})
    assert unadvertised["routes"] == [{"route": ROUTE, "wanted": True, "advertised": False, "served": False}]
    assert unadvertised["differ"] == ["advertise-routes"]


@pytest.mark.parametrize(
    "read, expected",
    [
        (
            {"rc": 1, "stdout": "", "stderr": "failed to connect to local tailscaled; it doesn't appear to be running"},
            {
                "installed": True,
                "running": False,
                "why": "failed to connect to local tailscaled; it doesn't appear to be running",
            },
        ),
        (
            {"rc": 2, "stdout": "", "msg": "[Errno 2] No such file or directory: b'tailscale'"},
            {"installed": False, "running": False, "why": "[Errno 2] No such file or directory: b'tailscale'"},
        ),
        (
            {"unreachable": True, "msg": "Failed to connect to the host via ssh"},
            {"unread": "Failed to connect to the host via ssh"},
        ),
    ],
    ids=["tailscaled-down", "not-installed", "host-unreachable"],
)
def test_a_node_whose_tailscale_does_not_answer(read, expected):
    skipped = {"skipped": True}
    found = pt.status(
        read, skipped, skipped, skipped, skipped, [ROUTE], ["tag:homeserver"], SETTINGS, [NAS], ["tcp/443"]
    )
    assert {
        k: v
        for k, v in found.items()
        if k not in ("wanted_routes", "wanted_tags", "guard_hosts", "guard_allow", "guard_allow_from", "guard_routes")
    } == expected


# What the package writes, which its unit passes as --port=$PORT.
DEFAULTS = '# Set the port to listen on for incoming VPN packets.\nPORT="41641"\n\nFLAGS=""\n'


def peer(name, **more):
    """Another device, as 1.104.7 lists it: offline and idle unless told."""
    return {"HostName": name, "TailscaleIPs": [PEER_IPV4], "Online": False, "Active": False, "CurAddr": ""} | more


def with_peers(*peers, **self_more):
    out = tailscale_status(Relay="sfo", **self_more)
    out["Peer"] = {f"nodekey:{p['HostName']}": p for p in peers}
    return out


def test_the_path_counts_the_peers_by_how_they_are_reached():
    status = with_peers(
        peer("mac", Online=True, Active=True, CurAddr="198.51.100.7:41641", Relay="sfo"),
        peer("phone", Online=True, Active=True, Relay="fra"),
        peer("tablet", Online=True, Active=True, Relay="fra"),
        peer("laptop", Online=True, Active=True, PeerRelay="192.0.2.60:40000:7", Relay="sfo"),
        peer("desktop", Online=True, Relay="sfo"),
        peer("old", Relay="sfo"),
    )
    assert pt.path(status) == {"direct": 1, "relayed": {"fra": 2}, "peer_relay": 1, "idle": 1, "home": "sfo"}


def test_the_path_makes_no_claim_about_the_nat():
    """tailscale netcheck probes from ports of its own, never from the one tailscaled listens on, which is the one the
    router's rule names, so what it says of the NAT's mapping is not the node's: nothing runs it, and the path says
    nothing of the NAT."""
    assert all(argv[:2] != ["tailscale", "netcheck"] for argv in reads.READS.values()), reads.READS
    found = state(status=with_peers(peer("mac", Online=True, Active=True, CurAddr="198.51.100.7:41641")))
    assert found["path"] == {"direct": 1, "relayed": {}, "peer_relay": 0, "idle": 0, "home": "sfo"}


def test_the_path_keeps_no_address_or_name():
    status = with_peers(peer("mac", Online=True, Active=True, CurAddr="198.51.100.7:41641"))
    text = json.dumps(pt.path(status))
    for kept_out in ("mac", "198.51.100.7", PEER_IPV4):
        assert kept_out not in text


@pytest.mark.parametrize(
    ("text", "port"),
    [
        pytest.param(DEFAULTS, 41641, id="package"),
        pytest.param("PORT=41642\n", 41642, id="bare"),
        pytest.param("export PORT='41643'  # moved\n", 41643, id="export"),
        pytest.param('PORT="41641"\nPORT="41644"\n', 41644, id="last-wins"),
        pytest.param('# PORT="41645"\nFLAGS=""\n', 0, id="commented"),
        pytest.param('PORT="0"\n', 0, id="random"),
        pytest.param('PORT=""\n', 0, id="empty"),
        pytest.param('PORT="41641\n', 0, id="unbalanced"),
        pytest.param(None, None, id="unread"),
    ],
)
def test_the_port_tailscaled_listens_on(text, port):
    assert pt.listens(text) == port


def port_items(defaults, port):
    items = pt.console(tailscale_status(), {}, [], ["tag:homeserver"], [], defaults, port, "/etc/default/tailscaled")
    return [i["text"] for i in items if i["kind"] == "port"]


def test_a_port_other_than_the_rules_is_reported():
    (text,) = port_items('PORT="41642"\n', 41641)
    assert text.startswith(
        "tailscaled on the node listens on port 41642 (PORT in /etc/default/tailscaled), not 41641, the port the "
        "router's rule for direct connections names, so peers behind NAT relay."
    ), text
    assert "tailscale_port in group_vars/all/local.yml, then just deploy router --tags opnsense_nat" in text
    (text,) = port_items('PORT="0"\n', 41641)
    assert text.startswith("tailscaled on the node listens on a random port (no PORT in /etc/default/tailscaled)")


@pytest.mark.parametrize(
    ("defaults", "port"),
    [
        pytest.param(DEFAULTS, 41641, id="the-same"),
        pytest.param('PORT="41642"\n', 0, id="no-rule"),
        pytest.param(None, 41641, id="unread"),
    ],
)
def test_no_port_is_reported_when_it_agrees_or_cannot_be_told(defaults, port):
    assert port_items(defaults, port) == []


def test_the_node_as_make_status_reads_it_with_its_path_and_port():
    status = with_peers(peer("mac", Online=True, Active=True, Relay="sfo"))
    found = state(status=status, defaults_read=ok('PORT="41642"\n'), port=41641)
    assert found["path"] == {"direct": 0, "relayed": {"sfo": 1}, "peer_relay": 0, "idle": 0, "home": "sfo"}
    assert found["port"] == {"listens": 41642, "wanted": 41641}
    assert [i["kind"] for i in found["console"]].count("port") == 1
    failed = {"rc": 1, "stdout": "", "stderr": "", "msg": "No such file or directory"}
    found = state(status=status, defaults_read=failed, port=41641)
    assert found["port"]["listens"] is None
    assert "port" not in [i["kind"] for i in found["console"]]


# The package's unit runs tailscaled --port=${PORT} $FLAGS, and tailscaled, like any Go program reading its flags,
# keeps the last --port (or -port) it is given, as --port=N or --port N: a port in FLAGS is the one it listens on.
@pytest.mark.parametrize(
    ("text", "port"),
    [
        pytest.param('PORT="41641"\nFLAGS="--port=41642"\n', 41642, id="equals"),
        pytest.param('PORT="41641"\nFLAGS="--port 41642"\n', 41642, id="space"),
        pytest.param('PORT="41641"\nFLAGS="--tun=userspace-networking -port=41642 -verbose=1"\n', 41642, id="dash"),
        pytest.param('PORT="41641"\nFLAGS="--port=41642 --port 41643"\n', 41643, id="the-last"),
        pytest.param('FLAGS="--port=41642"\nPORT="41641"\n', 41642, id="flags-first-in-the-file"),
        pytest.param('PORT="41700"\nFLAGS="--port 41641"\n', 41641, id="back-on-the-rules"),
        pytest.param('PORT="41641"\nFLAGS="--port=0"\n', 0, id="random"),
        pytest.param('PORT="41641"\nFLAGS="--tun=userspace-networking"\n', 41641, id="no-port-in-flags"),
    ],
)
def test_the_port_is_the_last_one_tailscaled_is_given(text, port):
    assert pt.listens(text) == port


def test_a_port_in_flags_is_reported_in_the_same_words_by_both():
    """The host's play and just status report the port through console(), so in the same words."""
    defaults = 'PORT="41641"\nFLAGS="--port=41642"\n'
    (text,) = port_items(defaults, 41641)
    assert text.startswith(
        "tailscaled on the node listens on port 41642 (--port in FLAGS in /etc/default/tailscaled), not 41641, the "
        "port the router's rule for direct connections names"
    ), text
    found = state(status=tailscale_status(), defaults_read=ok(defaults), port=41641)
    assert [i["text"] for i in found["console"] if i["kind"] == "port"] == [text]
    assert found["port"] == {"listens": 41642, "wanted": 41641}
    # PORT elsewhere, FLAGS putting it back on the rule's port: nothing to do.
    assert port_items('PORT="41700"\nFLAGS="--port 41641"\n', 41641) == []
