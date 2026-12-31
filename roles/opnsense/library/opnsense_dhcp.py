#!/usr/bin/python

DOCUMENTATION = r"""
---
module: opnsense_dhcp
short_description: Keep the LAN's DHCP on the router's Dnsmasq, and take it over from ISC's DHCP once
description:
  - Keeps Dnsmasq's DHCP as O(dhcp) says (C(/api/dnsmasq/settings/...)) the general settings it names (on, DNS on port
    53053 of the router itself, the LAN's interface, the domain, authoritative, a ping before an address is offered),
    one range on the LAN and a host entry for each of O(dhcp.hosts) in the domain, with its reserved address or only its
    name; and two of Unbound's query forwards (C(/api/unbound/settings/search_forward) and the rest), the domain and the
    LAN's reverse zone, to Dnsmasq. Objects whose description starts with "O(owner):" are the role's, added, corrected
    and deleted as needed; the router's other objects are never changed, and one that clashes with the role's is refused
    before anything is written. A change restarts Dnsmasq (C(POST /api/dnsmasq/service/reconfigure)), and Unbound when a
    forward changed, then reads each one's status until it runs (C(GET /api/dnsmasq/service/status)), since a restart
    answers ok whether the service starts or not. If one does not run within O(service_wait) seconds, or a write is
    refused, the run puts the router back as it found it, inferring nothing - every write undone, each service stopped
    or started to run as it did at the run's start, then every status and object read again and compared with what the
    run found (uuids aside) - and fails, saying what it left. A run with nothing to change reads whether Dnsmasq and
    Unbound run, and restarts one that does not.
  - While os-isc-dhcp, the plugin of ISC's DHCP, is installed, it refuses, unless O(takeover). It does so when ISC
    serves the LAN, since Dnsmasq cannot serve it beside ISC, and when ISC's configuration serves no interface too,
    since only the takeover removes the plugin, so that no later change to ISC's settings starts a second DHCP server.
    It names the takeover only while ISC serves no interface but the LAN, since the takeover refuses another. It
    reads ISC's state from the router's newest configuration revision
    (C(GET /api/core/backup/download/this/<id>)), since ISC has no settings API.
  - With O(takeover), while os-isc-dhcp is installed, it logs in to the web UI as O(gui_user), whose session may call
    ISC's service API that no API privilege grants, and refuses first anything that would leave the LAN without DHCP
    or with two servers. Before its first write it records, in O(record), the backup O(fallback) names and what it
    found running and saved. Then, in one run, it writes Dnsmasq's objects leaving Dnsmasq's enable as it is,
    deleting the router's own hosts that share a name, a MAC or an address with the role's; stops ISC
    (C(POST /api/dhcpv4/service/stop)); turns Dnsmasq on and starts it and restarts Unbound; and removes os-isc-dhcp
    (C(POST /api/core/firmware/remove/os-isc-dhcp)), polling the job (C(GET /api/core/firmware/upgradestatus)) and
    reading the installed plugins after it, the record's phase written as each step ends. A failure before the removal
    puts the router back as the record has it, as above.
  - A takeover run reads O(record) first. It resumes only an earlier run that left Dnsmasq serving the LAN (the phase
    serving), and only when the router is still so and holds what the settings give; it then only removes the plugin,
    and names the record's backup as the fallback. Objects that differ stop it, naming both causes (the settings
    changed, or the router's objects did) and showing what the router holds beside what the settings give. From any
    other unfinished phase, and when the role's objects are on a router with no such record, it stops with nothing sent
    but reads, naming the restore of that backup.
  - A run without O(takeover) reads O(record) too while os-isc-dhcp is installed, and when it says an earlier takeover
    run did not finish (writing, isc stopped, serving or putting back), stops with nothing sent but reads, saying what
    the record says and what the run reads of the router, and naming the takeover's command when the router is as a
    serving record left it, else the restore of the record's backup.
  - A run without O(takeover) that writes keeps a record of its own beside O(record), C(restart.json), written the
    same way before its first write, naming the services it will restart, and removed once they run, or once its
    put-back has put the router back as it was. A run killed in between leaves it, and the next run restarts those
    services with what is saved, with nothing to write too, saying why, since the router's API cannot tell what a
    service runs from what is saved. One it cannot read, or did not write, counts as naming both, with a warning.
  - Both records are written through a temporary file that is synced to disk before it is renamed over the old one
    (module_utils/opnsense_record.py), so that a controller that loses power leaves the old record or the new.
  - Without O(dhcp), it only reads whether Dnsmasq or Unbound holds the role's objects, its forwards counted, and
    refuses when one does, whether Dnsmasq is on or off, since the role never hands the LAN's DHCP to anyone else by
    itself; its message names the backup O(record) names, when there is one.
  - Never changes ISC's settings, never installs a plugin, and never touches Kea.
options:
  dhcp:
    description: The LAN's DHCP. Null, the module only refuses a router whose Dnsmasq holds the role's objects.
    type: dict
    suboptions:
      interface:
        description: The interface Dnsmasq serves, as OPNsense names it (C(lan)).
        type: str
        required: true
      range_start:
        description: The pool's first address.
        type: str
        required: true
      range_end:
        description: The pool's last address, in the same /24.
        type: str
        required: true
      domain:
        description: The domain Dnsmasq gives its clients' names.
        type: str
        required: true
      lease_time:
        description: The pool's leases, in seconds.
        type: int
        required: true
      host_lease_time:
        description: The host entries' leases, in seconds.
        type: int
        required: true
      hosts:
        description: The machines Dnsmasq knows by their MAC.
        type: list
        elements: dict
        required: true
        suboptions:
          name:
            description: Its name, under O(dhcp.domain).
            type: str
            required: true
          mac:
            description: Its MAC.
            type: str
            required: true
          address:
            description: The address reserved for it; empty, it only gets its name and a pool address.
            type: str
            default: ""
          description:
            description: What it is, after "O(owner):".
            type: str
            default: ""
  owner:
    description: What marks the objects as this role's, at the start of their description.
    type: str
    default: homeserver
  takeover:
    description: Take the LAN's DHCP over from ISC's, as O(gui_user), when os-isc-dhcp is installed.
    type: bool
    default: false
  gui_user:
    description: The web UI user the takeover logs in as.
    type: str
    default: root
  gui_password:
    description: Its password; needed only by the takeover.
    type: str
    default: ""
  service_wait:
    description: Seconds to wait for a service started or stopped to say so in its status.
    type: int
    default: 30
  record:
    description: >-
      The takeover's record, a JSON file beside the backups: the fallback's name, what the takeover found running and
      saved, and the last step that finished. Every run reads it; a takeover run writes it, and a run that finds
      os-isc-dhcp gone while it says only the removal is left moves it to that step, the router having finished the
      removal without the run that asked for it. Its directory also
      holds the record of a run without O(takeover), C(restart.json). Empty, as with no backup directory, the module
      reads and keeps neither, and a takeover refuses.
    type: path
    default: ""
  fallback:
    description: The backup a first takeover run took before it writes anything (C(config-<time>.xml)), its fallback.
    type: str
    default: ""
attributes:
  check_mode:
    support: full
    details: A dry run of the takeover logs in, to prove the password, and reads ISC's state and leases.
  diff_mode:
    support: none
  platform:
    platforms: posix
extends_documentation_fragment:
  - ansible.builtin.action_common_attributes
  - opnsense_api
  - opnsense_api.key
"""

