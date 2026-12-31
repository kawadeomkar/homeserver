"""A stateful stand-in for OPNsense 26.7's HTTPS API and the one web UI page roles/opnsense uses, for the role tests.

It serves what roles/opnsense calls, in the shapes OPNsense's source gives them (opnsense/core stable/26.7:
FirmwareController's info, remove, syncPlugins and upgradestatus; BackupController's backups and download; Unbound's
host overrides, query forwards and service; Dnsmasq's settings, hosts, ranges, service and leases (Dnsmasq.php's
validations); the auth module's API keys and privileges; SystemController's reboot; and opnsense/plugins' os-isc-dhcp
service and leases; www/diag_backup.php's restore, behind the login form of www/authgui.inc and the CSRF check of
www/csrf.inc; SourceNatController's mode, rules and the filter's reload, and Diagnostics' FirewallController's
query_states and del_state over pf's state table, as the lab router, 26.7.11, answered them), and answers anything
else 404, so an unexpected call fails the test. The API takes the key pair as HTTP basic authentication, and a wrong
one is answered 401; the key's user reaches only the modules its privileges name (each module's ACL.xml), 403
otherwise. The web UI takes root's password through the login form, and refuses any POST
without the session's CSRF token, 403; root's session may call the API too, each POST carrying the token as
X-CSRFToken (ApiControllerBase), as roles/opnsense does for what no privilege grants: ISC's service, the reboot, the API
keys and the privileges. An uploaded configuration is decrypted with the openssl command, as the router decrypts it, so
the role's encryption is proven against openssl itself. Every request is logged with whether it carried credentials,
so a test can prove none reached a server whose certificate was not the pinned one.

Two ports stand for the router's two addresses: --port, its own, where the router as it is known answers with the
pinned certificate, and --bootstrap-port, where a fresh install answers with a certificate of its own. While the
state says the router is fresh, its own address drops every connection; once a restore has rebooted it, the
bootstrap address does, and the own address drops connections for `reboot_seconds` first, as after a reboot the API
asks for.

State lives in a JSON file that is re-read for every request, so a test can change it between runs.

    python fake_opnsense.py --port 8443 --cert cert.pem --key key.pem --state state.json --call-log calls.jsonl \\
        [--bootstrap-port 8444 --bootstrap-cert fresh.pem --bootstrap-key fresh.key]
"""

import argparse
import base64
import email.parser
import email.policy
import html
import ipaddress
import json
import os
import re
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

API_KEY = "fake-opnsense-key-for-tests"
# Stand in for the API secret, root's web UI password and a secret the configuration holds; the tests check none of
# them reaches Ansible output or a backup file in the clear.
API_SECRET = "FAKE-OPNSENSE-SECRET-MUST-NOT-LEAK"
ROOT_PASSWORD = "FAKE-ROOT-PASSWORD-MUST-NOT-LEAK"
CONFIG_SECRET = "FAKE-CONFIG-SECRET-MUST-NOT-LEAK"
# The current release when the role was written.
RELEASE = "26.7.8_2"
# The one web UI page the fake serves, the Restore page: a login there redirects back to it.
PAGE = "/diag_backup.php"
# The router's own domain (System > Settings > General), which the apps' domain must differ from.
DOMAIN = "example.internal"
# An Unbound host override's fields, as search_host_override lists them.
HOST_FIELDS = (
    "enabled",
    "hostname",
    "domain",
    "rr",
    "mxprio",
    "mx",
    "ttl",
    "server",
    "txtdata",
    "addptr",
    "description",
)
UNBOUND = "/api/unbound/settings/"
DNSMASQ = "/api/dnsmasq/settings/"
FIRMWARE = "/api/core/firmware/"
ISC = "/api/dhcpv4/"
LOCK = threading.Lock()
# The API key's user, another user and a group, by the uuids the auth model keys them by.
KEY_USER = ("homeserver", "8a1c5d2e-0000-4000-8000-00000000c0de")
OTHER_USER = ("backups", "8a1c5d2e-0000-4000-8000-0000000000b2")
ADMINS = ("admins", "1999")
# Each module's privilege, by the start of the paths its ACL.xml lets in. ISC's service, the auth module and anything
# else name none the key holds: only root's session reaches them.
ACL = (
    ("/api/core/firmware/", "page-system-firmware-manualupdate"),
    ("/api/core/backup/", "page-diagnostics-configurationhistory"),
    ("/api/unbound/", "page-services-unbound"),
    ("/api/dnsmasq/", "page-services-dnsforwarder"),
    ("/api/firewall/source_nat/", "page-filter-snat-api"),
    # "Diagnostics: Show States": the state table's search and the drop of one state (and kill_states and the flushes,
    # which the fake does not serve).
    ("/api/diagnostics/firewall/query_states", "page-diagnostics-showstates"),
    ("/api/diagnostics/firewall/del_state", "page-diagnostics-showstates"),
    # "Lobby: Dashboard": the dashboard's system_* reads, which just status reads (opnsense_status).
    ("/api/diagnostics/system/system_", "page-system-login-logout"),
)
# The fields of Dnsmasq's hosts and ranges and of Unbound's forwards, as the models name them, with their defaults.
DNSMASQ_HOST = {"host": "", "domain": "", "local": "0", "ip": "", "cnames": "", "client_id": "", "hwaddr": ""}
DNSMASQ_HOST |= {"lease_time": "", "ignore": "0", "set_tag": "", "descr": "", "comments": "", "aliases": ""}
DNSMASQ_RANGE = {"interface": "", "set_tag": "", "start_addr": "", "end_addr": "", "subnet_mask": "", "constructor": ""}
DNSMASQ_RANGE |= {"mode": "", "prefix_len": "", "lease_time": "", "domain_type": "range", "domain": "", "nosync": "0"}
DNSMASQ_RANGE |= {"ra_mode": "", "ra_priority": "", "ra_mtu": "", "ra_interval": "", "ra_router_lifetime": ""}
DNSMASQ_RANGE |= {"description": ""}
DOT = {"enabled": "1", "type": "forward", "domain": "", "server": "", "port": "", "verify": ""}
DOT |= {"forward_tcp_upstream": "0", "forward_first": "0", "description": ""}
DNSMASQ_GENERAL = {"enable": "0", "port": "", "interface": "", "no_resolv": "0"}
DNSMASQ_DHCP = {
    "fqdn": "0",
    "domain": "",
    "local": "0",
    "authoritative": "0",
    "default_fw_rules": "1",
    "host_ping": "0",
}
INTERFACES = {"lan": "LAN", "wan": "WAN"}
# The device each interface is, as the configuration's interfaces/<name>/if names it (the lab router's, QEMU's virtio).
DEVICES = {"lan": "vtnet0", "wan": "vtnet1"}
# The router's WAN address and its gateway, which OPNsense's rule for the firewall's own outbound traffic routes to
# ("let out anything from firewall host itself (force gw)": route-to <gateway>@<device>).
WAN_ADDRESS, WAN_GATEWAY = "203.0.113.2", "203.0.113.1"
FORCE_GW = "let out anything from firewall host itself (force gw)"
STATES = "/api/diagnostics/firewall/"
SNAT = "/api/firewall/source_nat/"
# A source NAT rule's fields as the model keeps them (Filter.xml's snatrules.rule), with its defaults, in the order
# download_rules exports them after its @uuid column.
SNAT_RULE = {"enabled": "1", "nonat": "0", "nosync": "0", "sequence": "100", "interface": "", "ipprotocol": "inet"}
SNAT_RULE |= {"protocol": "any", "source_net": "any", "source_not": "0", "source_port": "", "destination_net": "any"}
SNAT_RULE |= {"destination_not": "0", "destination_port": "", "target": "", "target_port": "", "poolopts": ""}
SNAT_RULE |= {"poolopts_sourcehashkey": "", "staticnatport": "0", "log": "0", "categories": "", "tag": "", "tagged": ""}
SNAT_RULE |= {"endpoint-independent": "0", "description": ""}
SNAT_MODES = {
    "advanced": "Manual Source NAT rule generation",
    "automatic": "Automatic Source NAT rule generation",
    "disabled": "Disable Source NAT rule generation",
    "hybrid": "Hybrid Source NAT rule generation",
}
SNAT_BOOLEANS = ("enabled", "nonat", "nosync", "source_not", "destination_not", "staticnatport", "log")
SNAT_BOOLEANS += ("endpoint-independent",)


def fields_xml(fields):
    return "".join(f"<{k}>{html.escape(str(v))}</{k}>" for k, v in fields.items())


def element(tag, fields, attrs=""):
    return f"<{tag}{attrs}>{fields_xml(fields)}</{tag}>"


