"""The tailnet's policy, rendered in Python, for roles/tailscale_policy's tasks and its tests:

- tailscale_policy_errors: what the role refuses in its inputs, each problem a sentence naming the variable to change,
  the extras' merge included;
- tailscale_policy_text: the whole policy as HuJSON, the project's base and then the user's extras, each entry under a
  comment saying what it is for, and the marker that records what was written;
- tailscale_policy_plan: what a run does with the tailnet's live policy, as Tailscale's API serves it: nothing, write,
  or refuse a policy saved elsewhere since (README.md, "The write");
- tailscale_policy_api_error: what an answer of Tailscale's API means, a sentence, or "" when it is what was asked for;
- tailscale_policy_status: what just status says of the tailnet's policy, from the status entry point's reads.

The inputs are one mapping, as tasks/main.yml builds it from the role's variables: tag, routes, wider, nas,
proxmox_address, macs, login and extra (README.md, "Variables"). The base is scripts/runbooks/tailscale.md's section 1,
every variant of it, as code; the extras merge into it by the rules of the README's "Your own entries".
"""

import hashlib
import ipaddress
import json
import re
import textwrap

# The policy's sections whose entries are named (a mapping) and those whose entries are a list. A section of
# autoApprovers is one or the other too. Any other top-level key passes through as given.
MAPPINGS = ("tagOwners", "groups", "hosts", "ipsets", "postures")
LISTS = ("grants", "ssh", "tests", "nodeAttrs", "acls")
APPROVERS = {"routes": "map", "exitNode": "list"}

EXTRA = "From tailscale_policy_extra in group_vars/all/local.yml."
HEADER = (
    "The tailnet's policy, written by roles/tailscale_policy of the homeserver repository (just deploy tailnet) from",
    "group_vars/all/local.yml: the project's entries for the Proxmox host, then your own, from tailscale_policy_extra",
    "there. Change it there and run it again, never here: the marker below records the setup that wrote it and what it",
    "wrote, and the next run refuses a policy saved anywhere else since.",
)
# The marker's line: the setup, named by its Proxmox host's address, and the SHA-256 of what it wrote, as parsed JSON
# (digest). Tailscale serves a policy's comments as they were saved (README.md, "What was seen on the real tailnet").
MARKER = re.compile(r"(?m)^[ \t]*// homeserver marker: setup=(\S+) sha256=([0-9a-f]{64})[ \t]*$")
# A backup's name, the UTC time of the write it was taken before (tasks/api.yml).
BACKUP = re.compile(r"(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z\.hujson")

TAG = re.compile(r"tag:[A-Za-z0-9][A-Za-z0-9-]*\Z")
LOGIN = re.compile(r"[^@\s]+@[^@\s]+\Z")
MAC_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,15}\Z")

# The ports the owner's login must never reach on the NAS: NFS, the port mapper, SSH and SMB.
NAS_DENIED = (2049, 111, 22, 445)


class Section:
    """A part of the policy as written: its key (None for the whole policy, or an entry of a list), its kind (map,
    list, or value: a JSON value on one line), the comment lines above it, and its entries, each a Section. extra: it
    came from tailscale_policy_extra."""

    def __init__(self, key, kind, comment=(), entries=(), value=None, extra=False):
        self.key = key
        self.kind = kind
        self.comment = tuple(comment)
        self.entries = list(entries)
        self.value = value
        self.extra = extra

    def data(self):
        """What the section says, as parsed JSON."""
        if self.kind == "value":
            return self.value
        if self.kind == "map":
            return {entry.key: entry.data() for entry in self.entries}
        return [entry.data() for entry in self.entries]


def _value(key, value, comment=(), extra=False):
    return Section(key, "value", comment, value=value, extra=extra)


def _plain(value):
    """value as plain JSON types: the role passes Ansible's own mappings and strings."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    return str(value)


def _list(inputs, key):
    value = inputs.get(key)
    return value if isinstance(value, list) else []


def _ipv4(text):
    try:
        return str(ipaddress.IPv4Address(str(text).strip()))
    except ValueError:
        return None


def _network(text):
    try:
        return ipaddress.IPv4Network(str(text).strip())
    except ValueError:
        return None


def _cidr(text):
    """text as an IPv4 network in CIDR form, or None unless it is written as ipaddress writes that network back: a
    prefix length, and no blank, netmask, leading zero, trailing newline or host bits. roles/proxmox_tailscale takes
    the same routes and no others (its proxmox_tailscale_malformed_routes): this play runs first in proxmox.yml, so a
    route the host's play refused would otherwise have the policy written for it first."""
    try:
        network = ipaddress.IPv4Network(text)
    except (TypeError, ValueError):
        return None
    return network if str(network) == text else None


