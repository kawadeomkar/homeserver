#!/usr/bin/python

DOCUMENTATION = r"""
---
module: opnsense_source_nat
short_description: Keep the router's one source NAT rule for direct tailnet connections
description:
  - >-
    Keeps one source NAT rule of the role's own, found by its description, "O(owner): tailnet direct connections
    (roles/opnsense)": UDP from O(address) and source port O(port), out O(interface), translated to the interface's
    address, with Endpoint Independent on (OPNsense 26.7.2 and later), so the router keeps one public port for the
    node's WireGuard traffic whatever the peer, and a peer behind an easy NAT, or on a public address, can reach it
    directly. Tailscale still relays whenever it cannot.
  - Reads every source NAT rule through the CSV export (C(GET /api/firewall/source_nat/download_rules)), which lists
    them in every mode, and the outbound NAT mode (C(GET /api/firewall/source_nat/get)). Refuses, before writing
    anything, when two rules carry the description, and, with O(enabled), a router whose outbound NAT is Manual or
    Disabled, since someone chose that. Never edits, moves or deletes another rule, and never deletes its own.
  - Automatic mode loads no manual rule, and Hybrid loads every enabled one, so before it sets Hybrid it lists every
    enabled manual rule but its own (C(others)), and refuses, before writing anything, while there is one, unless
    O(load_manual) says to load them too.
  - With O(enabled), adds the rule (C(POST /api/firewall/source_nat/add_rule)), or sets back every field that differs
    (C(POST /api/firewall/source_nat/set_rule/<uuid>)), and turns Automatic into Hybrid
    (C(POST /api/firewall/source_nat/set)), which keeps every automatic rule, since OPNsense loads a source NAT rule
    only in Hybrid or Manual mode. Without it, turns the role's rule off
    (C(POST /api/firewall/source_nat/toggle_rule/<uuid>/0)) when it is on, and leaves the mode as it is; a user that
    may not read source NAT is reported, not a failure.
  - A change is applied (C(POST /api/firewall/source_nat/apply), which reloads pf). OPNsense 26.7 has no savepoint or
    rollback for it, so the module then confirms the router still answers through its API and reads the rule back,
    and its failure names the undo, the backup O(fallback), taken first, or the setting turned off.
  - With O(record), it writes that file before its first write, naming the backup O(fallback), and removes it once
    the change is applied, so a run cut off in between leaves it, and the next run applies what is saved, with nothing
    to write too, since the API cannot tell what pf runs from what is saved. That run names the record's backup as the
    undo, taken before the change, never one of its own, which would hold the change.
  - pf translates a connection when it makes its state, and tailscaled refreshes its UDP states every few seconds, so
    they never expire and keep the mapping they were made with. So the module lists the states of the rule's source
    (C(POST /api/diagnostics/firewall/query_states)), UDP from its address and port translated out its interface, and
    drops each by its id (C(POST /api/diagnostics/firewall/del_state/<id>)), every one right after it applied a change
    to the rule or the mode, and, with the rule on and nothing to change, every one when they map to more than one
    outside port, which Endpoint Independent never makes, so some were made before the rule. tailscaled makes them
    again within seconds, with the rule's mapping. It drops no other state.
  - A state names its interface when states are bound to interfaces; a floating one, OPNsense's default, only by the
    route the firewall's own outbound rule gives it (route-to <gateway>@<device>, while the gateway is forced), so the
    module reads the interface's device from the newest configuration revision
    (C(GET /api/core/backup/download/this/<id>)), and leaves, reporting them, the states of the source that name none.
    Turned off, a user that may not read the states is reported, not a failure.
options:
  enabled:
    description: Keep the rule on. False turns the role's rule off, when there is one, and adds none.
    type: bool
    default: true
  address:
    description: The LAN IPv4 address of the Tailscale node, the rule's source. Required with O(enabled).
    type: str
    default: ""
  port:
    description: The UDP port the node's tailscaled listens on, the rule's source port.
    type: int
    default: 41641
  interface:
    description: The WAN interface the rule translates on, as OPNsense names it.
    type: str
    default: wan
  owner:
    description: What starts the rule's description, marking it as this role's.
    type: str
    default: homeserver
  record:
    description: The file kept while a change is saved but not yet applied, naming the backup taken before it. Empty,
      none is kept.
    type: path
    default: ""
  fallback:
    description: The backup taken before the change, named as its undo when the router stops answering; a record of a
      change an earlier run saved names its own, which comes first.
    type: str
    default: ""
  load_manual:
    description: Set Hybrid from Automatic even though the router holds other enabled manual rules, which Hybrid loads
      too. False refuses, naming them.
    type: bool
    default: false
attributes:
  check_mode:
    support: full
  diff_mode:
    support: full
  platform:
    platforms: posix
extends_documentation_fragment:
  - ansible.builtin.action_common_attributes
  - opnsense_api
  - opnsense_api.key
"""

