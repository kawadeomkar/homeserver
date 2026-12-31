"""The judgments roles/proxmox_tailscale makes in Python, so that its own runs and just status say the same thing:

- proxmox_tailscale_wider: the routes as the node advertises them, wider than given (vars/main.yml);
- proxmox_tailscale_differ: which of the node's preferences differ from the role's, which node.yml then sets;
- proxmox_tailscale_console: what only the tailnet's admin console, or the owner on the node, can fix, which node.yml
  reports on every run and just status lists;
- proxmox_tailscale_status: the node's Tailscale, its guard and its forwarding, for just status (tasks/status.yml).

tailscale status --json lists every device and login on the tailnet. Only the node's own entry is ever kept: no other
device, login or the tailnet's name (a login's address, for a personal tailnet) leaves these functions. Of the other
devices, the path counts them and names the DERP regions they relay through, nothing else.
"""

import ipaddress
import json
import re
import shlex

# A set of the guard's table and its elements, as nft lists it and as the role writes it (one element a line, each
# followed by a comma). The lines before the elements hold no braces.
TABLE_SET = re.compile(r"set\s+(\w+)\s*\{[^{}]*?elements\s*=\s*\{([^{}]*)\}", re.S)


def _json(value):
    """A command's JSON output as a dict, {} for anything else (no output, an error, a list)."""
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _advertised(prefs):
    """advertise-routes, whether tailscale writes it as a list or a comma-separated string."""
    routes = prefs.get("advertise-routes") or ""
    routes = routes.split(",") if isinstance(routes, str) else routes
    return [str(r).strip() for r in routes if str(r).strip()]


def differ(prefs, routes, settings):
    """The preferences that differ from the role's, by tailscale set's flag name: advertise-routes compared as a set
    of routes, then every setting the role keeps. A setting tailscale does not know reads as different, and tailscale
    set then names it."""
    prefs = _json(prefs)
    out = []
    if sorted(_advertised(prefs)) != sorted(str(r) for r in routes or []):
        out.append("advertise-routes")
    return out + [key for key, value in (settings or {}).items() if key not in prefs or prefs[key] != value]


def _port(defaults):
    """(the UDP port tailscaled listens on, the setting it comes from: PORT or FLAGS) from its environment file
    (/etc/default/tailscaled, which the package writes with PORT="41641"). The package's unit runs tailscaled
    --port=${PORT} $FLAGS, and tailscaled, like any Go program reading its flags, keeps the last --port (or -port) it
    is given, as --port=N or --port N: so the last PORT the file sets, unless the last FLAGS it sets names a port, the
    last of which wins. 0 for none, or 0, which has tailscaled pick a port at random; None when the file was not
    read."""
    if defaults is None:
        return None, ""
    found = {}
    for line in str(defaults).splitlines():
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        for word in words[1:] if words[:1] == ["export"] else words:
            name, equals, value = word.partition("=")
            if equals and name in ("PORT", "FLAGS"):
                found[name] = value
    port, source = found.get("PORT", ""), "PORT"
    try:
        flags = shlex.split(found.get("FLAGS", ""))
    except ValueError:
        flags = []
    for i, flag in enumerate(flags):
        name, equals, value = flag.partition("=")
        if name in ("--port", "-port"):
            port, source = value if equals else (flags[i + 1] if i + 1 < len(flags) else ""), "FLAGS"
    return (int(port) if port.isdigit() else 0), source


def listens(defaults):
    """The UDP port tailscaled listens on, from its environment file's PORT and FLAGS (_port), 0 for a port picked at
    random, and None when the file was not read."""
    return _port(defaults)[0]


