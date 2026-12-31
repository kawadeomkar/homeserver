#!/usr/bin/python

DOCUMENTATION = r"""
---
module: opnsense_restore
short_description: Restore a whole configuration onto an OPNsense router through its web UI
description:
  - OPNsense's API cannot upload a configuration file, so this logs in to the web UI as O(gui_user) and restores one
    on its Restore page (C(diag_backup.php)), as a person would - the whole file, the history flushed, the console
    settings kept, then a reboot.
  - The file goes up still encrypted, with O(backup_password) for the router to decrypt it with; it is decrypted here
    first only to prove the password, never written anywhere.
  - With O(fingerprint_only) it only reads the SHA-256 of the certificate the router presents, sending nothing else,
    so that a fresh router's certificate can be checked before a password goes to it.
  - In check mode it logs in and opens the Restore page, which proves the password and the privilege, and restores
    nothing.
  - It refuses, before it logs in, a backup that lists no os-isc-dhcp but whose configuration still enables ISC's DHCP
    on an interface, onto a router that has os-isc-dhcp installed (O(router_plugins)) - a backup taken after the DHCP
    takeover removed the plugin, onto a router that has it back. A restore installs the plugins a backup lists but
    never removes one, so ISC's DHCP would start there, which the backup's router did not run.
  - It refuses too, before it logs in, a backup that holds the role's DHCP objects (Dnsmasq's hosts and ranges and
    Unbound's forwards whose description starts with O(owner)) when os-isc-dhcp would be installed once it is restored,
    because the router has the plugin or the backup lists it - a backup taken while a takeover had not finished, or
    from after one, onto a router that has the plugin back. The router would hold the role's objects beside the
    plugin, where no DHCP run can tell which backup is from before them. Its message names the takeover on the router
    as it is, when the router has the plugin, and the restore of O(fallback), when the takeover's record names one.
options:
  gui_user:
    description: The web UI user to log in as; on a fresh install, root.
    type: str
    default: root
  gui_password:
    description:
      - That user's password; on a fresh install, the one set in the installer.
      - Required unless O(fingerprint_only).
    type: str
    default: ""
  backup_file:
    description: The backup to restore, in OPNsense's encrypted format. Required unless O(fingerprint_only).
    type: path
  backup_password:
    description: The backup's password. Required unless O(fingerprint_only).
    type: str
    default: ""
  reboot:
    description: Reboot the router once the configuration is restored, as OPNsense recommends.
    type: bool
    default: true
  fingerprint_only:
    description: Only read and return the certificate's fingerprint.
    type: bool
    default: false
  router_plugins:
    description: The plugins installed on the router restored onto, by name; empty for a fresh install.
    type: list
    elements: str
    default: []
  owner:
    description: The marker the role's DHCP objects carry, a description starting with C(<owner>:).
    type: str
    default: homeserver
  fallback:
    description: The backup the DHCP takeover's record names, taken before the takeover wrote anything, which a refusal
      names; empty without a record.
    type: str
    default: ""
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
"""

RETURN = r"""
fingerprint:
  description: The SHA-256 of the certificate the router presents, colon-separated.
  type: str
  returned: always
restored:
  description: Whether the router said the configuration was restored.
  type: bool
  returned: success
rebooting:
  description: Whether it is rebooting into it. False when its interfaces do not match the configuration's.
  type: bool
  returned: success
would_restore:
  description: In check mode, whether a real run would restore - the login and the backup's password proven.
  type: bool
  returned: success
interface_mismatch:
  description: The router said the configuration's interfaces are not all on this machine, and postponed the reboot.
  type: bool
  returned: success
backup_version:
  description: The version the backup's header names, the release it was made on.
  type: str
  returned: success
plugins:
  description: The plugins the backup's configuration lists (system.firmware.plugins), which the router installs again
    when its own plugins are reinstalled.
  type: list
  elements: str
  returned: success
isc_serves:
  description: The interfaces the backup's configuration enables ISC's DHCP on.
  type: list
  elements: str
  returned: success
"""

import xml.etree.ElementTree as ET

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.opnsense_api import (
    OPNsenseError,
    OPNsenseWeb,
    alerts,
    connection_argument_spec,
    peer_fingerprint,
)
from ansible.module_utils.opnsense_crypt import CryptError, decrypt, headers, is_encrypted
from ansible.module_utils.opnsense_dnsmasq import DHCPError, configured_objects, isc

PAGE = "/diag_backup.php"
RESTORED = "The configuration has been restored."
MISMATCH = "Interfaces do not seem to match"
ISC_PLUGIN = "os-isc-dhcp"