RETURN = r"""
rule:
  description: >-
    What happened to the role's rule: added, corrected, enabled, disabled, unchanged, absent (none, and none wanted),
    or unread (the user may not read source NAT, with O(enabled) false). In a dry run, what would.
  type: str
  returned: success
corrected:
  description: "The fields set back, each as C(field: was → wanted)."
  type: list
  elements: str
  returned: success
mode:
  description: The outbound NAT mode once the module is done (automatic, hybrid, advanced or disabled).
  type: str
  returned: success
mode_was:
  description: The outbound NAT mode it found.
  type: str
  returned: success
applied:
  description: Whether the change was applied, pf reloaded with it.
  type: bool
  returned: success
unapplied:
  description: Whether an earlier run saved a change and was cut off before it applied it (its O(record)).
  type: bool
  returned: success
uuid:
  description: The role's rule's uuid, once there is one.
  type: str
  returned: success
fallback:
  description: >-
    The backup named as the undo: the one O(record) names when an earlier run saved a change and was cut off before it
    applied it, else O(fallback).
  type: str
  returned: success
others:
  description: >-
    The router's other enabled manual rules, which the Hybrid mode the module sets from Automatic loads too, each as
    its description, interface, source and translation; empty unless it sets Hybrid.
  type: list
  elements: str
  returned: success
writes:
  description: Whether the module saves a change to the rule or the mode (in a dry run, would).
  type: bool
  returned: success
stale:
  description: >-
    Why the states of the rule's source were dropped (in a dry run, would be): C(change), since each holds the mapping
    from before the change applied; C(before), since they map to more than one outside port, so some were made before
    the rule; empty, none were.
  type: str
  returned: success
source:
  description: The rule's source whose states the module read, as C(address:port); empty when it read none.
  type: str
  returned: success
dropped:
  description: How many of its states were dropped (in a dry run, would be).
  type: int
  returned: success
ports:
  description: How many outside ports the states dropped mapped to.
  type: int
  returned: success
unplaced:
  description: >-
    How many UDP states translated from the rule's source name no interface, neither bound to one nor routed out of
    one, so the module cannot tell they were translated out O(interface), and leaves them.
  type: int
  returned: success
unread:
  description: Whether the API user may not read the firewall's states, which the module then left as they are (only
    with O(enabled) false).
  type: bool
  returned: success
"""

import csv
import io
import ipaddress
import json
import re
import xml.etree.ElementTree as ET

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.opnsense_api import (
    OPNsenseAuthError,
    OPNsenseError,
    api_argument_spec,
    newest_revision,
    open_client,
)
from ansible.module_utils.opnsense_record import RecordError, forget, load, write

