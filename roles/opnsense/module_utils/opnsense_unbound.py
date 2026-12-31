"""What roles/opnsense keeps among the router's Unbound host overrides, worked out without the router.

The opnsense_unbound_hosts module reads the overrides and the router's configuration, and hands them here; these
functions say what to add, correct and delete, and what would stop Unbound. Nothing here talks to the router, so
tests/unit/test_opnsense_unbound.py covers it in process.

A host override with "*" as its hostname is a wildcard: OPNsense writes it as `local-zone: "<domain>" redirect` and
the domain's own `local-data` (src/etc/inc/plugins.inc.d/unbound.inc, unbound_add_host_entries), so every name
under the domain, and the domain itself, answers with its address. Unbound refuses to start with a zone declared twice
or with a name inside a redirect zone, and then answers nothing on the LAN. The same function declares the router's
own domain as a zone, and writes the router's own name under it, or under the domain ISC's DHCP gives an interface
it serves; and Unbound forwards the domain Dnsmasq's DHCP gives to Dnsmasq, where a wildcard would answer in its
place. So a wildcard for any of those domains is refused before anything is written, and so is one for a domain that
holds another override or an alias of one: search_host_override lists an override's aliases under its `_children`,
an alias without a hostname or a domain taking its override's.
"""

from __future__ import annotations

import ipaddress

# The fields the role writes and compares, as the host override model (OPNsense/Unbound/Unbound.xml) names them.
FIELDS = ("enabled", "hostname", "domain", "rr", "server", "addptr", "description")


class UnboundError(Exception):
    pass


def owned(row, owner):
    """Whether a search row is one of the role's own: an override (not an alias) whose description starts with
    "<owner>:"."""
    return not row.get("isAlias") and str(row.get("description") or "").startswith(f"{owner}:")


def record(host, owner):
    """A wanted host as the API takes it: lower case, its type from its address, its description marked with its
    owner, and no PTR record (a wildcard has none, and the address is shared by every name under it)."""
    try:
        address = ipaddress.ip_address(str(host.get("address", "")).strip())
    except ValueError:
        where = f"{host.get('hostname')}.{host.get('domain')}"
        raise UnboundError(f"{host.get('address')!r} is no IP address, for {where}") from None
    hostname = str(host.get("hostname", "")).strip().lower()
    domain = str(host.get("domain", "")).strip().lower().rstrip(".")
    if not hostname or not domain:
        raise UnboundError(f"a DNS record needs a hostname and a domain, not {host!r}")
    description = str(host.get("description") or "").strip()
    return {
        "enabled": "1",
        "hostname": hostname,
        "domain": domain,
        "rr": "A" if address.version == 4 else "AAAA",
        "server": str(address),
        "addptr": "0",
        "description": f"{owner}: {description}" if description else f"{owner}:",
    }


def key(entry):
    return (str(entry.get("hostname", "")).lower(), str(entry.get("domain", "")).lower(), str(entry.get("rr", "")))


def fields(row):
    """A row's fields the role compares, as text."""
    return {name: str(row.get(name) if row.get(name) is not None else "") for name in FIELDS}


def name(entry):
    """How a record is said: *.homeserver.internal → 192.0.2.10."""
    return f"{entry['hostname']}.{entry['domain']} → {entry['server']}"


def line(entry):
    """How a record is shown in a diff: with every field the role keeps, so a drift in any of them shows."""
    state = "enabled" if entry["enabled"] == "1" else "disabled"
    ptr = ", PTR" if entry["addptr"] == "1" else ""
    return f"{name(entry)} ({entry['rr']}, {state}{ptr}) {entry['description']}"


def change(before, entry):
    """How a correction is said: the record, then each field that changes."""
    changed = [
        f"{field} {before[field] or '(empty)'} → {entry[field]}" for field in FIELDS if before[field] != entry[field]
    ]
    return f"{name(entry)} ({', '.join(changed)})"