RETURN = r"""
takeover:
  description: Whether this run takes the LAN's DHCP over from ISC's (or, in a dry run, would).
  type: bool
  returned: success
steps:
  description: The takeover's steps this run took (or would take), in order.
  type: list
  elements: str
  returned: success
settings:
  description: >-
    Dnsmasq's general settings changed, as C(field: before → after).
  type: list
  elements: str
  returned: success
added:
  description: The objects added, as C(what name).
  type: list
  elements: str
  returned: success
updated:
  description: The objects corrected.
  type: list
  elements: str
  returned: success
deleted:
  description: The role's own objects deleted, no longer wanted.
  type: list
  elements: str
  returned: success
replaced:
  description: The router's own hosts the takeover deleted, which shared a name, a MAC or an address with the role's.
  type: list
  elements: str
  returned: success
isc:
  description: ISC's DHCP once the run is done (or would be) - C(absent), C(idle) (installed, serving no interface),
    C(serving) or C(removed).
  type: str
  returned: success
leases:
  description: Each of the role's hosts with the address Dnsmasq has leased it, or none.
  type: list
  elements: str
  returned: success
resumed:
  description: Whether the takeover resumes an earlier run that left Dnsmasq serving the LAN, as its record says.
  type: bool
  returned: success
fallback:
  description: >-
    The takeover's fallback by name - the backup the first run took before it wrote anything, from O(fallback) or the
    record; empty outside a takeover.
  type: str
  returned: success
started:
  description: The services a run with nothing to change found not running, and restarted (or, in a dry run, would).
  type: list
  elements: str
  returned: success
unapplied:
  description: >-
    The services an earlier run named in its record, C(restart.json), and was cut off before it restarted them: this
    run restarts them with what is saved (or, in a dry run, would).
  type: list
  elements: str
  returned: success
"""

import os
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.opnsense_api import (
    OPNsenseAuthError,
    OPNsenseError,
    api_argument_spec,
    firmware_job,
    newest_revision,
    open_client,
    open_web,
    service_status,
)
from ansible.module_utils.opnsense_dnsmasq import (
    DHCPError,
    clashing_hosts,
    conflicts,
    differences,
    flatten,
    host_fields,
    isc,
    marked,
    nest,
    plan_forwards,
    plan_hosts,
    plan_ranges,
    say_forward,
    say_host,
    say_range,
    setting_changes,
    snapshot,
    takeover_refusals,
    text,
    wanted,
    without_takeover,
)
from ansible.module_utils.opnsense_record import RecordError, load, write
from ansible.module_utils.opnsense_record import forget as forget_record

DNSMASQ = "/api/dnsmasq/settings/"
DNSMASQ_APPLY = "/api/dnsmasq/service/reconfigure"
DNSMASQ_STATUS = "/api/dnsmasq/service/status"
DNSMASQ_LEASES = "/api/dnsmasq/leases/search"
UNBOUND = "/api/unbound/settings/"
UNBOUND_APPLY = "/api/unbound/service/reconfigure"
UNBOUND_STATUS = "/api/unbound/service/status"
ISC_PLUGIN = "os-isc-dhcp"
ISC_SERVICE = "/api/dhcpv4/service/"
ISC_LEASES = "/api/dhcpv4/leases/searchLease"
FIRMWARE_INFO = "/api/core/firmware/info"
# Each service a run starts, stops or reads: its status, its start (a restart with what is saved), its stop; and how
# a message names it.
SERVICES = {
    "Dnsmasq": (DNSMASQ_STATUS, DNSMASQ_APPLY, "/api/dnsmasq/service/stop"),
    "Unbound": (UNBOUND_STATUS, UNBOUND_APPLY, "/api/unbound/service/stop"),
    "ISC": (ISC_SERVICE + "status", ISC_SERVICE + "start", ISC_SERVICE + "stop"),
}
SAID = {"Dnsmasq": "Dnsmasq", "Unbound": "Unbound", "ISC": "ISC's DHCP"}
# The record a run without the takeover keeps beside the takeover's while it writes: the services it will restart.
RESTART = "restart.json"
# The takeover's record's phases: the last step that finished. A run resumes only from serving; from these it stops.
PHASES = ("writing", "isc stopped", "serving", "removed", "putting back", "put back")
LEFT = {
    "writing": "it stopped while it wrote Dnsmasq's objects, before it touched ISC's DHCP, which should still "
    "serve the LAN",
    "isc stopped": "it stopped after it stopped ISC's DHCP and before Dnsmasq served the LAN, which may have no DHCP "
    "server now",
    "putting back": "it stopped while it put the router back, and the LAN may have no DHCP server now",
}
# The phases that leave a takeover unfinished, and what each says: a run without the switch stops on them.
UNFINISHED = LEFT | {
    "serving": "it left Dnsmasq serving the LAN and ISC's DHCP stopped, and only the removal of os-isc-dhcp is left"
}