def config(hostname, revision_time, description, marker="", state=None):
    """A configuration file as the router keeps it, small, its revision stamped as Config::save() stamps it: what the
    role reads of it (the router's domain, ISC's DHCP per interface, the plugins it lists, Kea's switch, Unbound's host
    overrides and forwards, Dnsmasq), from the router's state, so a restore brings the state back from it."""
    state = state or initial_view()
    isc = state.get("isc", {})
    dhcp = "".join(f"    <lan{i}><domain>{d}</domain></lan{i}>\n" for i, d in enumerate(state.get("dhcp_domains", [])))
    for name, given in isc.get("serves", {}).items():
        dhcp += (
            f"    <{name}><enable>1</enable><range><from>{given['from']}</from><to>{given['to']}</to></range>"
            f"<domain>{given.get('domain', '')}</domain></{name}>\n"
        )
    unbound = state.get("unbound", {})
    overrides = "".join(
        "      " + element("host", {k: h[k] for k in HOST_FIELDS}, f' uuid="{h["uuid"]}"') + "\n"
        for h in unbound.get("hosts", [])
    )
    dots = "".join(
        "      " + element("dot", {k: d[k] for k in DOT}, f' uuid="{d["uuid"]}"') + "\n"
        for d in unbound.get("dots", [])
    )
    dnsmasq = state.get("dnsmasq") or initial_dnsmasq()
    general = {k: dnsmasq["settings"][k] for k in DNSMASQ_GENERAL}
    hosts = "".join(
        "    " + element("hosts", {k: h[k] for k in DNSMASQ_HOST}, f' uuid="{h["uuid"]}"') + "\n"
        for h in dnsmasq["hosts"]
    )
    ranges = "".join(
        "    " + element("dhcp_ranges", {k: r[k] for k in DNSMASQ_RANGE}, f' uuid="{r["uuid"]}"') + "\n"
        for r in dnsmasq["ranges"]
    )
    plugins = ",".join(state.get("configured", []))
    kea = "1" if state.get("kea") else "0"
    interfaces = "".join(f"    <{name}><if>{device}</if></{name}>\n" for name, device in DEVICES.items())
    snat = state.get("snat") or initial_snat()
    snat_rules = "".join(
        "        " + element("rule", {k: r[k] for k in SNAT_RULE}, f' uuid="{r["uuid"]}"') + "\n" for r in snat["rules"]
    )
    return (
        '<?xml version="1.0"?>\n<opnsense>\n  <revision>\n'
        f"    <username>root@192.0.2.5</username>\n    <time>{revision_time}</time>\n"
        f"    <description>{html.escape(description)}</description>\n  </revision>\n"
        f"  <system>\n    <hostname>{hostname}</hostname>\n    <domain>{state.get('domain', DOMAIN)}</domain>\n"
        f"    <marker>{marker}</marker>\n    <firmware><plugins>{plugins}</plugins></firmware>\n  </system>\n"
        f"  <interfaces>\n{interfaces}  </interfaces>\n"
        f"  <dhcpd>\n{dhcp}  </dhcpd>\n"
        f"  <nat>\n    <outbound>\n      <mode>{snat['mode']}</mode>\n    </outbound>\n  </nat>\n"
        f'  <dnsmasq version="1.0.9">\n    {fields_xml(general)}\n'
        f"    {element('dhcp', dnsmasq['settings']['dhcp'])}\n{hosts}{ranges}  </dnsmasq>\n"
        f"  <OPNsense>\n    <unboundplus>\n      <general><enabled>1</enabled></general>\n    <hosts>\n{overrides}"
        f"    </hosts>\n    <dots>\n{dots}    </dots>\n    </unboundplus>\n"
        f"    <Kea><dhcp4><general><enabled>{kea}</enabled></general></dhcp4></Kea>\n"
        f"    <Firewall>\n      <Filter>\n        <snatrules>\n{snat_rules}        </snatrules>\n      </Filter>\n"
        "    </Firewall>\n  </OPNsense>\n"
        f"  <users><user><name>homeserver</name><password>{CONFIG_SECRET}</password></user></users>\n</opnsense>\n"
    )


def parse_config(content):
    """What config() wrote, read back from a configuration file: the parts of the state a restore replaces. None
    when it holds none of them (a file of another shape)."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    if root.find("./dnsmasq") is None:
        return None
    serves, dhcp_domains = {}, []
    for node in root.findall("./dhcpd/*"):
        if node.find("enable") is not None:
            serves[node.tag] = {
                "from": node.findtext("range/from") or "",
                "to": node.findtext("range/to") or "",
                "domain": node.findtext("domain") or "",
            }
        elif node.findtext("domain"):
            dhcp_domains.append(node.findtext("domain"))

    def rows(path, fields):
        return [{"uuid": n.get("uuid")} | {k: n.findtext(k) or "" for k in fields} for n in root.findall(path)]

    settings = {k: root.findtext(f"./dnsmasq/{k}") or "" for k in DNSMASQ_GENERAL}
    settings["dhcp"] = {k: root.findtext(f"./dnsmasq/dhcp/{k}") or "" for k in DNSMASQ_DHCP}
    plugins = [p for p in (root.findtext("./system/firmware/plugins") or "").split(",") if p]
    return {
        "domain": root.findtext("./system/domain") or DOMAIN,
        "dhcp_domains": dhcp_domains,
        "serves": serves,
        "configured": plugins,
        "kea": root.findtext("./OPNsense/Kea/dhcp4/general/enabled") == "1",
        "hosts": rows("./OPNsense/unboundplus/hosts/host", HOST_FIELDS),
        "dots": rows("./OPNsense/unboundplus/dots/dot", DOT),
        "dnsmasq": {
            "settings": settings,
            "hosts": rows("./dnsmasq/hosts", DNSMASQ_HOST),
            "ranges": rows("./dnsmasq/dhcp_ranges", DNSMASQ_RANGE),
        },
        "snat": {
            "mode": root.findtext("./nat/outbound/mode") or "automatic",
            "rules": rows("./OPNsense/Firewall/Filter/snatrules/rule", SNAT_RULE),
        },
    }


def hosts_file(state):
    """/var/etc/dnsmasq-hosts as OPNsense 26.7 writes it from Dnsmasq's hosts (_dnsmasq_add_host_entries in
    plugins.inc.d/dnsmasq.inc, aliases left out): a line for each address of a named host, "address name.domain name"
    with a domain and "address name" without. dnsmasq answers a reverse lookup with a line's first name."""
    lines = []
    for host in state["dnsmasq"]["hosts"]:
        for address in filter(None, str(host.get("ip") or "").split(",")):
            if address.startswith("::") or not host.get("host") or host["host"] == "*":
                continue
            names = f"{host['host']}.{host['domain']} {host['host']}" if host.get("domain") else host["host"]
            lines.append(f"{address}\t{names}\n")
    return "".join(lines)


def initial_dnsmasq():
    return {"settings": DNSMASQ_GENERAL | {"dhcp": dict(DNSMASQ_DHCP)}, "hosts": [], "ranges": []}


def initial_snat():
    return {"mode": "automatic", "rules": []}


def initial_view():
    """What a configuration holds before the state does: the factory's."""
    return {"domain": DOMAIN, "configured": [], "isc": {"serves": {}}, "dnsmasq": initial_dnsmasq()}


def revision(content_host, seconds, description, marker="", state=None):
    """A history entry: the id Config::backup() names the file by, the revision time it stamps (%0.2f) and the file."""
    revision_time = f"{seconds:0.2f}"
    return {
        "id": f"config-{seconds:.4f}.xml",
        "time": revision_time,
        "description": description,
        "username": "root@192.0.2.5",
        "content": config(content_host, revision_time, description, marker, state),
    }


def initial_state(version=RELEASE, plugins=("os-isc-dhcp",), revisions=3):
    """A router as it is known, on `version` with `plugins`, a few revisions in its history, the newest last. ISC's
    DHCP is installed but serves no interface, and Dnsmasq is off: a test that wants ISC serving the LAN says so
    (isc_serves)."""
    sets = version.split("_", 1)[0]
    start = time.time() - 3600
    state = {
        "version": version,
        "series": ".".join(version.split(".")[:2]),
        "packages": {"base": sets, "kernel": sets, "opnsense": version, "php83": "8.3.36", "unbound": "1.24.1"},
        "plugins": {name: "1.0" for name in plugins},
        # A plugin the router offers but has not installed, which the role must not report.
        "available": {"os-tailscale": "1.4", "os-ddclient": "1.29"},
        "fresh": False,
        "history": [],
        "root_password": ROOT_PASSWORD,
        "interface_mismatch": False,
        "reboot_seconds": 1,
        "down_until": 0,
        # The reboots asked for through the API (SystemController::rebootAction); ignore_reboot: it answers ok and
        # stays up.
        "reboots": 0,
        "ignore_reboot": False,
        # drop_after: a path (a prefix of one); once a request for it has been answered, every request is dropped
        # (dropping) until a test clears both, as when the router or the controller goes away half way through a run.
        "drop_after": "",
        "dropping": False,
        "restores": [],
        "domain": DOMAIN,
        "dhcp_domains": [],
        # Unbound's host overrides and their aliases as saved, and the overrides and query forwards as the running
        # Unbound serves them (the last apply that started it; None while it is stopped). privileged: the key's user
        # has "Services: Unbound"; readonly: it has "Deny config write"; fail_starts: how many applies to come Unbound
        # fails to start after; refuse_forward: a domain whose forward it refuses to add or set, so a write fails after
        # others.
        "unbound": {
            "hosts": [],
            "aliases": [],
            "dots": [],
            "running": [],
            "running_dots": [],
            "applies": 0,
            "readonly": False,
            "fail_starts": 0,
            "refuse_forward": "",
        },
        # The plugins system.firmware.plugins lists, which firmware/info marks configured and syncPlugins installs.
        "configured": list(plugins),
        "kea": False,
        # ISC's DHCP: the interfaces its configuration enables, each {from, to, domain}; whether dhcpd runs; its leases
        # ({address, mac, state, hostname, if}); fail_stop: it does not stop when asked; prepared: whether its chroot,
        # /var/dhcpd, is there. The plugin's dhcp and local hooks make it, which a boot runs and its service's start
        # does not, so a start finds it only after a boot with the plugin installed; pkg's removal leaves it.
        "isc": {"serves": {}, "running": False, "leases": [], "fail_stop": False, "prepared": "os-isc-dhcp" in plugins},
        # Dnsmasq: its settings, hosts and ranges as saved; whether it runs; fail_starts: how many restarts to come it
        # fails; the MACs of the LAN's machines, which it leases an address to while it serves DHCP.
        "dnsmasq": initial_dnsmasq() | {"running": False, "applies": 0, "fail_starts": 0, "clients": []},
        # Source NAT: the outbound mode and the rules as saved, and what pf loaded at the last apply or boot: the
        # rules, enabled ones alone, only in Hybrid or Manual mode, as pf.inc registers them; applies counted.
        "snat": initial_snat() | {"loaded": {"mode": "automatic", "rules": []}, "applies": 0},
        # pf's state table, each state as query_states lists it (pf_state); eim: the outside port Endpoint Independent
        # keeps for a source ("address:port") while a state of it holds that mapping. A reload leaves the states as
        # they are: pf translates a connection only when it makes its state.
        "pf": {"states": [], "eim": {}},
        # Firmware jobs: the log upgradestatus reads; the job under way; locked: another job holds the lock, so a new
        # one never starts; fail: a job ("REMOVE", "SYNC") whose pkg commands fail, though it logs ***DONE***.
        "firmware": {"log": "", "job": None, "locked": False, "fail": ""},
        # Each privilege's holders: user uuids and group ids (the auth model's Priv). The key's user holds every one
        # the role may need; another user and a group hold some too, which a grant must keep.
        "privileges": {
            priv: {
                "users": [KEY_USER[1]] + ([OTHER_USER[1]] if "configurationhistory" in priv else []),
                "groups": [ADMINS[1]],
            }
            for _, priv in ACL
        },
    }
    state["history"] = [
        revision("router", start + 60 * i, f"/system_general.php made changes {i}", state=state)
        for i in range(revisions)
    ]
    return state