def _wider(routes, bits):
    """Each route bits wider, as roles/proxmox_tailscale advertises it (its proxmox_tailscale_wider), each once."""
    out = []
    for route in routes:
        network = _network(route)
        if network is None:
            continue
        text = str(network.supernet(prefixlen_diff=bits)) if 0 < bits <= network.prefixlen else str(network)
        if text not in out:
            out.append(text)
    return out


def _input_errors(inputs):
    out = []
    names = {
        "tag": "tailscale_policy_tag",
        "routes": "tailscale_policy_routes",
        "wider": "tailscale_policy_routes_wider",
        "nas": "tailscale_policy_nas",
        "proxmox_address": "tailscale_policy_proxmox_address",
        "macs": "tailscale_policy_macs",
        "login": "tailscale_policy_login",
    }
    for key in ("routes", "nas", "macs"):
        if not isinstance(inputs.get(key), list):
            out.append(f"{names[key]} must be a list, not {json.dumps(inputs.get(key))}.")
    tag = str(inputs.get("tag") or "")
    if not TAG.match(tag):
        out.append(
            f"tailscale_policy_tag is the tag the Proxmox host joins with, tag:<name> in letters, digits and hyphens, "
            f"not {json.dumps(tag)}."
        )
    routes = [str(r) for r in _list(inputs, "routes")]
    bad = [r for r in routes if _cidr(r) is None]
    if bad:
        out.append(
            "tailscale_policy_routes takes the LAN's IPv4 networks in CIDR form, with no host bits set (192.0.2.0/24); "
            f"these are not: {', '.join(json.dumps(r) for r in bad)}."
        )
    wider = inputs.get("wider")
    if not isinstance(wider, int) or isinstance(wider, bool) or wider < 0:
        out.append(f"tailscale_policy_routes_wider must be a whole number of bits, 0 or more, not {json.dumps(wider)}.")
    else:
        short = [r for r in routes if r not in bad and _network(r).prefixlen < wider]
        if short:
            out.append(
                f"tailscale_policy_routes_wider is {wider} bits, more than the prefix length of {', '.join(short)}: "
                "lower it, or remove those routes."
            )
    nas = [str(a) for a in _list(inputs, "nas")]
    bad_nas = [a for a in nas if _ipv4(a) is None]
    if bad_nas:
        out.append(f"tailscale_policy_nas takes the NAS's IPv4 addresses; these are not: {', '.join(bad_nas)}.")
    if _ipv4(inputs.get("proxmox_address") or "") is None:
        out.append(
            "tailscale_policy_proxmox_address must be the Proxmox host's IPv4 address on the LAN (proxmox_address in "
            "group_vars/all/local.yml): the policy's marker names the setup by it, and with routes its tests reach the "
            "Proxmox UI there."
        )
    macs = _list(inputs, "macs")
    seen = set()
    for mac in macs:
        if not isinstance(mac, dict) or not MAC_NAME.match(str(mac.get("name") or "")):
            out.append(
                "Each of tailscale_policy_macs is {name, address}, its name up to 16 lower-case letters, digits and "
                f"hyphens, not {json.dumps(mac)}."
            )
        elif _ipv4(mac.get("address") or "") is None:
            out.append(f"tailscale_policy_macs: {mac['name']}'s address must be its IPv4 tailnet address.")
        elif mac["name"] in seen:
            out.append(f"tailscale_policy_macs names {mac['name']} twice.")
        else:
            seen.add(mac["name"])
    if macs and not (routes and nas):
        out.append(
            "tailscale_policy_macs lists Macs that back up to the NAS over the tailnet, which needs the host's routes "
            "and the NAS's address: set tailscale_policy_routes and tailscale_policy_nas, or empty it."
        )
    login = str(inputs.get("login") or "")
    if not LOGIN.match(login):
        out.append(
            "tailscale_policy_login must be the owner's Tailscale login, as the admin console's Users page shows it "
            f"(you@example.com, or you@github): the policy's tests check access for it, not {json.dumps(login)}."
        )
    return out