# Each kind of object: its search, add, set and delete endpoints, the key its body goes under, how it is said, and
# the endpoint that reads one whole.
KINDS = {
    "host": (DNSMASQ, "search_host", "add_host", "set_host/", "del_host/", "host", say_host, "get_host/"),
    "range": (DNSMASQ, "search_range", "add_range", "set_range/", "del_range/", "range", say_range, "get_range/"),
    "forward": (
        UNBOUND,
        "search_forward",
        "add_forward",
        "set_forward/",
        "del_forward/",
        "dot",
        say_forward,
        "get_forward/",
    ),
}


def rows(api, kind):
    base, search = KINDS[kind][:2]
    return [row for row in api.get(base + search).get("rows") or [] if isinstance(row, dict) and row.get("uuid")]


def say(kind, entry):
    return f"{kind} {KINDS[kind][6](entry)}"


def saved(answer, what):
    """An add or set answer: the answer, or an error naming the router's validations."""
    if not isinstance(answer, dict) or answer.get("result") != "saved":
        problems = (answer.get("validations") if isinstance(answer, dict) else None) or {}
        # The model's messages end in a full stop, which the sentence this goes into adds itself.
        said = "; ".join(f"{field}: {str(message).rstrip('.')}" for field, message in sorted(problems.items()))
        said = said or str(answer)
        raise OPNsenseError(f"the router refused {what}: {said}")
    return answer


def installed_plugins(api):
    plugins = api.get(FIRMWARE_INFO).get("plugin") or []
    return {str(p.get("name")) for p in plugins if isinstance(p, dict) and str(p.get("installed")) == "1"}


def newest_config(api):
    """How ISC's DHCP stands in the router's newest configuration revision, the one it runs."""
    revision, content = newest_revision(api)
    try:
        return isc(content)
    except DHCPError as exc:
        raise OPNsenseError(f"the router's revision {revision}: {exc}") from exc


class Writer:
    """Writes the role's objects through the API, keeping a journal so a failure can put them back."""

    def __init__(self, api):
        self.api = api
        self.journal = []

    def settings(self, changes):
        if not changes:
            return
        body = nest({name: after for name, (_, after) in changes.items()})
        saved(self.api.post(DNSMASQ + "set", {"dnsmasq": body}), "Dnsmasq's settings")
        self.journal.append(("settings", {name: before for name, (before, _) in changes.items()}))

    def whole(self, kind, uuid, fields):
        """Every field of an object about to be deleted, as the router reads it out, so putting it back loses none
        the role does not compare (a host's aliases, comments, local flag); the compared fields when it cannot."""
        base, key, get_path = KINDS[kind][0], KINDS[kind][5], KINDS[kind][7]
        try:
            answer = self.api.get(base + get_path + uuid)
        except OPNsenseError:
            return fields
        # get<Kind>Action answers an empty list for a uuid it does not know.
        found = answer.get(key) if isinstance(answer, dict) else None
        return {name: text(value) for name, value in found.items()} if isinstance(found, dict) and found else fields

    def free(self, uuid, entry, why):
        """Take a host's address away, keeping the rest: the router refuses an address another DHCP host holds."""
        base, set_path, key = KINDS["host"][0], KINDS["host"][3], KINDS["host"][5]
        saved(self.api.post(base + set_path + uuid, {key: dict(entry, ip="")}), f"freeing {entry['ip']} of {why}")

    def apply(self, kind, add, update, delete, why=""):
        base, _, add_path, set_path, del_path, key, _, _ = KINDS[kind]
        for uuid, before in delete:
            whole = self.whole(kind, uuid, before)
            answer = self.api.post(base + del_path + uuid)
            if not isinstance(answer, dict) or answer.get("result") not in ("deleted", "not found"):
                raise OPNsenseError(f"the router did not delete {say(kind, before)}{why}: {answer}")
            self.journal.append(("deleted", kind, whole))
        # An address handed from one of the role's hosts to another, or two swapped: each host giving up an address
        # another takes is freed of it first, since the router refuses an address another DHCP host holds.
        taken = {entry["ip"] for _, _, entry in update} | {entry["ip"] for entry in add} if kind == "host" else set()
        for uuid, before, entry in update:
            if before.get("ip") and before["ip"] != entry.get("ip") and before["ip"] in taken:
                self.free(uuid, before, say(kind, before))
                self.journal.append(("updated", kind, uuid, before, dict(before, ip="")))
        for uuid, before, entry in update:
            saved(self.api.post(base + set_path + uuid, {key: entry}), f"correcting {say(kind, entry)}")
            self.journal.append(("updated", kind, uuid, before, entry))
        for entry in add:
            answer = saved(self.api.post(base + add_path, {key: entry}), f"adding {say(kind, entry)}")
            self.journal.append(("added", kind, answer.get("uuid", "")))

    def undo(self, kinds=None):
        """Put back what the journal holds, newest first, of the kinds given (every kind when None). Returns what
        could not be put back."""
        failed, kept, steps = [], [], []
        for step in reversed(self.journal):
            kind = "settings" if step[0] == "settings" else step[1]
            (steps if kinds is None or kind in kinds else kept).append(step)
        # A host moved to an address another had gives it up first, so that each can take its own back.
        for step in steps:
            if step[0] == "updated" and step[1] == "host" and step[4].get("ip") and step[4]["ip"] != step[3].get("ip"):
                try:
                    self.free(step[2], step[4], say("host", step[4]))
                except OPNsenseError as exc:
                    failed.append(str(exc))
        for step in steps:
            kind = "settings" if step[0] == "settings" else step[1]
            try:
                if step[0] == "settings":
                    body = nest(step[1])
                    saved(self.api.post(DNSMASQ + "set", {"dnsmasq": body}), "Dnsmasq's settings as they were")
                    continue
                base, _, add_path, set_path, del_path, key, _, _ = KINDS[kind]
                if step[0] == "added":
                    self.api.post(base + del_path + step[2])
                elif step[0] == "updated":
                    saved(self.api.post(base + set_path + step[2], {key: step[3]}), f"restoring {say(kind, step[3])}")
                else:
                    saved(self.api.post(base + add_path, {key: step[2]}), f"restoring {say(kind, step[2])}")
            except OPNsenseError as exc:
                failed.append(str(exc))
        self.journal = list(reversed(kept))
        return failed


