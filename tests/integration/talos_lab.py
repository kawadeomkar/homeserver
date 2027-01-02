"""The lab cluster for test_talos_lab.py: the cluster's two nodes as QEMU VMs inside the testing VM, booted from the
pinned Talos ISO as Proxmox boots them (tests/CLAUDE.md, "The labs").

The VMs, the bridge and the checked downloads are lab_vm.py's. What the home has around the nodes is made here, per run:

- the hardware roles/proxmox_vm gives a node: q35 and OVMF, disks on virtio-scsi named after their slot, the i6300esb
  watchdog, the guest agent's channel, the system disk before the ISO in the boot order;
- the router: DHCP by reservation and DNS (dnsmasq), and a way out to the registries through the testing VM, which
  drops whatever a node sends to a private network, so that nothing in the lab can reach a real machine;
- the Proxmox host's address, a second one on the bridge, which the apps' NetworkPolicies deny;
- the Git repository Flux syncs: the commit under test, over HTTPS, as its main. One commit on top replaces the
  *.sops.yaml files the platform and the app groups under test need, which only the owner's age key opens, with the
  lab's own under the lab's key, and for app groups leaves monitoring out, which they have no room beside;
- the cluster's secrets bundle, its age key and its CA, made as the runbooks make them.

No address is written here: the lab's network is drawn from the range set aside for testing between networks
(RFC 2544), which no home or registry uses.
"""

from __future__ import annotations

import base64
import contextlib
import http.server
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_vm
from lab_vm import BRIDGE, REPO, LabError, Machine, download, random_mac, sh

PINS = yaml.safe_load((REPO / "group_vars" / "all" / "kubernetes.yml").read_text())
CONTROLPLANE, WORKER = (node["name"] for node in PINS["kubernetes_node_shape"])
SLOTS = PINS["kubernetes_disk_slots"]
DOMAIN = PINS["kubernetes_domain_default"]

# The releases the lab builds the cluster at, for just talos-upgrade to move it to the pins: those the home cluster runs
# until it makes the same move, with the installer's digest (scripts/runbooks/dependency-bumps.md, "The lab cluster").
PREVIOUS_TALOS = "v1.14.4"
PREVIOUS_INSTALLER_DIGEST = "sha256:20edf1e010a086443931174b66adbe858126b02b42016dfe46348d07aaf8801c"
PREVIOUS_KUBERNETES = "1.37.1"

# The tools a workstation has and the testing VM lacks, by checksum (the same runbook).
KUBECTL_VERSION = "1.37.4"
KUBECTL_SHA256 = "dbb78632a3ce9f64c5dbe98bf4200d3063ef67f806745cdf95caf0e1497f4ca8"
SOPS_VERSION = "3.13.3"
SOPS_SHA256 = "e5bec3346a873ae91d871550f3e698c1aad962aff462a080e40f25fde17fef6b"

CACHE = lab_vm.ISO_CACHE
PACKAGES = {"dnsmasq": "dnsmasq-base", "nft": "nftables", "age-keygen": "age"}
OVMF = Path("/usr/share/OVMF")
CA_FILE = "k8s/infrastructure/tls/homeserver-ca.sops.yaml"
INFRASTRUCTURE = "k8s/clusters/local/infrastructure.yaml"
# The app groups the lab can run, one at a time on one cluster (--lab-apps); Homepage is in every run, before them.
APP_GROUPS = [group for group in PINS["kubernetes_app_groups"] if group != "homepage"]
GIT_PORT, METRICS_PORT = 8443, 9100
# What fits the testing VM's 8 GiB beside QEMU: the control plane at the least the role takes, the worker with what the
# platform needs: its requests come to 2.7 GiB, 2.8 when both CoreDNS pods land there, which depends on
# the node that is ready first, and a node keeps about 570 MiB of its memory for itself.
SIZES = {
    CONTROLPLANE: {"cores": 2, "memory_mib": 2048, "system_disk_gib": 10},
    WORKER: {"cores": 4, "memory_mib": 3840, "system_disk_gib": 32, "data_disk_gib": 40},
}
# The worker's memory in a run of app groups (--lab-apps): beside the platform without monitoring or Homepage, which
# asks for up to 1 GiB, the largest group, media, asks for 2.3 GiB. It leaves the testing VM under 1 GiB, so no other
# run has it.
APPS_WORKER_MIB = 4352
# First octet, second octet, prefix: the networks a lab node may never send to.
PRIVATE = ((10, 0, 8), (172, 16, 12), (192, 168, 16), (100, 64, 10), (169, 254, 16))