def base(inputs):
    """The project's policy for these inputs, as a Section: scripts/runbooks/tailscale.md's section 1, the variant
    the settings make (routes or the host alone, a NAS or none, Macs that back up over the tailnet or none)."""
    tag = str(inputs["tag"])
    routes = [str(_network(r)) for r in inputs["routes"]]
    wider = inputs["wider"]
    nas = list(dict.fromkeys(_ipv4(a) for a in inputs["nas"])) if routes else []
    macs = [{"name": str(m["name"]), "address": _ipv4(m["address"])} for m in inputs["macs"]] if nas else []
    proxmox = _ipv4(inputs.get("proxmox_address") or "")
    login = str(inputs["login"])

    sections = [
        Section(
            "tagOwners",
            "map",
            ["The Proxmox host's tag, which only the tailnet's admins may give a device ([] would mean the same)."],
            [_value(tag, ["autogroup:admin"])],
        )
    ]
    if routes:
        count = {1: "one", 2: "two", 3: "three"}.get(wider, str(wider))
        bit = f"{count} bit{'s' if wider != 1 else ''} wider than the LAN's"
        how = (
            f"the prefix it advertises, {bit}, which an approver of the LAN's own prefix would not approve"
            if wider
            else "the LAN's prefix, as it advertises it"
        )
        sections.append(
            Section(
                "autoApprovers",
                "map",
                [f"The host's route is approved as soon as it is advertised, after a reinstall too: {how}."],
                [Section("routes", "map", entries=[_value(p, [tag]) for p in _wider(routes, wider)])],
            )
        )
    if macs:
        sections.append(
            Section(
                "hosts",
                "map",
                ["Each Mac that backs up to the NAS over the tailnet, by its tailnet_address, named for the tests."],
                [_value(f"mac-{m['name']}", m["address"]) for m in macs],
            )
        )
    if nas:
        sections.append(
            Section(
                "ipsets",
                "map",
                [
                    "The LAN without the NAS, whose NFS shares trust the Proxmox host's address, which the subnet "
                    "router gives every tailnet client."
                ],
                [_value("ipset:lan-but-nas", [f"add {r}" for r in routes] + [f"remove {a}" for a in nas])],
            )
        )

    member = "autogroup:member"
    grants = []
    if routes:
        lan = ["ipset:lan-but-nas"] if nas else routes
        but = " but the NAS" if nas else ""
        grants.append(
            _value(
                None,
                {"src": [member], "dst": lan, "ip": ["*"]},
                [f"Your devices: every LAN address{but}, on every port (the router's DNS included)."],
            )
        )
    if nas:
        grants.append(
            _value(
                None,
                {"src": [member], "dst": nas, "ip": ["tcp:443"]},
                ["The NAS: its web UI and API only. Never NFS (2049), the port mapper (111) or mountd."],
            )
        )
    for mac in macs:
        grants.append(
            _value(
                None,
                {"src": [mac["address"]], "dst": nas, "ip": ["tcp:445"]},
                [f"The Mac {mac['name']} alone, by its tailnet_address: the NAS's SMB, for Time Machine."],
            )
        )
    grants.append(
        _value(
            None,
            {"src": [member], "dst": [tag], "ip": ["*"]},
            ["The Proxmox host itself, at its tailnet address."],
        )
    )
    grants.append(
        _value(None, {"src": [member], "dst": ["autogroup:self"], "ip": ["*"]}, ["Your devices among themselves."])
    )
    sections.append(
        Section(
            "grants",
            "list",
            ["No grant has the host's tag as its source: the host cannot start a connection to any of your devices."],
            grants,
        )
    )
    sections.append(
        Section(
            "ssh",
            "list",
            [
                "Tailscale's own rule for a new tailnet, kept: Tailscale SSH to your own devices, after a recent",
                "login. The Proxmox host runs no Tailscale SSH (roles/proxmox_tailscale turns it off).",
            ],
            [
                _value(
                    None,
                    {
                        "action": "check",
                        "src": [member],
                        "dst": ["autogroup:self"],
                        "users": ["autogroup:nonroot", "root"],
                    },
                )
            ],
        )
    )

    host = [f"{tag}:22", f"{tag}:8006"]
    if routes:
        accept = [f"{a}:443" for a in nas] + [f"{proxmox}:8006"] + host
        reach = "the Proxmox UI at the host's LAN address"
        reach = f"the NAS's web UI, {reach}" if nas else reach
        why = f"Your login reaches {reach} and the host's SSH and UI at its tailnet address"
    else:
        accept = host
        why = "Your login reaches the host's SSH and UI at its tailnet address, which is all the tailnet reaches"
    owner = {"src": login, "accept": accept}
    if nas:
        owner["deny"] = [f"{a}:{port}" for a in nas for port in NAS_DENIED]
        why += ", never the NAS's NFS, port mapper, SSH or SMB"
    tests = [_value(None, owner, [f"{why}: no save can cut remote access to the host."])]
    for mac in macs:
        tests.append(
            _value(
                None,
                {"src": f"mac-{mac['name']}", "accept": [f"{a}:445" for a in nas], "deny": [f"{a}:2049" for a in nas]},
                [f"The Mac {mac['name']}: the NAS's SMB, and still no NFS."],
            )
        )
    sections.append(
        Section(
            "tests",
            "list",
            [
                "Tailscale runs these on every save and refuses a policy that fails them. src is your login",
                "(tailscale_login), as the admin console's Users page shows it.",
            ],
            tests,
        )
    )
    return Section(None, "map", HEADER, sections)