def console(status, serve, routes, tags, guard_hosts, defaults=None, port=0, defaults_file="/etc/default/tailscaled"):
    """What only the admin console, or the owner on the node, can fix, each {kind, text}: routes the node advertises
    but does not serve, tags other than the role's, a node key that expires, a Serve configuration, a port other than
    the one a rule elsewhere names (`port`, 0 for none, against `defaults`, the environment file's text, None when
    unread), and Tailscale's own health warnings. `status` and `serve` are tailscale status --json's and serve status
    --json's output."""
    status, serve = _json(status), _json(serve)
    running = status.get("BackendState") == "Running"
    me = status.get("Self") or {}
    primary = me.get("PrimaryRoutes") or []
    node_tags = me.get("Tags") or []
    tags = list(tags or [])
    out = []
    unapproved = [str(r) for r in routes or [] if str(r) not in primary]
    if running and unapproved:
        out.append(
            {
                "kind": "routes",
                "text": "Advertised but not approved, or served by another subnet router: "
                + ", ".join(unapproved)
                + ". Approve them in the admin console, or add the auto-approver from scripts/runbooks/tailscale.md.",
            }
        )
    if running and sorted(node_tags) != sorted(tags):
        out.append(
            {
                "kind": "tags",
                "text": f"The node is tagged {', '.join(node_tags) if node_tags else 'with nothing'}, not "
                f"{', '.join(tags)}. Tags change only by re-authenticating: edit them in the admin console (Machines, "
                "Edit ACL tags).",
            }
        )
    if running and me.get("KeyExpiry"):
        out.append(
            {
                "kind": "expiry",
                "text": f"The node key expires at {me['KeyExpiry']}, and remote access with it: disable key expiry for "
                "the machine in the admin console.",
            }
        )
    if serve:
        out.append(
            {
                "kind": "serve",
                "text": "Tailscale Serve or Funnel is configured on the node. It connects from the node itself, with "
                "the address the guarded hosts trust, which the guard cannot see: check that no target is one of "
                + (", ".join(guard_hosts or []) or "them")
                + ".",
            }
        )
    port = int(port or 0)
    found, source = _port(defaults)
    if port and found is not None and found != port:
        where = f"port {found}" if found else "a random port"
        if source == "FLAGS":
            where += f" (--port in FLAGS in {defaults_file})"
        else:
            where += f" (PORT in {defaults_file})" if found else f" (no PORT in {defaults_file})"
        out.append(
            {
                "kind": "port",
                "text": f"tailscaled on the node listens on {where}, not {port}, the port the router's rule for direct "
                "connections names, so peers behind NAT relay. Make the two agree (in this repo: tailscale_port in "
                "group_vars/all/local.yml, then just deploy router --tags opnsense_nat).",
            }
        )
    out += [{"kind": "health", "text": f"Tailscale reports: {warning}"} for warning in status.get("Health") or []]
    return out


def path(status):
    """How the node reaches its peers, counted, from tailscale status --json: the peers it has a session with, direct
    (a current address) or relayed, through a peer relay or a DERP region, by region; the peers online it has no
    session with; and its own DERP region. It says nothing of the NAT in front: tailscale netcheck, which measures it,
    probes from ports of its own, never from the one tailscaled listens on and the router's rule names, so what it
    finds is not what the node's own traffic meets."""
    status = _json(status)
    out = {"direct": 0, "relayed": {}, "peer_relay": 0, "idle": 0}
    for peer in (status.get("Peer") or {}).values():
        if not isinstance(peer, dict) or not (peer.get("Active") or peer.get("Online")):
            continue
        if not peer.get("Active"):
            out["idle"] += 1
        elif peer.get("CurAddr"):
            out["direct"] += 1
        elif peer.get("PeerRelay"):
            out["peer_relay"] += 1
        else:
            region = str(peer.get("Relay") or "") or "unknown"
            out["relayed"][region] = out["relayed"].get(region, 0) + 1
    return out | {"home": str((status.get("Self") or {}).get("Relay") or "")}


def _table(text):
    """The guard's sets as loaded: the routes, the guarded hosts, what each guarded host still allows, and what it
    allows one tailnet client alone, as allow_from's words: <protocol>/<port> from <client>."""
    sets = {
        name: [e.strip() for e in body.replace("\n", " ").split(",") if e.strip()]
        for name, body in TABLE_SET.findall(text or "")
    }
    allow = {}
    for entry in sets.get("guarded_allow", []):
        parts = [p.strip() for p in entry.split(" . ")]
        if len(parts) == 3:
            allow.setdefault(parts[0], []).append(f"{parts[1]}/{parts[2]}")
    allow_from = {}
    for entry in sets.get("guarded_allow_from", []):
        parts = [p.strip() for p in entry.split(" . ")]
        if len(parts) == 4:
            allow_from.setdefault(parts[1], []).append(f"{parts[2]}/{parts[3]} from {parts[0]}")
    return {
        "routes": sets.get("routes", []),
        "guarded": sets.get("guarded", []),
        "allow": allow,
        "allow_from": allow_from,
    }


def allow_from(entries):
    """proxmox_tailscale_guard_allow_from as the guard's listing reads (_table's allow_from): what each guarded host
    allows one tailnet client alone, sorted, so the configuration and the loaded table compare."""
    out = {}
    for entry in entries or []:
        if isinstance(entry, dict):
            out.setdefault(str(entry.get("host")), set()).add(f"{entry.get('port')} from {entry.get('source')}")
    return {host: sorted(words) for host, words in out.items()}


def wider(routes, bits=0):
    """Each route as the node advertises it, bits wider than given: 192.0.2.0/24, one bit wider, is 192.0.2.0/23,
    which a Mac on the LAN itself, with its own route to the /24, never prefers. Each once, in order. A route that is
    no IPv4 network in CIDR form, or narrower than bits allow, stays as given, for tasks/main.yml's check to refuse."""
    widen = bits if isinstance(bits, int) and not isinstance(bits, bool) and bits > 0 else 0
    out = []
    for route in routes if isinstance(routes, (list, tuple)) else []:
        text = str(route)
        try:
            network = ipaddress.IPv4Network(text)
            if widen and widen <= network.prefixlen:
                text = str(network.supernet(prefixlen_diff=widen))
        except ValueError:
            pass
        if text not in out:
            out.append(text)
    return out


