#!/usr/bin/python

DOCUMENTATION = r"""
---
module: opnsense_privileges
short_description: Prove the role's API user holds the privileges its stages need, and grant them as root when asked
description:
  - >-
    For each of O(stages), reads one page of the privilege it needs through the API key (C(GET)); the router answers
    403 to a user without it. C(connect) needs "System: Firmware", C(backup) "Diagnostics: Configuration History",
    C(dns) "Services: Unbound" and the history, C(dhcp) "Services: Dnsmasq DNS/DHCP: Settings" and the other three,
    C(nat) "Firewall: NAT: Source NAT", "Diagnostics: Show States" and the history, C(status) (just status's read,
    opnsense_status) "Lobby: Dashboard".
  - Without O(grant), a missing privilege fails the module, naming each and the run variable that grants them.
  - With O(grant), it logs in to the web UI as O(gui_user), finds the key's user among the API keys
    (C(GET /api/auth/user/search_api_key)), and for each missing privilege reads its holders
    (C(GET /api/auth/priv/get_item/<privilege>)) and sets them to the same users and groups plus that user
    (C(POST /api/auth/priv/set_item/<privilege>)), which replaces the holders, so none is lost. Then it reads each page
    through the key again.
  - Never takes a privilege away, and never changes a user, a group or a key.
options:
  stages:
    description: The role's stages this run reaches.
    type: list
    elements: str
    choices: [backup, connect, dhcp, dns, nat, status]
    required: true
  grant:
    description: Grant the missing privileges to the key's user, as O(gui_user).
    type: bool
    default: false
  gui_user:
    description: The web UI user that grants them, which holds every privilege.
    type: str
    default: root
  gui_password:
    description: Its password.
    type: str
    default: ""
attributes:
  check_mode:
    support: full
    details: A dry run with O(grant) logs in, to prove the password, and says what it would grant.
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
user:
  description: The key's user, when the module looked it up (with O(grant) and something missing).
  type: str
  returned: success
held:
  description: The privileges the stages need that the key's user held already, by name.
  type: list
  elements: str
  returned: success
granted:
  description: The privileges granted (or, in a dry run, that would be), by name.
  type: list
  elements: str
  returned: success
"""

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.opnsense_api import (
    OPNsenseAuthError,
    OPNsenseError,
    api_argument_spec,
    open_client,
    open_web,
)

# Each stage's privileges: the ACL's id (the models' ACL/ACL.xml), its name as System > Access shows it, and a page
# of it that reads nothing secret and changes nothing.
FIRMWARE = ("page-system-firmware-manualupdate", "System: Firmware", "/api/core/firmware/running")
HISTORY = (
    "page-diagnostics-configurationhistory",
    "Diagnostics: Configuration History",
    "/api/core/backup/backups/this",
)
UNBOUND = ("page-services-unbound", "Services: Unbound", "/api/unbound/service/status")
DNSMASQ = ("page-services-dnsforwarder", "Services: Dnsmasq DNS/DHCP: Settings", "/api/dnsmasq/service/status")
# Its patterns cover the rules, the mode and the filter's reload (ACL.xml's page-filter-snat-api, 26.7).
SNAT = ("page-filter-snat-api", "Firewall: NAT: Source NAT", "/api/firewall/source_nat/get")
# The firewall's states, which the NAT stage lists and drops those from its rule's source (ACL.xml's
# page-diagnostics-showstates covers query_states and del_state, and kill_states and the flushes, which nothing here
# calls). Its page answers a GET with no states, without asking pf.
STATES = ("page-diagnostics-showstates", "Diagnostics: Show States", "/api/diagnostics/firewall/query_states")
# The dashboard's reads, which just status makes (opnsense_status): the router's time, memory and disks. It also lets
# its user save its own dashboard's layout, which nothing here calls.
DASHBOARD = ("page-system-login-logout", "Lobby: Dashboard", "/api/diagnostics/system/system_time")
# What each stage calls: the DNS records and the DHCP read the newest revision too, the DHCP writes Unbound's
# forwards and removes os-isc-dhcp, and the NAT drops the states its rule's source made before it and backs the router
# up before it writes. just status reads with the others too, and adds the dashboard's.
STAGES = {
    "connect": [FIRMWARE],
    "backup": [HISTORY],
    "dns": [UNBOUND, HISTORY],
    "dhcp": [DNSMASQ, UNBOUND, FIRMWARE, HISTORY],
    "nat": [SNAT, STATES, HISTORY],
    "status": [DASHBOARD],
}

