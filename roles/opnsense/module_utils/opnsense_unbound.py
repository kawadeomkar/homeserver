"""What roles/opnsense keeps among the router's Unbound host overrides, worked out without the router.

The opnsense_unbound_hosts module reads the overrides and the router's configuration, and hands them here; these
functions say what to add, correct and delete, and what would stop Unbound. Nothing here talks to the router, so
tests/unit/test_opnsense_unbound.py covers it in process.

A host override with "*" as its hostname is a wildcard: OPNsense writes it as `local-zone: "<domain>" redirect` and
the domain's own `local-data` (src/etc/inc/plugins.inc.d/unbound.inc, unbound_add_host_entries), so every name
under the domain, and the domain itself, answers with its address. Unbound refuses a configuration that declares a
zone twice, and then answers nothing on the LAN, so a wildcard for the router's own domain, a DHCP domain, or a domain
another override already uses, is refused before anything is written.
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


def plan(rows, wanted, owner):
    """What to do: (add, update, delete), each a list. add holds records; update (uuid, before, record); delete
    (uuid, before). Rows that are not the role's own are never in it."""
    mine = [row for row in rows if owned(row, owner)]
    add, update, delete, matched = [], [], [], set()
    for entry in wanted:
        found = next((row for row in mine if key(row) == key(entry) and row["uuid"] not in matched), None)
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
                f"{zone} is the router's own domain or a DHCP domain: a wildcard for it would declare its zone a "
                "second time, and Unbound would stop answering. Give the apps another domain (kubernetes_domain)."
            )
        for row in rows:
            if owned(row, owner) or str(row.get("enabled", "1")) != "1":
                continue
            domain = str(row.get("domain", "")).lower().rstrip(".")
            if domain == zone or domain.endswith("." + zone):
                what = row.get("description") or "no description"
                problems.append(
                    f"The router's own override {row.get('hostname')}.{domain} ({what}) is inside {zone}, which the "
                    "wildcard answers for whole: delete or move it by hand, or give the apps another domain."
                )
    return problems
