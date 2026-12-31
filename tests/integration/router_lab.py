"""The lab router for test_router_lab.py: OPNsense in a QEMU VM inside the testing VM, where a second DHCP server
breaks nothing (roles/opnsense/README.md, "The lab").

Everything here runs on the testing VM (~/.claude/tools/test-vm.sh), never on the Mac or in CI: it installs QEMU,
makes a Linux bridge with no uplink, and boots the release's nano image on it, the router's LAN on the bridge and its
WAN on QEMU's own user-mode network, for package downloads. No address is written here: the router's LAN address is
read from its console as it boots, and every other lab address is a host of that prefix, which the harness refuses
when the testing VM's own network uses it.

The image is the release's, its SHA-256 pinned below (scripts/runbooks/dependency-bumps.md). It is older than the
role's floor, and the role never updates a router, so the harness updates it within its series through the router's
own firmware API, as root with the factory password, and keeps the updated disk under ~/.cache/router-lab for later
runs. The starting state is the home router's, not the factory's: a seed made from the updated router's own
configuration (ISC on the LAN, Dnsmasq off, os-isc-dhcp listed, an API user holding the privileges the home router's
key held before the DHCP stage), which the role's fresh-router restore loads onto a router booted from the updated
disk again. The key, its user's password and the backup password are made per run and stay on the testing VM.
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles" / "opnsense"

RELEASE = "26.7"
IMAGE = f"OPNsense-{RELEASE}-nano-amd64.img.bz2"
IMAGE_URL = f"https://pkg.opnsense.org/releases/{RELEASE}/{IMAGE}"
# From the release's OPNsense-26.7-checksums-amd64.sha256 on the same mirror.
IMAGE_SHA256 = "28d5e2f37e40d87468a924e3006ef10e2ddc6de485b85333d9e3958c84d0cb9d"

CACHE = Path.home() / ".cache" / "router-lab"
BRIDGE = "br-lab"
FACTORY_ROOT_PASSWORD = "opnsense"
LOGIN_PATH = "/diag_backup.php"
LAB_USER = "homeserver"
# What the home router's key held before the DHCP stage: the release check and plugins, the history, the DNS record.
SEED_PRIVILEGES = (
    "page-system-firmware-manualupdate",
    "page-diagnostics-configurationhistory",
    "page-services-unbound",
)
ISC_PLUGIN = "os-isc-dhcp"

# The console's summary after every boot: "LAN (vtnet0) -> v4: <address>/<prefix>".
LAN_LINE = re.compile(r"LAN \(vtnet0\)\s+->\s+v4:\s+([0-9.]+)/(\d+)")
LOGIN = re.compile(r"login:")
# The banner each boot prints before that summary: "*** <host>: OPNsense 26.7.8_2 (amd64) ***".
BANNER = re.compile(r"OPNsense (\d+\.\d+[0-9._]*) \(amd64")
PACKAGES = {
    "qemu-system-x86_64": "qemu-system-x86",
    "qemu-img": "qemu-utils",
    "bunzip2": "bzip2",
    "dig": "dnsutils",
    "busybox": "busybox",
}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# The role's own client and backup format, under the names Ansible ships them as.
api = _load("ansible.module_utils.opnsense_api", ROLE / "module_utils" / "opnsense_api.py")
crypt = _load("ansible.module_utils.opnsense_crypt", ROLE / "module_utils" / "opnsense_crypt.py")


class LabError(Exception):
    pass


def sh(*cmd, sudo=False, check=True, timeout=900):
    """Run a command and return its output; sudo -n, since the testing VM's account has passwordless sudo."""
    full = [*(["sudo", "-n"] if sudo else []), *map(str, cmd)]
    proc = subprocess.run(full, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if check and proc.returncode:
        said = (proc.stderr or proc.stdout).strip()[-1500:]
        raise LabError(f"{' '.join(full)} exited {proc.returncode}: {said}")
    return proc.stdout


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def release_tuple(version):
    """(26, 7, 8) of "26.7.8_2"; () of what is no release."""
    found = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", str(version or ""))
    return tuple(int(part or 0) for part in found.groups()) if found else ()


def floor():
    """The role's opnsense_min_version, read from its defaults."""
    text = (ROLE / "defaults" / "main.yml").read_text()
    return re.search(r'^opnsense_min_version:\s*"?([0-9.]+)"?', text, re.M)[1]


def prepare_host():
    """QEMU, the KVM device and the bridge, on the testing VM."""
    if sys.platform != "linux" or not Path("/dev/kvm").exists():
        raise LabError("the lab needs Linux with /dev/kvm: run it on the testing VM (test-vm.sh run)")
    missing = sorted({package for tool, package in PACKAGES.items() if not shutil.which(tool)})
    if missing:
        sh("apt-get", "-o", "DPkg::Lock::Timeout=600", "update", "-q", sudo=True, timeout=1800)
        sh("apt-get", "-o", "DPkg::Lock::Timeout=600", "install", "-yq", *missing, sudo=True, timeout=1800)
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        sh("chmod", "0666", "/dev/kvm", sudo=True)
    if not Path(f"/sys/class/net/{BRIDGE}").exists():
        sh("ip", "link", "add", BRIDGE, "type", "bridge", sudo=True)
    sh("ip", "link", "set", BRIDGE, "up", sudo=True)


def tap(name):
    """A tap device on the bridge that this account's QEMU may open."""
    if not Path(f"/sys/class/net/{name}").exists():
        sh("ip", "tuntap", "add", "dev", name, "mode", "tap", "user", getpass.getuser(), sudo=True)
    sh("ip", "link", "set", name, "master", BRIDGE, "up", sudo=True)
    return name


def random_mac():
    """A random address in QEMU's own range, so no two lab machines share QEMU's default one."""
    return "52:54:00:" + ":".join(f"{b:02x}" for b in secrets.token_bytes(3))


def image():
    """The release's nano image, raw, downloaded once and checked against the pin."""
    CACHE.mkdir(parents=True, exist_ok=True)
    raw = CACHE / IMAGE.removesuffix(".bz2")
    if raw.exists():
        return raw
    packed = CACHE / IMAGE
    if not packed.exists() or _sha256(packed) != IMAGE_SHA256:
        part = CACHE / (IMAGE + ".part")
        sh("curl", "-fsSL", "--retry", "3", "-o", part, IMAGE_URL, timeout=3600)
        got = _sha256(part)
        if got != IMAGE_SHA256:
            part.unlink()
            raise LabError(f"{IMAGE_URL} has SHA-256 {got}, not the pinned {IMAGE_SHA256}")
        part.rename(packed)
    sh("bunzip2", "-k", "-f", packed, timeout=1800)
    return raw


def overlay(base, path):
    """A fresh qcow2 disk at `path` that writes over `base` and leaves it as it is."""
    path.unlink(missing_ok=True)
    sh("qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", path)
    return path


class Machine:
    """One QEMU VM: its console in a file, its monitor on a socket, its first NIC on the lab's bridge."""

    def __init__(self, work, name, disk, memory=2048, cpus=2, wan=False, extra=(), mac=None):
        self.work, self.name, self.disk = Path(work), name, disk
        self.memory, self.cpus, self.wan, self.extra = memory, cpus, wan, list(extra)
        self.console_path = self.work / f"{name}.console"
        self.serial_path = self.work / f"{name}.serial"
        self.monitor_path = self.work / f"{name}.monitor"
        self.mac = mac or random_mac()
        self.proc = None

    def start(self):
        self.console_path.write_text("")
        nic = tap(f"tap-{self.name}"[:15])
        cmd = [
            *("qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", str(self.cpus), "-m", str(self.memory)),
            # The console on a socket a reader may connect to, and everything it prints in a file as well.
            *("-display", "none", "-serial", "chardev:console"),
            *("-chardev", f"socket,id=console,path={self.serial_path},server=on,wait=off,logfile={self.console_path}"),
            *("-monitor", f"unix:{self.monitor_path},server,nowait"),
            *("-netdev", f"tap,id=lan,ifname={nic},script=no,downscript=no"),
            *("-device", f"virtio-net-pci,netdev=lan,mac={self.mac}"),
        ]
        if self.disk:
            cmd += ["-drive", f"file={self.disk},if=virtio,format=qcow2"]
        if self.wan:
            cmd += ["-netdev", "user,id=wan", "-device", f"virtio-net-pci,netdev=wan,mac={random_mac()}"]
        log = (self.work / f"{self.name}.qemu.log").open("w")
        self.proc = subprocess.Popen(cmd + self.extra, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

    def console(self):
        return self.console_path.read_text(errors="replace") if self.console_path.exists() else ""

    def wait_console(self, pattern, timeout, after=0):
        """The first match of `pattern` in the console past offset `after`, waiting up to `timeout` seconds."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = pattern.search(self.console(), after)
            if found:
                return found
            if self.proc and self.proc.poll() is not None:
                raise LabError(f"{self.name}'s QEMU exited {self.proc.returncode}: {self._qemu_log()}")
            time.sleep(2)
        raise LabError(
            f"{self.name}'s console showed no {pattern.pattern!r} in {timeout} s: ...{self.console()[-1500:]}"
        )

    def _qemu_log(self):
        path = self.work / f"{self.name}.qemu.log"
        return path.read_text(errors="replace")[-800:] if path.exists() else ""

    def monitor(self, command):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(10)
            conn.connect(str(self.monitor_path))
            conn.sendall(command.encode() + b"\n")
            time.sleep(1)

    def stop(self, timeout=240):
        """Power the VM off through ACPI, as its power button would, and kill it only if it does not go."""
        if not self.proc or self.proc.poll() is not None:
            return
        try:
            self.monitor("system_powerdown")
            self.proc.wait(timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            self.proc.wait(timeout=30)

    def kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=30)


class Router(Machine):
    """The lab router. `lan` is its LAN interface (address and prefix) as its console printed it."""

    def __init__(self, work, disk):
        super().__init__(work, "router", disk, memory=3072, cpus=2, wan=True)
        self.lan = None
        self.fingerprint = ""
        self.version = ""

    def boot(self, timeout=900):
        self.start()
        self.wait_booted(0, timeout)

    def wait_booted(self, after, timeout=900):
        """Wait, from console offset `after`, for the LAN line and the login prompt, put the controller on the LAN's
        prefix (join), then wait for the web UI."""
        found = self.wait_console(LAN_LINE, timeout, after)
        self.lan = ipaddress.ip_interface(f"{found[1]}/{found[2]}")
        banners = BANNER.findall(self.console(), after, found.start())
        self.version = banners[-1] if banners else ""
        self.wait_console(LOGIN, timeout, found.end())
        join(self.lan)
        deadline = time.monotonic() + 300
        while True:
            try:
                self.fingerprint = api.peer_fingerprint(str(self.lan.ip), 443, timeout=10)
                return
            except api.OPNsenseError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(5)

    @property
    def host(self):
        return str(self.lan.ip)

    def shell(self, command, timeout=180):
        """What `command` prints in a root shell on the router's console: logged in with the factory password,
        through the console menu's "8) Shell", logged out after. For reading only (the plan's section 7): the lab
        router changes only through the role."""
        if len(command) > 200:
            # The console's terminal takes a line of at most MAX_CANON, 255 bytes, with the markers around it.
            raise LabError(f"a console command is at most 200 characters: {command[:60]}...")
        marker = secrets.token_hex(6)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            conn.connect(str(self.serial_path))
            seen = b""

            def until(pattern, send=None, wait=timeout):
                nonlocal seen
                if send is not None:
                    conn.sendall(send.encode() + b"\r")
                deadline = time.monotonic() + wait
                while time.monotonic() < deadline:
                    found = re.search(pattern, seen.decode(errors="replace"), re.S)
                    if found:
                        seen = seen[len(seen.decode(errors="replace")[: found.end()].encode()) :]
                        return found
                    with contextlib.suppress(TimeoutError):
                        seen += conn.recv(65536)
                raise LabError(f"the router's console showed no {pattern!r}: ...{seen[-800:]!r}")

            conn.sendall(b"\r")
            prompt = until(r"login:|Enter an option:|# $")
            if prompt[0] == "login:":
                until(r"Password:", "root")
                until(r"Enter an option:", FACTORY_ROOT_PASSWORD)
                prompt = until(r"", "8")
            elif prompt[0] == "Enter an option:":
                until(r"", "8")
            until(r"# ", None, 30)
            # Root's shell is tcsh, which knows neither $(...) nor 2>&1: run the command in sh, which the menu's
            # shell then is, so its exit goes back to the menu.
            until(r"# ", "exec /bin/sh", 30)
            found = until(
                rf"BEGIN-{marker}\r?\n(.*?)END-{marker}", f"echo BEGIN-{marker}; {command}; echo END-{marker}"
            )
            output = found[1].replace("\r\n", "\n")
            # Back to the menu and out, as far as the console goes: the next call starts from wherever this ends.
            try:
                until(r"Enter an option:", "exit", 15)
                conn.sendall(b"0\r")
            except LabError:
                pass
            return output

    def root(self):
        """A web UI session as root, with the factory password, on the pinned certificate."""
        web = api.OPNsenseWeb(self.host, cert_sha256=self.fingerprint, timeout=120)
        web.login("root", FACTORY_ROOT_PASSWORD, LOGIN_PATH)
        return web


def join(lan):
    """Give the bridge an address of the router's prefix, the controller's, refusing a prefix the testing VM's own
    network uses (its routes). Returns the controller's interface."""
    network = lan.network
    if network.prefixlen != 24:
        raise LabError(f"the router's LAN is {network}: the lab expects the factory's /24")
    for route in json.loads(sh("ip", "-j", "route")):
        dst, dev = route.get("dst"), route.get("dev")
        if dev == BRIDGE or dst in (None, "default"):
            continue
        if ipaddress.ip_network(dst, strict=False).overlaps(network):
            raise LabError(f"the testing VM's own network ({dst} on {dev}) overlaps the router's LAN {network}")
    controller = ipaddress.ip_interface(f"{network[250]}/{network.prefixlen}")
    sh("ip", "addr", "replace", str(controller), "dev", BRIDGE, sudo=True)
    return controller


def lab_hosts(network):
    """The lab's addresses, all hosts of the router's prefix: ISC's range in the seed, and the role's own."""
    return {
        "isc_range": (str(network[100]), str(network[199])),
        "dhcp_range": (str(network[100]), str(network[199])),
    }


# The firmware API's job log (scripts/firmware/config.sh): every job ends with one of these.
DONE, REBOOT = "***DONE***", "***REBOOT***"


def _status(web):
    """firmware/upgradestatus's answer, or None when it does not come whole. The factory release breaks the chunked
    body of a large answer (firmware/info's, seen on 26.7: the chunk sizes do not match the data), so the harness
    reads the version from the console's banner and follows a job by the console, retrying a status that broke."""
    try:
        return web.get("/api/core/firmware/upgradestatus")
    except api.OPNsenseError:
        return None


def _job(web, router, offset, before, timeout):
    """Wait for the firmware job just started to end: "done", or "reboot" once the router has rebooted (a new LAN line
    on its console past `offset`) and its web UI answers again."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if LAN_LINE.search(router.console(), offset):
            router.wait_booted(offset, timeout=max(60, int(deadline - time.monotonic())))
            return "reboot"
        status = _status(web)
        log = str((status or {}).get("log") or "")
        if status and log != before and DONE in log and REBOOT not in log and status.get("status") == "done":
            return "done"
        time.sleep(10)
    raise LabError(f"the router's firmware job did not end in {timeout} s")


def update(router, timeout=3600):
    """Update the router within its series until it reaches the role's floor, as root through its firmware API
    (firmware/update, which fetches and installs what the mirror offers, rebooting when the base or the kernel
    changed). Returns the version reached, as the console's banner names it."""
    want = release_tuple(floor())
    for _ in range(4):
        if release_tuple(router.version) >= want:
            return router.version
        web = router.root()
        before = str((_status(web) or {}).get("log") or "")
        offset = len(router.console())
        answer = web.post("/api/core/firmware/update")
        if answer.get("status") != "ok":
            raise LabError(f"the router refused the update: {answer}")
        if _job(web, router, offset, before, timeout) == "done":
            # Packages alone: the banner is the boot's, so read the version through the console's shell.
            router.version = router.shell("opnsense-version -v").strip() or router.version
    raise LabError(f"the router did not reach {floor()} in four updates: it runs {router.version}")


def updated_disk(work):
    """The nano image updated to the role's floor, made once and kept in the cache; (path, version)."""
    base = CACHE / f"updated-{IMAGE_SHA256[:12]}.qcow2"
    marker = base.with_suffix(".version")
    if base.exists() and marker.exists():
        return base, marker.read_text().strip()
    raw = image()
    fresh = CACHE / "updating.qcow2"
    fresh.unlink(missing_ok=True)
    sh("qemu-img", "convert", "-q", "-f", "raw", "-O", "qcow2", raw, fresh, timeout=1800)
    sh("qemu-img", "resize", "-q", fresh, "16G")
    router = Router(work, fresh)
    try:
        router.boot()
        version = update(router)
    finally:
        router.stop()
    fresh.rename(base)
    marker.write_text(version + "\n")
    return base, version


def grant(web, privilege, username):
    """Add `username` to a privilege's holders, as the role's own grant does (opnsense_privileges.py)."""
    item = web.get(f"/api/auth/priv/get_item/{privilege}").get("priv") or {}
    users = item.get("users") or {}
    uuid = next((u for u, o in users.items() if isinstance(o, dict) and o.get("value") == username), "")
    if not uuid:
        raise LabError(f"the router lists no user {username} for {privilege}")
    holders = [u for u, o in users.items() if isinstance(o, dict) and o.get("selected") in (1, "1", True)]
    groups = [g for g, o in (item.get("groups") or {}).items() if isinstance(o, dict) and o.get("selected") in (1, "1")]
    answer = web.post(
        f"/api/auth/priv/set_item/{privilege}",
        {"priv": {"users": ",".join([*holders, uuid]), "groups": ",".join(groups)}},
    )
    if answer.get("result") != "saved":
        raise LabError(f"the router refused to grant {privilege} to {username}: {answer}")


def seed_config(xml_text, network):
    """The router's own configuration made the home router's: past its setup wizard, ISC serving the LAN with its
    range, Dnsmasq off with no range, os-isc-dhcp among the plugins. A factory configuration still holds
    trigger_initial_wizard, and while it does, the boot's plugin registration (register.php sync, which then runs as
    resync) drops every listed plugin that is not installed, so the restore's plugin step would find nothing to
    install."""
    root = ET.fromstring(xml_text)
    for wizard in root.findall("trigger_initial_wizard"):
        root.remove(wizard)
    dhcpd = root.find("dhcpd")
    if dhcpd is None:
        dhcpd = ET.SubElement(root, "dhcpd")
    lan = dhcpd.find("lan")
    if lan is not None:
        dhcpd.remove(lan)
    lan = ET.SubElement(dhcpd, "lan")
    ET.SubElement(lan, "enable").text = "1"
    span = ET.SubElement(lan, "range")
    start, end = lab_hosts(network)["isc_range"]
    ET.SubElement(span, "from").text = start
    ET.SubElement(span, "to").text = end
    dnsmasq = root.find("dnsmasq")
    if dnsmasq is not None:
        for old in dnsmasq.findall("dhcp_ranges"):
            dnsmasq.remove(old)
        enable = dnsmasq.find("enable")
        if enable is None:
            enable = ET.SubElement(dnsmasq, "enable")
        enable.text = "0"
    system = root.find("system")
    firmware = system.find("firmware")
    if firmware is None:
        firmware = ET.SubElement(system, "firmware")
    plugins = firmware.find("plugins")
    if plugins is None:
        plugins = ET.SubElement(firmware, "plugins")
    listed = [p.strip() for p in (plugins.text or "").split(",") if p.strip()]
    plugins.text = ",".join([*listed, ISC_PLUGIN] if ISC_PLUGIN not in listed else listed)
    return '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def make_seed(router, backup_dir, backup_password, version):
    """On the router booted from the updated disk: the lab's API user and key with the seed's privileges, then its
    configuration, made the home router's, written encrypted as a backup the role can restore. Returns (key, secret,
    the backup's name)."""
    web = router.root()
    answer = web.post(
        "/api/auth/user/add",
        {"user": {"name": LAB_USER, "password": secrets.token_urlsafe(32), "descr": "the role's lab user"}},
    )
    if answer.get("result") != "saved":
        raise LabError(f"the router refused the lab's user: {answer}")
    keys = web.post(f"/api/auth/user/add_api_key/{LAB_USER}")
    if not keys.get("key") or not keys.get("secret"):
        raise LabError(f"the router made no API key: it answered with {sorted(keys)}")
    for privilege in SEED_PRIVILEGES:
        grant(web, privilege, LAB_USER)
    status, _, text = web.request("GET", "/api/core/backup/download/this", accept="application/xml")
    if status != 200 or "<opnsense>" not in text:
        raise LabError(f"the router's configuration did not download: {status} {text[:200]!r}")
    seed = seed_config(text, router.lan.network)
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = f"config-{int(time.time())}.xml"
    path = backup_dir / name
    path.write_text(crypt.encrypt(seed.encode(), backup_password, version=f"OPNsense {version}"))
    path.chmod(0o600)
    return keys["key"], keys["secret"], name


# udhcpc's event script, written into each run's work directory: it records every event with what the server said,
# and gives the namespace's interface the address it was given.
UDHCPC_SCRIPT = """#!/bin/sh
echo "$1 ip=$ip mask=$mask lease=$lease serverid=$serverid hostname=$hostname domain=$domain dns=$dns" \\
  "message=$message" >> "$(dirname "$0")/$interface.events"
case "$1" in
  bound|renew) ip addr flush dev "$interface"; ip addr add "$ip/${mask:-24}" dev "$interface" ;;
  deconfig) ip addr flush dev "$interface" ;;
esac
"""


def _events(line):
    kind, _, rest = line.partition(" ")
    fields = dict(part.split("=", 1) for part in re.findall(r"\w+=\S*", rest))
    return {"event": kind, **fields}


class Client:
    """A DHCP client on the lab's bridge: a network namespace with one interface, its own MAC, and busybox's udhcpc."""

    def __init__(self, work, name, mac=None):
        self.work, self.name = Path(work), name
        self.ns, self.dev, self.peer = f"lab-{name}", f"c-{name}"[:15], f"b-{name}"[:15]
        self.mac = mac or random_mac()
        self.script = self.work / "udhcpc.sh"
        self.pidfile = self.work / f"{name}.udhcpc.pid"

    @property
    def events_path(self):
        return self.work / f"{self.dev}.events"

    def up(self):
        if not self.script.exists():
            self.script.write_text(UDHCPC_SCRIPT)
            self.script.chmod(0o755)
        if self.ns not in sh("ip", "netns", "list"):
            sh("ip", "netns", "add", self.ns, sudo=True)
            sh("ip", "link", "add", self.dev, "type", "veth", "peer", "name", self.peer, sudo=True)
            sh("ip", "link", "set", self.dev, "netns", self.ns, sudo=True)
            sh("ip", "-n", self.ns, "link", "set", self.dev, "address", self.mac, sudo=True)
            sh("ip", "-n", self.ns, "link", "set", "lo", "up", sudo=True)
            sh("ip", "-n", self.ns, "link", "set", self.dev, "up", sudo=True)
            sh("ip", "link", "set", self.peer, "master", BRIDGE, "up", sudo=True)
        return self

    def events(self):
        if not self.events_path.exists():
            return []
        return [_events(line) for line in self.events_path.read_text().splitlines() if line.strip()]

    def _udhcpc(self, *more, hostname=None):
        cmd = ["ip", "netns", "exec", self.ns, "busybox", "udhcpc", "-i", self.dev, "-s", self.script]
        if hostname:
            cmd += ["-x", f"hostname:{hostname}"]
        return [*cmd, *more]

    def lease(self, hostname=None, request=None, timeout=90):
        """Ask for a lease once, from scratch or asking for `request` (INIT-REBOOT, as a machine that boots again);
        the bound event's fields, or None when no server gave one."""
        before = len(self.events())
        more = ["-f", "-q", "-n", "-t", "8", "-T", "3"] + (["-r", request] if request else [])
        sh(*self._udhcpc(*more, hostname=hostname), sudo=True, check=False, timeout=timeout)
        bound = [e for e in self.events()[before:] if e["event"] == "bound"]
        return bound[-1] if bound else None

    def start(self, hostname=None):
        """udhcpc kept running in the background, so the lease renews as a real client's does (renew())."""
        sh(*self._udhcpc("-b", "-p", self.pidfile, "-t", "8", "-T", "3", hostname=hostname), sudo=True, timeout=120)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not any(e["event"] == "bound" for e in self.events()):
            time.sleep(1)
        return self.address()

    def renew(self, timeout=60):
        """Renew the running client's lease now, as at T1: a unicast REQUEST to the server that gave it; the events
        it caused."""
        before = len(self.events())
        sh("kill", "-USR1", self.pidfile.read_text().strip(), sudo=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            new = self.events()[before:]
            if any(e["event"] in ("bound", "renew") for e in new):
                return new
            time.sleep(1)
        return self.events()[before:]

    def address(self):
        bound = [e for e in self.events() if e["event"] in ("bound", "renew")]
        return bound[-1]["ip"] if bound else None

    def down(self):
        if self.pidfile.exists():
            sh("kill", self.pidfile.read_text().strip(), sudo=True, check=False)
            self.pidfile.unlink(missing_ok=True)
        if self.ns in sh("ip", "netns", "list"):
            sh("ip", "link", "del", self.peer, sudo=True, check=False)
            sh("ip", "netns", "del", self.ns, sudo=True, check=False)


def _pin(name):
    text = (REPO / "group_vars" / "all" / "kubernetes.yml").read_text()
    return re.search(rf"^{name}:\s*(\S+)", text, re.M)[1]


def talos_iso(sha256=None):
    """The ISO the cluster's VMs first boot, at the repo's pins (talos_version, kubernetes_iso_schematic and
    kubernetes_iso_sha256 in group_vars/all/kubernetes.yml), from the Image Factory as the Proxmox host fetches it.
    `sha256`, given, is accepted in place of the pinned one (--talos-iso-sha256); each is cached under its own name."""
    version, schematic = _pin("talos_version"), _pin("kubernetes_iso_schematic")
    sha256 = sha256 or _pin("kubernetes_iso_sha256")
    path = CACHE / f"talos-{version}-{schematic[:8]}-{sha256[:12]}-metal-amd64.iso"
    if path.exists():
        return path
    part = path.with_suffix(".part")
    sh(
        "curl",
        "-fsSL",
        "--retry",
        "3",
        "-o",
        part,
        f"https://factory.talos.dev/image/{schematic}/{version}/metal-amd64.iso",
        timeout=3600,
    )
    got = _sha256(part)
    if got != sha256:
        part.unlink()
        raise LabError(f"the Talos ISO has SHA-256 {got}, not the pinned {sha256}")
    part.rename(path)
    return path


def revoke(web, privilege, username):
    """Take `username` off a privilege's holders, keeping the others: the lab's own setup for a refusal."""
    item = web.get(f"/api/auth/priv/get_item/{privilege}").get("priv") or {}
    users = item.get("users") or {}
    kept = [
        u
        for u, o in users.items()
        if isinstance(o, dict) and o.get("selected") in (1, "1") and o.get("value") != username
    ]
    groups = [g for g, o in (item.get("groups") or {}).items() if isinstance(o, dict) and o.get("selected") in (1, "1")]
    answer = web.post(
        f"/api/auth/priv/set_item/{privilege}", {"priv": {"users": ",".join(kept), "groups": ",".join(groups)}}
    )
    if answer.get("result") != "saved":
        raise LabError(f"the router refused to revoke {privilege}: {answer}")


def removal_timing(web, plugin, poll=0.25, timeout=300):
    """POST firmware/remove/<plugin> as root and time its job from the answer: when the log first differs from the
    one read before the POST, and when it ends. With the plugin locked the removal fails and removes nothing.
    Returns {"answered", "changed", "done"} in seconds after the POST, and how many polls read the old log."""

    def log():
        try:
            return str(web.get("/api/core/firmware/upgradestatus").get("log") or "")
        except api.OPNsenseError:
            return None

    before = log()
    start = time.monotonic()
    web.post(f"/api/core/firmware/remove/{plugin}")
    timing, stale = {"answered": round(time.monotonic() - start, 2)}, 0
    while time.monotonic() - start < timeout:
        now = log()
        if now is not None and now != before and "changed" not in timing:
            timing["changed"] = round(time.monotonic() - start, 2)
        if now is not None and now == before:
            stale += 1
        if now is not None and now != before and DONE in now:
            timing["done"] = round(time.monotonic() - start, 2)
            break
        time.sleep(poll)
    timing["polls_reading_the_old_log"] = stale
    return timing


def dig(server, *query):
    """What the router's Unbound answers (dig +short), one line each."""
    return sh("dig", "+short", "+time=3", "+tries=2", f"@{server}", *query, check=False).split()