def malformed_routes(routes):
    """The routes, IPv6 apart, that are no IPv4 network in CIDR form as ipaddress writes it back: a bare address, a
    netmask, a blank, a leading zero, a trailing newline or host bits set. tailscale set refuses a prefix with host
    bits, and the rest would reach the tailnet policy's auto-approver as some other network. roles/tailscale_policy,
    whose play runs first in proxmox.yml, takes the same routes and no others (its _cidr). IPv6 routes are refused by a
    sentence of their own (tasks/main.yml)."""
    out = []
    for route in routes if isinstance(routes, (list, tuple)) else []:
        text = str(route)
        if ":" in text:
            continue
        try:
            written = str(ipaddress.IPv4Network(text))
        except ValueError:
            written = None
        if written != text:
            out.append(text)
    return out


def _ok(result):
    return isinstance(result, dict) and result.get("rc") == 0


def _why(result):
    """The first line of why a read failed."""
    result = result if isinstance(result, dict) else {}
    text = (result.get("stderr") or result.get("msg") or "").strip()
    return text.splitlines()[0] if text else "it failed"


def status(
    status_read,
    prefs_read=None,
    serve_read=None,
    table_read=None,
    forwarding_read=None,
    routes=(),
    tags=(),
    settings=None,
    guard_hosts=(),
    guard_allow=(),
    guard_allow_from=(),
    guard_routes=(),
    defaults_read=None,
    port=0,
    defaults_file="/etc/default/tailscaled",
):
    """The node as just status reports it, from tasks/status.yml's reads (each of tailscale_read's results, or the
    task's own result when the host did not answer): tailscale status --json, get --json, serve status --json, nft list
    table inet tailnet_guard, sysctl -n net.ipv4.ip_forward and tailscaled's environment file. Only the node's own entry
    of the status is kept, and of the others only the path's counts. routes are the ones the node advertises,
    guard_routes the ones its guard lets tailnet clients reach: narrower, or the same."""
    routes = [str(r) for r in routes or []]
    out = {
        "wanted_routes": routes,
        "wanted_tags": list(tags or []),
        "guard_hosts": list(guard_hosts or []),
        "guard_allow": list(guard_allow or []),
        "guard_allow_from": allow_from(guard_allow_from),
        "guard_routes": [str(r) for r in guard_routes or []],
    }
    read = status_read if isinstance(status_read, dict) else {}
    if read.get("unreachable"):
        return {**out, "unread": read.get("msg") or "it did not answer"}
    if not _ok(read):
        why = _why(read)
        installed = "No such file" not in why and read.get("rc") != 127
        return {**out, "installed": installed, "running": False, "why": why}
    state = _json(read.get("stdout"))
    me = state.get("Self") or {}
    prefs = _json(prefs_read.get("stdout")) if _ok(prefs_read) else {}
    advertised = _advertised(prefs)
    primary = me.get("PrimaryRoutes") or []
    table = table_read if isinstance(table_read, dict) else {}
    forwarding = (forwarding_read or {}).get("stdout", "").strip() if _ok(forwarding_read) else ""
    defaults = (defaults_read or {}).get("stdout", "") if _ok(defaults_read) else None
    found = listens(defaults)
    out.update(
        {
            "installed": True,
            "running": True,
            "backend": state.get("BackendState") or "",
            "version": (state.get("Version") or "").split("-")[0],
            "suffix": state.get("MagicDNSSuffix") or "",
            "dns_name": (me.get("DNSName") or "").rstrip("."),
            "addresses": list(me.get("TailscaleIPs") or []),
            "tags": list(me.get("Tags") or []),
            "key_expiry": me.get("KeyExpiry") or "",
            "routes": [
                {"route": r, "wanted": r in routes, "advertised": r in advertised, "served": r in primary}
                for r in sorted(set(routes) | set(advertised))
            ],
            "prefs_read": _ok(prefs_read),
            "differ": differ(prefs, routes, settings) if _ok(prefs_read) else [],
            "settings": {key: prefs.get(key) for key in settings or {}} if _ok(prefs_read) else {},
            "snat": prefs.get("snat-subnet-routes", True),
            "serve": bool(_json(serve_read.get("stdout"))) if _ok(serve_read) else False,
            "health": list(state.get("Health") or []),
            "guard": {"loaded": True, **_table(table.get("stdout"))} if _ok(table) else {"loaded": False},
            "forwarding": {"1": True, "0": False}.get(forwarding),
            "path": path(state),
            "port": {"listens": found, "wanted": int(port or 0)},
            "console": console(
                state,
                (serve_read or {}).get("stdout") if _ok(serve_read) else {},
                routes,
                tags,
                guard_hosts,
                defaults,
                port,
                defaults_file,
            ),
        }
    )
    return out


class FilterModule:
    def filters(self):
        return {
            "proxmox_tailscale_differ": differ,
            "proxmox_tailscale_console": console,
            "proxmox_tailscale_status": status,
            "proxmox_tailscale_wider": wider,
            "proxmox_tailscale_malformed_routes": malformed_routes,
        }