def _kind(value):
    return "mapping" if isinstance(value, dict) else "list" if isinstance(value, list) else "value"


def _json_kind(value):
    """What a JSON value that is no object is, as a sentence names it."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, int | float):
        return "a number"
    return "a string" if isinstance(value, str) else "a list"


def _merge_map(section, given, where, out):
    """The extras' keys added to a mapping section; a key it sets already is refused unless equal."""
    have = {entry.key: entry for entry in section.entries}
    for key, value in given.items():
        if key not in have:
            section.entries.append(_value(key, value, extra=True))
        elif have[key].data() != value:
            out.append(
                f"tailscale_policy_extra sets {where} {key}, which the project's entries set to "
                f"{json.dumps(have[key].data())}: remove it from tailscale_policy_extra, or give it the same value."
            )


def _merge_section(section, name, kind, given, where, out):
    if kind == "map":
        if not isinstance(given, dict):
            out.append(f"tailscale_policy_extra's {where} must be a mapping, not a {_kind(given)}.")
        else:
            _merge_map(section, given, where, out)
    elif not isinstance(given, list):
        out.append(f"tailscale_policy_extra's {where} must be a list, not a {_kind(given)}.")
    else:
        section.entries.extend(_value(None, entry, extra=True) for entry in given)


def _spelt(names, known, where, out):
    """The names refused for their case, each with a sentence in out. Tailscale may match the policy's keys without
    regard to case, as Go's encoding/json does: an extra spelt TagOwners would then be read as tagOwners and replace
    the project's entries there, and two spellings of one key would replace each other (README.md, "Your own
    entries"). Compared case folded (str.casefold(), Unicode's case folding), not lowered: Go folds the long s
    (U+017F) to an s, as casefold() does, where str.lower() leaves it as it is."""
    canonical = {name.casefold(): name for name in known}
    seen = {}
    refused = set()
    for name in names:
        folded = str(name).casefold()
        if folded in canonical and name != canonical[folded]:
            out.append(
                f"tailscale_policy_extra{where} names {name}, which Tailscale may read as {canonical[folded]}, as it "
                f"matches the policy's keys without regard to case: write it {canonical[folded]}."
            )
            refused.add(name)
        elif folded in seen:
            out.append(
                f"tailscale_policy_extra{where} names both {seen[folded]} and {name}, which Tailscale may read as one "
                "section, as it matches the policy's keys without regard to case: keep one."
            )
            refused.update((seen[folded], name))
        seen.setdefault(folded, name)
    return refused