def started(api, apply_path, status_path, wait):
    """Restart a service with what is saved: '' once its status says it runs, else what went wrong. A reconfigure
    answers ok whether the service starts or not (pluginctl exits 0; Unbound starts in the background)."""
    answer = api.post(apply_path)
    if not isinstance(answer, dict) or answer.get("status") != "ok":
        return str((answer or {}).get("status_msg") or answer) if isinstance(answer, dict) else str(answer)
    status = service_status(api, status_path, "running", timeout=wait)
    return "" if status == "running" else f"it is {status} after the restart"


def isc_status(web, want=None, wait=0):
    """ISC's status through the web session (running, stopped, ...), waited for until it is want."""
    return service_status(web, ISC_SERVICE + "status", want or "", timeout=wait if want else 0)


def lease_report(api, goal):
    """Each of the role's hosts with the address Dnsmasq leased it."""
    try:
        leases = [row for row in api.get(DNSMASQ_LEASES).get("rows") or [] if isinstance(row, dict)]
    except OPNsenseError:
        return []
    by_mac = {str(row.get("hwaddr") or "").lower(): str(row.get("address") or "") for row in leases}
    report = []
    for entry in goal["hosts"]:
        leased = by_mac.get(entry["hwaddr"], "")
        note = ""
        if entry["ip"] and leased and leased != entry["ip"]:
            note = f", not its reserved {entry['ip']}"
        report.append(f"{entry['host']}: {leased + note if leased else 'no lease'}")
    return report


