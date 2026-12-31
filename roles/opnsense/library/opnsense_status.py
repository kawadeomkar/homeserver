#!/usr/bin/python

DOCUMENTATION = r"""
---
module: opnsense_status
short_description: Read the router's state and health for just status, with GETs alone, changing nothing
description:
  - >-
    Reads, through the API key and each with a C(GET), what roles/status reports of the router. The firmware
    information (C(/api/core/firmware/info), "System: Firmware") gives its release, the plugins installed and what its
    last update check found, which it keeps until it reboots; no update check is started. Its time, uptime and load,
    memory and disks (C(/api/diagnostics/system/system_time), C(system_resources), C(system_disk), "Lobby: Dashboard").
    Unbound's service (C(/api/unbound/service/status), "Services: Unbound"). With O(dhcp), Dnsmasq's service and leases
    (C(/api/dnsmasq/service/status), C(/api/dnsmasq/leases/search), "Services: Dnsmasq DNS/DHCP: Settings"). The
    configuration history's revisions (C(/api/core/backup/backups/this), "Diagnostics: Configuration History"), their
    ids and times, never their content.
  - >-
    The router's clock is the HTTP C(Date) header of the first answer, its web server's own clock in GMT, beside this
    machine's clock halfway through that request; C(system_time) gives the router's local time with a zone
    abbreviation, which only says the router's offset from GMT, by which the last update check's time is read.
  - >-
    A router that does not answer, refuses the key or presents another certificate than the pinned one fails the
    module, having sent the key to no other server. A read refused for a missing privilege (403) leaves its part null
    and names the privilege in RV(refused); any other failure of a read after the first leaves its part null and says
    why in RV(errors).
  - >-
    Returns no MAC, no client's hostname and not the router's name. Runs on the controller, with Python's standard
    library alone.
options:
  dhcp:
    description: Read Dnsmasq's service and leases, the LAN's DHCP since the takeover.
    type: bool
    default: false
  reserved:
    description:
      - The machines the router knows by their MAC, whose leases are looked up. Each lease is returned under its
        machine's name, never with its MAC.
    type: list
    elements: dict
    default: []
    suboptions:
      name:
        description: Its name.
        type: str
        required: true
      mac:
        description: Its MAC.
        type: str
        required: true
      address:
        description: The address reserved for it; empty, it takes one from the pool.
        type: str
        default: ""
  backup_dir:
    description:
      - Where the role backs the router's configuration up; the newest backup there is compared with the router's
        newest revision. Empty, no backup is looked for.
    type: path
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
  - opnsense_api.key
"""

RETURN = r"""
api_host:
  description: The address that answered.
  type: str
  returned: success
date:
  description: The router's clock, from the first answer's HTTP C(Date) header, in RFC 3339 UTC; empty without one.
  type: str
  returned: success
read_at:
  description: This machine's clock halfway through the request that read RV(date), in RFC 3339 UTC.
  type: str
  returned: success
version:
  description: The version opnsense-version prints, null when the firmware information was not read.
  type: str
  returned: success
release:
  description: The version without its hotfix suffix.
  type: str
  returned: success
series:
  description: The release series.
  type: str
  returned: success
plugins:
  description: The names of the plugins installed, sorted; null when the firmware information was not read.
  type: list
  elements: str
  returned: success
updates:
  description:
    - What the router's last update check found, null when the firmware information was not read. Without a check
      since the router booted, only C(checked) false and C(latest).
    - C(packages) counts the packages to add, upgrade, reinstall, downgrade or remove, C(sets) the base and kernel sets
      to upgrade, C(major) names a new major release, C(connection) is the mirror's answer (C(ok), else why not), and
      C(last_check) is when, in RFC 3339 UTC, empty when the router's offset from GMT was not read.
  type: dict
  returned: success
  sample: {checked: true, connection: ok, packages: 3, sets: 0, needs_reboot: false, major: "",
           latest: "26.7.9", last_check: "2026-12-28T09:12:01+00:00"}
system:
  description:
    - The router's uptime in seconds, its load averages, its memory in bytes and each local file system's use in
      bytes, by mount point; null when its time was not read, and each other part null when it was not read.
  type: dict
  returned: success
  sample: {uptime: 864000, load: [0.12, 0.10, 0.08], memory: {total: 8589934592, used: 1073741824},
           disks: [{mountpoint: /, type: zfs, used: 2147483648, available: 100000000000}]}
services:
  description: Unbound's and, with O(dhcp), Dnsmasq's service status (C(running), C(stopped), C(disabled)); null for
    one not read.
  type: dict
  returned: success
leases:
  description:
    - With O(dhcp), each of O(reserved) by its name, its reserved address, the IPv4 addresses Dnsmasq leases its MAC
      and when each lease ends (seconds since the epoch, 0 for never), and whether another MAC holds its reserved
      address; null when the leases were not read.
  type: list
  elements: dict
  returned: success
  sample:
    - {name: homeserver-cp-1, address: 192.0.2.30, leased: [{address: 192.0.2.30, expire: 1767000000}], taken: false}
backup:
  description:
    - The router's newest revision and the newest backup in O(backup_dir), each by id and time (seconds since the
      epoch), and whether the router's history still holds that backup, C(in_history); when it does not, the role's
      backup stage refuses to back the router up, since it was restored or reinstalled since, or has made more
      revisions than it keeps. C(stored) null when there is none. Null when the history was not read or O(backup_dir)
      is empty.
  type: dict
  returned: success
refused:
  description: Each privilege the key's user lacks for a read, by name, with the parts left unread.
  type: list
  elements: dict
  returned: success
  sample: [{privilege: "Lobby: Dashboard", parts: [uptime, memory, disks]}]
errors:
  description: Each part whose read failed otherwise, with why.
  type: dict
  returned: success
"""