def isc_serves(state, interface="lan", start="192.0.2.100", end="192.0.2.199", domain=""):
    """ISC's DHCP serving an interface with that range, running, as a saved revision."""
    state["isc"]["serves"][interface] = {"from": start, "to": end, "domain": domain}
    state["isc"]["running"] = True
    return save_revision(state, "/services_dhcp.php made changes")


def holds(state, privilege, user=KEY_USER):
    return user[1] in state["privileges"][privilege]["users"]


def fresh_state(**more):
    """A freshly installed router: no API key, root's password from the installer, a factory configuration, and no
    os-isc-dhcp, which 26.7's installer leaves out (the lab router's factory image, 2026-12-29)."""
    state = initial_state(**({"plugins": ()} | more))
    state["fresh"] = True
    state["history"] = [revision("OPNsense", time.time() - 60, "Factory configuration")]
    return state


def save_revision(state, description, marker=""):
    """A change made on the router: a new revision of its state, as any save in the web UI or the API makes one."""
    seconds = max(float(h["id"][7:-4]) for h in state["history"]) + 1
    state["history"].append(revision("router", seconds, description, marker, state=state))
    return state


def host_override(**given):
    """An Unbound host override as the model keeps it (OPNsense/Unbound/Unbound.xml), with its defaults."""
    host = {"enabled": "1", "hostname": "", "domain": "", "rr": "A", "mxprio": "", "mx": "", "ttl": "", "server": ""}
    host |= {"txtdata": "", "addptr": "1", "description": ""}
    return {"uuid": str(uuid.uuid4())} | host | {k: str(v) for k, v in given.items()}


def host_validations(host):
    """What addBase()/setBase() answer for an override the model refuses, or {}."""
    found = {}
    name = host.get("hostname", "")
    if name not in ("", "*") and not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", name, re.I):
        found["host.hostname"] = "A valid hostname must be specified."
    if not re.fullmatch(
        r"(?:(?:[a-z0-9]|[a-z0-9][a-z0-9\-]*[a-z0-9])\.)*(?:[a-z0-9]|[a-z0-9][a-z0-9\-]*[a-z0-9])",
        host.get("domain", ""),
        re.I,
    ):
        found["host.domain"] = "A valid domain must be specified."
    if host.get("rr") not in ("A", "AAAA", "MX", "TXT"):
        found["host.rr"] = "Option not in list."
    if host.get("rr") in ("A", "AAAA"):
        try:
            ipaddress.ip_address(host.get("server", ""))
        except ValueError:
            found["host.server"] = "The field IP address is required."
    return found


def alias(host, **given):
    """An alias of a host override as the model keeps it: its hostname and domain empty to take the override's."""
    entry = {"uuid": str(uuid.uuid4()), "enabled": "1", "host": host["uuid"], "hostname": "", "domain": ""}
    return entry | {"description": ""} | {k: str(v) for k, v in given.items()}


def unbound_names(state):
    """Each (hostname, domain) the saved overrides and their aliases answer for, as unbound.inc's
    unbound_add_host_entries writes them: enabled ones only, an alias taking its override's hostname or domain where it
    gives none."""
    unbound = state["unbound"]
    names = []
    for host in unbound["hosts"]:
        if host["enabled"] != "1":
            continue
        names.append((host["hostname"], host["domain"]))
        for entry in unbound["aliases"]:
            if entry["host"] == host["uuid"] and entry["enabled"] == "1":
                names.append((entry["hostname"] or host["hostname"], entry["domain"] or host["domain"]))
    return names


def unbound_starts(state):
    """Whether Unbound starts with the saved overrides, from what unbound.inc writes: a wildcard is a redirect zone,
    the router's own domain is a zone, and the router's own name is local data under its domain or the domain of a
    DHCP interface. Unbound stops at a zone declared twice and at local data inside a redirect zone, and while
    fail_starts says it fails."""
    unbound = state["unbound"]
    if unbound["fail_starts"] > 0:
        unbound["fail_starts"] -= 1
        return False
    names = unbound_names(state)
    zones = [domain for hostname, domain in names if hostname == "*"]
    inside = [domain for hostname, domain in names if hostname != "*"] + [state["domain"], *state["dhcp_domains"]]
    beneath = any(domain == zone or domain.endswith("." + zone) for domain in inside for zone in zones)
    return len(zones) == len(set(zones)) and state["domain"] not in zones and not beneath


def dnsmasq_host_problems(host, others):
    """Dnsmasq.php's checks of a host: a DHCP host (one with a MAC or client id) needs a name or an address, takes one
    IPv4 address, no wildcard name, and no address another DHCP host has."""
    problems = {}
    if host["hwaddr"] or host["client_id"]:
        addresses = [a for a in host["ip"].split(",") if a]
        taken = {a for other in others if other["hwaddr"] or other["client_id"] for a in other["ip"].split(",") if a}
        for address in addresses:
            if address in taken:
                problems["host.ip"] = f"'{address}' is already used in another DHCP host entry."
        if len([a for a in addresses if ":" not in a]) > 1:
            problems["host.ip"] = "For IPv4 dhcp reservations, only a single address is allowed."
        if not host["host"] and not addresses:
            text = "At least a hostname or IP address must be provided for DHCP reservations."
            problems |= {"host.host": text, "host.ip": text}
        if host["host"] == "*":
            problems["host.host"] = "Wildcard entries are not allowed for DHCP reservations."
    elif not host["host"] or not host["ip"]:
        text = "Both hostname and IP address are required for host overrides."
        problems |= {"host.host": text, "host.ip": text}
    return problems


def dnsmasq_range_problems(entry, others):
    """Dnsmasq.php's checks of a range that the role's could meet."""
    problems = {}
    if entry["domain"] and entry["domain_type"] == "interface" and not entry["interface"]:
        problems["range.domain_type"] = "A domain of type 'Interface' requires an interface to be selected."
    if not entry["end_addr"] and entry["mode"] != "static":
        problems["range.end_addr"] = "End address may only be left empty for static ipv4 ranges."
    return problems


def dnsmasq_leases(state):
    """What Dnsmasq leases the LAN's machines: a host entry's address at its MAC, else the next address of the pool."""
    dnsmasq = state["dnsmasq"]
    pool = next(iter(dnsmasq["ranges"]), None)
    taken = {h["ip"] for h in dnsmasq["hosts"] if h["ip"]}
    free = []
    if pool:
        first, last = ipaddress.IPv4Address(pool["start_addr"]), ipaddress.IPv4Address(pool["end_addr"])
        free = [
            str(ipaddress.IPv4Address(n))
            for n in range(int(first), int(last) + 1)
            if str(ipaddress.IPv4Address(n)) not in taken
        ]
    rows = []
    for mac in dnsmasq["clients"]:
        host = next((h for h in dnsmasq["hosts"] if mac in h["hwaddr"].split(",")), None)
        address = host["ip"] if host and host["ip"] else (free.pop(0) if free else "")
        if address:
            rows.append(
                {
                    "expire": int(time.time()) + 86400,
                    "hwaddr": mac,
                    "iaid": "",
                    "address": address,
                    "hostname": host["host"] if host else "*",
                    "client_id": "",
                    "if": "igc1",
                    "if_descr": "LAN",
                    "mac_info": "",
                    "lease_type": "ipv4",
                }
            )
    return rows


def apply_config(state, content):
    """A restored configuration replaces what the state keeps of one; the plugins installed stay, as pkg keeps them.
    Then the services start as the router's boot starts them (boot)."""
    parsed = parse_config(content)
    if parsed is None:
        return
    state["domain"], state["dhcp_domains"] = parsed["domain"], parsed["dhcp_domains"]
    state["configured"], state["kea"] = parsed["configured"], parsed["kea"]
    state["isc"]["serves"] = parsed["serves"]
    state["unbound"]["hosts"], state["unbound"]["dots"] = parsed["hosts"], parsed["dots"]
    state["dnsmasq"].update(parsed["dnsmasq"])
    state["snat"].update(parsed["snat"])
    boot(state)


def boot(state):
    """What the router's boot starts: ISC's DHCP where installed and enabled, once its dhcp hook has made the chroot;
    Dnsmasq when enabled and dhcpd leaves it the DHCP port; Unbound when its overrides let it; pf with the NAT saved
    and no state."""
    isc = state["isc"]
    isc["prepared"] = isc["prepared"] or "os-isc-dhcp" in state["plugins"]
    isc["running"] = "os-isc-dhcp" in state["plugins"] and bool(isc["serves"])
    dnsmasq = state["dnsmasq"]
    dnsmasq["running"] = dnsmasq["settings"]["enable"] == "1" and not (state["isc"]["running"] and dnsmasq["ranges"])
    start_unbound(state, unbound_starts(state))
    state["snat"]["loaded"] = snat_loaded(state)
    # A boot starts pf with no state.
    state["pf"] = {"states": [], "eim": {}}


def snat_loaded(state):
    """What pf loads of source NAT on a filter reload: the enabled rules in Hybrid or Manual mode, none otherwise
    (plugins.inc.d/pf.inc registers them only then)."""
    snat = state["snat"]
    rules = [dict(r) for r in snat["rules"] if r["enabled"] == "1"] if snat["mode"] in ("hybrid", "advanced") else []
    return {"mode": snat["mode"], "rules": rules}