def main():
    spec = api_argument_spec()
    spec.update(
        dhcp=dict(
            type="dict",
            options=dict(
                interface=dict(type="str", required=True),
                range_start=dict(type="str", required=True),
                range_end=dict(type="str", required=True),
                domain=dict(type="str", required=True),
                lease_time=dict(type="int", required=True),
                host_lease_time=dict(type="int", required=True),
                hosts=dict(
                    type="list",
                    elements="dict",
                    required=True,
                    options=dict(
                        name=dict(type="str", required=True),
                        mac=dict(type="str", required=True),
                        address=dict(type="str", default=""),
                        description=dict(type="str", default=""),
                    ),
                ),
            ),
        ),
        owner=dict(type="str", default="homeserver"),
        takeover=dict(type="bool", default=False),
        gui_user=dict(type="str", default="root"),
        gui_password=dict(type="str", default="", no_log=True),
        service_wait=dict(type="int", default=30),
        record=dict(type="path", default=""),
        fallback=dict(type="str", default=""),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    owner = module.params["owner"]
    wait = module.params["service_wait"]
    path = module.params["record"]
    if module.params["dhcp"] is None:
        refuse_leftovers(module, owner, path)
    try:
        goal = wanted(module.params["dhcp"], owner)
    except DHCPError as exc:
        module.fail_json(msg=str(exc))

    result = dict(
        changed=False,
        takeover=False,
        steps=[],
        settings=[],
        added=[],
        updated=[],
        deleted=[],
        replaced=[],
        isc="absent",
        leases=[],
        resumed=False,
        fallback="",
        started=[],
        unapplied=[],
    )
    try:
        api = open_client(module)
        plugins = installed_plugins(api)
        state = newest_config(api)
        current = flatten(api.get(DNSMASQ + "get").get("dnsmasq") or {})
        hosts, ranges, forwards = rows(api, "host"), rows(api, "range"), rows(api, "forward")
        runs = {name: status_of(api, name) == "running" for name in ("Dnsmasq", "Unbound")}
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc), **result)

    interface = goal["interface"]
    isc_installed = ISC_PLUGIN in plugins
    serving = isc_installed and interface in state["serves"]
    result["isc"] = "serving" if serving else "idle" if isc_installed else "absent"
    takeover = module.params["takeover"] and isc_installed
    if not isc_installed:
        try:
            gone = read_record(path)
        except OPNsenseError:
            gone = None  # with the plugin gone no run acts on the record: an unreadable one stops nothing
        if gone and gone["phase"] == "serving":
            removed_since(module, path, gone)
    if isc_installed and not takeover:
        # A run without the switch reads the record too: during an unfinished takeover the configuration alone says
        # ISC serves the LAN, when Dnsmasq may serve it or nothing does.
        try:
            unfinished = read_record(path)
        except OPNsenseError as exc:
            module.fail_json(msg=f"{exc}. Nothing was sent to the router but reads.", **result)
        if unfinished and unfinished["phase"] in UNFINISHED:
            refuse_unfinished(module, unfinished, path, current, runs, result)
    if isc_installed and not takeover:
        module.fail_json(msg=without_takeover(state, interface), **result)
    # A run without the takeover reads the record an earlier one keeps while it writes: what it was cut off before
    # restarting is restarted with what is saved, since the API cannot tell what a service runs from what is saved.
    restarts = os.path.join(os.path.dirname(path), RESTART) if path else ""
    if not takeover:
        result["unapplied"] = read_restarts(module, restarts)

    web, isc_now, leases, record, resume = None, "", [], None, False
    if takeover:
        try:
            record = read_record(path)
        except OPNsenseError as exc:
            module.fail_json(msg=f"{exc}. Nothing was sent to the router but reads.", **result)
        try:
            web = open_web(module)
            isc_now = isc_status(web)
            if isc_now == "running":
                answer = web.get(ISC_LEASES)
                leases = [
                    row
                    for row in answer.get("rows") or []
                    if isinstance(row, dict) and str(row.get("state") or "") == "active"
                ]
        except OPNsenseError as exc:
            module.fail_json(msg=f"The takeover needs the web UI login, which failed: {exc}", **result)
        phase = record["phase"] if record else ""
        ours = [say("host", host_fields(row)) for row in hosts if marked(row.get("descr"), owner)]
        ours += [say("range", row) for row in ranges if marked(row.get("description"), owner)]
        ours += [say("forward", row) for row in forwards if marked(row.get("description"), owner)]
        if phase in LEFT:
            result["fallback"] = record["backup"]
            refuse_resume(module, record, path, LEFT[phase], result)
        resume = phase == "serving"
        if not resume and ours:
            result["fallback"] = record["backup"] if record else ""
            module.fail_json(
                msg=f"Dnsmasq and Unbound hold the role's objects ({'; '.join(ours)}) while os-isc-dhcp is installed, "
                f"and no record of an unfinished takeover ({path}) says how they got there, so the role cannot tell "
                "which backup is from before them, and the takeover does not start. Nothing was written. "
                + (
                    "Restore the backup taken before the first takeover, which its record names: just deploy router "
                    f"-e opnsense_restore={record['backup']}"
                    if record
                    else "No record names a backup from before them, so this run names none: they got there outside "
                    "the role, since a restore refuses a backup that would put them beside the plugin. Restore, by its "
                    f"name, one of the backups in {os.path.dirname(path)} from before they were written"
                )
                + " (scripts/runbooks/opnsense.md, section 8).",
                **result,
            )
        result["fallback"] = record["backup"] if resume else module.params["fallback"]
        result["resumed"] = resume
        if resume:
            found = not_as_t4_left_it(isc_now, current, runs, record)
            if found:
                refuse_resume(
                    module,
                    record,
                    path,
                    "its record says it left Dnsmasq serving the LAN and ISC's DHCP stopped, but now "
                    + ", ".join(found),
                    result,
                )

    problems = conflicts(hosts, ranges, forwards, goal, owner, replace=takeover)
    if state["kea"]:
        problems.append("Kea's DHCPv4 is on: the LAN would have two DHCP servers, and the role never changes Kea.")
    if takeover and not resume:
        problems += takeover_refusals(state, goal, module.params["dhcp"], leases)
    if problems:
        module.fail_json(msg="Nothing was written to the router's DHCP. " + " ".join(dict.fromkeys(problems)), **result)

    dnsmasq_on = current.get("enable") == "1"
    replaced = clashing_hosts(hosts, goal["hosts"], owner) if takeover else []
    replaced_ids = {uuid for uuid, _, _ in replaced}
    kept_hosts = [row for row in hosts if row["uuid"] not in replaced_ids]
    # The takeover writes Dnsmasq's objects leaving its enable as it is: off, it stays off until T4.
    changes = setting_changes(current, goal["settings"], None if takeover and not resume else "1")
    host_plan = plan_hosts(kept_hosts, goal["hosts"], owner)
    range_plan = plan_ranges(ranges, goal["range"], owner)
    forward_plan = plan_forwards(forwards, goal["forwards"], owner)
    plans = {"host": host_plan, "range": range_plan, "forward": forward_plan}

    result["settings"] = [f"{name}: {before or '(none)'} → {after}" for name, (before, after) in changes.items()]
    result["added"] = [say(kind, entry) for kind, p in plans.items() for entry in p[0]]
    result["updated"] = [say(kind, entry) for kind, p in plans.items() for _, _, entry in p[1]]
    result["deleted"] = [say(kind, before) for kind, p in plans.items() for _, before in p[2]]
    result["replaced"] = [f"{say_host(entry)} ({entry['descr'] or 'no description'})" for _, entry, _ in replaced]
    dnsmasq_changed = bool(changes or replaced or any(host_plan) or any(range_plan))
    unbound_changed = any(forward_plan)
    if resume and (dnsmasq_changed or unbound_changed):
        # The record holds no copy of the objects that run wrote, so which side changed is not known: both are said.
        module.fail_json(
            msg="An earlier takeover run left Dnsmasq serving the LAN, its record says, and only os-isc-dhcp's removal "
            "is left, which writes nothing; but the router does not hold what the DHCP settings give: "
            f"{'; '.join(beside_settings(changes, plans, replaced))}. Either the DHCP settings in "
            "group_vars/all/local.yml changed since that run began, or the router's objects were changed since. "
            "Nothing was sent to the router but reads. If the settings changed, put them back as they were and run "
            "the same command again, then change them. Otherwise, restore the backup that run took before it wrote "
            "anything, which puts ISC's DHCP back as it was, just deploy router -e "
            f"opnsense_restore={record['backup']}, then run the takeover again (scripts/runbooks/opnsense.md, "
            f"section 8). Its record: {path}.",
            **result,
        )
    if takeover:
        result["takeover"] = True
        result["steps"] = (
            ["Dnsmasq serves the LAN and ISC's DHCP is stopped, as an earlier takeover run left them"]
            if resume
            else [
                "write Dnsmasq's DHCP" + (" with Dnsmasq off" if not dnsmasq_on else "") + " and Unbound's forwards",
                "stop ISC's DHCP" if isc_now == "running" else f"ISC's DHCP is {isc_now} already",
                f"{'restart' if runs['Dnsmasq'] else 'start'} Dnsmasq and restart Unbound",
            ]
        ) + [f"remove {ISC_PLUGIN}"]
    # A run with nothing to write still starts a service that does not run: a run whose restart failed may have left
    # one stopped with what is saved. What an earlier run was cut off before restarting is restarted either way.
    if not takeover and not (dnsmasq_changed or unbound_changed):
        result["started"] = [
            name for name in ("Dnsmasq", "Unbound") if not runs[name] and name not in result["unapplied"]
        ]
    restart = {
        "Dnsmasq": dnsmasq_changed or "Dnsmasq" in result["unapplied"],
        "Unbound": unbound_changed or "Unbound" in result["unapplied"],
    }
    result["changed"] = takeover or any(restart.values()) or bool(result["started"])
    if module.check_mode or not result["changed"]:
        result["isc"] = "removed" if takeover else result["isc"]
        result["leases"] = lease_report(api, goal) if dnsmasq_on else []
        module.exit_json(**result)
    if not takeover and not (dnsmasq_changed or unbound_changed):
        start_stopped(module, api, result["unapplied"] + result["started"], result, wait)
        forget(module, restarts)
        result["leases"] = lease_report(api, goal)
        module.exit_json(**result)

    if resume:
        remove_isc(module, api, result, record, path)
        result["leases"] = lease_report(api, goal)
        module.exit_json(**result)

    # What the put-back restores: every service as it ran, and every object, as the run found them.
    before = {"runs": dict(runs), "objects": snapshot(current, hosts, ranges, forwards)}
    if takeover:
        if not module.params["fallback"] or not path:
            module.fail_json(msg="The takeover needs its backup and its record. Nothing was written.", **result)
        before["runs"]["ISC"] = isc_now == "running"
        before["isc"] = {"installed": isc_installed, "serves": sorted(state["serves"])}
        record = {"backup": module.params["fallback"], "before": before}
        try:
            write_record(path, record, "writing")
        except OPNsenseError as exc:
            module.fail_json(msg=f"{exc}. Nothing was written to the router.", **result)
    elif restarts:
        try:
            write_record(restarts, {"restart": [name for name, due in restart.items() if due]}, "writing")
        except OPNsenseError as exc:
            module.fail_json(msg=f"{exc}. Nothing was written to the router.", **result)
    # What an earlier run left to restart counts as restarted by this one, so that a put-back restarts it too.
    writer, touched, failure = Writer(api), set(result["unapplied"]), ""
    try:
        writer.apply("host", [], [], [(uuid, entry) for uuid, entry, _ in replaced], " (replaced)")
        writer.settings(changes)
        for kind in ("range", "host", "forward"):
            writer.apply(kind, *plans[kind])
        if takeover:
            failure = take_over(api, web, writer, record, path, isc_now, touched, wait)
        else:
            for name, due in restart.items():
                if due:
                    touched.add(name)
                    refused = started(api, SERVICES[name][1], SERVICES[name][0], wait)
                    if refused:
                        failure = f"{name} did not start with the changed configuration ({refused})"
                        break
    except OPNsenseError as exc:
        failure = str(exc)
    if failure:
        if takeover:
            try:
                write_record(path, record, "putting back")
            except OPNsenseError as exc:
                failure += f"; {exc}"
        now, left = put_back(api, web, writer, before, touched, wait)
        if not takeover and not left:
            forget(module, restarts)
        put_back_failed(module, failure, now, left, record, path, result)
    if takeover:
        remove_isc(module, api, result, record, path)
    else:
        forget(module, restarts)
    result["leases"] = lease_report(api, goal)
    module.exit_json(**result)


