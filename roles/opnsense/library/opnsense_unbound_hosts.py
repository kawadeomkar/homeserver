#!/usr/bin/python

DOCUMENTATION = r"""
---
module: opnsense_unbound_hosts
short_description: Keep the router's own DNS records among Unbound's host overrides
description:
  - Reads Unbound's host overrides (C(GET /api/unbound/settings/search_host_override)) and keeps those whose
    description starts with "O(owner):" as O(hosts) says. It adds what is missing, corrects what differs, and deletes
    the rest of its own. Every other override is left alone.
  - A host named C(*) is a wildcard, every name under its domain and the domain itself. Before writing anything, it
    refuses one for the router's own domain or a DHCP domain (read from the router's newest configuration revision,
    C(GET /api/core/backup/download/this/<id>)), or a domain another override or an alias of one uses, any of which
    would stop Unbound. It refuses to delete a record of its own that carries aliases it did not make, which the
    deletion would delete too; a record that moves to another domain is corrected in place, keeping them.
  - When something changed it applies the change (C(POST /api/unbound/service/reconfigure)), which stops Unbound and
    starts it again, a few seconds without DNS on the LAN, then reads Unbound's status
    (C(GET /api/unbound/service/status)), since the restart answers ok whether Unbound starts or not. If Unbound is
    not running within O(service_wait) seconds, it puts the overrides back as they were, applies them again, and
    fails.
options:
  hosts:
    description: The records wanted. An empty list deletes the role's own and adds none.
    type: list
    elements: dict
    required: true
    suboptions:
      hostname:
        description: The host's name, or C(*) for every name under O(hosts[].domain).
        type: str
        required: true
      domain:
        description: The domain the name is under.
        type: str
        required: true
      address:
        description: Its IPv4 or IPv6 address, which makes it an A or an AAAA record.
        type: str
        required: true
      description:
        description: What it is for, after "O(owner):".
        type: str
        default: ""
  owner:
    description: What marks the overrides as this role's, at the start of their description.
    type: str
    default: homeserver
  service_wait:
    description: Seconds to wait for Unbound to run again after a restart.
    type: int
    default: 30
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
added:
  description: The records added, as C(name → address).
  type: list
  elements: str
  returned: success
updated:
  description: The records corrected, each with the fields that change.
  type: list
  elements: str
  returned: success
deleted:
  description: The role's own records deleted, no longer wanted.
  type: list
  elements: str
  returned: success
applied:
  description: Whether Unbound was restarted with the change.
  type: bool
  returned: success
records:
  description: The role's own records once it is done (or, in a dry run, as they would be).
  type: list
  elements: str
  returned: success
"""

import xml.etree.ElementTree as ET

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.opnsense_api import OPNsenseError, api_argument_spec, open_client, service_status
from ansible.module_utils.opnsense_unbound import (
    FIELDS,
    UnboundError,
    bound_aliases,
    change,
    conflicts,
    fields,
    line,
    name,
    owned,
    plan,
    record,
)

SEARCH = "/api/unbound/settings/search_host_override"
ADD = "/api/unbound/settings/add_host_override"
SET = "/api/unbound/settings/set_host_override/"
DELETE = "/api/unbound/settings/del_host_override/"
APPLY = "/api/unbound/service/reconfigure"
STATUS = "/api/unbound/service/status"


def router_domains(api):
    """The router's own domain and its DHCP domains, from its newest configuration revision."""
    history = api.get("/api/core/backup/backups/this").get("items") or []
    newest = max(history, key=lambda h: float(h.get("time") or 0), default=None)
    if newest is None:
        raise OPNsenseError("the router lists no configuration revision (api/core/backup/backups/this)")
    try:
        config = ET.fromstring(api.download(f"/api/core/backup/download/this/{newest['id']}"))
    except ET.ParseError as exc:
        raise OPNsenseError(f"the router's revision {newest['id']} is no configuration: {exc}") from exc
    found = [config.findtext("./system/domain") or ""]
    found += [element.findtext("domain") or "" for element in config.findall("./dhcpd/*")]
    return [domain for domain in found if domain]


def saved(answer, what):
    """An add or set answer: the result, or an error naming the router's validations."""
    if answer.get("result") != "saved":
        problems = answer.get("validations") or {}
        said = "; ".join(f"{field}: {message}" for field, message in sorted(problems.items())) or str(answer)
        raise OPNsenseError(f"the router refused {what}: {said}")
    return answer


def apply(api, wait):
    """Restart Unbound with the saved overrides: '' once it runs, else what went wrong. The restart answers ok
    whether Unbound starts or not, so its status says."""
    answer = api.post(APPLY)
    if answer.get("status") != "ok":
        return str(answer.get("status_msg") or answer)
    status = service_status(api, STATUS, "running", timeout=wait)
    return "" if status == "running" else f"Unbound is {status} after the restart"


