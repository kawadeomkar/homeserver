"""An answer's shape: its key paths and the types found at each, never a value, and how two shapes differ.

A path is written as the reports print it: ``[]`` for any element of a list, ``<key>`` for any key that is data, and
names joined by dots (``[].topology.data[].status``); ``$`` is the answer itself. The elements of a list, and the
entries of a mapping whose keys are data, are taken together, so a path holds every type any of them has there.

A key that is data, such as an interface's name, a disk's serial, a dataset, a VM's id, an address, a MAC or a
tailnet name, never becomes part of a path. Which keys are data is told three ways:

- the read declares its mapping (``maps``), the only way for names that look like any field's (a pool called ``data``);
- the key has a form no field of these APIs has (DATA_KEY), and then every key of its mapping is data;
- each entry is one of OPNsense's choices, ``{value, selected}``, whose keys are what can be chosen.

Pure Python with no imports beyond the standard library: it also runs on the Proxmox host.
"""

import re

KEY = "<key>"
ITEM = "[]"
ROOT = "$"

# The forms of a key that is data and never a field's name. A VM's own options (scsi0, net0, ide2) are fields: Proxmox
# names them, and the roles read them by those names.
DATA_KEY = re.compile(
    r"""
      .*[\s:/@.\\].*                                      # an address, a MAC, a path, a dataset, a DNS or tailnet name
    | [0-9].*                                             # a VM's id, a PCI address, a serial that begins with a digit
    | (?=.*[0-9])[0-9A-Fa-f-]{8,}                         # a UUID, a guid, a digest
    | (?=.*[0-9])(?=.*[A-Z])[0-9A-Z_-]{6,}                # a serial number, a hostname in capitals
    | (en|eth|wl|ww|ib|bond|br|vmbr|tap|veth|fwbr|fwpr|fwln|wg|tailscale|igb|igc|ixl|ix|em|vtnet|lagg|vlan)
      [a-z]{0,2}[0-9][0-9a-z_-]*                          # a network interface, Linux's names and FreeBSD's
    | (?!md5\Z)(nvme|da|ada|nda|nvd|md|dm-|loop|sr|zd)[0-9][0-9a-z]*   # a disk
    | (sd[a-z]{1,2}|(vd|hd|xvd)[a-z])[0-9]*
    """,
    re.VERBOSE,
)
# An enumeration's value outside the known ones is said only when it is a word such as an API's states are.
WORD = re.compile(r"[A-Za-z][A-Za-z_-]{0,23}")


def is_data_key(key):
    """Whether a mapping's key is data by its form alone."""
    return not isinstance(key, str) or not key or DATA_KEY.fullmatch(key) is not None


def _is_choices(value):
    return bool(value) and all(isinstance(v, dict) and {"value", "selected"} <= set(v) for v in value.values())


def _join(path, part):
    if part == ITEM:
        return path + ITEM if path != ROOT else ITEM
    return part if path == ROOT else f"{path}.{part}"


def _type(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "object" if value else "empty"
    # PHP writes an empty mapping as an empty list, so an empty one says neither which it is nor what it holds.
    return "list" if value else "empty"


def shape(answer, maps=(), enums=None):
    """{path: {"types": [...], "within": path or None, "entry": bool}} of an answer. `maps` are the paths of the
    mappings whose keys are data, `enums` {path: the values known there}. `within` is the path it was found in, and
    `entry` whether it is a list's element or a data key's entry, which another answer may simply have none of."""
    enums = enums or {}
    out = {}

    def add(value, path, within, entry):
        found = out.setdefault(path, {"types": set(), "within": within, "entry": entry})
        found["types"].add(_type(value))
        if path in enums and isinstance(value, str) and value not in enums[path]:
            found["types"].add(f"the value {value}" if WORD.fullmatch(value) else "a value of another form")
        if isinstance(value, dict):
            data = path in maps or any(is_data_key(key) for key in value) or _is_choices(value)
            for key, inner in value.items():
                add(inner, _join(path, KEY if data else key), path, data)
        elif isinstance(value, list):
            for inner in value:
                add(inner, _join(path, ITEM), path, True)

    add(answer, ROOT, None, False)
    return {path: {**found, "types": sorted(found["types"])} for path, found in out.items()}


def merged(shapes):
    """Several answers' shapes, of one read made for several VMs or storages, as one."""
    out = {}
    for one in shapes:
        for path, found in one.items():
            into = out.setdefault(path, {**found, "types": []})
            into["types"] = sorted(set(into["types"]) | set(found["types"]))
    return out


def differences(fake, machine, optional=(), nullable=()):
    """How a machine's shape differs from its fake's, as [{path, fake, machine}], each side its types in words.

    Only the fake's paths are looked for: a role reads what its fake answers, or its tests fail, so a field the fake
    leaves out is one no role reads, and its name is never said. A path is missing when the machine answered the
    mapping around it without it; under a list, a mapping of data keys or a field that was empty or absent, nothing
    can be told and nothing is said, nor of a path in `optional` (all of them, with "*"). A type is a difference when
    the machine answers one the fake never does, bar null at a path in `nullable`."""
    out, gone, any_may = [], set(), "*" in optional
    for path, wanted in fake.items():
        within = wanted["within"]
        if within in gone:
            gone.add(path)
            continue
        found = machine.get(path)
        if found is None:
            gone.add(path)
            around = machine.get(within, {}).get("types", [])
            if not wanted["entry"] and "object" in around and not (any_may or path in optional):
                out.append({"path": path, "fake": _words(wanted["types"]), "machine": "missing"})
            continue
        known = set(wanted["types"]) - {"empty", "null"}
        # A fake that only ever answers nothing here says nothing about the type.
        new = set(found["types"]) - set(wanted["types"]) - {"empty"}
        if path in nullable:
            new -= {"null"}
        if known and new:
            out.append({"path": path, "fake": _words(wanted["types"]), "machine": _words(found["types"])})
    return out


def shared(fake, machine):
    """The fake's paths whose types the machine's answer says something of too. None means the comparison proved
    nothing: one side answered an empty list or mapping, or nothing at all (no VM running for a guest agent to
    answer), so no path of the fake could be looked for."""
    blank = {"empty", "null"}
    return [
        path
        for path, wanted in fake.items()
        if path in machine and set(wanted["types"]) - blank and set(machine[path]["types"]) - blank
    ]


def _words(types):
    return " or ".join(types)