def snat_rule(**given):
    """A source NAT rule as the model keeps it, with its defaults: one made on the router."""
    return {"uuid": str(uuid.uuid4())} | SNAT_RULE | {k: str(v) for k, v in given.items()}


def snat_csv(rules):
    """download_rules' export: a header naming @uuid and every field, a line for each rule, ';' between fields, a
    field quoted as PHP's fputcsv quotes one (holding a space, a ';' or a quote), the description among them."""

    def cell(value):
        value = str(value)
        return '"' + value.replace('"', '""') + '"' if any(c in value for c in ' ;"\t\r\n') else value

    lines = [";".join(["@uuid", *SNAT_RULE])]
    lines += [";".join(cell(v) for v in [r["uuid"], *(r[k] for k in SNAT_RULE)]) for r in rules]
    return "\n".join(lines) + "\n"


def pf_state(proto, direction, inside, outside, peer, nat=True, route="", iface="all", age="00:00:10", **more):
    """A state as Diagnostics' query_states lists it (scripts/filter/lib/states.py reading pfctl -vvs state), the lab
    router's shape: `inside` and `peer` as "address:port"; an outbound state translated from `inside` shows it under
    nat_addr and nat_port and the translated source, `outside`, under src_addr and src_port; floating (iface "all",
    the default State Type) unless bound to a device; `route` the "<gateway>@<device>" its rule routes it to."""
    address, port = inside.split(":")
    peer_address, peer_port = peer.split(":")
    row = {"label": secrets.token_hex(16), "descr": FORCE_GW if route else "Default allow LAN to any rule"}
    row |= {"nat_addr": None, "nat_port": None, "gateway": None, "iface": iface, "proto": proto, "ipproto": "ipv4"}
    row |= {"flags": [], "direction": direction, "dst_addr": peer_address, "dst_port": peer_port}
    if direction == "out" and nat:
        out_address, out_port = outside.split(":")
        row |= {"nat_addr": address, "nat_port": port, "src_addr": out_address, "src_port": out_port}
    else:
        row |= {"src_addr": address, "src_port": port}
    row |= {"state": "MULTIPLE:MULTIPLE" if proto == "udp" else "ESTABLISHED:ESTABLISHED", "age": age}
    row |= {"expires": "00:01:00", "pkts": [6, 6], "bytes": [192, 192]}
    row["id"] = f"{secrets.randbits(64):016x}/650cf747"
    if route:
        row["route-to"] = route
    return row | {"interface": iface} | more


def eim_rule(state, inside):
    """Whether pf runs an enabled source NAT rule with Endpoint Independent for `inside` ("address:port") on the WAN."""
    address, port = inside.split(":")
    return any(
        r["enabled"] == "1"
        and r["endpoint-independent"] == "1"
        and r["protocol"] == "UDP"
        and r["interface"] == "wan"
        and r["source_net"] == address
        and r["source_port"] == port
        for r in state["snat"]["loaded"]["rules"]
    )


def tailscaled(state, inside, peers):
    """What tailscaled's traffic to `peers` makes of pf's state table: for each peer without a state from `inside`, the
    LAN's inbound state, unless it is still there, and the WAN's outbound one, translated as pf runs the source NAT
    now: with the role's rule, the one outside port Endpoint Independent keeps for the source while a state holds it;
    otherwise a new port for each. A state already there keeps its mapping while traffic refreshes it."""
    pf = state["pf"]
    out = [s for s in pf["states"] if s["direction"] == "out" and f"{s['nat_addr']}:{s['nat_port']}" == inside]
    have = {f"{s['dst_addr']}:{s['dst_port']}" for s in out}
    lan = {
        f"{s['dst_addr']}:{s['dst_port']}"
        for s in pf["states"]
        if s["direction"] == "in" and f"{s['src_addr']}:{s['src_port']}" == inside
    }
    if pf["eim"].get(inside) not in {s["src_port"] for s in out}:
        pf["eim"].pop(inside, None)
    for peer in peers:
        if peer in have:
            continue
        port = str(20000 + secrets.randbelow(40000))
        if eim_rule(state, inside):
            port = pf["eim"].setdefault(inside, port)
        if peer not in lan:
            pf["states"].append(pf_state("udp", "in", inside, "", peer))
        route = f"{WAN_GATEWAY}@{DEVICES['wan']}"
        pf["states"].append(pf_state("udp", "out", inside, f"{WAN_ADDRESS}:{port}", peer, route=route))
    return state


def mapped(state, inside):
    """The outside ports pf's outbound UDP states from `inside` map to, one per state."""
    return [
        s["src_port"]
        for s in state["pf"]["states"]
        if s["proto"] == "udp" and s["direction"] == "out" and f"{s['nat_addr']}:{s['nat_port']}" == inside
    ]


def state_matches(row, phrase):
    """query_states' search (states.py's split_filter_clauses): an address, with ":port" or not, matches a state with
    that address and port among its source, destination, translated or gateway address; any other word must appear in
    the state's values."""
    for word in phrase.split():
        address, _, port = word.partition(":")
        try:
            network = ipaddress.ip_network(address)
        except ValueError:
            if word not in " ".join(str(v) for v in row.values() if v):
                return False
            continue
        if not any(
            row.get(field)
            and ipaddress.ip_address(row[field]) in network
            and (not port or port == row.get(f"{pre}_port"))
            for field, pre in (("src_addr", "src"), ("dst_addr", "dst"), ("nat_addr", "nat"), ("gateway", "gat"))
        ):
            return False
    return True


def snat_validations(rule):
    """What the model refuses of a rule, by field, in its words where the lab router said them."""
    out = {}
    if rule["interface"] not in INTERFACES:
        out["rule.interface"] = "Option [] not in list."
    for field in ("source_port", "destination_port", "target_port"):
        port = rule[field]
        ends = port.split(":") if port else []
        numbers = len(ends) <= 2 and all(e.isdigit() and 1 <= int(e) <= 65535 for e in ends)
        if port and not numbers:
            out[f"rule.{field}"] = "Please specify a valid portnumber, name, alias or range."
    for field in ("source_net", "destination_net"):
        try:
            if rule[field] != "any":
                ipaddress.ip_network(rule[field], strict=False)
        except ValueError:
            out[f"rule.{field}"] = "Please specify a valid network segment or IP address."
    if rule["protocol"] not in ("any", "TCP", "UDP", "TCP/UDP", "ICMP"):
        out["rule.protocol"] = "Option not in list."
    if rule["ipprotocol"] not in ("inet", "inet6"):
        out["rule.ipprotocol"] = "Option not in list."
    out |= {f"rule.{k}": "Value should be a boolean (0,1)." for k in SNAT_BOOLEANS if rule[k] not in ("0", "1")}
    return out


def start_unbound(state, started):
    """Unbound as an apply or a boot leaves it: serving the saved overrides and forwards, or stopped."""
    unbound = state["unbound"]
    unbound["running"] = [dict(h) for h in unbound["hosts"]] if started else None
    unbound["running_dots"] = [dict(d) for d in unbound["dots"]] if started else None


def running(state):
    """The newest history entry, which is the running configuration."""
    return max(state["history"], key=lambda h: float(h["id"][7:-4]))


def entry(name, version, installed, repository="OPNsense", configured=None):
    """A row of firmware/info's package or plugin list: every value a string, as the PHP builds it. A plugin is
    configured when system.firmware.plugins lists it, installed or not."""
    return {
        "name": name,
        "version": version,
        "comment": f"{name} package",
        "flatsize": "1.00 MiB",
        "locked": "N/A",
        "automatic": "N/A",
        "license": "BSD2CLAUSE",
        "repository": repository,
        "origin": f"opnsense/{name}",
        "provided": "1",
        "installed": "1" if installed else "0",
        "path": f"{repository}/opnsense/{name}",
        "configured": "1" if (installed if configured is None else configured) else "0",
    }


def firmware_info(state):
    packages = [entry(n, v, True) for n, v in state["packages"].items()]
    packages += [entry(n, v, True) for n, v in state["plugins"].items()]
    packages += [entry(n, v, False) for n, v in state["available"].items()]
    configured = state.get("configured", list(state["plugins"]))
    plugins = [entry(n, v, True, configured=n in configured) | {"tier": "2"} for n, v in state["plugins"].items()]
    plugins += [entry(n, v, False, configured=n in configured) | {"tier": "3"} for n, v in state["available"].items()]
    # A plugin the configuration lists that is neither installed nor offered: listed, not installed (infoAction).
    plugins += [
        entry(n, "1.0", False, configured=True) | {"tier": "2"}
        for n in configured
        if n not in state["plugins"] and n not in state["available"]
    ]
    return {
        "product_id": "opnsense",
        "product_version": state["version"],
        "package": sorted(packages, key=lambda p: p["name"]),
        "plugin": plugins,
        "changelog": [{"series": state["series"], "version": state["version"], "date": "2026-10-31"}],
        "product": {
            "product_abi": state["series"],
            "product_arch": "amd64",
            "product_name": "OPNsense",
            "product_nickname": "Sensible Shrike",
            "product_series": state["series"],
            "product_version": state["version"],
            "product_latest": router_status(state)["latest"] or state["version"],
            # The real record names its mirror; the role must never return it.
            "product_mirror": "https://pkg.opnsense.org/${ABI}",
            # The last update check's answer (/tmp/pkg_upgrade.json), None until the router checks after a boot.
            "product_check": router_status(state)["product_check"],
        },
    }