def merge(policy, extra):
    """The extras merged into the base, in place, and the list of what was refused (README.md, "Your own entries")."""
    out = []
    if not isinstance(extra, dict):
        return [f"tailscale_policy_extra must be a mapping of the policy's sections, not a {_kind(extra)}."]
    have = {section.key: section for section in policy.entries}
    refused = _spelt(extra, (*MAPPINGS, *LISTS, "autoApprovers"), "", out)
    for name, given in extra.items():
        if name in refused:
            continue
        kind = "map" if name in MAPPINGS else "list" if name in LISTS else None
        if name == "autoApprovers":
            if not isinstance(given, dict):
                out.append(f"tailscale_policy_extra's autoApprovers must be a mapping, not a {_kind(given)}.")
                continue
            approvers = have.get(name)
            if approvers is None:
                approvers = Section(name, "map", extra=True)
                policy.entries.append(approvers)
                have[name] = approvers
            inner = {entry.key: entry for entry in approvers.entries}
            wrong_case = _spelt(given, APPROVERS, "'s autoApprovers", out)
            for key, value in given.items():
                if key in wrong_case:
                    continue
                where = f"autoApprovers.{key}"
                if key not in inner:
                    if key in APPROVERS and _kind(value) != ("mapping" if APPROVERS[key] == "map" else "list"):
                        want = "a mapping" if APPROVERS[key] == "map" else "a list"
                        out.append(f"tailscale_policy_extra's {where} must be {want}, not a {_kind(value)}.")
                    else:
                        approvers.entries.append(_value(key, value, extra=True))
                elif key in APPROVERS:
                    _merge_section(inner[key], key, APPROVERS[key], value, where, out)
                elif inner[key].data() != value:
                    out.append(f"tailscale_policy_extra sets {where}, which the project's entries set too.")
        elif name in have and kind:
            _merge_section(have[name], name, kind, given, name, out)
        elif name in have:
            if have[name].data() != given:
                out.append(
                    f"tailscale_policy_extra sets {name}, which the project's entries set to another value: remove it "
                    "from tailscale_policy_extra."
                )
        elif kind == "map" and not isinstance(given, dict):
            out.append(f"tailscale_policy_extra's {name} must be a mapping, not a {_kind(given)}.")
        elif kind == "list" and not isinstance(given, list):
            out.append(f"tailscale_policy_extra's {name} must be a list, not a {_kind(given)}.")
        elif kind:
            section = Section(name, kind, extra=True)
            _merge_section(section, name, kind, given, name, out)
            policy.entries.append(section)
        else:
            policy.entries.append(_value(name, given, extra=True))
    return out


def render(inputs):
    """(the policy as a Section, what was refused) for the role's inputs."""
    inputs = _plain(inputs if isinstance(inputs, dict) else {})
    out = _input_errors(inputs)
    if out:
        return None, out
    policy = base(inputs)
    out = merge(policy, inputs.get("extra") if inputs.get("extra") is not None else {})
    return policy, out


def _line(value):
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


# The longest line a comment is wrapped to, its indent included.
WIDTH = 120


def _write(section, depth, lines, top=False):
    pad = "  " * depth
    if section.comment:
        lines.extend(f"{pad}// {line}" for line in textwrap.wrap(" ".join(section.comment), WIDTH - len(pad) - 3))
    head = pad + (f"{json.dumps(section.key, ensure_ascii=False)}: " if section.key is not None else "")
    end = "" if top else ","
    if section.kind == "value":
        lines.append(f"{head}{_line(section.value)}{end}")
        return
    lines.append(head + ("{" if section.kind == "map" else "["))
    marked = section.extra
    for entry in section.entries:
        if entry.extra and not marked:
            lines.append(f"{pad}  // {EXTRA}")
            marked = True
        _write(entry, depth + 1, lines)
    lines.append(pad + ("}" if section.kind == "map" else "]") + end)


def text(policy, marker=None):
    """The policy as HuJSON: each comment on a line of its own, each entry on one line, trailing commas, and the
    marker's line, when given, after the header."""
    lines = [f"// {line}" for line in textwrap.wrap(" ".join(policy.comment), WIDTH - 3)]
    if marker:
        lines.append(marker)
    _write(Section(policy.key, policy.kind, (), policy.entries, extra=policy.extra), 0, lines, top=True)
    return "\n".join(lines) + "\n"


