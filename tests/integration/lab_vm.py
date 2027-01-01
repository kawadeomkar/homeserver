"""What the labs share: QEMU VMs on a bridge inside the testing VM (tests/CLAUDE.md, "The labs").

A lab boots a real product from a pinned, checksummed image and runs this repo's roles against it. Everything here runs
on the testing VM (~/.claude/tools/test-vm.sh), never on the Mac or in CI: it installs QEMU, makes a Linux bridge, with
no uplink unless a lab routes one (talos_lab.py does), and boots VMs on it, their consoles in files. router_lab.py is
the first lab built on it.
"""

from __future__ import annotations

import getpass
import hashlib
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BRIDGE = "br-lab"
# Where the Talos ISO is kept between runs on one testing VM.
ISO_CACHE = Path.home() / ".cache" / "talos-lab"
# What every lab needs, by the command that says whether it is there.
PACKAGES = {"qemu-system-x86_64": "qemu-system-x86", "qemu-img": "qemu-utils"}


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


def prepare_host(packages):
    """QEMU, the KVM device and the bridge, on the testing VM, with the lab's own `packages` ({command: package})."""
    if sys.platform != "linux" or not Path("/dev/kvm").exists():
        raise LabError("the lab needs Linux with /dev/kvm: run it on the testing VM (test-vm.sh run)")
    missing = sorted({package for tool, package in {**PACKAGES, **packages}.items() if not shutil.which(tool)})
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


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, path, sha256):
    """`url` at `path`, once it has the pinned SHA-256; a file there with that checksum is kept."""
    if path.exists() and _sha256(path) == sha256:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    sh("curl", "-fsSL", "--retry", "3", "-o", part, url, timeout=3600)
    got = _sha256(part)
    if got != sha256:
        part.unlink()
        raise LabError(f"{url} has SHA-256 {got}, not the pinned {sha256}")
    return part.rename(path)


def pin(name):
    """A pin of group_vars/all/kubernetes.yml, as its line writes it."""
    text = (REPO / "group_vars" / "all" / "kubernetes.yml").read_text()
    return re.search(rf"^{name}:\s*(\S+)", text, re.M)[1]


def talos_iso(sha256=None):
    """The ISO the cluster's VMs first boot, at the repo's pins (talos_version, kubernetes_iso_schematic and
    kubernetes_iso_sha256 in group_vars/all/kubernetes.yml), from the Image Factory as the Proxmox host fetches it.
    `sha256`, given, is accepted in place of the pinned one (--talos-iso-sha256); each is cached under its own name."""
    version, schematic = pin("talos_version"), pin("kubernetes_iso_schematic")
    sha256 = sha256 or pin("kubernetes_iso_sha256")
    path = ISO_CACHE / f"talos-{version}-{schematic[:8]}-{sha256[:12]}-metal-amd64.iso"
    return download(f"https://factory.talos.dev/image/{schematic}/{version}/metal-amd64.iso", path, sha256)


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