def cidr(first, second, prefix):
    return str(ipaddress.ip_network(((first << 24) | (second << 16), prefix)))


class Network:
    """The lab's LAN on the bridge, the testing VM its router."""

    def __init__(self, work):
        self.work = Path(work)
        self.net = ipaddress.ip_network((((198 << 24) | (18 << 16)) + (secrets.randbelow(512) << 8), 24))
        self.gateway, self.proxmox = self.host(1), self.host(2)
        self.nodes = {CONTROLPLANE: self.host(11), WORKER: self.host(12)}
        self.macs = {name: random_mac() for name in self.nodes}
        self.lb_range, self.lb_traefik, self.lb_frigate = (
            f"{self.host(200)}-{self.host(209)}",
            self.host(200),
            self.host(201),
        )
        self.pid = self.work / "dnsmasq.pid"

    def host(self, n):
        return str(self.net[n])

    def up(self):
        sh("ip", "addr", "flush", "dev", BRIDGE, sudo=True)
        for address in (self.gateway, self.proxmox):
            sh("ip", "addr", "add", f"{address}/{self.net.prefixlen}", "dev", BRIDGE, sudo=True)
        sh("sysctl", "-q", "-w", "net.ipv4.ip_forward=1", sudo=True)
        private = ", ".join(cidr(*p) for p in PRIVATE)
        rules = self.work / "lab.nft"
        rules.write_text(
            "table ip talos_lab {\n"
            "  chain forward { type filter hook forward priority 0;\n"
            f'    iifname "{BRIDGE}" ip daddr {{ {private} }} counter drop\n'
            f'    oifname "{BRIDGE}" ct state new iifname != "{BRIDGE}" drop\n  }}\n'
            "  chain postrouting { type nat hook postrouting priority 100;\n"
            f'    ip saddr {self.net} oifname != "{BRIDGE}" masquerade\n  }}\n}}\n'
        )
        sh("nft", "-f", rules, sudo=True)
        sh(
            *("dnsmasq", "--conf-file=/dev/null", "--user=root", f"--pid-file={self.pid}", "--bind-interfaces"),
            *(f"--listen-address={self.gateway}", f"--dhcp-leasefile={self.work / 'leases'}"),
            *(f"--dhcp-range={self.net.network_address},static,1h", f"--dhcp-option=option:router,{self.gateway}"),
            *(f"--dhcp-host={self.macs[name]},{address}" for name, address in self.nodes.items()),
            sudo=True,
        )

    def down(self):
        if self.pid.exists():
            sh("pkill", "-F", self.pid, sudo=True, check=False)
        sh("nft", "delete", "table", "ip", "talos_lab", sudo=True, check=False)
        sh("ip", "addr", "flush", "dev", BRIDGE, sudo=True, check=False)


class Node(Machine):
    """A node's VM, with the hardware roles/proxmox_vm gives it (group_vars/proxmox/vms.yml)."""

    def __init__(self, work, name, iso, mac):
        size = SIZES[name]
        short = "cp" if name == CONTROLPLANE else "worker"
        work = Path(work)
        firmware = work / f"{short}.vars.fd"
        shutil.copy(OVMF / "OVMF_VARS_4M.fd", firmware)
        extra = ["-machine", "q35"]
        extra += ["-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={OVMF / 'OVMF_CODE_4M.fd'}"]
        extra += ["-drive", f"if=pflash,format=raw,unit=1,file={firmware}"]
        extra += ["-device", "virtio-scsi-pci,id=scsihw0"]
        for kind in ("system", "data"):
            gib = size.get(f"{kind}_disk_gib", 0)
            if not gib:
                continue
            slot = SLOTS[kind]
            disk = work / f"{short}-{kind}.qcow2"
            sh("qemu-img", "create", "-q", "-f", "qcow2", disk, f"{gib}G")
            boot = ",bootindex=1" if kind == "system" else ""
            extra += ["-drive", f"file={disk},if=none,id=drive-{slot},format=qcow2,discard=unmap"]
            extra += [
                "-device",
                f"scsi-hd,bus=scsihw0.0,scsi-id={slot[4:]},drive=drive-{slot},device_id=drive-{slot}{boot}",
            ]
        extra += [
            "-drive",
            f"file={iso},if=none,id=iso,media=cdrom,readonly=on",
            "-device",
            "ide-cd,drive=iso,bootindex=2",
        ]
        extra += ["-device", "i6300esb", "-action", "watchdog=reset", "-device", "virtio-serial-pci"]
        extra += ["-chardev", f"socket,id=qga,path={work / f'{short}.qga'},server=on,wait=off"]
        extra += ["-device", "virtserialport,chardev=qga,name=org.qemu.guest_agent.0"]
        super().__init__(work, short, None, memory=size["memory_mib"], cpus=size["cores"], extra=extra, mac=mac)

    def discard(self):
        """Stop the VM and delete its disks, which pytest would keep for three runs: 10 GiB each time, on a small VM."""
        self.kill()
        for disk in self.work.glob(f"{self.name}-*.qcow2"):
            disk.unlink()