def take_over(api, web, writer, record, path, isc_now, touched, wait):
    """T3 and T4, once Dnsmasq's objects are written: stop ISC, then turn Dnsmasq on and start it and restart Unbound,
    each read until its status says so. What failed, or ''. The phase isc stopped is written before ISC is told to
    stop, so that writing always means ISC was not touched; serving once Dnsmasq and Unbound run."""
    write_record(path, record, "isc stopped")
    if isc_now == "running":
        touched.add("ISC")
        web.post(ISC_SERVICE + "stop")
        # A stopped ISC reads `disabled` while its configuration enables it on no interface: one that ran with a
        # change to its settings saved and not applied (not_as_t4_left_it says why).
        want = "stopped" if isc_enabled(record) else "disabled"
        now = isc_status(web, want, wait)
        if now != want:
            return f"ISC's DHCP did not stop (it is {now})"
    enable = flatten(api.get(DNSMASQ + "get").get("dnsmasq") or {}).get("enable")
    if enable != "1":
        writer.settings({"enable": (enable or "0", "1")})
    for name, what in (("Dnsmasq", "Dnsmasq did not start"), ("Unbound", "Unbound did not start with the forwards")):
        touched.add(name)
        refused = started(api, SERVICES[name][1], SERVICES[name][0], wait)
        if refused:
            return f"{what} ({refused})"
    write_record(path, record, "serving")
    return ""


def put_back(api, web, writer, before, touched, wait):
    """Put the router back as `before` records it, inferring nothing: undo this run's writes; stop each service it has
    not running that runs now; start each it has running that this run stopped or restarted, or that does not run
    now (Dnsmasq and Unbound restarted with what is saved again, ISC started); then read every service and object
    again. Returns each service's state, running or not, and what is not as `before` has it."""
    left = writer.undo()
    clients = {"ISC": web, "Dnsmasq": api, "Unbound": api}
    names = [name for name in ("ISC", "Dnsmasq", "Unbound") if name in before["runs"]]
    runs = {}
    for name in names:
        try:
            runs[name] = status_of(clients[name], name) == "running"
        except OPNsenseError as exc:
            left.append(f"reading {SAID[name]}'s status failed: {exc}")
    for name in names:
        if not before["runs"][name] and runs.get(name):
            try:
                clients[name].post(SERVICES[name][2])
                settle(clients[name], name, False, wait)
            except OPNsenseError as exc:
                left.append(f"stopping {SAID[name]} failed: {exc}")
    for name in ("Dnsmasq", "Unbound", "ISC"):
        if name in names and before["runs"][name] and (name in touched or not runs.get(name)):
            try:
                clients[name].post(SERVICES[name][1])
                settle(clients[name], name, True, wait)
            except OPNsenseError as exc:
                left.append(f"starting {SAID[name]} failed: {exc}")
    now = {}
    for name in names:
        try:
            now[name] = status_of(clients[name], name) == "running"
        except OPNsenseError as exc:
            left.append(f"reading {SAID[name]}'s status failed: {exc}")
            continue
        if now[name] != before["runs"][name]:
            did = "did" if before["runs"][name] else "did not"
            left.append(f"{SAID[name]} {said_runs(now[name])}, and it {did} before")
    try:
        left += differences(before["objects"], read_snapshot(api))
    except OPNsenseError as exc:
        left.append(f"reading the objects again failed: {exc}")
    return now, left


def put_back_failed(module, failure, now, left, record, path, result):
    """Fail, saying what the put-back left: the router as before the run, or what is not and how to restore it."""
    if "ISC" in now:
        result["isc"] = "serving" if now["ISC"] else "idle"
    services = ", ".join(f"{SAID[name]} {said_runs(runs)}" for name, runs in now.items())
    if not left and record is not None:
        try:
            write_record(path, record, "put back")
        except OPNsenseError as exc:
            left = [str(exc)]
    if not left:
        module.fail_json(
            msg=f"{'The takeover stopped: ' if record is not None else ''}{failure}. The role put the router back as "
            f"it was before the run: every change undone; {services}."
            + (" The next takeover run starts again from the beginning." if record is not None else ""),
            **result,
        )
    backup = record["backup"] if record is not None else "latest"
    module.fail_json(
        msg=f"{'The takeover stopped: ' if record is not None else ''}{failure}. Putting the router back left it not "
        f"as it was before the run: {'; '.join(left)}. "
        + ("The LAN may have no DHCP server: restore " if record is not None else "Restore ")
        + f"the router now: just deploy router -e opnsense_restore={backup} (scripts/runbooks/opnsense.md, section "
        + ("8)." if record is not None else "6)."),
        **result,
    )