def digest(data):
    """The SHA-256 of a policy as parsed JSON, whatever its comments, spacing and key order."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def marker(setup, data):
    """The marker's line for a policy this setup writes."""
    return f"// homeserver marker: setup={setup} sha256={digest(data)}"


def setup_name(address):
    """The name a setup goes by wherever the role prints one: the first 12 hex digits of the SHA-256 of its Proxmox
    host's address, as defaults/main.yml names its directory, so no path or message carries the address. It is no
    secret: an address on a LAN is found from it in moments."""
    return hashlib.sha256(str(address).strip().encode()).hexdigest()[:12]


def read_marker(hujson_text):
    """(setup, sha256) from a policy's marker line, or None without one."""
    found = MARKER.search(hujson_text or "")
    return (found.group(1), found.group(2)) if found else None


def _outside_strings(hujson_text, step):
    """hujson_text with step(text, i) applied at each index outside a JSON string: step returns (what to keep, the
    next index)."""
    out, i, n = [], 0, len(hujson_text)
    while i < n:
        if hujson_text[i] == '"':
            j = i + 1
            while j < n and hujson_text[j] != '"':
                j += 2 if hujson_text[j] == "\\" else 1
            out.append(hujson_text[i : j + 1])
            i = j + 1
        else:
            kept, i = step(hujson_text, i)
            out.append(kept)
    return "".join(out)


def _comment(text, i):
    if text.startswith("//", i):
        end = text.find("\n", i)
        return "", len(text) if end < 0 else end
    if text.startswith("/*", i):
        end = text.find("*/", i + 2)
        return "", len(text) if end < 0 else end + 2
    return text[i], i + 1


def _trailing_comma(text, i):
    if text[i] == "," and text[i + 1 :].lstrip(" \t\r\n")[:1] in ("]", "}"):
        return "", i + 1
    return text[i], i + 1


def _strip(hujson_text):
    """HuJSON as JSON: its comments dropped, then each comma before a closing bracket, outside strings."""
    return _outside_strings(_outside_strings(hujson_text, _comment), _trailing_comma)


def hujson(hujson_text):
    """A HuJSON text as data. Raises ValueError, with JSON's message, for one that does not parse."""
    return json.loads(_strip(hujson_text))


def _entry(value):
    return _line(value) if isinstance(value, (dict, list)) else json.dumps(value, ensure_ascii=False)


def changes(old, new):
    """What differs between two policies as parsed JSON, by section and entry, one line each: what a write would
    change in old to make it new."""
    out = []
    for key in list(new) + [k for k in old if k not in new]:
        out.extend(_section_changes(key, old, new))
    return out


def _section_changes(name, old, new):
    key = name.rsplit(".", 1)[-1]
    before, after = old.get(key), new.get(key)
    if before == after:
        return []
    if key not in old:
        return [f"{name}: added, {_entry(after)}"]
    if key not in new:
        return [f"{name}: removed, {_entry(before)}"]
    if isinstance(before, dict) and isinstance(after, dict):
        if name == "autoApprovers":
            inner = list(after) + [k for k in before if k not in after]
            return [line for k in inner for line in _section_changes(f"{name}.{k}", before, after)]
        out = []
        for inner in list(after) + [k for k in before if k not in after]:
            if inner not in before:
                out.append(f"{name}: + {inner} {_entry(after[inner])}")
            elif inner not in after:
                out.append(f"{name}: - {inner} {_entry(before[inner])}")
            elif before[inner] != after[inner]:
                out.append(f"{name}: {inner} {_entry(before[inner])} becomes {_entry(after[inner])}")
        return out
    if isinstance(before, list) and isinstance(after, list):
        gone = [entry for entry in before if entry not in after]
        added = [entry for entry in after if entry not in before]
        out = [f"{name}: - {_entry(entry)}" for entry in gone] + [f"{name}: + {_entry(entry)}" for entry in added]
        return out or [f"{name}: the same entries in another order"]
    return [f"{name}: {_entry(before)} becomes {_entry(after)}"]