import os
import re
import time
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.opnsense_api import (
    OPNsenseAuthError,
    OPNsenseClient,
    OPNsenseError,
    api_argument_spec,
    release_of,
)

# The privileges each read needs, by the names System > Access gives them (opnsense_privileges.py's map holds them
# with their ACL ids; tests/unit/test_opnsense_status.py checks the two agree).
FIRMWARE = "System: Firmware"
DASHBOARD = "Lobby: Dashboard"
UNBOUND = "Services: Unbound"
DNSMASQ = "Services: Dnsmasq DNS/DHCP: Settings"
HISTORY = "Diagnostics: Configuration History"

# What system_time's uptime says (SystemController::formatUptime): "N day(s), HH:MM:SS", the word through gettext, or
# "HH:MM:SS" under a day.
UPTIME = re.compile(r"^(?:(\d+)\D+,\s*)?(\d+):(\d{2}):(\d{2})$")
# PHP's date("D M j G:i:s T Y") and FreeBSD's date(1) ("%a %b %e %H:%M:%S %Z %Y"), in the router's own zone, whose
# abbreviation is left out: the router's offset from GMT is worked out from its Date header instead.
STAMP = re.compile(r"^[A-Za-z]{3} ([A-Za-z]{3}) +(\d{1,2}) (\d{1,2}):(\d{2}):(\d{2}) \S+ (\d{4})$")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# A backup is named after its revision's id (library/opnsense_backup.py and filter_plugins/opnsense.py order them the
# same way; the unit tests check the three agree).
BACKUP_ID = re.compile(r"^config-(\d+)(?:\.(\d+))?(?:_(\d+))?\.xml$")
# The file systems disk_info.py lists that can fill: not the read-only boot ones.
FILE_SYSTEMS = ("tmpfs", "ufs", "zfs")


class Reader(OPNsenseClient):
    """The API client, keeping each answer's HTTP status and Date header and this machine's clock halfway through."""

    answered = None

    def _send(self, method, path, body, headers):
        before = time.time()
        status, response_headers, raw = super()._send(method, path, body, headers)
        date = next((value for name, value in response_headers if name.lower() == "date"), "")
        self.answered = {"status": status, "date": date, "read_at": (before + time.time()) / 2}
        return status, response_headers, raw