KEYS = "/api/auth/user/search_api_key"
GET = "/api/auth/priv/get_item/"
SET = "/api/auth/priv/set_item/"


def needed(stages):
    """The privileges the stages need, each once, in the stages' order."""
    found = []
    for stage in stages:
        found += [privilege for privilege in STAGES[stage] if privilege not in found]
    return found


def missing(api, privileges):
    """Those of the privileges the key's user lacks: the router answers 403 to their page."""
    lacking = []
    for privilege in privileges:
        try:
            api.get(privilege[2])
        except OPNsenseAuthError as exc:
            if "answered 403" not in str(exc):
                raise
            lacking.append(privilege)
    return lacking


def selected(options):
    """The uuids an option field marks selected ({uuid: {value, selected}})."""
    options = options if isinstance(options, dict) else {}
    return [u for u, option in options.items() if isinstance(option, dict) and str(option.get("selected")) == "1"]


def key_user(web, api_key):
    """The username the API key belongs to."""
    rows = web.get(KEYS).get("rows") or []
    found = [row.get("username") for row in rows if isinstance(row, dict) and row.get("key") == api_key]
    if not found:
        raise OPNsenseError("no user of the router holds the role's API key: the vault's key is another router's")
    return str(found[0])


def grant(web, privilege, username):
    """Add the user to the privilege's holders, keeping every other user and group that holds it."""
    item = web.get(GET + privilege[0]).get("priv") or {}
    users = item.get("users") or {}
    named = [u for u, option in users.items() if isinstance(option, dict) and option.get("value") == username]
    uuid = named[0] if named else ""
    if not uuid:
        raise OPNsenseError(f"the router lists no user {username} for {privilege[1]}")
    holders = selected(users)
    body = {"priv": {"users": ",".join([*holders, uuid]), "groups": ",".join(selected(item.get("groups")))}}
    answer = web.post(SET + privilege[0], body)
    if answer.get("result") != "saved":
        raise OPNsenseError(f"the router refused to grant {privilege[1]} to {username}: {answer}")


def main():
    spec = api_argument_spec()
    spec.update(
        stages=dict(type="list", elements="str", required=True, choices=sorted(STAGES)),
        grant=dict(type="bool", default=False),
        gui_user=dict(type="str", default="root"),
        gui_password=dict(type="str", default="", no_log=True),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    privileges = needed(module.params["stages"])
    try:
        api = open_client(module)
        lacking = missing(api, privileges)
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc))
    names = [privilege[1] for privilege in lacking]
    result = dict(
        changed=False,
        user="",
        held=[privilege[1] for privilege in privileges if privilege not in lacking],
        granted=[],
    )
    if not lacking:
        module.exit_json(**result)
    if not module.params["grant"]:
        module.fail_json(
            msg=f"The role's API user lacks {', '.join(names)}, which this run needs. Nothing was changed. "
            "just deploy router --tags opnsense_privileges -e opnsense_grant_privileges=true grants them and "
            "changes nothing else, as root with the vault's vault_opnsense_root_password "
            "(scripts/runbooks/opnsense.md, section 1).",
            **result,
        )

    try:
        web = open_web(module)
        result["user"] = key_user(web, module.params["api_key"])
        result["granted"] = names
        result["changed"] = True
        if module.check_mode:
            module.exit_json(**result)
        for privilege in lacking:
            grant(web, privilege, result["user"])
        still = missing(api, lacking)
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc), **result)
    if still:
        module.fail_json(
            msg=f"The router saved the grant, but its API still refuses {result['user']} "
            f"{', '.join(privilege[1] for privilege in still)}. Nothing else was changed.",
            **result,
        )
    module.exit_json(**result)


if __name__ == "__main__":
    main()