def plan(live_text, live, inputs, overwrite=False, restore=None):
    """What a run does with the tailnet's live policy (live_text as HuJSON, live as parsed JSON), as a mapping:
    action (none, write or refuse), why (a sentence, for a refusal), kind (for a refusal: unmarked, another or edited,
    whether the live policy has no marker, another setup's, or one whose hash it no longer has), changes (changes(live,
    what is written)), text (the HuJSON to write) and data (what it parses to, for the read-back). With restore, a
    backup's HuJSON text, that text is written back whatever the live policy's marker says, and ours says whether it
    carries this setup's own marker, which decides what the next run does with it (README.md, "The write")."""
    if restore is not None:
        try:
            data = hujson(restore)
            wrong = (
                "" if isinstance(data, dict) else f"it holds {_json_kind(data)}, not an object of the policy's sections"
            )
        except ValueError as error:
            wrong = str(error)
        if wrong:
            why = f"The backup to restore is not a policy Tailscale reads: {wrong}. Nothing was written."
            return {"action": "refuse", "why": why, "kind": "", "changes": [], "text": "", "data": None}
        body = restore
    else:
        policy, out = render(inputs)
        if out:
            raise ValueError(" ".join(out))
        data = policy.data()
        body = text(policy, marker(_ipv4(inputs["proxmox_address"]), data))
    live = _plain(live) if isinstance(live, dict) else {}
    result = {"action": "none", "why": "", "kind": "", "changes": changes(live, data), "text": body, "data": data}
    if restore is not None:
        found = read_marker(restore)
        result["ours"] = found == (_ipv4(inputs["proxmox_address"]), digest(data))
    if data == live:
        return result
    result["action"] = "write"
    if restore is not None or overwrite:
        return result
    found = read_marker(live_text)
    setup = _ipv4(inputs["proxmox_address"])
    if found is None:
        kind, why = (
            "unmarked",
            (
                "carries no marker of this project's: it was written by hand, in the console or by another tool, and a "
                "write would replace all of it"
            ),
        )
    elif found[0] != setup:
        kind, why = (
            "another",
            (
                f"was written by another setup, {setup_name(found[0])}, not this one, {setup_name(setup)} (each named "
                "by a hash of its Proxmox host's address, the name of its default directory under "
                "~/.tailscale/homeserver): a write would replace that setup's entries"
            ),
        )
    elif found[1] != digest(live):
        kind = "edited"
        why = "was saved elsewhere since this project wrote it (in the console, or through the API by another tool)"
    else:
        return result
    result.update(action="refuse", kind=kind, setup=setup_name(found[0]) if found else "")
    keep = 'tailscale_policy_extra in group_vars/all/local.yml (roles/tailscale_policy/README.md, "Your own entries")'
    if kind == "another":
        # The run lists none of that setup's entries (tasks/api.yml): they carry its addresses and its owner's login.
        then = (
            "This run lists none of them, since they carry that setup's addresses: see them in the admin console's "
            f"Access controls, move what you mean to keep into {keep}, then replace it once"
        )
    else:
        then = f"Move what you mean to keep into {keep} until just check tailnet shows only what you mean to change, "
        then += "then replace it once"
    result["why"] = (
        f"The tailnet's policy {why}. {then} with just deploy tailnet -e tailscale_policy_overwrite=true. Nothing was "
        "written."
    )
    return result


# What each call of the run asks Tailscale's API for, in the sentences api_error writes.
CALLS = {
    "token": "a token for the policy client",
    "read": "the tailnet's policy",
    "validate": "a check of the policy",
    "write": "the policy's write",
    "settings": "the tailnet's settings",
    "lock": "the console's lock",
}