def beside_settings(changes, plans, replaced):
    """What the router holds next to what the settings give, for a resumed takeover's refusal: every setting, object
    and clashing host of the router that the run would change."""
    said = [
        f"setting {name}: {before or '(none)'} on the router, {after or '(none)'} in the settings"
        for name, (before, after) in changes.items()
    ]
    for kind, (add, update, delete) in plans.items():
        said += [f"{say(kind, entry)}: none on the router, in the settings" for entry in add]
        said += [
            f"{say(kind, entry)}: "
            + ", ".join(
                f"{field} {before.get(field) or '(none)'} on the router, {value or '(none)'} in the settings"
                for field, value in entry.items()
                if before.get(field) != value
            )
            for _, before, entry in update
        ]
        said += [f"{say(kind, before)}: on the router, none in the settings" for _, before in delete]
    said += [
        f"host {say_host(entry)} ({entry['descr'] or 'no description'}): on the router, not the role's, with "
        + " and ".join(why)
        for _, entry, why in replaced
    ]
    return said


def not_as_t4_left_it(isc_now, current, runs, record):
    """What differs, on a takeover resumed from its record's `serving`, from what T4 left. ISC's status is `stopped`
    when its configuration enables it on an interface and `disabled` when on none (ApiMutableServiceControllerBase's
    statusAction, os-isc-dhcp's serviceEnabled), and the role never changes ISC's settings, so the record's T0 says
    which T4 left."""
    found = []
    left = "stopped" if isc_enabled(record) else "disabled"
    if isc_now == "running":
        found.append("ISC's DHCP is running")
    elif {isc_now, left} == {"stopped", "disabled"}:
        found.append(
            f"ISC's configuration enables it on {'an interface' if isc_now == 'stopped' else 'no interface'}, which it "
            f"did {'not ' if isc_now == 'stopped' else ''}when the takeover began (its status reads {isc_now}, where "
            f"that run left it {left})"
        )
    elif isc_now != left:
        found.append(f"ISC's status reads {isc_now}, where that run left it {left}")
    if current.get("enable") != "1" or not runs["Dnsmasq"]:
        found.append("Dnsmasq does not run")
    if not runs["Unbound"]:
        found.append("Unbound does not run")
    return found


def isc_enabled(record):
    """Whether ISC's configuration enabled it on an interface at the takeover's start, as its record says; a record
    that does not say counts as enabled."""
    before = record.get("before", {}).get("isc")
    return not isinstance(before, dict) or bool(before.get("serves"))


def refuse_resume(module, record, path, why, result):
    module.fail_json(
        msg=f"An earlier takeover run did not finish, and this one does not resume it: {why}. Nothing was sent to the "
        "router but reads. Restore the backup that run took before it wrote anything, just deploy router -e "
        f"opnsense_restore={record['backup']}, then run the takeover again (scripts/runbooks/opnsense.md, section 8). "
        f"Its record: {path}.",
        **result,
    )


def load_record(path, what):
    """A record the role keeps beside the backups, or None when there is none."""
    try:
        return load(path, what)
    except RecordError as exc:
        raise OPNsenseError(str(exc)) from exc


def read_restarts(module, path):
    """The services a run without the takeover named in its record before its first write, and was cut off before it
    restarted; none when there is no record. One it cannot read, or did not write, names both: a needless restart
    costs seconds, while a missed one leaves a service running what is not saved, and no run would say so."""
    what = "the record of an earlier run's restarts"
    try:
        record = load_record(path, what)
    except OPNsenseError as exc:
        module.warn(f"{exc}; Dnsmasq and Unbound are restarted with what is saved, as such a record asks.")
        return ["Dnsmasq", "Unbound"]
    if record is None:
        return []
    names = record.get("restart") if isinstance(record, dict) else None
    if (
        not isinstance(names, list)
        or not all(isinstance(name, str) for name in names)
        or not set(names) <= {"Dnsmasq", "Unbound"}
        or record.get("phase") != "writing"
    ):
        module.warn(f"{what} {path} is not one the role wrote; Dnsmasq and Unbound are restarted with what is saved.")
        return ["Dnsmasq", "Unbound"]
    return [name for name in ("Dnsmasq", "Unbound") if name in names]


def forget(module, path):
    """Remove a run's record of its restarts, once they or its put-back are done."""
    failed = forget_record(path)
    if failed:
        module.warn(f"removing {path} failed ({failed}): the next run restarts Dnsmasq or Unbound again, needlessly.")


def read_record(path):
    """The takeover's record, or None when there is none."""
    record = load_record(path, "the takeover's record")
    if record is None:
        return None
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("before"), dict)
        or not record.get("backup")
        or record.get("phase") not in PHASES
    ):
        raise OPNsenseError(f"the takeover's record {path} is not one the role wrote")
    return record


def write_record(path, record, phase):
    """The record whole with its new phase, synced through a temporary file beside it, readable by its owner alone."""
    try:
        write(path, record, phase)
    except RecordError as exc:
        raise OPNsenseError(str(exc)) from exc


def read_snapshot(api):
    current = flatten(api.get(DNSMASQ + "get").get("dnsmasq") or {})
    return snapshot(current, rows(api, "host"), rows(api, "range"), rows(api, "forward"))


def status_of(client, name):
    return str(client.get(SERVICES[name][0]).get("status") or "unknown")


def settle(client, name, runs, wait, sleep=time.sleep, clock=time.monotonic):
    """A service's status once it runs (runs) or does not, or as it is when wait seconds have passed."""
    deadline = clock() + wait
    while True:
        status = status_of(client, name)
        if (status == "running") == runs or clock() >= deadline:
            return status
        sleep(2)


def said_runs(runs):
    return "runs" if runs else "does not run"