# What just status reads of the router that the role's stages never do (opnsense_status): its uptime, load, memory and
# file systems, its clock and zone, and its last update check. A test sets state["status"] to change any of them.
STATUS = {
    "uptime": 12 * 86400 + 3723,
    "loadavg": "0.21, 0.18, 0.12",
    "memory": {"total": 8 * 2**30, "used": 2 * 2**30},
    # disk_info.py's devices: the file systems df lists, the boot one and a device file system it leaves out.
    "devices": [
        {"device": "zroot/ROOT/default", "type": "zfs", "mountpoint": "/", "used": 3 * 2**30, "available": 97 * 2**30},
        {"device": "tmpfs", "type": "tmpfs", "mountpoint": "/tmp", "used": 2**20, "available": 2**30},
        {"device": "efiboot", "type": "msdosfs", "mountpoint": "/boot/efi", "used": 2**20, "available": 2**28},
        {"device": "devfs", "type": "devfs", "mountpoint": "/dev", "used": 1024, "available": 0},
    ],
    # Seconds east of GMT the router's zone is, and how far its clock runs ahead of the real time.
    "offset": 3600,
    "zone": "CET",
    "clock_ahead": 0,
    "product_check": None,
    "latest": "",
}


def router_status(state):
    return STATUS | (state.get("status") or {})


def router_time(state, seconds):
    """PHP's date("D M j G:i:s T Y") in the router's zone."""
    status = router_status(state)
    when = datetime.fromtimestamp(seconds + status["offset"], UTC)
    return f"{when:%a %b} {when.day} {when.hour}:{when:%M:%S} {status['zone']} {when.year}"


def date_command(state, seconds):
    """FreeBSD's date(1) in the router's zone ("%a %b %e %H:%M:%S %Z %Y"), as check.sh stamps a check."""
    status = router_status(state)
    when = datetime.fromtimestamp(seconds + status["offset"], UTC)
    return f"{when:%a %b} {when.day:2d} {when:%H:%M:%S} {status['zone']} {when.year}"


def uptime_text(seconds):
    """SystemController::formatUptime."""
    days, rest = divmod(int(seconds), 86400)
    clock = f"{rest // 3600:02d}:{rest % 3600 // 60:02d}:{rest % 60:02d}"
    return f"{days} {'days' if days > 1 else 'day'}, {clock}" if days else clock


def update_check(state, last_check, packages=(), sets=(), connection="ok", major=""):
    """A last update check as check.sh writes it, `last_check` seconds since the epoch, as date(1) prints it in the
    router's zone: each of `packages` an upgrade, each of `sets` a set upgrade."""
    return {
        "api_version": "2",
        "connection": connection,
        "downgrade_packages": [],
        "download_size": "",
        "last_check": date_command(state, last_check),
        "needs_reboot": "0",
        "new_packages": [],
        "os_version": "FreeBSD 14.3-RELEASE-p7",
        "product_id": "opnsense",
        "product_target": "opnsense",
        "product_version": state["version"],
        "product_abi": state["series"],
        "reinstall_packages": [],
        "remove_packages": [],
        "repository": "OPNsense",
        "upgrade_major_message": "",
        "upgrade_major_version": major,
        "upgrade_needs_reboot": "1" if sets else "0",
        "upgrade_packages": [
            {"name": name, "current_version": "1.0", "new_version": "1.1", "repository": "OPNsense"}
            for name in packages
        ],
        "upgrade_sets": [
            {"name": name, "current_version": "26.7", "new_version": "26.7.1", "repository": "OPNsense"}
            for name in sets
        ],
    }