BASE = "/api/firewall/source_nat/"
RULES = BASE + "download_rules"
MODE = BASE + "get"
SET_MODE = BASE + "set"
ADD = BASE + "add_rule"
SET = BASE + "set_rule/"
TOGGLE = BASE + "toggle_rule/"
APPLY = BASE + "apply"
# The firewall's states ("Diagnostics: Show States"): the search, and the drop of one by its id and its creator's.
STATES = "/api/diagnostics/firewall/query_states"
DROP = "/api/diagnostics/firewall/del_state/"
# The states asked for at a time; the search's own default is 9999.
PAGE = 500
# A state's id as query_states names it, "<id>/<creatorid>" in hex, which del_state takes as two path segments.
STATE_ID = re.compile(r"^[0-9a-f]{1,16}/[0-9a-f]{1,8}$")
# What pfctl -k id says, which del_state returns: "killed 1 states", or 0 for one already gone.
KILLED = re.compile(r"killed (\d+) states")
# The fields that decide what the rule matches and how it translates, which the module keeps; the rest (its
# sequence, logging, categories, the tag it sets, nosync, the source hash key) it leaves as found.
KEPT = (
    "enabled",
    "nonat",
    "interface",
    "ipprotocol",
    "protocol",
    "source_net",
    "source_not",
    "source_port",
    "destination_net",
    "destination_not",
    "destination_port",
    "target",
    "target_port",
    "poolopts",
    "staticnatport",
    "endpoint-independent",
    "tagged",
)
MODES = {"automatic": "Automatic", "hybrid": "Hybrid", "advanced": "Manual", "disabled": "Disabled"}


def marker(owner):
    return f"{owner}: tailnet direct connections (roles/opnsense)"


def wanted(address, port, interface, owner):
    """The rule as the role keeps it: what add_rule takes, and what the export lists for it."""
    return {
        "enabled": "1",
        "nonat": "0",
        "interface": interface,
        "ipprotocol": "inet",
        "protocol": "UDP",
        "source_net": address,
        "source_not": "0",
        "source_port": str(port),
        "destination_net": "any",
        "destination_not": "0",
        "destination_port": "",
        "target": "",
        "target_port": "",
        "poolopts": "",
        "staticnatport": "0",
        "endpoint-independent": "1",
        "tagged": "",
        "description": marker(owner),
    }


def rules(raw):
    """Every source NAT rule the export lists, each a dict of its columns, the uuid under @uuid."""
    text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else str(raw)
    if not text.strip():
        return []
    rows = list(csv.DictReader(io.StringIO(text), delimiter=";"))
    if rows and "@uuid" not in rows[0]:
        raise OPNsenseError(f"the router's source NAT export has no @uuid column: {text[:200]!r}")
    return rows


def selected(options):
    """The key an option field marks selected ({key: {value, selected}}), or ''."""
    options = options if isinstance(options, dict) else {}
    found = [k for k, option in options.items() if isinstance(option, dict) and str(option.get("selected")) == "1"]
    return found[0] if found else ""


def read_mode(api):
    answer = api.get(MODE)
    mode = selected(((answer.get("filter") or {}).get("general") or {}).get("snat_mode"))
    if mode not in MODES:
        raise OPNsenseError(f"the router names no outbound NAT mode the module knows: {json.dumps(answer)[:300]}")
    return mode


def saved(answer, what):
    """A write's answer, or an error naming the router's validations."""
    if answer.get("result") != "saved":
        problems = answer.get("validations") or {}
        said = "; ".join(f"{field}: {message}" for field, message in sorted(problems.items())) or str(answer)
        raise OPNsenseError(f"the router refused {what}: {said}")
    return answer


def described(rule):
    """A rule as a refusal and the report name it: its description, interface, source and translation."""
    name = f'"{rule["description"]}"' if rule.get("description") else "a rule without a description"
    source = ("not " if rule.get("source_not") == "1" else "") + (rule.get("source_net") or "any")
    source += f" port {rule['source_port']}" if rule.get("source_port") else ""
    if rule.get("nonat") == "1":
        translation = "no NAT"
    else:
        translation = "to " + (rule.get("target") or "the interface's address")
        translation += f" port {rule['target_port']}" if rule.get("target_port") else ""
    return f"{name} (on {rule.get('interface') or 'no interface'}, from {source}, {translation})"


def lines(mode, rule):
    """The mode and the role's rule as diff lines: the fields the module keeps."""
    out = [f"outbound NAT mode: {mode}"]
    if rule is None:
        return "\n".join([*out, "rule: none"]) + "\n"
    return "\n".join(out + [f"rule {field}: {rule.get(field, '')}" for field in KEPT]) + "\n"


