"""What roles/opnsense keeps of the LAN's DHCP on the router's Dnsmasq, worked out without the router.

The opnsense_dhcp module reads Dnsmasq's settings, ranges and hosts, Unbound's query forwards, and the router's
newest configuration revision, and hands them here; these functions say what to write, add, correct and delete, what
must be refused first, and how ISC's DHCP stands. Nothing here talks to the router, so
tests/unit/test_opnsense_dnsmasq.py covers it in process.

The objects the role writes carry its owner marker, a description starting with "<owner>:", as the Unbound records do
(module_utils/opnsense_unbound.py). Any other object is the router's own: never changed, and refused when it would
clash with the role's (a host with one of the role's MACs, addresses or names, a range on the LAN, a forward for the
role's domains), except the hand-made hosts the takeover replaces. Dnsmasq's general settings have no marker: the role
keeps the few it names (SETTINGS) and leaves the rest as they are.

The fields and their spelling are the model's (OPNsense/Dnsmasq/Dnsmasq.xml, 26.7, model 1.0.9); what Dnsmasq refuses
is Dnsmasq.php's performValidation; Unbound's forwards are its "dots" (OPNsense/Unbound/Unbound.xml) of type forward.
"""

from __future__ import annotations

import ipaddress
import json
import xml.etree.ElementTree as ET

# Dnsmasq answers DNS on this port, on the router itself, so Unbound keeps port 53 for the LAN and forwards the LAN's
# names and addresses to it.
DNS_PORT = "53053"
FORWARD_SERVER = "127.0.0.1"

# The fields the role writes and compares. A host's ip and hwaddr are lists the API joins with commas.
HOST_FIELDS = ("host", "domain", "ip", "hwaddr", "lease_time", "descr")
RANGE_FIELDS = ("interface", "start_addr", "end_addr", "lease_time", "domain_type", "domain", "description")
FORWARD_FIELDS = ("enabled", "type", "domain", "server", "port", "description")


class DHCPError(Exception):
    pass


def marked(text, owner):
    return str(text or "").startswith(f"{owner}:")


def mark(description, owner):
    description = str(description or "").strip()
    return f"{owner}: {description}" if description else f"{owner}:"


def as_list(value):
    """A list field as the API gives it: a comma-joined string, a list, or an option dict ({key: {selected}})."""
    if isinstance(value, dict):
        return [key for key, option in value.items() if isinstance(option, dict) and str(option.get("selected")) == "1"]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in str(value or "").split(",") if item.strip()]


def text(value):
    """A field as text: an option field's selected keys, joined."""
    if isinstance(value, (dict, list)):
        return ",".join(as_list(value))
    return "" if value is None else str(value)


def range_of(start, end):
    """The pool's two ends as addresses, refused unless both are IPv4, in one /24, the start below the end."""
    try:
        first, last = ipaddress.IPv4Address(str(start).strip()), ipaddress.IPv4Address(str(end).strip())
    except ValueError as exc:
        raise DHCPError(f"the DHCP range must be two IPv4 addresses, not {start}-{end}: {exc}") from None
    if ipaddress.ip_network(f"{first}/24", strict=False) != ipaddress.ip_network(f"{last}/24", strict=False):
        raise DHCPError(f"the DHCP range {first}-{last} spans more than one /24")
    if first >= last:
        raise DHCPError(f"the DHCP range {first}-{last} starts at or after its end")
    return first, last


def reverse_zone(address):
    """The /24's reverse zone, which Unbound forwards to Dnsmasq: 2.0.192.in-addr.arpa for 192.0.2.x."""
    return ".".join(reversed(str(address).split(".")[:3])) + ".in-addr.arpa"