def system_answer(state, path):
    """Diagnostics/Api/SystemController's dashboard reads, None for another path."""
    status = router_status(state)
    now = time.time() + status["clock_ahead"]
    if path == "/api/diagnostics/system/system_time":
        return {
            "uptime": uptime_text(status["uptime"]),
            "datetime": router_time(state, now),
            "boottime": router_time(state, now - status["uptime"]),
            "bootid": "4a5e1e4b-0000-4000-8000-000000000001",
            "config": router_time(state, float(running(state)["time"])),
            "loadavg": status["loadavg"],
        }
    if path == "/api/diagnostics/system/system_resources":
        memory = status["memory"]
        return {
            "memory": {
                "total": str(memory["total"]),
                "total_frmt": str(memory["total"] // 2**20),
                "used": memory["used"],
                "used_frmt": str(memory["used"] // 2**20),
            }
        }
    if path == "/api/diagnostics/system/system_disk":
        return {
            "devices": [
                {
                    "device": d["device"],
                    "type": d["type"],
                    "used_bytes": d["used"],
                    "available_bytes": d["available"],
                    "total_bytes": d["used"] + d["available"],
                    "used_pct": round(100 * d["used"] / ((d["used"] + d["available"]) or 1)),
                    "mountpoint": d["mountpoint"],
                }
                for d in status["devices"]
                if d["type"] in ("cd9660", "msdosfs", "tmpfs", "ufs", "zfs")
            ]
        }
    return None


def backups(state):
    """BackupController::backupsAction: every history entry, newest first, without its file."""
    items = []
    for h in sorted(state["history"], key=lambda h: float(h["id"][7:-4]), reverse=True):
        when = datetime.fromtimestamp(float(h["time"]), UTC).isoformat()
        items.append(
            {
                "time": h["time"],
                "time_iso": when,
                "description": h["description"],
                "username": h["username"],
                "filesize": len(h["content"]),
                "id": h["id"],
            }
        )
    return {"items": items}


def openssl_decrypt(text, password):
    """What Base::decrypt() does: the base64 body after the headers, through openssl enc -d with the headers' own
    cipher, hash and iterations. None when openssl refuses it."""
    head, body, started = {}, [], False
    for line in text.splitlines():
        if line.startswith("---- BEGIN config.xml") or line.startswith("---- END config.xml"):
            continue
        if not started and ":" in line:
            name, _, value = line.partition(":")
            head[name.strip().lower()] = value.strip()
            continue
        started = True
        body.append(line.strip())
    with tempfile.TemporaryDirectory() as work:
        sealed, opened = Path(work, "enc"), Path(work, "dec")
        sealed.write_bytes(base64.b64decode("".join(body)))
        command = ["openssl", "enc", "-d", f"-{head.get('cipher', '').lower()}", "-md", head.get("hash", "").lower()]
        command += [
            "-pbkdf2",
            "-iter",
            head.get("pbkdf2", "0"),
            "-in",
            sealed,
            "-out",
            opened,
            "-pass",
            "env:FAKE_OPNSENSE_PASSWORD",
        ]
        # The password reaches openssl through its environment, never a file.
        environment = os.environ | {"FAKE_OPNSENSE_PASSWORD": password}
        if subprocess.run(command, capture_output=True, env=environment).returncode:
            return None
        return opened.read_text()


# The pages, as the PHP renders the parts the role reads: the CSRF input the output handler adds to each POST form,
# the login form, and the alert boxes of print_input_errors() and print_info_box().
def csrf_input(session):
    return f'<input type="hidden" name="{session["key"]}" value="{session["token"]}" autocomplete="new-password" />'


def login_page(session, error=""):
    alert = f'<div class="alert alert-danger" role="alert">{html.escape(error)}</div>' if error else ""
    return (
        f'<html><head></head><body class="page-login">{alert}<form method="post">{csrf_input(session)}'
        '<input id="usernamefld" type="text" name="usernamefld" /><input id="passwordfld" type="password" '
        'name="passwordfld" /><button type="submit" name="login" value="1">Login</button></form></body></html>'
    )


def backup_page(session, info=(), errors=()):
    boxes = ""
    if errors:
        items = "".join(f"<li>{html.escape(e)}</li>" for e in errors)
        boxes += (
            '<div class="col-xs-12"><div class="alert alert-danger" role="alert">\n<button type="button" '
            'class="close" data-dismiss="alert"><span aria-hidden="true">&times;</span><span class="sr-only">'
            "Close</span></button>\n<p>The following input errors were detected:</p>\n<ul>"
            f"{items}</ul></div></div>"
        )
    for line in info:
        boxes += (
            '<div class="col-xs-12">\n  <div class="alert alert-info" role="alert" style="min-height: 65px;">\n    \n'
            f'    <div style="margin-top: 8px;">{line}</div>\n  </div>\n</div>\n'
        )
    return (
        f"<html><head></head><body>{boxes}"
        f'<form method="post" enctype="multipart/form-data">{csrf_input(session)}<input name="conffile" type="file" />'
        '<input name="restore" type="submit" value="Restore configuration" /></form></body></html>'
    )


def handler(state_path, call_log, sessions, address):
    expected = "Basic " + base64.b64encode(f"{API_KEY}:{API_SECRET}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        clock_ahead = 0

        def load(self):
            return json.loads(Path(state_path).read_text())

        def save(self, state):
            Path(state_path).write_text(json.dumps(state, indent=1))

        def log(self, **record):
            with LOCK, Path(call_log).open("a") as log:
                log.write(json.dumps({"address": address, "method": self.command, "path": self.path} | record) + "\n")

        def send(self, status, body, content_type="application/json", headers=()):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def answers(self, state):
            """Whether this address answers now: the router's own unless it is fresh or rebooting, the bootstrap
            address only while it is fresh."""
            if address == "bootstrap":
                return state["fresh"]
            return not state["fresh"] and time.time() >= state["down_until"]

        def session(self):
            cookie = self.headers.get("Cookie") or ""
            sid = dict(p.strip().split("=", 1) for p in cookie.split(";") if "=" in p).get("PHPSESSID")
            if sid not in sessions:
                sid = secrets.token_hex(8)
                sessions[sid] = {"key": secrets.token_urlsafe(12), "token": secrets.token_urlsafe(12), "user": None}
            return sid, sessions[sid]

        def serve(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            with LOCK:
                state = self.load()
            if state["dropping"] or not self.answers(state):
                # As an address nothing answers on: the connection closes before any answer.
                self.close_connection = True
                self.log(credentials=False, dropped=True)
                return
            if self.path.startswith("/api/"):
                self.api(state, body)
            elif self.path == PAGE:
                self.web(state, body)
            else:
                self.log(credentials=False)
                self.send(404, "<html>Not found</html>", "text/html")
            if state["drop_after"] and self.path.startswith(state["drop_after"]):
                with LOCK:
                    after = self.load()
                    after["dropping"] = True
                    self.save(after)

        def api(self, state, body=b""):
            """ApiControllerBase's authentication: the key pair, or a logged-in web session, whose POSTs must carry
            its CSRF token as X-CSRFToken. The key's user reaches only what its privileges name; root reaches all."""
            authorization = self.headers.get("Authorization")
            cookie = self.headers.get("Cookie") or ""
            sid = dict(p.strip().split("=", 1) for p in cookie.split(";") if "=" in p).get("PHPSESSID")
            session = sessions.get(sid) if authorization is None else None
            root = authorization is None and bool(session and session["user"])
            bad_token = root and self.command != "GET" and self.headers.get("X-CSRFToken") != session["token"]
            self.log(credentials=authorization is not None or root, **({"csrf": False} if bad_token else {}))
            forbidden = json.dumps({"status": 403, "message": "Forbidden"})
            # The Date header of the answer, by the router's own clock (date_time_string).
            self.clock_ahead = router_status(state)["clock_ahead"]
            if state["fresh"] or (authorization != expected and not root):
                self.send(401, json.dumps({"status": 401, "message": "Authentication Failed"}))
                return
            if bad_token:
                self.send(403, forbidden)
                return
            if not root:
                privilege = next((priv for start, priv in ACL if self.path.startswith(start)), None)
                if privilege is None or not holds(state, privilege):
                    self.send(403, forbidden)
                    return
                if state["unbound"]["readonly"] and self.command == "POST" and "/service/" not in self.path:
                    # Config::save() refuses for a user with user-config-readonly, which 26.7 enforces on the API.
                    denied = "User homeserver denied for write access (user-config-readonly set)"
                    self.send(500, json.dumps({"errorMessage": denied, "errorTitle": "General access"}))
                    return
            if self.path.startswith(FIRMWARE):
                self.firmware(state)
            elif self.command == "GET" and self.path == "/api/core/firmware/info":
                self.send(200, json.dumps(firmware_info(state)))
            elif self.command == "GET" and self.path == "/api/core/backup/backups/this":
                self.send(200, json.dumps(backups(state)))
            elif self.command == "GET" and self.path.startswith("/api/core/backup/download/this/"):
                wanted = self.path.rsplit("/", 1)[-1]
                found = next((h for h in state["history"] if h["id"] == wanted), None)
                # downloadAction sends nothing for a backup it does not have.
                self.send(200, found["content"] if found else b"", "application/octet-stream")
            elif self.path.startswith("/api/unbound/"):
                self.unbound(state, body)
            elif self.path.startswith("/api/dnsmasq/"):
                self.dnsmasq(state, body)
            elif self.path.startswith(ISC) and "os-isc-dhcp" in state["plugins"]:
                self.isc(state)
            elif self.path.startswith("/api/auth/"):
                self.auth(state, body)
            elif self.path.startswith(SNAT):
                self.source_nat(state, body)
            elif self.path.startswith(STATES):
                self.states(state, body)
            elif self.command == "POST" and self.path == "/api/core/system/reboot":
                # rebootAction answers, then configd reboots the router, which boots as a restore's reboot does.
                state["reboots"] += 1
                if not state["ignore_reboot"]:
                    boot(state)
                    state["down_until"] = time.time() + state["reboot_seconds"]
                self.done(state, {"status": "ok"})
            elif self.command == "GET" and system_answer(state, self.path) is not None:
                self.send(200, json.dumps(system_answer(state, self.path)))
            else:
                self.not_found()

        def date_time_string(self, timestamp=None):
            """The Date header every answer carries, by the router's clock, which may run ahead."""
            return super().date_time_string((time.time() if timestamp is None else timestamp) + self.clock_ahead)

        def not_found(self):
            self.send(404, json.dumps({"errorMessage": "Endpoint not found", "errorTitle": "Error"}))

        def done(self, state, answer):
            with LOCK:
                self.save(state)
            self.send(200, json.dumps(answer))

        def firmware(self, state):
            """FirmwareController: info, the probe's running, and the jobs remove and syncPlugins, which configd
            starts in the background under flock -n (launcher.sh), so the answer comes first; upgradestatus reads
            their log, which starts ***GOT REQUEST TO <job>*** and ends ***DONE*** whether pkg worked or not."""
            jobs = state["firmware"]
            path = self.path.split("?", 1)[0]
            if self.command == "GET" and path == FIRMWARE + "info":
                self.send(200, json.dumps(firmware_info(state)))
            elif self.command == "GET" and path == FIRMWARE + "running":
                self.send(200, json.dumps({"status": "busy" if jobs["job"] else "ready"}))
            elif self.command == "POST" and (path.startswith(FIRMWARE + "remove/") or path == FIRMWARE + "syncPlugins"):
                if not jobs["locked"]:
                    request = "SYNC" if path.endswith("syncPlugins") else "REMOVE"
                    jobs["job"] = {"request": request, "package": path.rsplit("/", 1)[-1], "polls": 1}
                    jobs["log"] = f"***GOT REQUEST TO {request}***\n"
                self.done(state, {"status": "ok", "msg_uuid": str(uuid.uuid4())})
            elif self.command == "GET" and path == FIRMWARE + "upgradestatus":
                job = jobs["job"]
                if job and job["polls"] > 0:
                    job["polls"] -= 1
                    jobs["log"] += "Updating OPNsense repository catalogue...\n"
                elif job:
                    self.finish(state, job)
                    jobs["job"] = None
                    jobs["log"] += "***DONE***\n"
                log = jobs["log"]
                status = "error" if not log else "done" if "***DONE***" in log else "running"
                self.done(state, {"status": status, "log": log})
            else:
                self.not_found()

        def finish(self, state, job):
            """What a job's pkg commands leave: remove.sh's pkg remove and register.php remove, which drops the
            plugin from system.firmware.plugins; sync.sh's install of every listed plugin not installed."""
            if state["firmware"]["fail"] == job["request"]:
                state["firmware"]["log"] += "pkg: an error occurred\n"
                return
            if job["request"] == "REMOVE":
                state["plugins"].pop(job["package"], None)
                state["configured"] = [p for p in state["configured"] if p != job["package"]]
                save_revision(state, f"Plugin {job['package']} removed")
            else:
                for name in state["configured"]:
                    state["plugins"].setdefault(name, "1.0")

        def unbound(self, state, body):
            """Unbound's host overrides and its apply, as 26.7's SettingsController and ServiceController answer."""
            unbound = state["unbound"]
            path = self.path.split("?", 1)[0]
            if "_forward" in path:
                self.forwards(state, path, body)
                return
            if path == UNBOUND + "search_host_override":
                # searchHostOverrideAction: each override's aliases under its _children, as copies of the override
                # with the alias's uuid, enabled, hostname, domain and description.
                rows = []
                for h in unbound["hosts"]:
                    row = h | {"%rr": {"A": "A (IPv4 address)"}.get(h["rr"], h["rr"]), "isAlias": False}
                    children = [
                        row
                        | {k: a[k] for k in ("uuid", "enabled", "hostname", "domain", "description")}
                        | {"isAlias": True}
                        for a in unbound["aliases"]
                        if a["host"] == h["uuid"]
                    ]
                    rows.append(row | ({"_children": children} if children else {}))
                self.send(200, json.dumps({"rows": rows, "rowCount": len(rows), "total": len(rows), "current": 1}))
                return
            if path == "/api/unbound/service/status":
                status = "running" if unbound["running"] is not None else "stopped"
                self.send(200, json.dumps({"status": status, "widget": {}}))
                return
            if self.command != "POST":
                self.not_found()
                return
            given = json.loads(body or b"{}").get("host") or {}
            target = path.rsplit("/", 1)[-1]
            found = next((h for h in unbound["hosts"] if h["uuid"] == target), None)
            if path == UNBOUND + "add_host_override":
                host = host_override(**{k: v for k, v in given.items() if k in HOST_FIELDS})
                answer = {"result": "failed", "validations": host_validations(host)}
                if not answer["validations"]:
                    unbound["hosts"].append(host)
                    save_revision(state, "/api/unbound/settings/add_host_override made changes")
                    answer = {"result": "saved", "uuid": host["uuid"]}
            elif path.startswith(UNBOUND + "set_host_override/") and found:
                host = found | {k: str(v) for k, v in given.items() if k in HOST_FIELDS}
                answer = {"result": "failed", "validations": host_validations(host)}
                if not answer["validations"]:
                    found.update(host)
                    save_revision(state, "/api/unbound/settings/set_host_override made changes")
                    answer = {"result": "saved"}
            elif path.startswith(UNBOUND + "del_host_override/"):
                # delHostOverrideAction deletes the aliases bound to the override with it.
                answer = {"result": "not found"}
                if found:
                    unbound["aliases"] = [a for a in unbound["aliases"] if a["host"] != found["uuid"]]
                    unbound["hosts"].remove(found)
                    save_revision(state, "/api/unbound/settings/del_host_override made changes")
                    answer = {"result": "deleted"}
            elif path == "/api/unbound/service/reconfigure":
                # Stop, then start: what runs after is the saved overrides, or nothing when Unbound refused them. The
                # answer is ok either way: unbound.inc starts Unbound in the background, and pluginctl -c exits 0.
                unbound["applies"] += 1
                start_unbound(state, unbound_starts(state))
                answer = {"status": "ok"}
            elif path == "/api/unbound/service/stop":
                start_unbound(state, False)
                answer = {"response": ""}
            else:
                answer = {"result": "failed"}
            self.done(state, answer)

        def forwards(self, state, path, body):
            """Unbound's query forwards: its "dots" of type forward. searchForwardAction lists those alone, and the add
            and set actions force the type (SettingsController); the model wants a domain and a server address."""
            dots = state["unbound"]["dots"]
            target = path.rsplit("/", 1)[-1]
            found = next((d for d in dots if d["uuid"] == target), None)
            given = {k: str(v) for k, v in (json.loads(body or b"{}").get("dot") or {}).items() if k in DOT}
            if self.command == "GET" and path == UNBOUND + "search_forward":
                rows = [d for d in dots if d["type"] == "forward"]
                self.send(200, json.dumps({"rows": rows, "rowCount": len(rows), "total": len(rows), "current": 1}))
                return
            if self.command == "GET" and path.startswith(UNBOUND + "get_forward/"):
                # getForwardAction: one forward, every field, or an empty list for an unknown uuid.
                self.send(200, json.dumps({"dot": {k: v for k, v in found.items() if k != "uuid"}} if found else []))
                return
            if self.command != "POST":
                self.not_found()
                return
            if path == UNBOUND + "add_forward" or (path.startswith(UNBOUND + "set_forward/") and found):
                dot = (found or {"uuid": str(uuid.uuid4())} | DOT) | given | {"type": "forward"}
                problems = {}
                if not re.fullmatch(
                    r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]*[a-z0-9])?", dot["domain"], re.I
                ):
                    problems["dot.domain"] = "A valid domain must be specified."
                try:
                    ipaddress.ip_address(dot["server"])
                except ValueError:
                    problems["dot.server"] = "A valid IP address must be specified."
                if dot["port"] and not dot["port"].isdigit():
                    problems["dot.port"] = "Please specify a valid port number."
                if dot["domain"] == state["unbound"]["refuse_forward"]:
                    problems["dot.domain"] = "A forward the test refuses."
                if problems:
                    self.done(state, {"result": "failed", "validations": problems})
                    return
                if found:
                    found.update(dot)
                else:
                    dots.append(dot)
                save_revision(state, f"{path} made changes")
                self.done(state, {"result": "saved"} | ({} if found else {"uuid": dot["uuid"]}))
            elif path.startswith(UNBOUND + "del_forward/"):
                if found:
                    dots.remove(found)
                    save_revision(state, f"{path} made changes")
                self.done(state, {"result": "deleted" if found else "not found"})
            else:
                self.done(state, {"result": "failed"})

        def dnsmasq(self, state, body):
            """Dnsmasq's settings, hosts, ranges, service and leases, as 26.7's controllers answer and Dnsmasq.php
            validates: an address in two DHCP hosts, a DHCP host with neither name nor address, a range whose domain
            type is interface without one, and port 53 while Unbound holds it."""
            dnsmasq = state["dnsmasq"]
            path = self.path.split("?", 1)[0]
            settings = dnsmasq["settings"]
            if self.command == "GET" and path == DNSMASQ + "get":
                shown = {k: v for k, v in settings.items() if k not in ("dhcp", "interface")}
                chosen = settings["interface"].split(",")
                shown["interface"] = {k: {"value": v, "selected": int(k in chosen)} for k, v in INTERFACES.items()}
                shown["dhcp"] = settings["dhcp"] | {"%domain": state["domain"]}
                self.send(200, json.dumps({"dnsmasq": shown}))
                return
            kinds = {"host": ("hosts", DNSMASQ_HOST), "range": ("ranges", DNSMASQ_RANGE)}
            for kind, (where, _) in kinds.items():
                if self.command == "GET" and path == DNSMASQ + f"search_{kind}":
                    rows = dnsmasq[where]
                    self.send(200, json.dumps({"rows": rows, "rowCount": len(rows), "total": len(rows), "current": 1}))
                    return
                if self.command == "GET" and path.startswith(DNSMASQ + f"get_{kind}/"):
                    # get<Kind>Action: one object, every field, or an empty list for an unknown uuid.
                    found = next((r for r in dnsmasq[where] if r["uuid"] == path.rsplit("/", 1)[-1]), None)
                    self.send(200, json.dumps({kind: {k: v for k, v in found.items() if k != "uuid"}} if found else []))
                    return
            if self.command == "GET" and path == "/api/dnsmasq/service/status":
                # statusAction asks rc.d first: a dnsmasq that runs is running whatever its enable says.
                status = "running" if dnsmasq["running"] else "stopped" if settings["enable"] == "1" else "disabled"
                self.send(200, json.dumps({"status": status, "widget": {}}))
                return
            if self.command == "GET" and path == "/api/dnsmasq/leases/search":
                rows = dnsmasq_leases(state) if dnsmasq["running"] else []
                self.send(200, json.dumps({"rows": rows, "rowCount": len(rows), "total": len(rows), "current": 1}))
                return
            if self.command != "POST":
                self.not_found()
                return
            given = json.loads(body or b"{}")
            if path == DNSMASQ + "set":
                changed = given.get("dnsmasq") or {}
                after = settings | {k: str(v) for k, v in changed.items() if k in DNSMASQ_GENERAL}
                after["dhcp"] = settings["dhcp"] | {
                    k: str(v) for k, v in (changed.get("dhcp") or {}).items() if k in DNSMASQ_DHCP
                }
                if after["enable"] == "1" and after["port"] in ("", "53"):
                    self.done(
                        state,
                        {
                            "result": "failed",
                            "validations": {"dnsmasq.port": "Unbound is currently using this port."},
                        },
                    )
                    return
                dnsmasq["settings"] = after
                save_revision(state, "/api/dnsmasq/settings/set made changes")
                self.done(state, {"result": "saved"})
                return
            if path == "/api/dnsmasq/service/stop":
                # stopAction runs rc.d's stop whatever the enable says.
                dnsmasq["running"] = False
                self.done(state, {"response": ""})
                return
            if path == "/api/dnsmasq/service/reconfigure":
                # Stop, then start when enabled: dnsmasq does not start while dhcpd holds the DHCP port, nor while
                # fail_starts says so. The answer is ok either way (pluginctl -s exits 0).
                dnsmasq["applies"] += 1
                dnsmasq["running"] = False
                if settings["enable"] == "1":
                    if dnsmasq["fail_starts"] > 0:
                        dnsmasq["fail_starts"] -= 1
                    elif not (state["isc"]["running"] and dnsmasq["ranges"]):
                        dnsmasq["running"] = True
                self.done(state, {"status": "ok"})
                return
            for kind, (where, fields) in kinds.items():
                rows = dnsmasq[where]
                target = path.rsplit("/", 1)[-1]
                found = next((r for r in rows if r["uuid"] == target), None)
                if path == DNSMASQ + f"add_{kind}" or (path.startswith(DNSMASQ + f"set_{kind}/") and found):
                    values = {
                        k: ",".join(v) if isinstance(v, list) else str(v) for k, v in (given.get(kind) or {}).items()
                    }
                    item = (found or {"uuid": str(uuid.uuid4())} | fields) | {
                        k: v for k, v in values.items() if k in fields
                    }
                    others = [r for r in rows if r["uuid"] != item["uuid"]]
                    problems = (dnsmasq_host_problems if kind == "host" else dnsmasq_range_problems)(item, others)
                    if problems:
                        self.done(state, {"result": "failed", "validations": problems})
                        return
                    if found:
                        found.update(item)
                    else:
                        rows.append(item)
                    save_revision(state, f"{path} made changes")
                    self.done(state, {"result": "saved"} | ({} if found else {"uuid": item["uuid"]}))
                    return
                if path.startswith(DNSMASQ + f"del_{kind}/"):
                    if found:
                        rows.remove(found)
                        save_revision(state, f"{path} made changes")
                    self.done(state, {"result": "deleted" if found else "not found"})
                    return
            self.done(state, {"result": "failed"})

        def source_nat(self, state, body):
            """Source NAT as 26.7's SourceNatController answered on the lab router: the mode (get, set), the rules'
            export in every mode, add_rule, set_rule (which merges what it is given), toggle_rule and the filter's
            reload (apply, a POST; a GET answers status error). No savepoint or rollback: 404, as there. The state's
            snat `ignores` names fields the model does not know, which a write then leaves out, as a release without
            them would."""
            snat = state["snat"]
            ignored = snat.get("ignores") or []
            path = self.path.split("?", 1)[0]
            if self.command == "GET" and path == SNAT + "get":
                options = {k: {"selected": int(k == snat["mode"]), "value": v} for k, v in SNAT_MODES.items()}
                self.send(200, json.dumps({"filter": {"general": {"snat_mode": options}}}))
                return
            if self.command == "GET" and path == SNAT + "download_rules":
                self.send(200, snat_csv(snat["rules"]), "text/csv;charset=UTF-8")
                return
            parts = path[len(SNAT) :].split("/")
            if parts[0] not in ("set", "add_rule", "set_rule", "toggle_rule", "apply"):
                self.not_found()
                return
            if self.command != "POST":
                self.send(200, json.dumps({"status": "error"} if parts[0] == "apply" else {"result": "failed"}))
                return
            given = json.loads(body or b"{}")
            found = next((r for r in snat["rules"] if len(parts) > 1 and r["uuid"] == parts[1]), None)
            if parts[0] == "apply":
                snat["applies"] += 1
                snat["loaded"] = snat_loaded(state)
                answer = {"status": "OK\n\n"}
            elif parts[0] == "set":
                mode = ((given.get("filter") or {}).get("general") or {}).get("snat_mode")
                answer = {"result": "failed", "validations": {"filter.general.snat_mode": "Option not in list."}}
                if mode in SNAT_MODES:
                    snat["mode"] = mode
                    save_revision(state, "/api/firewall/source_nat/set made changes")
                    answer = {"result": "saved"}
            elif parts[0] == "add_rule":
                known = {k: v for k, v in (given.get("rule") or {}).items() if k in SNAT_RULE and k not in ignored}
                rule = snat_rule(**known)
                answer = {"result": "failed", "validations": snat_validations(rule)}
                if not answer["validations"]:
                    snat["rules"].append(rule)
                    save_revision(state, "/api/firewall/source_nat/add_rule made changes")
                    answer = {"result": "saved", "uuid": rule["uuid"]}
            elif parts[0] == "set_rule" and found:
                rule = found | {
                    k: str(v) for k, v in (given.get("rule") or {}).items() if k in SNAT_RULE and k not in ignored
                }
                answer = {"result": "failed", "validations": snat_validations(rule)}
                if not answer["validations"]:
                    found.update(rule)
                    save_revision(state, "/api/firewall/source_nat/set_rule made changes")
                    answer = {"result": "saved"}
            elif parts[0] == "toggle_rule" and found:
                # toggleBase: an explicit 0 or 1 sets it, nothing flips it; saved only when it changes.
                wanted = parts[2] if len(parts) > 2 else ("0" if found["enabled"] == "1" else "1")
                answer = {"changed": found["enabled"] != wanted, "result": "Enabled" if wanted == "1" else "Disabled"}
                if answer["changed"]:
                    found["enabled"] = wanted
                    save_revision(state, "/api/firewall/source_nat/toggle_rule made changes")
            else:
                answer = {"result": "failed"}
            self.done(state, answer)

        def states(self, state, body):
            """Diagnostics' FirewallController as the lab router answered: query_states, a POST taking searchPhrase,
            rowCount and current, which a GET answers with no states; del_state/<id>/<creatorid>, a POST answered with
            what pfctl -k id says, "killed 0 states" for one already gone."""
            path = self.path.split("?", 1)[0][len(STATES) :]
            pf = state["pf"]
            if path == "query_states":
                if self.command != "POST":
                    self.send(200, json.dumps({"rows": [], "rowCount": 0, "total": 0, "current": 0}))
                    return
                given = json.loads(body or b"{}")
                count, current = int(given.get("rowCount") or 9999), int(given.get("current") or 1)
                found = [s for s in pf["states"] if state_matches(s, str(given.get("searchPhrase") or ""))]
                rows = found[(current - 1) * count :][:count]
                self.send(
                    200, json.dumps({"rows": rows, "rowCount": len(rows), "total": len(found), "current": current})
                )
                return
            if path.startswith("del_state/"):
                if self.command != "POST":
                    self.send(200, json.dumps({"result": ""}))
                    return
                wanted = path[len("del_state/") :]
                kept = [s for s in pf["states"] if s["id"] != wanted]
                killed = len(pf["states"]) - len(kept)
                pf["states"] = kept
                self.done(state, {"result": f"killed {killed} states\n\n\n"})
                return
            self.not_found()

        def isc(self, state):
            """os-isc-dhcp's ServiceController and LeasesController: reached only by root's session (its ACL.xml
            names no privilege the key holds), and gone once the plugin is removed. serviceEnabled reads whether
            any interface is enabled, so start and reconfigure run dhcpd only then."""
            isc = state["isc"]
            path = self.path.split("?", 1)[0]
            if self.command == "GET" and path == ISC + "service/status":
                status = "running" if isc["running"] else "stopped" if isc["serves"] else "disabled"
                self.send(200, json.dumps({"status": status, "widget": {}}))
            elif self.command == "GET" and path == ISC + "leases/searchLease":
                rows = isc["leases"]
                self.send(200, json.dumps({"rows": rows, "rowCount": len(rows), "total": len(rows), "current": 1}))
            elif self.command == "POST" and path == ISC + "service/stop":
                isc["running"] = isc["running"] and isc["fail_stop"]
                self.done(state, {"response": "OK"})
            elif self.command == "POST" and path in (ISC + "service/start", ISC + "service/reconfigure"):
                # dhcpd_dhcp4_configure() writes its configuration into the chroot without making it: with none,
                # dhcpd exits at once ("Can't open /etc/dhcpd.conf").
                isc["running"] = bool(isc["serves"]) and isc["prepared"]
                self.done(state, {"status": "ok"} if path.endswith("reconfigure") else {"response": "OK"})
            else:
                self.not_found()

        def auth(self, state, body):
            """The auth module, root's alone: the API keys (UserController::searchApiKeyAction) and the privileges
            (PrivController), whose set_item replaces a privilege's holders with the uuids and group ids given."""
            path = self.path.split("?", 1)[0]
            users = dict([KEY_USER[::-1], OTHER_USER[::-1]])
            if self.command == "GET" and path == "/api/auth/user/search_api_key":
                rows = [
                    {"username": KEY_USER[0], "key": API_KEY, "id": "1", "created": "2026-11-09", "descr": "the role"},
                    {
                        "username": OTHER_USER[0],
                        "key": "another-users-key",
                        "id": "2",
                        "created": "2026-11-09",
                        "descr": "",
                    },
                ]
                self.send(200, json.dumps({"rows": rows, "rowCount": len(rows), "total": len(rows), "current": 1}))
                return
            privilege = path.rsplit("/", 1)[-1]
            if privilege not in state["privileges"]:
                self.not_found()
                return
            held = state["privileges"][privilege]
            if self.command == "GET" and path.startswith("/api/auth/priv/get_item/"):
                shown = {
                    "users": {u: {"value": n, "selected": int(u in held["users"])} for u, n in users.items()},
                    "groups": {ADMINS[1]: {"value": ADMINS[0], "selected": int(ADMINS[1] in held["groups"])}},
                }
                self.send(200, json.dumps({"priv": {"id": privilege} | shown}))
            elif self.command == "POST" and path.startswith("/api/auth/priv/set_item/"):
                given = json.loads(body or b"{}").get("priv") or {}
                held["users"] = [u for u in str(given.get("users") or "").split(",") if u in users]
                held["groups"] = [g for g in str(given.get("groups") or "").split(",") if g == ADMINS[1]]
                save_revision(state, f"{path} made changes")
                self.done(state, {"result": "saved"})
            else:
                self.not_found()

        def web(self, state, body):
            sid, session = self.session()
            cookie = (("Set-Cookie", f"PHPSESSID={sid}; path=/; secure; HttpOnly"),)
            if self.command == "GET":
                self.log(credentials=False)
                page = backup_page(session) if session["user"] else login_page(session)
                self.send(200, page, "text/html", cookie)
                return
            fields, files = self.form(body)
            if fields.get(session["key"]) != session["token"]:
                self.log(credentials="passwordfld" in fields or "decrypt_password" in fields, csrf=False)
                self.send(403, "<html><head><title>CSRF check failed</title></head></html>", "text/html")
                return
            if "login" in fields:
                self.log(credentials=True, login=fields.get("usernamefld"))
                if fields.get("usernamefld") == "root" and fields.get("passwordfld") == state["root_password"]:
                    # session_regenerate_id(): a new id, the same session data.
                    sessions.pop(sid)
                    sid = secrets.token_hex(8)
                    sessions[sid] = session | {"user": "root"}
                    headers = (("Set-Cookie", f"PHPSESSID={sid}; path=/; secure; HttpOnly"), ("Location", PAGE))
                    self.send(302, "", "text/html", headers)
                else:
                    self.send(200, login_page(session, "Wrong username or password."), "text/html", cookie)
                return
            if not session["user"]:
                self.log(credentials=False)
                self.send(200, login_page(session), "text/html", cookie)
                return
            self.log(credentials=True, restore="restore" in fields)
            self.restore(state, session, fields, files, cookie)

        def form(self, body):
            kind = self.headers.get("Content-Type") or ""
            if kind.startswith("multipart/form-data"):
                message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                    f"Content-Type: {kind}\r\n\r\n".encode() + body
                )
                fields, files = {}, {}
                for part in message.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    data = part.get_payload(decode=True) or b""
                    if part.get_filename() is not None:
                        files[name] = data
                    else:
                        fields[name] = data.decode()
                return fields, files
            return {k: v[0] for k, v in parse_qs(body.decode()).items()}, {}

        def restore(self, state, session, fields, files, cookie):
            text = files.get("conffile", b"").decode(errors="replace")
            data = text
            if fields.get("decrypt"):
                if not fields.get("decrypt_password"):
                    errors = ["You must supply the password for decryption."]
                    self.send(200, backup_page(session, errors=errors), "text/html", cookie)
                    return
                data = openssl_decrypt(text, fields["decrypt_password"])
            if data is None or "<opnsense>" not in data:
                errors = [
                    "The uploaded file could not be decrypted."
                    if data is None
                    else "The configuration could not be restored."
                ]
                self.send(200, backup_page(session, errors=errors), "text/html", cookie)
                return
            said = ["The configuration has been restored."]
            reboot = bool(fields.get("rebootafterrestore"))
            with LOCK:
                state = self.load()
                state["restores"].append(
                    {
                        "address": address,
                        "content": data,
                        "keepconsole": bool(fields.get("keepconsole")),
                        "flush_history": bool(fields.get("flush_history")),
                        "reboot": reboot,
                    }
                )
                if state["interface_mismatch"]:
                    said[0] += " Interfaces do not seem to match, please check the assignments now for missing devices."
                    if reboot:
                        said[0] += " Postponing reboot."
                    reboot = False
                apply_config(state, data)
                if fields.get("flush_history"):
                    # system flush config_history, then write_config('System restore flushed local history').
                    seconds = time.time()
                    entry_ = revision("router", seconds, "System restore flushed local history")
                    entry_["content"] = data
                    state["history"] = [entry_]
                if reboot:
                    said[0] += " The system is rebooting now. This may take one minute."
                    state["fresh"] = False
                    state["down_until"] = time.time() + state["reboot_seconds"]
                self.save(state)
            self.send(200, backup_page(session, info=said), "text/html", cookie)

        do_GET = serve
        do_POST = serve

        def log_message(self, *args):
            pass

    return Handler


def server(port, cert, key, state, call_log, sessions, address):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler(state, call_log, sessions, address))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    return httpd


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--call-log", required=True)
    parser.add_argument("--bootstrap-port", type=int)
    parser.add_argument("--bootstrap-cert")
    parser.add_argument("--bootstrap-key")
    args = parser.parse_args()
    if not Path(args.state).exists():
        Path(args.state).write_text(json.dumps(initial_state(), indent=1))
    sessions = {}
    if args.bootstrap_port:
        fresh = server(
            args.bootstrap_port,
            args.bootstrap_cert,
            args.bootstrap_key,
            args.state,
            args.call_log,
            sessions,
            "bootstrap",
        )
        threading.Thread(target=fresh.serve_forever, daemon=True).start()
    server(args.port, args.cert, args.key, args.state, args.call_log, sessions, "router").serve_forever()


if __name__ == "__main__":
    main()
