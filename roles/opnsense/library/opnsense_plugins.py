#!/usr/bin/python

DOCUMENTATION = r"""
---
module: opnsense_plugins
short_description: Install the plugins a restored configuration lists and the router lacks
description:
  - Reads the router's plugins (C(GET /api/core/firmware/info)), where a plugin its configuration lists
    (C(system.firmware.plugins)) but that is not installed shows as configured and not installed.
  - Installs those, and only those (C(POST /api/core/firmware/syncPlugins), the router's own "reinstall the configured
    plugins"), polls the job (C(GET /api/core/firmware/upgradestatus)), and reads the plugins again.
  - When os-isc-dhcp was among them and the router's configuration enables ISC's DHCP on an interface, it starts ISC
    with it (C(POST /api/dhcpv4/service/reconfigure)), as O(gui_user), whose web UI session may call ISC's service API
    that no API privilege grants, and reads its status until it runs (C(GET /api/dhcpv4/service/status)), since a
    reconfigure answers ok whether dhcpd starts or not.
  - When ISC does not run then, it reboots the router once (C(POST /api/core/system/reboot)) and reads ISC's status
    again until it runs. ISC's start writes its configuration into a chroot, C(/var/dhcpd), that only the plugin's
    dhcp and local hooks make, which a boot runs; a router that has not booted with the plugin installed has none, and
    dhcpd exits at once. The lab router showed this on 2026-12-29, and a reboot was what started it.
  - Never removes a plugin, and never updates the router or any plugin it has.
options:
  gui_user:
    description: The web UI user that starts ISC's DHCP.
    type: str
    default: root
  gui_password:
    description: Its password.
    type: str
    default: ""
  service_wait:
    description: Seconds to wait for ISC's DHCP to say it runs.
    type: int
    default: 30
  reboot_wait:
    description: Seconds to wait, after a reboot, for the router to come back and say that ISC's DHCP runs.
    type: int
    default: 900
  reboot_poll:
    description: Seconds between the questions while waiting.
    type: int
    default: 15
attributes:
  check_mode:
    support: full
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
installed:
  description: The plugins installed (or, in a dry run, that would be).
  type: list
  elements: str
  returned: success
isc_started:
  description: Whether ISC's DHCP was started with the configuration that enables it.
  type: bool
  returned: success
rebooted:
  description: Whether the router was rebooted to start ISC's DHCP.
  type: bool
  returned: success
"""

import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.opnsense_api import (
    OPNsenseError,
    api_argument_spec,
    firmware_job,
    newest_revision,
    open_client,
    open_web,
    service_status,
)
from ansible.module_utils.opnsense_dnsmasq import DHCPError, isc

FIRMWARE_INFO = "/api/core/firmware/info"
ISC_PLUGIN = "os-isc-dhcp"
ISC_STATUS = "/api/dhcpv4/service/status"


def missing(api):
    """The plugins the configuration lists that the router has not installed."""
    plugins = api.get(FIRMWARE_INFO).get("plugin") or []
    return sorted(
        str(p.get("name"))
        for p in plugins
        if isinstance(p, dict) and str(p.get("configured")) == "1" and str(p.get("installed")) != "1"
    )


def after_reboot(module, sleep=time.sleep, clock=time.monotonic):
    """ISC's status once it runs after the router's reboot, or the last one read (or why none could be) when
    reboot_wait has passed. Until the router goes down it still says stopped, and while it is down nothing answers."""
    deadline = clock() + module.params["reboot_wait"]
    status = "stopped"
    while clock() < deadline:
        sleep(module.params["reboot_poll"])
        try:
            status = str(open_web(module).get(ISC_STATUS).get("status") or "unknown")
        except OPNsenseError as exc:
            status = f"unread ({exc})"
            continue
        if status == "running":
            break
    return status


def main():
    spec = api_argument_spec()
    spec.update(
        gui_user=dict(type="str", default="root"),
        gui_password=dict(type="str", default="", no_log=True),
        service_wait=dict(type="int", default=30),
        reboot_wait=dict(type="int", default=900),
        reboot_poll=dict(type="int", default=15),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    result = dict(changed=False, installed=[], isc_started=False, rebooted=False)
    try:
        api = open_client(module)
        lacking = missing(api)
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc), **result)
    if not lacking:
        module.exit_json(**result)
    result.update(changed=True, installed=lacking)
    if module.check_mode:
        module.exit_json(**result)
    try:
        firmware_job(api, "/api/core/firmware/syncPlugins", "SYNC")
        still = missing(api)
        if still:
            raise OPNsenseError(f"the router still lacks {', '.join(still)} after reinstalling its configured plugins")
        if ISC_PLUGIN in lacking:
            revision, content = newest_revision(api)
            try:
                serves = isc(content)["serves"]
            except DHCPError as exc:
                raise OPNsenseError(f"the router's revision {revision}: {exc}") from exc
            if serves:
                web = open_web(module)
                answer = web.post("/api/dhcpv4/service/reconfigure")
                if answer.get("status") != "ok":
                    raise OPNsenseError(f"ISC's DHCP did not start: {answer.get('status_msg') or answer}")
                status = service_status(web, ISC_STATUS, "running", timeout=module.params["service_wait"])
                if status != "running":
                    answer = web.post("/api/core/system/reboot")
                    if answer.get("status") != "ok":
                        raise OPNsenseError(f"ISC's DHCP is {status} after its start, and the router refused a reboot")
                    result["rebooted"] = True
                    status = after_reboot(module)
                    if status != "running":
                        raise OPNsenseError(
                            f"ISC's DHCP is {status} after its start and {module.params['reboot_wait']} seconds after "
                            "the router was told to reboot"
                        )
                result["isc_started"] = True
    except OPNsenseError as exc:
        module.fail_json(msg=f"The restore is done, but {exc}", **result)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