def read_record(path):
    """An earlier run's record of a change it saved and was cut off before applying, with the backup it took before the
    change (module_utils/opnsense_record.py), or None."""
    try:
        record = load(path, "The record of an earlier run's NAT change")
    except RecordError as exc:
        raise OPNsenseError(str(exc)) from exc
    if record is not None and (not isinstance(record, dict) or record.get("apply") is not True):
        raise OPNsenseError(f"the record of an earlier run's NAT change {path} is not one the role wrote")
    return record


def own_rule(found, description):
    """(the role's rule, None without one; a refusal, or ''): two or more carrying its description are refused, since
    the role cannot tell which is its own."""
    mine = [rule for rule in found if rule.get("description") == description]
    if len(mine) > 1:
        return None, (
            f"{len(mine)} source NAT rules carry the role's description, {description!r} "
            f"({', '.join(rule['@uuid'] for rule in mine)}), so the role cannot tell which is its own, and nothing was "
            "written to the router. Delete the copies that are not wanted, or restore a backup from before they were "
            "made (just deploy router -e opnsense_restore=<backup>); the role never deletes a rule itself."
        )
    return (mine[0] if mine else None), ""


def mode_refusal(mode, enabled):
    """The refusal of an outbound NAT in Manual or Disabled mode, which someone chose, while the rule is on; or ''."""
    if not enabled or mode not in ("advanced", "disabled"):
        return ""
    return (
        f"The router's outbound NAT is in {MODES[mode]} mode, which someone chose, and the role sets Hybrid "
        "only from Automatic: OPNsense loads a source NAT rule only in Hybrid or Manual mode, and in Manual mode "
        "it makes none for the LAN by itself. Nothing was written to the router. If that mode was not meant, set "
        "Automatic or Hybrid again (Firewall: NAT: Source NAT); otherwise turn direct connections off "
        "(opnsense_tailscale_direct: false in group_vars/all/local.yml)."
    )


def loaded_beside(found, description, mode, enabled):
    """Every enabled manual rule but the role's, described, that Hybrid would start loading: only when the rule is on
    and the mode is Automatic, from which the role sets Hybrid."""
    if not enabled or mode != "automatic":
        return []
    return [described(rule) for rule in found if rule.get("description") != description and rule.get("enabled") == "1"]


def others_refusal(others, load_manual):
    """The refusal of Hybrid over the router's own enabled manual rules, naming each, unless asked to load them; or
    ''."""
    if not others or load_manual:
        return ""
    count = f"{len(others)} rule{'s' if len(others) > 1 else ''}"
    return (
        "The router's outbound NAT is in Automatic mode, which loads no manual source NAT rule, and Hybrid, "
        f"which the role sets for its own rule, loads every enabled one: {count} the router holds would start "
        f"translating too: {'; '.join(others)}. Nothing was written to the "
        "router. If each is meant to translate, run again with -e opnsense_nat_load_manual_rules=true. If not, "
        "the role changes no rule it did not make: leave direct connections off (opnsense_tailscale_direct: false "
        "in group_vars/all/local.yml), or restore a backup from before the rule was made (just deploy router "
        "-e opnsense_restore=<backup>)."
    )


def plan(mine, mode, want, enabled):
    """(what happens to the rule, the fields set back, the mode wanted, the rule after) from what the router holds:
    the role's rule (None without one) and the mode."""
    if not enabled:
        if mine is None:
            return "absent", [], mode, None
        if mine.get("enabled") == "1":
            return "disabled", [], mode, {**mine, "enabled": "0"}
        return "unchanged", [], mode, mine
    differ = [f"{f}: {mine.get(f, '')} → {want[f]}" for f in KEPT if mine is not None and mine.get(f, "") != want[f]]
    if mine is None:
        action = "added"
    elif not differ:
        action = "unchanged"
    elif differ == [f"enabled: {mine.get('enabled', '')} → 1"]:
        action = "enabled"
    else:
        action = "corrected"
    return action, differ, "hybrid" if mode == "automatic" else mode, {**(mine or {}), **want}