def aliases(row):
    """An override's aliases, as search_host_override lists them under it, each with the hostname and domain it
    answers for: an alias leaves either empty to take its override's."""
    found = []
    for child in row.get("_children") or []:
        if isinstance(child, dict):
            found.append(
                child
                | {
                    "hostname": str(child.get("hostname") or row.get("hostname") or ""),
                    "domain": str(child.get("domain") or row.get("domain") or ""),
                }
            )
    return found


def plan(rows, wanted, owner):
    """What to do: (add, update, delete), each a list. add holds records; update (uuid, before, record); delete
    (uuid, before). Rows that are not the role's own are never in it. A record of its own that is no longer wanted
    becomes a wanted one of the same name and type, under another domain, by a correction: the override keeps its
    uuid and any alias bound to it, which deleting it would delete too."""
    mine = [row for row in rows if owned(row, owner)]
    add, update, delete, matched, left = [], [], [], set(), []
    for entry in wanted:
        found = next((row for row in mine if key(row) == key(entry) and row["uuid"] not in matched), None)
        if found is None:
            left.append(entry)
            continue
        matched.add(found["uuid"])
        before = fields(found)
        if before != entry:
            update.append((found["uuid"], before, entry))
    for entry in left:
        moved = next(
            (
                row
                for row in mine
                if row["uuid"] not in matched and key(row)[0] == key(entry)[0] and key(row)[2] == key(entry)[2]
            ),
            None,
        )
        if moved is None:
            add.append(entry)
            continue
        matched.add(moved["uuid"])
        update.append((moved["uuid"], fields(moved), entry))
    for row in mine:
        if row["uuid"] not in matched:
            delete.append((row["uuid"], fields(row)))
    return add, update, delete


def bound_aliases(rows, delete):
    """Why deleting the role's own records would delete what it did not make: del_host_override deletes the aliases
    bound to the override with it. A list of sentences, empty when there is nothing."""
    problems = []
    by_uuid = {row.get("uuid"): row for row in rows}
    for uuid, before in delete:
        bound = aliases(by_uuid.get(uuid) or {})
        if bound:
            names = ", ".join(sorted(f"{alias['hostname']}.{alias['domain']}" for alias in bound))
            problems.append(
                f"The role would delete its record {name(before)}, which is no longer wanted, but the router keeps "
                f"aliases bound to it ({names}) that the role did not make, and deleting the record deletes them too."
            )
    return problems


def conflicts(rows, wanted, owner, router_domains):
    """Why the wanted records would stop Unbound, or answer for names that are not theirs: a list of sentences, empty
    when there is nothing. router_domains: the router's own domain and its DHCP domains."""
    problems = []
    keys = [key(entry) for entry in wanted]
    for repeated in sorted({k for k in keys if keys.count(k) > 1}):
        problems.append(f"{repeated[0]}.{repeated[1]} ({repeated[2]}) is wanted twice.")
    domains = {domain.lower().rstrip(".") for domain in router_domains if domain}
    for entry in wanted:
        if entry["hostname"] != "*":
            continue
        zone = entry["domain"]
        if zone in domains:
            problems.append(
                f"{zone} is the router's own domain or a DHCP domain, under which Unbound already answers for the "
                "router's own name, or which it forwards to Dnsmasq for the LAN's machines: a wildcard for it would "
                "stop Unbound, or answer in their place. Give the apps another domain (kubernetes_domain in "
                "group_vars/all/local.yml)."
            )
        for row in rows:
            if str(row.get("enabled", "1")) != "1":
                continue
            names = [] if owned(row, owner) else [(row, "override")]
            names += [(alias, "alias") for alias in aliases(row) if str(alias.get("enabled", "1")) == "1"]
            for found, what in names:
                domain = str(found.get("domain", "")).lower().rstrip(".")
                if domain == zone or domain.endswith("." + zone):
                    said = found.get("description") or "no description"
                    problems.append(
                        f"The router's {what} {found.get('hostname')}.{domain} ({said}) is inside {zone}, which the "
                        "wildcard answers for whole, and Unbound would not start with both: give the apps another "
                        "domain (kubernetes_domain in group_vars/all/local.yml)."
                    )
    return problems