def wanted(dhcp, owner):
    """The settings, range, hosts and forwards the role keeps, from the module's dhcp option. Raises DHCPError."""
    first, last = range_of(dhcp["range_start"], dhcp["range_end"])
    domain = str(dhcp["domain"]).strip().lower().rstrip(".")
    interface = str(dhcp["interface"]).strip()
    if not domain or not interface:
        raise DHCPError("the DHCP stage needs a domain and an interface")
    settings = {
        "port": DNS_PORT,
        "interface": interface,
        "no_resolv": "1",
        "dhcp.fqdn": "1",
        "dhcp.domain": domain,
        "dhcp.local": "1",
        "dhcp.authoritative": "1",
        "dhcp.default_fw_rules": "1",
        "dhcp.host_ping": "1",
    }
    pool = {
        "interface": interface,
        "start_addr": str(first),
        "end_addr": str(last),
        "lease_time": str(int(dhcp["lease_time"])),
        "domain_type": "interface",
        "domain": domain,
        "description": mark("the LAN's pool", owner),
    }
    hosts, seen = [], {}
    for host in dhcp["hosts"]:
        name = str(host.get("name") or "").strip().lower()
        mac = str(host.get("mac") or "").strip().lower()
        address = str(host.get("address") or "").strip()
        if not name or not mac:
            raise DHCPError(f"a DHCP host needs a name and a MAC, not {host!r}")
        if address:
            try:
                ipaddress.IPv4Address(address)
            except ValueError:
                raise DHCPError(f"{address!r} is no IPv4 address, for {name}") from None
        for what, value in (("name", name), ("MAC", mac), ("address", address)):
            if value and (what, value) in seen:
                raise DHCPError(f"{name} and {seen[what, value]} have the same {what}, {value}")
            seen[what, value] = name
        # In the LAN's domain: OPNsense writes a host with an address into dnsmasq's hosts file as "address
        # name.domain name", or as "address name" without a domain, and dnsmasq answers a reverse lookup with the
        # line's first name, before the lease's qualified one (seen on the lab router, 26.7).
        hosts.append(
            {
                "host": name,
                "domain": domain,
                "ip": address,
                "hwaddr": mac,
                "lease_time": str(int(dhcp["host_lease_time"])),
                "descr": mark(host.get("description") or name, owner),
            }
        )
    forwards = [
        forward(domain, mark("the LAN's names, from Dnsmasq", owner)),
        forward(reverse_zone(first), mark("the LAN's addresses, from Dnsmasq", owner)),
    ]
    return {"settings": settings, "range": pool, "hosts": hosts, "forwards": forwards, "interface": interface}


def forward(domain, description):
    return {
        "enabled": "1",
        "type": "forward",
        "domain": domain,
        "server": FORWARD_SERVER,
        "port": DNS_PORT,
        "description": description,
    }


def flatten(settings):
    """Dnsmasq's settings/get answer ({"dnsmasq": {...}}) as {"field": text, "dhcp.field": text}."""
    found = {}
    for name, value in (settings or {}).items():
        if name == "dhcp" and isinstance(value, dict):
            found.update({f"dhcp.{key}": text(item) for key, item in value.items() if not key.startswith("%")})
        elif not name.startswith("%") and not isinstance(value, list):
            found[name] = text(value)
    return found


def nest(flat):
    """{"dhcp.domain": x, "port": y} as settings/set takes it: {"port": y, "dhcp": {"domain": x}}."""
    body = {}
    for name, value in flat.items():
        if name.startswith("dhcp."):
            body.setdefault("dhcp", {})[name[5:]] = value
        else:
            body[name] = value
    return body


def setting_changes(current, settings, enable):
    """The general settings that differ: {field: (before, after)}. enable: "1", "0", or None to leave it."""
    goal = dict(settings)
    if enable is not None:
        goal["enable"] = enable
    changes = {}
    for name, value in goal.items():
        before = current.get(name, "")
        same = sorted(as_list(before)) == sorted(as_list(value)) if name == "interface" else before == value
        if not same:
            changes[name] = (before, value)
    return changes


def host_fields(row):
    """A host row's fields the role compares, as text, its lists sorted and its MACs in lower case."""
    found = {name: text(row.get(name)) for name in HOST_FIELDS}
    found["ip"] = ",".join(sorted(as_list(found["ip"])))
    found["hwaddr"] = ",".join(sorted(mac.lower() for mac in as_list(found["hwaddr"])))
    return found


def range_fields(row):
    return {name: text(row.get(name)) for name in RANGE_FIELDS}


def forward_fields(row):
    return {name: text(row.get(name)) for name in FORWARD_FIELDS}


def say_host(entry):
    """How a host is said: homeserver-cp-1 (<mac>) → 192.0.2.30, or without an address, homeassistant (<mac>)."""
    address = f" → {entry['ip']}" if entry.get("ip") else ""
    return f"{entry['host']} ({entry['hwaddr']}){address}"


def say_range(entry):
    return f"{entry['start_addr']}-{entry['end_addr']} on {entry['interface']}"


def say_forward(entry):
    return f"{entry['domain']} → {entry['server']}:{entry['port']}"


def plan(rows, goal, key, fields, owner, mark_field):
    """What to do with one kind of object: (add, update, delete). add holds records; update (uuid, before, record);
    delete (uuid, before). Rows that are not the role's own are never in it."""
    mine = [row for row in rows if marked(row.get(mark_field), owner)]
    add, update, delete, matched = [], [], [], set()
    for entry in goal:
        found = next((row for row in mine if key(fields(row)) == key(entry) and row["uuid"] not in matched), None)
        if found is None:
            add.append(entry)
            continue
        matched.add(found["uuid"])
        before = fields(found)
        if before != entry:
            update.append((found["uuid"], before, entry))
    for row in mine:
        if row["uuid"] not in matched:
            delete.append((row["uuid"], fields(row)))
    return add, update, delete