def refuse_unfinished(module, record, path, current, runs, result):
    """A run without the takeover's switch while its record says an earlier takeover run did not finish: say what the
    record says and what this run reads (ISC's own status needs the takeover's root login), send nothing, and name the
    way on: the takeover's command when the router reads as a serving record left it, else the record's backup."""
    phase, backup = record["phase"], record["backup"]
    on = current.get("enable") == "1"
    seen = (
        f"Dnsmasq {said_runs(runs['Dnsmasq'])}{'' if on else ' (its enable off)'} and Unbound "
        f"{said_runs(runs['Unbound'])}; whether ISC's DHCP runs only the takeover's root login reads"
    )
    if phase == "serving" and on and runs["Dnsmasq"] and runs["Unbound"]:
        way = (
            "Finish it with the takeover's command, which reads that ISC's DHCP is still stopped and then only removes "
            "the plugin: just deploy router -e opnsense_dhcp_takeover=true. Or go back to ISC's DHCP: just deploy "
            f"router -e opnsense_restore={backup}"
        )
    else:
        way = (
            f"Restore the backup that run took before it wrote anything{' now' if phase != 'writing' else ''}, just "
            f"deploy router -e opnsense_restore={backup}, then run the takeover again"
        )
    module.fail_json(
        msg=f"An earlier takeover run did not finish, its record says: {UNFINISHED[phase]}. As this run reads the "
        f"router, {seen}. Nothing was sent to the router but reads. {way} (scripts/runbooks/opnsense.md, section 8). "
        f"Its record: {path}.",
        **result,
    )


def refuse_leftovers(module, owner, path):
    """Without a DHCP range: refuse while Dnsmasq or Unbound hold the role's objects, which no run would correct any
    more, whether Dnsmasq is on or off, naming the backup the takeover's record names. A key that may not read Dnsmasq
    never wrote any."""
    result = dict(changed=False, takeover=False, steps=[], settings=[], added=[], updated=[], deleted=[])
    result |= dict(replaced=[], isc="absent", leases=[], resumed=False, fallback="", started=[], unapplied=[])
    try:
        api = open_client(module)
        found = [say("range", entry) for entry in rows(api, "range") if marked(entry.get("description"), owner)]
        found += [say("host", host_fields(e)) for e in rows(api, "host") if marked(e.get("descr"), owner)]
        found += [say("forward", e) for e in rows(api, "forward") if marked(e.get("description"), owner)]
    except OPNsenseAuthError as exc:
        if "answered 403" in str(exc):
            module.exit_json(**result)
        module.fail_json(msg=str(exc), **result)
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc), **result)
    if found:
        try:
            record = read_record(path)
        except OPNsenseError:
            record = None
        if record and record["phase"] == "serving":
            try:
                gone = ISC_PLUGIN not in installed_plugins(api)
            except OPNsenseError as exc:
                module.fail_json(msg=str(exc), **result)
            if gone:
                record = removed_since(module, path, record)
        said = f" The takeover's record ({path}) names it." if record else ""
        if record and record["phase"] in UNFINISHED:
            said += f" It says an earlier takeover run did not finish: {UNFINISHED[record['phase']]}."
        module.fail_json(
            msg="group_vars/all/local.yml gives no router_dhcp_range, but the router's Dnsmasq and Unbound hold the "
            f"role's {len(found)} objects ({'; '.join(found)}), which no run would correct any more. Put "
            "router_dhcp_range back. The role hands the LAN's DHCP to nothing else"
            + (
                ": to go back to ISC's, restore the backup taken before the takeover (just deploy router -e "
                f"opnsense_restore={record['backup']}; scripts/runbooks/opnsense.md, section 8)."
                if record
                else ", and no takeover's record names a backup from before them (scripts/runbooks/opnsense.md, "
                "section 8)."
            )
            + said,
            **result,
        )
    module.exit_json(**result)


def removed_since(module, path, record):
    """T6 finished on the router without the run that asked for it: killed, or its poll of the firmware job failed,
    and configd ended the job by itself. The record, which still says serving, is moved to removed, so that no run
    says the removal is left, and a takeover after a restore of an older backup is a first attempt; a dry run only
    reads it so."""
    if module.check_mode:
        return dict(record, phase="removed")
    try:
        write_record(path, record, "removed")
    except OPNsenseError as exc:
        module.warn(f"os-isc-dhcp is removed, but its record still says only the removal is left: {exc}.")
    return record


def start_stopped(module, api, names, result, wait):
    """Restart, with what is saved, the services a run with nothing to write found not running, or an earlier run was
    cut off before it restarted."""
    for name in names:
        try:
            refused = started(api, SERVICES[name][1], SERVICES[name][0], wait)
        except OPNsenseError as exc:
            refused = str(exc)
        if refused:
            why = (
                "An earlier run saved changes and was cut off before it restarted " + name
                if name in result["unapplied"]
                else f"{name} was not running"
            )
            module.fail_json(
                msg=f"{why}, and it did not start when the role restarted it ({refused}): the LAN has no "
                f"{'DHCP' if name == 'Dnsmasq' else 'DNS'} until it does, or until the router is restored "
                "(just deploy router -e opnsense_restore=latest).",
                **result,
            )


def remove_isc(module, api, result, record, path):
    """T6: remove os-isc-dhcp, then read the installed plugins; the record's phase becomes removed."""
    try:
        firmware_job(api, f"/api/core/firmware/remove/{ISC_PLUGIN}", "REMOVE")
        if ISC_PLUGIN in installed_plugins(api):
            raise OPNsenseError(f"the router still lists {ISC_PLUGIN} installed after its removal")
    except OPNsenseError as exc:
        result["isc"] = "idle"
        module.fail_json(
            msg=f"Dnsmasq serves the LAN, and ISC's DHCP is stopped, but removing {ISC_PLUGIN} failed: {exc}. "
            + (
                "While it is installed its configuration still enables it, so a reboot would start ISC's DHCP again, "
                "and Dnsmasq, which cannot take the DHCP port beside it, would not run."
                if isc_enabled(record)
                else "Its configuration enables it on no interface, so a reboot starts Dnsmasq and no ISC, but while "
                "it is installed a change to ISC's settings could start it beside Dnsmasq."
            )
            + f" Run the same command again now: the takeover's record ({path}) says Dnsmasq serves the LAN, so it "
            f"only removes the plugin. To go back instead: just deploy router -e opnsense_restore={record['backup']}.",
            **result,
        )
    result["isc"] = "removed"
    try:
        write_record(path, record, "removed")
    except OPNsenseError as exc:
        module.warn(f"os-isc-dhcp is removed, but {exc}; no later takeover run reads it, since ISC is gone.")


if __name__ == "__main__":
    main()