def api_error(result, call):
    """What an answer of Tailscale's API to `call` (a key of CALLS) means, as a sentence, or "" when it is what was
    asked for. result is the uri module's: status (-1 when nothing answered), msg, json and content. A check always
    answers 200: {} or nothing when the policy is good, else Tailscale's message (README.md, "What was seen on the
    real tailnet"). Never returns the token or the policy: only Tailscale's message and its tests' errors."""
    result = result if isinstance(result, dict) else {}
    status = result.get("status", -1)
    body = result.get("json") if isinstance(result.get("json"), dict) else {}
    what = CALLS[call]
    if status == 200:
        if call == "token" and not body.get("access_token"):
            return f"Tailscale's API answered {what} without one."
        if call != "validate" or str(result.get("content") or "").strip() in ("", "{}"):
            return ""
    message = str(body.get("message") or result.get("msg") or "no message").strip().rstrip(".")
    errors = [
        f"{item.get('user') or item.get('src') or 'a test'}: {error}"
        for item in body.get("data") or []
        if isinstance(item, dict)
        for error in item.get("errors") or []
    ]
    detail = message + (f" ({'; '.join(errors)})" if errors else "")
    if status == 200:
        return f"Tailscale refused the policy: {detail}. Nothing was written."
    if status == -1:
        return f"Tailscale's API did not answer for {what}: {detail}."
    if status == 401:
        return (
            f"Tailscale refused the policy client (401) for {what}: check vault_tailscale_policy_client_id and "
            "vault_tailscale_policy_client_secret in the vault (just vault), and that the client is still in the admin "
            "console's Trust credentials."
        )
    if status in (403, 404) and call != "write":
        return (
            f"Tailscale refused {what} ({status}: {message}): the policy client needs the scope policy_file "
            "(scripts/runbooks/tailscale.md, section 1)."
        )
    if status == 412:
        return (
            "The tailnet's policy changed between this run's read and its write (412): run again, which reads it "
            "anew. Nothing was written."
        )
    if status == 429:
        return f"Tailscale is limiting this client's calls (429) for {what}: wait a minute and run again."
    if call == "write":
        return f"Tailscale refused the policy's write ({status}): {detail}. The tailnet keeps the policy it had."
    return f"Tailscale's API answered {status} for {what}: {detail}."


def status(token, live, settings, inputs, backups=(), lock=True):
    """What just status says of the tailnet's policy, from the status entry point's reads, each the uri module's
    result: the token, the live policy as HuJSON and the tailnet's settings. A mapping: state, one of matches (the
    tailnet holds what this configuration renders), pending (this setup wrote it, and the next run changes `changes`
    entries), refused (the next run refuses it: kind and setup as plan gives them), invalid (the configuration does
    not render: why) or unread (why); written, the UTC time of this setup's last write from the newest of `backups`
    (their paths), "" without one; and lock, whether the console's lock is on, None when it is not asked for or was
    not read. Never the policy, the token or a login."""
    token, live, settings = (r if isinstance(r, dict) else {} for r in (token, live, settings))
    times = sorted(found.groups() for b in backups or [] if (found := BACKUP.fullmatch(str(b).rsplit("/", 1)[-1])))
    written = "{}-{}-{}T{}:{}:{}Z".format(*times[-1]) if times else ""
    out = {"state": "", "why": "", "changes": 0, "kind": "", "setup": "", "written": written, "lock": None}
    error = api_error(token, "token") or api_error(live, "read")
    if not error:
        try:
            data = hujson(str(live.get("content") or ""))
        except ValueError as e:
            error = f"Tailscale served a policy that does not parse: {e}."
    if error:
        return {**out, "state": "unread", "why": error}
    if lock and not api_error(settings, "settings"):
        body = settings.get("json") if isinstance(settings.get("json"), dict) else {}
        out["lock"] = body.get("aclsExternallyManagedOn") is True
    try:
        found = plan(live["content"], data, inputs)
    except ValueError as e:
        return {**out, "state": "invalid", "why": str(e)}
    if found["action"] == "refuse":
        return {**out, "state": "refused", "kind": found["kind"], "setup": found["setup"]}
    if found["action"] == "write":
        return {**out, "state": "pending", "changes": len(found["changes"])}
    return {**out, "state": "matches"}


def errors(inputs):
    """What the role refuses in its inputs, each a sentence; [] when the policy renders."""
    return render(inputs)[1]


def policy_text(inputs):
    """The rendered policy as HuJSON, with its marker. Refuses inputs errors() refuses, which the role checks first."""
    policy, out = render(inputs)
    if out:
        raise ValueError(" ".join(out))
    data = policy.data()
    return text(policy, marker(_ipv4(_plain(inputs)["proxmox_address"]), data))


class FilterModule:
    def filters(self):
        return {
            "tailscale_policy_errors": errors,
            "tailscale_policy_text": policy_text,
            "tailscale_policy_plan": plan,
            "tailscale_policy_api_error": api_error,
            "tailscale_policy_status": status,
        }