def plan_hosts(rows, goal, owner):
    return plan(rows, goal, lambda entry: entry["host"], host_fields, owner, "descr")


def plan_ranges(rows, pool, owner):
    """The role keeps one range: its own on the LAN is corrected, any other of its own deleted."""
    return plan(rows, [pool], lambda entry: entry["interface"], range_fields, owner, "description")


def plan_forwards(rows, goal, owner):
    forwards = [row for row in rows if text(row.get("type")) == "forward"]
    return plan(forwards, goal, lambda entry: entry["domain"], forward_fields, owner, "description")


def clashing_hosts(rows, goal, owner):
    """The router's own hosts that share a name, a MAC or an address with one of the role's: [(uuid, fields, why)]."""
    names = {entry["host"]: entry["host"] for entry in goal}
    macs = {entry["hwaddr"]: entry["host"] for entry in goal}
    addresses = {entry["ip"]: entry["host"] for entry in goal if entry["ip"]}
    found = []
    for row in rows:
        if marked(row.get("descr"), owner):
            continue
        entry = host_fields(row)
        why = []
        if entry["host"].lower() in names:
            why.append(f"the name of {names[entry['host'].lower()]}")
        why += [f"the MAC of {macs[mac]}" for mac in as_list(entry["hwaddr"]) if mac in macs]
        why += [f"the address of {addresses[ip]}" for ip in as_list(entry["ip"]) if ip in addresses]
        if why:
            found.append((row["uuid"], entry, why))
    return found


def conflicts(hosts, ranges, forwards, goal, owner, replace=False):
    """Why the role's objects cannot be written beside the router's own, as sentences, empty when nothing clashes:
    one of its hosts (unless replace, the takeover, which deletes them), a range on the LAN, or a forward for one of
    the role's domains. Dnsmasq would refuse the first (an address in two DHCP hosts) or serve two pools."""
    problems = []
    if not replace:
        for _, entry, why in clashing_hosts(hosts, goal["hosts"], owner):
            problems.append(
                f"Dnsmasq's host {say_host(entry)} ({entry['descr'] or 'no description'}) has {', '.join(why)}, "
                "and the role changes no host it did not make outside the takeover: correct group_vars/all/local.yml "
                "if it is wrong."
            )
    for row in ranges:
        entry = range_fields(row)
        if not marked(entry["description"], owner) and entry["interface"] == goal["interface"]:
            problems.append(
                f"Dnsmasq already has a range on {entry['interface']}, {say_range(entry)} "
                f"({entry['description'] or 'no description'}), which the role did not make: the role keeps the LAN's "
                "only pool, and changes nothing it did not make."
            )
    domains = {entry["domain"] for entry in goal["forwards"]}
    for row in forwards:
        entry = forward_fields(row)
        if not marked(entry["description"], owner) and entry["domain"].lower().rstrip(".") in domains:
            problems.append(
                f"Unbound already forwards {entry['domain']} to {entry['server']} "
                f"({entry['description'] or 'no description'}), which the role did not make and does not change: "
                "give the LAN another domain (router_dhcp_domain in group_vars/all/local.yml)."
            )
    return problems


def isc(config_xml):
    """How ISC's DHCP stands in a configuration file: {"serves": {interface: (from, to)}, "kea": bool,
    "plugins": [the plugins the configuration lists]}. dhcpd.inc serves an interface whose dhcpd/<if> has an enable
    element (isset), and Kea's switch is OPNsense/Kea/dhcp4/general/enabled."""
    try:
        config = ET.fromstring(config_xml)
    except ET.ParseError as exc:
        raise DHCPError(f"the router's configuration does not parse: {exc}") from None
    serves = {}
    for element in config.findall("./dhcpd/*"):
        if element.find("enable") is not None:
            serves[element.tag] = (
                (element.findtext("range/from") or "").strip(),
                (element.findtext("range/to") or "").strip(),
            )
    kea = (config.findtext("./OPNsense/Kea/dhcp4/general/enabled") or "").strip() == "1"
    plugins = [p.strip() for p in (config.findtext("./system/firmware/plugins") or "").split(",") if p.strip()]
    return {"serves": serves, "kea": kea, "plugins": plugins}


def configured_objects(config_xml, owner):
    """The role's objects a configuration file holds, as the messages say them: Dnsmasq's ranges and hosts and Unbound's
    forwards whose description carries the owner's mark, each a model's element whose children are its fields."""
    try:
        config = ET.fromstring(config_xml)
    except ET.ParseError as exc:
        raise DHCPError(f"the configuration does not parse: {exc}") from None

    def rows(path):
        return [{child.tag: child.text or "" for child in node} for node in config.findall(path)]

    found = [say_range(range_fields(r)) for r in rows("./dnsmasq/dhcp_ranges") if marked(r.get("description"), owner)]
    found += [say_host(host_fields(r)) for r in rows("./dnsmasq/hosts") if marked(r.get("descr"), owner)]
    found += [
        say_forward(forward_fields(r))
        for r in rows("./OPNsense/unboundplus/dots/dot")
        if marked(r.get("description"), owner)
    ]
    return found


