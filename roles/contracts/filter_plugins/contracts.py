"""What just contracts prints, from what contract_read found on each machine.

The text goes through just status's own masking of addresses (roles/status's filters), though a path holds only names
the fake's answers have too: a second lock, should a read's shape ever carry more.
"""

import importlib.util
import sys
from pathlib import Path


def _status():
    """roles/status/filter_plugins/status.py, loaded by path once: a filter plugin is no module another can import."""
    name = "homeserver_status_filters"
    if name not in sys.modules:
        path = Path(__file__).resolve().parents[2] / "status" / "filter_plugins" / "status.py"
        spec = importlib.util.spec_from_file_location(name, path)
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


NAMES = {
    "nas": "the NAS",
    "proxmox": "the Proxmox host",
    "router": "the router",
    "tailnet": "Tailscale's API",
    "cluster": "the cluster's nodes",
}
FAKES = {
    "nas": "fake_truenas.py",
    "proxmox": "fake_pve.py",
    "router": "fake_opnsense.py",
    "tailnet": "fake_tailscale_api.py",
    "cluster": "fake_talos.py",
}


def _count(number, one, many):
    return f"{number} {one if number == 1 else many}"


def contracts_counts(found):
    """{differences, unread, compared, nothing} over what was found, {system: contract_read's reads}: `compared` the
    reads whose answers shared a path to compare, `nothing` those that did not, which are neither the same nor a
    difference."""
    reads = [read for system in found.values() for read in system]
    return {
        "compared": sum("differences" in read and "nothing" not in read for read in reads),
        "nothing": sum("nothing" in read for read in reads),
        "differences": sum(len(read.get("differences", [])) for read in reads),
        "unread": sum("unread" in read for read in reads),
    }


def contracts_report(found):
    """The report's lines, the gist first: each difference under its machine, with the read, the roles that make it and
    both sides' types, each read without an answer, and each whose answers had nothing to compare, which proved
    nothing. A machine whose every answer matches its fake's is one line."""
    counts = contracts_counts(found)
    if not found:
        return ["No machine was read."]
    lines = [
        f"{_count(counts['differences'], 'difference', 'differences')} in {_count(counts['compared'], 'read', 'reads')}"
        + (f", {counts['nothing']} with nothing to compare" if counts["nothing"] else "")
        + (f", {counts['unread']} not read" if counts["unread"] else "")
    ]
    for system, reads in found.items():
        mine = contracts_counts({system: reads})
        said = f"{NAMES[system]} and {FAKES[system]}: "
        if not mine["compared"] and not mine["nothing"]:
            lines.append(f"{said}not compared: {reads[0]['unread'] if reads else 'no reads'}")
            continue
        differ = _count(mine["differences"], "difference", "differences") if mine["differences"] else "the same"
        nothing = f", {mine['nothing']} with nothing to compare" if mine["nothing"] else ""
        lines.append(f"{said}{differ} in {_count(mine['compared'], 'read', 'reads')}{nothing}")
        for read in reads:
            by = ", ".join(read["by"])
            if "unread" in read:
                lines.append(f"  {read['name']} (roles: {by}): not read: {read['unread']}")
            if "nothing" in read:
                lines.append(f"  {read['name']} (roles: {by}): nothing to compare: {read['nothing']}")
            for one in read.get("differences", []):
                sides = f"{one['fake']} in the fake, {one['machine']} on the machine"
                lines.append(f"  {read['name']} (roles: {by}): {one['path']}: {sides}")
    return [_status().mask_addresses(line) for line in lines]


def contracts_next(found, command=""):
    """NEXT STEPS' record (roles/CLAUDE.md): a line per machine that differs from its fake, or was not read whole, each
    with `command`, where what to do is written; an empty record says nothing is left."""
    out = {}
    for system, reads in found.items():
        mine = contracts_counts({system: reads})
        text = []
        if mine["differences"]:
            text.append(f"{_count(mine['differences'], 'answer differs', 'answers differ')} from {FAKES[system]}'s")
        if mine["unread"]:
            text.append(f"{_count(mine['unread'], 'read', 'reads')} had no answer")
        out[system] = {"text": "; ".join(text), "command": command} if text else ""
    return {"contracts": out}


class FilterModule:
    def filters(self):
        return {
            "contracts_counts": contracts_counts,
            "contracts_next": contracts_next,
            "contracts_report": contracts_report,
        }