def iso(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat() if seconds is not None else ""


def header_time(text):
    """Seconds since the epoch of an HTTP date, None for anything else."""
    try:
        return parsedate_to_datetime(text).timestamp() if text else None
    except (TypeError, ValueError, IndexError):
        return None


def stamp(text):
    """The wall-clock time a router's stamp names, as a naive datetime, None for anything else."""
    match = STAMP.match(str(text or "").strip())
    if not match or match.group(1) not in MONTHS:
        return None
    month, day, hour, minute, second, year = match.groups()
    try:
        return datetime(int(year), MONTHS.index(month) + 1, int(day), int(hour), int(minute), int(second))
    except ValueError:
        return None


def offset(local_text, date_header):
    """The router's offset from GMT, in seconds rounded to the quarter hour, from its local time and the Date header of
    the same answer; None when either is missing."""
    local, utc = stamp(local_text), header_time(date_header)
    if local is None or utc is None:
        return None
    naive_utc = datetime.fromtimestamp(utc, UTC).replace(tzinfo=None)
    return round((local - naive_utc).total_seconds() / 900) * 900


def uptime(text):
    match = UPTIME.match(str(text or "").strip())
    if not match:
        return None
    days, hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def load(text):
    parts = [p.strip() for p in str(text or "").split(",")]
    try:
        return [float(p) for p in parts] if len(parts) == 3 else None
    except ValueError:
        return None


def number(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def memory(answer):
    found = (answer or {}).get("memory") if isinstance(answer, dict) else None
    total, used = number((found or {}).get("total")), number((found or {}).get("used"))
    return {"total": total, "used": used} if total and used is not None else None


def disks(answer):
    devices = (answer or {}).get("devices") if isinstance(answer, dict) else None
    out = []
    for device in devices or []:
        if not isinstance(device, dict) or device.get("type") not in FILE_SYSTEMS:
            continue
        used, available = number(device.get("used_bytes")), number(device.get("available_bytes"))
        if used is None or available is None:
            continue
        out.append({"mountpoint": str(device.get("mountpoint") or ""), "type": device["type"]})
        out[-1] |= {"used": used, "available": available}
    return sorted(out, key=lambda d: d["mountpoint"])


def updates(product, router_offset):
    """What firmware/info's product record says of the last update check (product_check, the router's
    /tmp/pkg_upgrade.json), counted as FirmwareController::statusAction counts it."""
    product = product if isinstance(product, dict) else {}
    check = product.get("product_check")
    latest = str(product.get("product_latest") or "")
    if not isinstance(check, dict):
        return {"checked": False, "latest": latest}
    names = set()
    for kind in ("new_packages", "reinstall_packages", "upgrade_packages", "downgrade_packages", "remove_packages"):
        names |= {str(p.get("name")) for p in check.get(kind) or [] if isinstance(p, dict)}
    last = stamp(check.get("last_check"))
    when = ""
    if last is not None and router_offset is not None:
        when = (last - timedelta(seconds=router_offset)).replace(tzinfo=UTC).isoformat()
    return {
        "checked": True,
        "connection": str(check.get("connection") or ""),
        "packages": len(names),
        "sets": len([s for s in check.get("upgrade_sets") or [] if isinstance(s, dict)]),
        "needs_reboot": str(check.get("needs_reboot") or "0") == "1"
        or str(check.get("upgrade_needs_reboot") or "0") == "1",
        "major": str(check.get("upgrade_major_version") or ""),
        "latest": latest,
        "last_check": when,
    }


def leases(rows, reserved):
    """Each reserved machine's IPv4 leases, found by its MAC, and whether another MAC holds its reserved address. No
    MAC is returned."""
    by_mac, holder = {}, {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        address, mac = str(row.get("address") or ""), str(row.get("hwaddr") or "").lower()
        if not address or ":" in address:
            continue
        by_mac.setdefault(mac, []).append({"address": address, "expire": number(row.get("expire")) or 0})
        holder.setdefault(address, set()).add(mac)
    out = []
    for machine in reserved or []:
        mac, address = str(machine.get("mac") or "").lower(), str(machine.get("address") or "")
        leased = sorted(by_mac.get(mac, []), key=lambda lease: lease["address"])
        taken = bool(address) and bool(holder.get(address, set()) - {mac})
        out.append({"name": str(machine["name"]), "address": address, "leased": leased, "taken": taken})
    return out


def installed(plugins):
    """The names of the installed plugins of firmware/info's plugin list, sorted."""
    return sorted(str(p.get("name")) for p in plugins or [] if isinstance(p, dict) and str(p.get("installed")) == "1")


def order(name):
    match = BACKUP_ID.match(name)
    if not match:
        return None
    seconds, fraction, nanoseconds = match.groups()
    return (float(f"{seconds}.{fraction or 0}"), int(nanoseconds or -1))


def revision_time(name):
    found = order(name)
    return found[0] if found else None


def backup(history, backup_dir):
    """The router's newest revision and the newest backup stored, each {id, time}, the backup with whether the
    router's history holds it: library/opnsense_backup.py's decide() calls a router whose history lacks it diverged."""
    items = [i for i in (history or {}).get("items") or [] if isinstance(i, dict) and order(str(i.get("id") or ""))]
    if not items:
        return None
    newest = max(items, key=lambda i: order(str(i["id"])))
    stored = []
    if os.path.isdir(backup_dir):
        stored = sorted((n for n in os.listdir(backup_dir) if order(n)), key=order)
    return {
        "router": {"id": str(newest["id"]), "time": revision_time(str(newest["id"]))},
        "stored": (
            {
                "id": stored[-1],
                "time": revision_time(stored[-1]),
                "in_history": stored[-1] in {str(i["id"]) for i in items},
            }
            if stored
            else None
        ),
    }


class Status:
    """The reads, in order. The first proves the router answers with the key; each after it fails alone."""

    def __init__(self, api):
        self.api = api
        self.refused = {}
        self.errors = {}
        self.date = None

    def read(self, path, privilege, parts, first=False):
        self.api.answered = None
        try:
            answer = self.api.get(path)
        except OPNsenseError as exc:
            answer = None
            if isinstance(exc, OPNsenseAuthError) and (self.api.answered or {}).get("status") == 403:
                held = self.refused.setdefault(privilege, [])
                held.extend(part for part in parts if part not in held)
            elif first:
                raise
            else:
                self.errors[parts[0]] = str(exc)
        if self.date is None and self.api.answered:
            self.date = dict(self.api.answered)
        return answer if isinstance(answer, dict) else None


def gather(api, dhcp=False, reserved=(), backup_dir=""):
    """What the module returns. Raises OPNsenseError when the router does not answer or refuses the key."""
    reads = Status(api)
    info = reads.read("/api/core/firmware/info", FIRMWARE, ["version", "updates"], first=True)
    clock = reads.read("/api/diagnostics/system/system_time", DASHBOARD, ["uptime", "memory", "disks"])
    router_offset = offset(clock.get("datetime"), (api.answered or {}).get("date")) if clock else None
    system = None
    if clock is not None:
        resources = reads.read("/api/diagnostics/system/system_resources", DASHBOARD, ["memory"])
        filesystems = reads.read("/api/diagnostics/system/system_disk", DASHBOARD, ["disks"])
        system = {
            "uptime": uptime(clock.get("uptime")),
            "load": load(clock.get("loadavg")),
            "memory": memory(resources),
            "disks": disks(filesystems) if filesystems is not None else None,
        }
    services = {"unbound": None, "dnsmasq": None}
    unbound = reads.read("/api/unbound/service/status", UNBOUND, ["unbound"])
    services["unbound"] = str(unbound.get("status") or "") if unbound else None
    found_leases = None
    if dhcp:
        dnsmasq = reads.read("/api/dnsmasq/service/status", DNSMASQ, ["dnsmasq", "leases"])
        services["dnsmasq"] = str(dnsmasq.get("status") or "") if dnsmasq else None
        if dnsmasq is not None:
            rows = reads.read("/api/dnsmasq/leases/search", DNSMASQ, ["leases"])
            found_leases = leases(rows.get("rows"), reserved) if rows is not None else None
    stored = None
    if backup_dir:
        history = reads.read("/api/core/backup/backups/this", HISTORY, ["backup"])
        stored = backup(history, os.path.expanduser(backup_dir)) if history is not None else None
    product = (info or {}).get("product") if isinstance((info or {}).get("product"), dict) else {}
    version = str((info or {}).get("product_version") or product.get("product_version") or "") if info else None
    date = reads.date or {}
    return {
        "date": iso(header_time(date.get("date"))),
        "read_at": iso(date.get("read_at")),
        "version": version,
        "release": release_of(version) if info else None,
        "series": str(product.get("product_series") or "") if info else None,
        "plugins": installed(info.get("plugin")) if info else None,
        "updates": updates(product, router_offset) if info else None,
        "system": system,
        "services": services,
        "leases": found_leases,
        "backup": stored,
        "refused": [{"privilege": name, "parts": parts} for name, parts in sorted(reads.refused.items())],
        "errors": reads.errors,
    }


def main():
    spec = api_argument_spec()
    spec.update(
        dhcp=dict(type="bool", default=False),
        reserved=dict(
            type="list",
            elements="dict",
            default=[],
            options=dict(
                name=dict(type="str", required=True),
                mac=dict(type="str", required=True),
                address=dict(type="str", default=""),
            ),
        ),
        backup_dir=dict(type="path", default=""),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    params = module.params
    try:
        api = Reader(
            params["api_host"],
            params["api_key"],
            params["api_secret"],
            port=params["api_port"],
            validate_certs=params["validate_certs"],
            cert_sha256=params["api_cert_sha256"],
            timeout=params["api_timeout"],
        )
        found = gather(api, params["dhcp"], params["reserved"], params["backup_dir"] or "")
    except OPNsenseError as exc:
        module.fail_json(msg=str(exc))
    module.exit_json(changed=False, api_host=params["api_host"], **found)


if __name__ == "__main__":
    main()