# What a snapshot holds, as a put-back's message names it.
SNAPSHOT = {
    "settings": "Dnsmasq's general settings",
    "hosts": "Dnsmasq's hosts",
    "ranges": "Dnsmasq's ranges",
    "forwards": "Unbound's forwards",
}


def snapshot(settings, hosts, ranges, forwards):
    """What a put-back must leave as it was: Dnsmasq's general settings (flatten()'s), and its hosts and ranges and
    Unbound's forwards with every field the API reads but the uuid, which an object added back gets anew."""

    def objects(rows):
        found = [{name: text(value) for name, value in row.items() if name != "uuid"} for row in rows]
        return sorted(found, key=lambda row: json.dumps(row, sort_keys=True))

    return {
        "settings": dict(settings),
        "hosts": objects(hosts),
        "ranges": objects(ranges),
        "forwards": objects(forwards),
    }


def differences(before, after):
    """What differs between two snapshots, as phrases."""
    return [f"{what} differ from before the run" for key, what in SNAPSHOT.items() if before.get(key) != after.get(key)]


def takeover_refusals(state, goal, dhcp, leases):
    """Why ISC's LAN cannot be taken over, as sentences (T0). state: isc()'s; leases: ISC's active leases, each
    {address, mac, hostname}."""
    problems = []
    interface = goal["interface"]
    others = sorted(set(state["serves"]) - {interface})
    if others:
        problems.append(
            f"ISC's DHCP serves {', '.join(others)}"
            + (f" too, not only {interface}" if interface in state["serves"] else f", not {interface}")
            + ": the takeover would leave it without DHCP, and the role serves one interface only."
        )
    wanted_range = (goal["range"]["start_addr"], goal["range"]["end_addr"])
    if interface in state["serves"] and state["serves"][interface] != wanted_range:
        problems.append(
            f"ISC's range on {interface} is {'-'.join(state['serves'][interface]) or 'not set'}, but router_dhcp_range "
            f"in group_vars/all/local.yml is {'-'.join(wanted_range)}: the takeover keeps ISC's range, so clients keep "
            "their addresses. Set router_dhcp_range to ISC's."
        )
    if state["kea"]:
        problems.append("Kea's DHCPv4 is on: the LAN would have two DHCP servers, and the role never changes Kea.")
    reserved = {entry["ip"]: entry for entry in goal["hosts"] if entry["ip"]}
    for lease in leases:
        entry = reserved.get(str(lease.get("address") or ""))
        if entry and str(lease.get("mac") or "").lower() != entry["hwaddr"]:
            problems.append(
                f"ISC has leased {entry['ip']}, which the takeover reserves for {entry['host']}, to another device "
                f"({lease.get('mac')}, {lease.get('hostname') or 'no name'}): both would answer at that address. "
                "Find that device, or reserve another address in local.yml."
            )
    return problems


def without_takeover(state, interface):
    """Why a run without the takeover's switch leaves the DHCP alone while os-isc-dhcp is installed (state: isc()'s),
    as one message: ISC serving the interface, or enabled on no interface, or on others alone. ISC on another interface
    stops the takeover too (takeover_refusals), since the role serves one interface only, so the message names the
    takeover only where it would run."""
    serving = interface in state["serves"]
    others = ", ".join(sorted(set(state["serves"]) - {interface}))
    return (
        (
            f"ISC's DHCP serves {interface}{' and ' + others if others else ''}: os-isc-dhcp is installed and its "
            "configuration enables it there, so Dnsmasq cannot serve the LAN beside it."
            if serving
            else "os-isc-dhcp, the plugin of ISC's DHCP, is installed, though its configuration enables it on "
            + (f"{others}, not {interface}" if others else "no interface")
            + ". Dnsmasq takes the LAN's DHCP only through the takeover, which removes the plugin, so that no "
            "later change to ISC's settings starts a second DHCP server beside it."
        )
        + " The DHCP was left as it is. "
        + (
            f"The takeover refuses too: removing the plugin would leave {others} without DHCP, and the role "
            "serves one interface only."
            if others
            else "The first run takes it over: just deploy router -e opnsense_dhcp_takeover=true "
            "(scripts/runbooks/opnsense.md, section 8)."
        )
        + " To "
        + ("keep ISC's" if serving else "leave the router's DHCP as it is")
        + ", delete router_dhcp_range, truenas_mac and proxmox_mac from group_vars/all/local.yml."
    )