def tls_context(certificate, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    return context


def serve(address, port, handler, context=None):
    server = http.server.ThreadingHTTPServer((address, port), handler)
    server.daemon_threads = True
    if context:
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Metrics(http.server.BaseHTTPRequestHandler):
    """What stands where the Proxmox host's node exporter does, and answers anyone a NetworkPolicy lets through."""

    def do_GET(self):
        body = b"lab_proxmox_host 1\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def git_handler(root):
    """git's own HTTP server program, git http-backend, behind Python's: the reads a clone makes, and no push."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def backend(self):
            path, _, query = self.path.partition("?")
            length = int(self.headers.get("Content-Length") or 0)
            environment = {
                "PATH": os.environ["PATH"],
                "GIT_PROJECT_ROOT": str(root),
                "GIT_HTTP_EXPORT_ALL": "1",
                "GIT_CONFIG_NOSYSTEM": "1",
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "REQUEST_METHOD": self.command,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(length),
                "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
            }
            answer = subprocess.run(
                ["git", "http-backend"], input=self.rfile.read(length), env=environment, capture_output=True
            )
            head, _, body = answer.stdout.partition(b"\r\n\r\n")
            headers = [line.split(": ", 1) for line in head.decode().split("\r\n") if ": " in line]
            self.send_response(next((int(v.split()[0]) for k, v in headers if k == "Status"), 200))
            for name, value in headers:
                if name != "Status":
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = backend

        def log_message(self, *args):
            pass

    return Handler


class Workstation:
    """What the owner's workstation holds for this cluster, and the commands run on it: every one a real one."""

    def __init__(self, work, network):
        self.work, self.network = Path(work), network
        self.config = self.work / "talos"
        self.config.mkdir(mode=0o700)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        self.age_key = self.work / "homeserver.agekey"
        self.inventory = self.work / "inventory"
        self.settings = self.work / "local.json"
        self.flux_url = f"https://{network.gateway}:{GIT_PORT}/homeserver.git"

    def prepare(self):
        kubectl = download(
            f"https://dl.k8s.io/release/v{KUBECTL_VERSION}/bin/linux/amd64/kubectl",
            CACHE / f"kubectl-{KUBECTL_VERSION}",
            KUBECTL_SHA256,
        )
        sops = download(
            f"https://github.com/getsops/sops/releases/download/v{SOPS_VERSION}/sops-v{SOPS_VERSION}.linux.amd64",
            CACHE / f"sops-{SOPS_VERSION}",
            SOPS_SHA256,
        )
        for name, path in (("kubectl", kubectl), ("sops", sops)):
            path.chmod(0o755)
            (self.bin / name).symlink_to(path)
        sh("talosctl", "gen", "secrets", "-o", self.config / "secrets.yaml")
        sh("age-keygen", "-o", self.age_key)
        self.age_key.chmod(0o600)
        self.recipient = sh("age-keygen", "-y", self.age_key).strip()
        self.inventory.write_text(
            f"[kubernetes]\nhomeserver-k8s ansible_connection=local ansible_python_interpreter={sys.executable}\n"
        )
        # ansible.cfg names the vault's password file, which Ansible wants there though no vault is.
        (self.work / "vault_pass").write_text(secrets.token_urlsafe(24) + "\n")
        self.settings.write_text(json.dumps(self.local_settings(), indent=1))

    def local_settings(self):
        """local.yml's settings for the lab, as a host without a NAS gives them, and nothing else."""
        n = self.network
        return {
            "proxmox_address": n.proxmox,
            "kubernetes_node_addresses": n.nodes,
            "kubernetes_node_macs": n.macs,
            "kubernetes_node_sizes": SIZES,
            "kubernetes_media_on_data_volume": True,
            "kubernetes_lb_range": n.lb_range,
            "kubernetes_lb_traefik_ip": n.lb_traefik,
            "kubernetes_lb_frigate_ip": n.lb_frigate,
            "kubernetes_ingress_allowed_range": str(n.net),
            "kubernetes_talos_config_dir": str(self.config),
            "kubernetes_apps": ["homepage"],
            "sops_age_key_file": str(self.age_key),
            # Not .sops.yaml's, which names the owner's: the lab encrypts its own Secrets (Repository.seal).
            "flux_bootstrap_age_recipients": [self.recipient],
            "flux_sync_url": self.flux_url,
        }

    @property
    def env(self):
        return {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "VENV": str(Path(sys.executable).parents[1]),
            "ANSIBLE_INVENTORY": str(self.inventory),
            "ANSIBLE_VAULT_PASSWORD_FILE": str(self.work / "vault_pass"),
            "ANSIBLE_NOCOLOR": "1",
            "KUBECONFIG": str(self.config / "kubeconfig"),
            "TALOSCONFIG": str(self.config / "talosconfig"),
        }

    def run(self, *cmd, check=True, timeout=600, stdin=None):
        """A command on the workstation: what it prints on stdout, or with check=False its code and everything it
        prints. talosctl warns on stderr of nodes older than itself, which the lab's are until T7."""
        proc = subprocess.run(
            [str(c) for c in cmd],
            **{"env": self.env, "cwd": REPO, "text": True, "timeout": timeout},
            **({"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if check else subprocess.STDOUT,
        )
        if check and proc.returncode:
            said = (proc.stderr or proc.stdout).strip()[-1500:]
            raise LabError(f"{' '.join(map(str, cmd))} exited {proc.returncode}: {said}")
        return proc.stdout if check else (proc.returncode, proc.stdout)

    def just(self, *args, extra=None, timeout=3600):
        """A just recipe that runs a playbook, with the lab's settings where local.yml's would be; (code, output)."""
        given = ["-e", f"@{self.settings}"]
        if extra:
            given += ["-e", json.dumps(extra)]
        started = time.monotonic()
        code, out = self.run("just", *args, *given, check=False, timeout=timeout)
        print(f"$ just {' '.join(args)}{' -e ' + json.dumps(extra) if extra else ''}\n{out}", end="")
        print(f"(exit {code}, {time.monotonic() - started:.0f} s)")
        return code, out

    def talosctl(self, node, *args, **kwargs):
        address = self.network.nodes[node]
        endpoint = self.network.nodes[CONTROLPLANE]
        return self.run("talosctl", "-e", endpoint, "-n", address, *args, **kwargs)

    def talos_json(self, node, *args):
        return json.loads(self.talosctl(node, "get", *args, "-o", "json"))

    def kubectl(self, *args, **kwargs):
        return self.run("kubectl", *args, **kwargs)

    def kube_json(self, *args):
        return json.loads(self.run("kubectl", *args, "-o", "json"))


def certificate_authority(domain):
    """The cluster's CA, as scripts/runbooks/tls.md makes it; (certificate, key), in PEM."""
    key = sh("openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
    everything = "excluded;IP:" + "/".join([str(ipaddress.IPv4Address(0))] * 2) + ",excluded;IP:::/::"
    certificate = subprocess.run(
        [
            *("openssl", "req", "-x509", "-new", "-key", "/dev/stdin", "-days", "2", "-sha256"),
            *("-subj", f"/O=homeserver/CN={domain} lab CA", "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0"),
            *("-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash"),
            *("-addext", f"nameConstraints=critical,permitted;DNS:{domain},{everything}"),
        ],
        **{"input": key, "capture_output": True, "text": True, "check": True},
    ).stdout
    return certificate, key


class Repository:
    """The commit under test, served to Flux as the main of a repository of the lab's own."""

    def __init__(self, work, station, groups=()):
        self.root = Path(work) / "git"
        self.root.mkdir()
        self.station = station
        self.tree = Path(work) / "tree"
        self.ca, key = certificate_authority(DOMAIN)
        self.tested = sh("git", "-C", REPO, "rev-parse", "HEAD").strip()
        sh("git", "clone", "-q", "--no-checkout", REPO, self.tree)
        self.git("checkout", "-q", "-B", "main", self.tested)
        self.seal(CA_FILE, {"tls.crt": self.ca, "tls.key": key})
        self.replaced = [CA_FILE, *(path for group in groups for path in self.app_secrets(group))]
        if groups:
            self.leave_out("infra-monitoring")
        self.git("commit", "-q", "-am", "test(labs): the lab's own Secrets, under the lab's own age key")
        self.commit = self.git("rev-parse", "HEAD").strip()
        self.changed = self.git("diff", "--name-only", self.tested, self.commit).split()
        sh("git", "clone", "-q", "--bare", self.tree, self.root / "homeserver.git")
        self.certificate = Path(work) / "git.crt"
        self.key = Path(work) / "git.key"
        sh(
            *(
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-nodes",
                "-days",
                "2",
            ),
            *("-keyout", self.key, "-out", self.certificate, "-subj", "/CN=lab git"),
            *("-addext", f"subjectAltName=IP:{station.network.gateway}"),
        )

    def git(self, *args):
        who = ("-c", "user.name=lab", "-c", "user.email=lab@example.invalid", "-c", "commit.gpgsign=false")
        return sh("git", "-C", self.tree, *who, *args)

    def leave_out(self, name):
        """One Kustomization of the platform's, never applied. Suspending it in the cluster would do for Flux, but its
        Ready condition then stays a generation behind, and the role's wait for every Kustomization waits for it."""
        path = self.tree / INFRASTRUCTURE
        documents = re.split(r"^---\n", path.read_text(), flags=re.M)
        kept = [d for d in documents if ((yaml.safe_load(d) or {}).get("metadata") or {}).get("name") != name]
        assert len(kept) == len(documents) - 1, f"{name} is not one document of {INFRASTRUCTURE}"
        path.write_text("---\n".join(kept))
        self.replaced.append(INFRASTRUCTURE)

    def app_secrets(self, group):
        """The group's Secrets made anew as k8s/README-secrets.md makes them, their paths: the database and its user
        named after the group, one password for the database in both Secrets that hold it, and everything else drawn."""
        database = secrets.token_urlsafe(24)
        known = {
            **{"MYSQL_DATABASE": group, "MYSQL_USER": group, "MYSQL_PASSWORD": database},
            "PHOTOPRISM_DATABASE_PASSWORD": database,
        }
        paths = sorted(str(p.relative_to(self.tree)) for p in (self.tree / "k8s/apps" / group).glob("*.sops.yaml"))
        for path in paths:
            keys = yaml.safe_load((self.tree / path).read_text())["data"]
            self.seal(path, {key: known.get(key) or secrets.token_urlsafe(24) for key in keys})
        return paths

    def seal(self, path, values):
        """The Secret of `path` with `values` in it, encrypted by sops for the lab's age key, the tracked file's own
        name, namespace and type kept."""
        tracked = yaml.safe_load((self.tree / path).read_text())
        tracked.pop("sops")
        tracked["data"] = {key: base64.b64encode(value.encode()).decode() for key, value in values.items()}
        sealed = self.station.run(
            *("sops", "--config", "/dev/null", "--encrypt", "--age", self.station.recipient),
            *(
                "--encrypted-regex",
                "^(data|stringData)$",
                "--input-type",
                "yaml",
                "--output-type",
                "yaml",
                "/dev/stdin",
            ),
            stdin=yaml.safe_dump(tracked),
        )
        (self.tree / path).write_text(sealed)

    def trust(self, stop):
        """Give Flux the lab's certificate for this repository, the one thing the home cluster, whose repository is on
        GitHub, has no need of: the FluxInstance's own field for it (spec.sync.pullSecret), added once the role has made
        the FluxInstance, under another field manager than the role's, which therefore leaves it alone."""
        kubectl = self.station.kubectl
        while not stop.wait(3):
            if kubectl("get", "fluxinstance", "flux", "-n", "flux-system", check=False)[0]:
                continue
            name = ("generic", "lab-git", "-n", "flux-system")
            kubectl("create", "secret", *name, f"--from-file=ca.crt={self.certificate}", check=False)
            patch = json.dumps({"spec": {"sync": {"pullSecret": "lab-git"}}})
            code, _ = kubectl(
                *("patch", "fluxinstance", "flux", "-n", "flux-system", "--type=merge", "--field-manager=lab"),
                *("-p", patch),
                check=False,
            )
            if code == 0:
                return


@contextlib.contextmanager
def trusting(repository):
    stop = threading.Event()
    thread = threading.Thread(target=repository.trust, args=(stop,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=60)


def answers(address, port, timeout=5):
    """How a TCP connection from the lab's LAN ends: open, refused, or dropped, which is what a firewall does."""
    try:
        socket.create_connection((address, port), timeout=timeout).close()
        return "open"
    except ConnectionRefusedError:
        return "refused"
    except OSError:
        return "dropped"


def wait_for(what, probe, timeout, every=5):
    """The first true answer of `probe`, waiting up to `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = probe()
        if found:
            return found
        time.sleep(every)
    raise LabError(f"no {what} within {timeout} s")


def changed(out):
    """How many tasks the run changed on the cluster's host, from its PLAY RECAP."""
    return int(re.search(r"^homeserver-k8s\s+: ok=\d+\s+changed=(\d+)", out, re.M)[1])