def undo(api, journal):
    """Put the overrides back as they were, newest change first. Returns what could not be undone."""
    failed = []
    for step in reversed(journal):
        try:
            if step[0] == "added":
                api.post(DELETE + step[1])
            elif step[0] == "updated":
                saved(api.post(SET + step[1], {"host": step[2]}), f"restoring {name(step[2])}")
            else:
                saved(api.post(ADD, {"host": step[1]}), f"restoring {name(step[1])}")
        except OPNsenseError as exc:
            failed.append(str(exc))
    return failed


def main():
    spec = api_argument_spec()
    spec.update(
        hosts=dict(
            type="list",
            elements="dict",
            required=True,
            options=dict(
                hostname=dict(type="str", required=True),
                domain=dict(type="str", required=True),
                address=dict(type="str", required=True),
                description=dict(type="str", default=""),
            ),
        ),
        owner=dict(type="str", default="homeserver"),
        service_wait=dict(type="int", default=30),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    owner = module.params["owner"]
    try:
        wanted = [record(host, owner) for host in module.params["hosts"]]
    except UnboundError as exc:
        module.fail_json(msg=str(exc))

    try:
        api = open_client(module)
        rows = [row for row in api.get(SEARCH).get("rows") or [] if isinstance(row, dict)]
        domains = router_domains(api) if any(entry["hostname"] == "*" for entry in wanted) else []
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc))
    problems = conflicts(rows, wanted, owner, domains)
    if problems:
        module.fail_json(msg="Nothing was written to the router. " + " ".join(problems))

    add, update, delete = plan(rows, wanted, owner)
    problems = bound_aliases(rows, delete)
    if problems:
        module.fail_json(msg="Nothing was written to the router. " + " ".join(problems))
    mine = sorted(line(fields(row)) for row in rows if owned(row, owner))
    after = sorted(line(entry) for entry in wanted)
    result = dict(
        changed=bool(add or update or delete),
        added=[name(entry) for entry in add],
        updated=[change(before, entry) for _, before, entry in update],
        deleted=[name(before) for _, before in delete],
        applied=False,
        records=sorted(name(entry) for entry in wanted),
        diff=dict(before="\n".join(mine) + "\n" if mine else "", after="\n".join(after) + "\n" if after else ""),
    )
    if not result["changed"] or module.check_mode:
        if not result["changed"]:
            result.pop("diff")
        module.exit_json(**result)

    journal = []
    try:
        for entry in add:
            answer = saved(api.post(ADD, {"host": entry}), f"adding {name(entry)}")
            journal.append(("added", answer["uuid"]))
        for uuid, before, entry in update:
            saved(api.post(SET + uuid, {"host": entry}), f"correcting {name(entry)}")
            journal.append(("updated", uuid, {field: before[field] for field in FIELDS}))
        for uuid, before in delete:
            answer = api.post(DELETE + uuid)
            if answer.get("result") not in ("deleted", "not found"):
                raise OPNsenseError(f"the router did not delete {name(before)}: {answer}")
            journal.append(("deleted", before))
    except OPNsenseError as exc:
        left = undo(api, journal)
        module.fail_json(
            msg=f"{exc}. Unbound still runs the overrides it had: nothing was applied"
            + (
                f", and these changes could not be undone: {'; '.join(left)}"
                if left
                else ", and every saved change was undone"
            ),
            **result,
        )

    try:
        refused = apply(api, module.params["service_wait"])
    except OPNsenseError as exc:
        module.fail_json(
            msg=f"The overrides were saved, but restarting Unbound with them failed ({exc}): whether it runs is "
            "unknown, and the LAN has no DNS while it does not. Run the same command again, which reads its status; "
            "if it does not run, just deploy router -e opnsense_restore=latest restores the router as the last run "
            "left it.",
            **result,
        )
    if refused:
        left = undo(api, journal)
        try:
            again = apply(api, module.params["service_wait"])
        except OPNsenseError as exc:
            again = str(exc)
        module.fail_json(
            msg=f"Unbound did not start with the changed overrides ({refused}). The role put them back"
            + (f", but could not undo everything ({'; '.join(left)})" if left else "")
            + (
                " and Unbound started again with them."
                if not again
                else f" and Unbound did not start again either ({again}): the LAN has no DNS until it does, or "
                "until the router is restored (just deploy router -e opnsense_restore=latest)."
            ),
            **result,
        )
    result["applied"] = True
    module.exit_json(**result)


if __name__ == "__main__":
    main()