def device_of(content, interface):
    """The device an interface is (interfaces/<name>/if) in a configuration file, or '' for an interface it lacks."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise OPNsenseError(f"the router's newest configuration revision cannot be read: {exc}") from exc
    return (root.findtext(f"./interfaces/{interface}/if") or "").strip() if re.fullmatch(r"\w+", interface) else ""


def of_rule(rows, address, port, device):
    """(the states pf translated from the rule's source out its interface, those translated from it that name no
    interface): UDP, outbound, from `address`:`port` inside (nat_addr and nat_port, as query_states lists a translated
    state). A state bound to an interface names it as its own; a floating one, OPNsense's default (iface "all"), only by
    the route its rule gives it, which the firewall's own outbound rule does ("force gw": route-to <gateway>@<device>).
    Nothing else of the source's: never its TCP states, the LAN's side of a connection, or a state out another
    interface."""
    mine, unplaced = [], []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("proto")).lower() != "udp" or row.get("direction") != "out":
            continue
        if row.get("nat_addr") != address or str(row.get("nat_port")) != str(port):
            continue
        routed = str(row.get("route-to") or "")
        if device and (row.get("iface") == device or routed.rpartition("@")[2] == device):
            mine.append(row)
        elif device and row.get("iface") == "all" and not routed:
            unplaced.append(row)
    return mine, unplaced


def outside(states):
    """The outside ports the states map to, each once."""
    return sorted({str(state.get("src_port")) for state in states})


def stale(states, change, kept):
    """Why the states are dropped, or '': 'change', every one, after a change to the rule or the mode, since each holds
    the mapping from before it; 'before', with the rule kept as it is, when they map to more than one outside port,
    which Endpoint Independent never makes, so some were made before the rule."""
    if not states:
        return ""
    if change:
        return "change"
    return "before" if kept and len(outside(states)) > 1 else ""


def read_states(api, address, port):
    """Every state of the source the state table's search finds (an address and port among a state's addresses), a
    page at a time."""
    rows, current = [], 1
    while True:
        body = {"searchPhrase": f"{address}:{port}", "rowCount": PAGE, "current": current}
        answer = api.post(STATES, body)
        page = answer.get("rows") if isinstance(answer, dict) else None
        if not isinstance(page, list):
            raise OPNsenseError(f"the router's state table answered {json.dumps(answer)[:300]}")
        rows += page
        if not page or len(rows) >= int(answer.get("total") or 0):
            return rows
        current += 1


def drop_states(api, states):
    """Drop each state by its id; how many the router says it dropped, none for one already gone."""
    dropped = 0
    for state in states:
        name = str(state.get("id") or "")
        if not STATE_ID.match(name):
            raise OPNsenseError(f"the router lists a state whose id, {name!r}, is not a state's id")
        answer = api.post(DROP + name)
        said = KILLED.search(str((answer or {}).get("result") or ""))
        if said is None:
            raise OPNsenseError(f"the router did not drop the state {name}: it answered {answer!r}")
        dropped += int(said[1])
    return dropped


def source_states(api, rule):
    """(the states pf translated from the rule's source out its interface, those of the source that name no
    interface), the interface's device read from the router's newest configuration revision."""
    address, port = rule.get("source_net", ""), rule.get("source_port", "")
    device = device_of(newest_revision(api)[1], rule.get("interface", ""))
    return of_rule(read_states(api, address, port), address, port, device)


def main():
    spec = api_argument_spec()
    spec.update(
        enabled=dict(type="bool", default=True),
        address=dict(type="str", default=""),
        port=dict(type="int", default=41641),
        interface=dict(type="str", default="wan"),
        owner=dict(type="str", default="homeserver"),
        record=dict(type="path", default=""),
        fallback=dict(type="str", default=""),
        load_manual=dict(type="bool", default=False),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    params = module.params
    enabled, record = params["enabled"], params["record"]
    if enabled:
        try:
            address = str(ipaddress.IPv4Address(params["address"].strip()))
        except ValueError:
            module.fail_json(msg=f"address must be the Tailscale node's IPv4 address, not {params['address']!r}.")
        if not 1 <= params["port"] <= 65535:
            module.fail_json(msg=f"port must be a UDP port, from 1 to 65535, not {params['port']}.")
    else:
        address = params["address"].strip()
    want = wanted(address, params["port"], params["interface"], params["owner"])
    result = dict(changed=False, rule="unread", corrected=[], mode="", mode_was="", applied=False, unapplied=False)
    result.update(uuid="", others=[], fallback="", writes=False, stale="", source="", dropped=0, ports=0, unplaced=0)
    result["unread"] = False

    try:
        api = open_client(module)
        earlier = read_record(record)
        result["unapplied"] = earlier is not None
        # The undo is the backup from before the change: for a change an earlier run saved, the one it took.
        result["fallback"] = str((earlier or {}).get("backup") or "") or params["fallback"]
        try:
            mode = read_mode(api)
            found = rules(api.download(RULES))
        except OPNsenseAuthError as exc:
            if enabled or "answered 403" not in str(exc):
                raise
            # Turned off, the stage needs no privilege of its own: a user that never held it made no rule.
            module.exit_json(**result)
    except OPNsenseError as exc:
        module.fail_json(msg=f"{exc}. Nothing was written to the router.")
    mine, refused = own_rule(found, want["description"])
    if refused:
        module.fail_json(msg=refused, **result)
    result["mode_was"] = mode
    refused = mode_refusal(mode, enabled)
    if refused:
        module.fail_json(msg=refused, **result)
    result["others"] = loaded_beside(found, want["description"], mode, enabled)
    refused = others_refusal(result["others"], params["load_manual"])
    if refused:
        module.fail_json(msg=refused, **result)
    action, differ, mode_wanted, after = plan(mine, mode, want, enabled)
    result.update(
        rule=action,
        corrected=differ if action in ("corrected", "enabled") else [],
        mode=mode_wanted,
        uuid=(mine or {}).get("@uuid", ""),
    )
    writes = action in ("added", "corrected", "enabled", "disabled") or mode_wanted != mode
    change = writes or result["unapplied"]
    # The states of the rule's source, as the rule stands once the run is done: while it is on, and after a change
    # while it is off (turned off, its source is still its own). Off and unchanged, none is read.
    rule = after if enabled or change else None
    states, unplaced = [], []
    if rule is not None:
        result["source"] = f"{rule.get('source_net', '')}:{rule.get('source_port', '')}"
        try:
            states, unplaced = source_states(api, rule)
        except OPNsenseAuthError as exc:
            if enabled or "answered 403" not in str(exc):
                module.fail_json(msg=f"{exc}. Nothing was written to the router.", **result)
            # Turned off, the stage needs no privilege of its own: the states keep the mapping they were made with.
            result["unread"] = True
        except OPNsenseError as exc:
            module.fail_json(msg=f"{exc}. Nothing was written to the router.", **result)
    why = stale(states, change, enabled and not change)
    result.update(writes=writes, stale=why, unplaced=len(unplaced))
    if why:
        result.update(dropped=len(states), ports=len(outside(states)))
    result["changed"] = change or why == "before"
    # Only when the task asks for it: ansible-playbook --diff prints any difference a module returns, whatever the
    # task's own diff says, and the role's write leaves it to the plan before it.
    if writes and module._diff:
        result["diff"] = dict(before=lines(mode, mine), after=lines(mode_wanted, after))
    if not result["changed"] or module.check_mode:
        module.exit_json(**result)
    if change:
        apply_change(module, api, result, earlier, want, writes, (mode, mode_wanted), action)
        # Every state of the source made before the reload holds the mapping from before the change.
        if rule is not None and not result["unread"]:
            try:
                states, unplaced = source_states(api, rule)
            except OPNsenseError as exc:
                module.fail_json(msg=f"The router applied the change, but reading its states failed ({exc}).", **result)
            result.update(stale="change" if states else "", ports=len(outside(states)), unplaced=len(unplaced))
    result["dropped"] = 0
    try:
        for state in states:
            result["dropped"] += drop_states(api, [state])
    except OPNsenseError as exc:
        done = f"after dropping {result['dropped']} of {len(states)}"
        module.fail_json(
            msg=(
                f"The router applied the change, but dropping the states of {result['source']} failed ({exc}), {done}: "
                "those left keep the mapping from before the change while tailscaled's traffic refreshes them."
                + (" The next run drops them while they map to more than one outside port." if enabled else "")
            )
            if change
            else f"Dropping the states of {result['source']} made before the rule failed ({exc}), {done}. Nothing else "
            "was changed; the next run drops those left.",
            **result,
        )
    module.exit_json(**result)


def apply_change(module, api, result, earlier, want, writes, modes, action):
    """Save the change (writes: to the rule or the mode; none, for a change an earlier run saved), apply it and read it
    back, failing with its undo named; once it reads back as written, the record is forgotten."""
    record, enabled = module.params["record"], module.params["enabled"]
    mode, mode_wanted = modes
    try:
        if record and writes:
            write(record, {"apply": True, "backup": result["fallback"]}, "saving")
        if action == "added":
            result["uuid"] = str(saved(api.post(ADD, {"rule": want}), "adding the rule").get("uuid") or "")
        elif action in ("corrected", "enabled"):
            saved(api.post(SET + result["uuid"], {"rule": want}), "setting the rule back")
        elif action == "disabled":
            answer = api.post(TOGGLE + result["uuid"] + "/0")
            if answer.get("result") != "Disabled":
                raise OPNsenseError(f"the router did not turn the rule off: {answer}")
        if mode_wanted != mode:
            saved(api.post(SET_MODE, {"filter": {"general": {"snat_mode": mode_wanted}}}), "setting Hybrid mode")
    except (OPNsenseError, RecordError) as exc:
        module.fail_json(
            msg=f"{exc}. Nothing was applied: pf runs the router's NAT as before"
            + (
                ", and the next run applies what this one saved before it stopped."
                if record
                else "; what this run saved before it stopped is loaded at the router's next filter reload."
            ),
            **result,
        )

    taken = "the run that was cut off" if (earlier or {}).get("backup") else "this run"
    undo = (
        f"restore the backup {taken} took first (just deploy router -e opnsense_restore={result['fallback']})"
        if result["fallback"]
        else "turn opnsense_tailscale_direct off and run again"
    )
    try:
        answer = api.post(APPLY)
    except OPNsenseError as exc:
        module.fail_json(
            msg=f"The change was saved, but applying it failed ({exc}): whether pf runs it is unknown. "
            + ("The next run applies it again. " if record else "")
            + f"To undo it, {undo}.",
            **result,
        )
    if str(answer.get("status") or "").strip() != "OK":
        module.fail_json(
            msg=f"The change was saved, but the router's filter reload answered {answer!r}. "
            + ("The next run applies it again. " if record else "")
            + f"To undo it, {undo}.",
            **result,
        )
    try:
        now = read_mode(api)
        back = [rule for rule in rules(api.download(RULES)) if rule.get("description") == want["description"]]
    except OPNsenseError as exc:
        module.fail_json(
            msg=f"The router applied the change, but no longer answers through its API ({exc}). Once it answers, "
            f"{undo}; if it does not, its console can restore a backup.",
            **result,
        )
    # What the router holds now, planned again: nothing left to do, or the change did not take.
    again, differ = plan(back[0] if len(back) == 1 else None, now, want, enabled)[:2]
    if now != mode_wanted or len(back) > 1 or again not in ("unchanged", "absent") or (enabled and not back):
        held = f"; its rule differs ({', '.join(differ)})" if differ else ""
        module.fail_json(
            msg=f"The router applied the change, but reads back outbound NAT mode {now} and {len(back)} rule(s) of "
            f"the role's{held}, not what was written. To undo the change, {undo}.",
            **result,
        )
    left = forget(record)
    if left:
        module.warn(f"removing {record} failed ({left}): the next run applies the router's NAT again, needlessly.")
    result["applied"] = True


if __name__ == "__main__":
    main()