def main():
    spec = connection_argument_spec()
    spec.update(
        gui_user=dict(type="str", default="root"),
        gui_password=dict(type="str", default="", no_log=True),
        backup_file=dict(type="path"),
        backup_password=dict(type="str", default="", no_log=True),
        reboot=dict(type="bool", default=True),
        fingerprint_only=dict(type="bool", default=False),
        router_plugins=dict(type="list", elements="str", default=[]),
        owner=dict(type="str", default="homeserver"),
        fallback=dict(type="str", default=""),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    params = module.params
    host, port = params["api_host"], params["api_port"]
    if not host:
        module.fail_json(msg="no router address given")
    try:
        fingerprint = peer_fingerprint(host, port, params["api_timeout"])
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc), fingerprint="")
    result = dict(
        fingerprint=fingerprint,
        restored=False,
        would_restore=False,
        rebooting=False,
        interface_mismatch=False,
        backup_version="",
        plugins=[],
        isc_serves=[],
    )
    if params["fingerprint_only"]:
        module.exit_json(changed=False, **result)

    missing = [name for name in ("gui_password", "backup_file", "backup_password") if not params[name]]
    if missing:
        module.fail_json(msg=f"missing {', '.join(missing)}", **result)
    try:
        with open(params["backup_file"]) as handle:
            text = handle.read()
    except OSError as exc:
        module.fail_json(msg=f"cannot read {params['backup_file']}: {exc}", **result)
    if not is_encrypted(text):
        module.fail_json(msg=f"{params['backup_file']} is not in OPNsense's encrypted format", **result)
    result["backup_version"] = headers(text).get("version", "")
    try:
        plain = decrypt(text, params["backup_password"])
    except CryptError as exc:
        module.fail_json(msg=f"{params['backup_file']}: {exc}", **result)
    try:
        listed = ET.fromstring(plain).findtext("./system/firmware/plugins") or ""
        serves = isc(plain)["serves"]
        ours = configured_objects(plain, params["owner"])
    except (ET.ParseError, DHCPError) as exc:
        module.fail_json(msg=f"{params['backup_file']} holds no configuration: {exc}", **result)
    result["plugins"] = [name.strip() for name in listed.split(",") if name.strip()]
    result["isc_serves"] = sorted(serves)
    name = params["backup_file"].rsplit("/", 1)[-1]
    if ISC_PLUGIN in params["router_plugins"] and ISC_PLUGIN not in result["plugins"] and serves:
        module.fail_json(
            msg=f"{name} is from a router without {ISC_PLUGIN}, the plugin of ISC's DHCP, but its configuration still "
            f"enables ISC on {', '.join(result['isc_serves'])}. This router has the plugin installed, and a restore "
            "installs the plugins a backup lists but never removes one, so ISC's DHCP would serve there after the "
            "reboot, and a Dnsmasq the backup has serving the LAN could not run beside it: the router would not run "
            "as the backup has it. Nothing was restored. To put the LAN's DHCP on Dnsmasq again, run the takeover on "
            "the router as it is: just deploy router -e opnsense_dhcp_takeover=true (scripts/runbooks/opnsense.md, "
            "section 8).",
            **result,
        )
    installed = ISC_PLUGIN in params["router_plugins"]
    beside = [
        why
        for why, given in (("this router has it", installed), ("the backup lists it", ISC_PLUGIN in result["plugins"]))
        if given
    ]
    if ours and beside:
        ways = []
        if installed:
            ways.append(
                "To put the LAN's DHCP on Dnsmasq, run the takeover on the router as it is: just deploy router -e "
                "opnsense_dhcp_takeover=true"
            )
        if params["fallback"]:
            ways.append(
                "To go back to ISC's DHCP as it was before the takeover, restore the backup its record names: just "
                f"deploy router -e opnsense_restore={params['fallback']}"
            )
        module.fail_json(
            msg=f"{name} holds the role's DHCP objects ({'; '.join(ours)}), and {ISC_PLUGIN}, the plugin of ISC's "
            f"DHCP, would be installed once it is restored ({' and '.join(beside)}): "
            + (
                "it was taken while a DHCP takeover had not finished"
                if ISC_PLUGIN in result["plugins"]
                else "it is from after the DHCP takeover removed the plugin, and a restore never removes one"
            )
            + ". The router would hold the role's objects beside the plugin, where no DHCP run can tell which backup "
            "is from before them, and each would refuse. Nothing was restored. "
            + (
                ". ".join(ways)
                if ways
                else "Restore a backup from before that takeover began, or one from after it finished, by its name"
            )
            + " (scripts/runbooks/opnsense.md, section 8).",
            **result,
        )

    try:
        web = OPNsenseWeb(
            host,
            port,
            validate_certs=params["validate_certs"],
            cert_sha256=params["api_cert_sha256"],
            timeout=params["api_timeout"],
        )
        web.login(params["gui_user"], params["gui_password"], PAGE)
        _, token = web.page(PAGE)
        if module.check_mode:
            result["would_restore"] = True
            module.exit_json(changed=True, **result)
        fields = {
            token[0]: token[1],
            "restore": "Restore configuration",
            "decrypt": "on",
            "decrypt_password": params["backup_password"],
            "keepconsole": "on",
            "flush_history": "on",
        }
        if params["reboot"]:
            fields["rebootafterrestore"] = "on"
        page = web.post_form(PAGE, fields, {"conffile": (name, text.encode())})
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc), **result)

    errors = alerts(page, "danger")
    said = alerts(page, "info")
    if errors:
        module.fail_json(msg="the router refused the restore: " + " ".join(errors), **result)
    if not any(RESTORED in line for line in said):
        module.fail_json(msg="the router did not say the configuration was restored: " + " ".join(said), **result)
    result["restored"] = True
    result["interface_mismatch"] = any(MISMATCH in line for line in said)
    result["rebooting"] = params["reboot"] and not result["interface_mismatch"]
    module.exit_json(changed=True, **result)


if __name__ == "__main__":
    main()
