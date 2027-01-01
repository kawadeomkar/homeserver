"""Every fake, started and seeded as the tests seed it, and the shapes of its answers to just contracts' reads.

just contracts (contracts.yml) runs this on the workstation for the fakes' side of its comparison: each fake on a port
of its own, on loopback, its state and certificates in a temporary directory that goes with the run, read by the same
code that reads the machines (roles/contracts/module_utils/contract_reads.py). It prints {system: {read: {"shape": ...}
or {"unread": why}}} as JSON. No machine is reached and nothing is written in the repository.

    python tests/integration/contract_fakes.py

The seeds are test_status.py's, each a machine as this repository leaves it, filled in where a list would be empty: an
empty list says nothing of what it holds. test_contracts.py runs a second set of these fakes as the machines.
"""

import contextlib
import hashlib
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tests" / "policy"), str(ROOT / "tests")]

import ansible.module_utils  # noqa: E402

# The modules import their role's module_utils as ansible.module_utils.<name>, as Ansible ships them.
for _utils in sorted(ROOT.glob("roles/*/module_utils")):
    if str(_utils) not in ansible.module_utils.__path__:
        ansible.module_utils.__path__.append(str(_utils))

import certs  # noqa: E402
import fake_opnsense  # noqa: E402
import fake_truenas  # noqa: E402
import test_status as seeds  # noqa: E402
from ansible.module_utils import contract_reads as reads  # noqa: E402

# The cluster's nodes and the Proxmox host, at local.yml.example's addresses.
NODES = [seeds.CONTROL_PLANE, "192.0.2.31"]
PROXMOX = "192.0.2.20"
POLICY = """// A tailnet's policy in the shape roles/tailscale_policy renders.
{
  "tagOwners": {"tag:example": ["autogroup:admin"]},
  "autoApprovers": {"routes": {"192.0.2.0/24": ["tag:example"]}},
  "hosts": {"nas": "192.0.2.10"},
  "grants": [{"src": ["autogroup:member"], "dst": ["nas"], "ip": ["tcp:443"]}],
  "ssh": [{"action": "check", "src": ["autogroup:member"], "dst": ["autogroup:self"], "users": ["autogroup:nonroot"]}],
  "tests": [{"src": "someone@example.com", "accept": ["nas:443"]}],
}
"""
LOCK = {"aclsExternallyManagedOn": True, "aclsExternalLink": "https://example.com/policy"}


def seed_nas(path):
    """The NAS with every section of just status to show, and one of each thing roles/truenas makes."""
    seeds.seed_nas(path)
    seeds.seed_macs(path)
    seeds.seed_details(path)
    fake = fake_truenas.FakeTrueNAS(path)
    fake.load()
    fake.s["alerts"] = [
        {
            "uuid": "1",
            "klass": "ScrubPaused",
            "level": "WARNING",
            "formatted": "A scrub is paused.",
            "text": "A scrub is paused.",
            "datetime": fake_truenas.date(time.time()),
            "dismissed": False,
        }
    ]
    # An alert service as roles/truenas makes one, and one it never touches, whose attributes are not all text, as a
    # real NAS's were on 2026-12-31: of TrueNAS's kinds, only an SNMP trap has a number and a boolean among them. And a
    # network change waiting for its check-in, which a NAS answers with the seconds left, and otherwise with null,
    # which the read allows.
    fake.s["alert_services"] = [
        {
            "id": 1,
            "name": "homeserver",
            "type__title": "Email",
            "attributes": {"type": "Mail", "email": "admin@example.com"},
            "level": "WARNING",
            "enabled": True,
        },
        {
            "id": 2,
            "name": "traps",
            "type__title": "SNMP Trap",
            "attributes": {"type": "SNMPTrap", "host": "192.0.2.50", "port": 162, "v3": False, "community": None},
            "level": "CRITICAL",
            "enabled": False,
        },
    ]
    fake.s["checkin_waiting"] = 60
    # The Macs' shares refuse the Proxmox host's address, as group_vars/nas/timemachine.yml makes them.
    for share in fake.s["smb_shares"]:
        share["options"]["hostsdeny"] = [PROXMOX]
    fake.save()


def seed_router(path):
    """The router as roles/opnsense leaves it, Dnsmasq serving the LAN."""
    seeds.seed_router({"state": path, "calls": path.with_suffix(".calls")}, backed_up=False)


def seed_proxmox(path):
    """The host with this setup's VMs and storages, the boot delay roles/proxmox_storage sets with a NAS, a container
    no role made, as a host may have, and two nightly backups among its tasks."""
    container = {"vmid": 200, "name": "other", "status": "running"}
    seeds.seed(path, containers=[container], node={"startall-onboot-delay": 120})
    seeds.seed_backups(path, [(1, {}), (0, {})])


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait(proc, port):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and proc.poll() is None:
        with contextlib.suppress(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        time.sleep(0.1)
    raise RuntimeError(f"{proc.args[1]} did not start")


def seed_cluster(path):
    """just status's cluster, whose test asks the control plane alone, with the worker answering talosctl too."""
    seeds.seed_cluster(path)
    state = json.loads(path.read_text())
    state["nodes"] = {node: {"mode": "configured"} for node in NODES}
    path.write_text(json.dumps(state))


@contextlib.contextmanager
def running(work):
    """{system: how contract_read reaches its fake}, every fake seeded in `work` and running until the block ends."""
    work = Path(work)
    ca, cert, key = certs.ca_and_server(work, "contracts")
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    states = {"nas": work / "nas.json", "router": work / "router.json", "tailnet": work / "tailnet.json"}
    seed_nas(states["nas"])
    seed_router(states["router"])
    secret = os.urandom(8).hex()
    client = {"client_id": "contracts", "client_secret": secret, "policy": POLICY, "settings": LOCK}
    states["tailnet"].write_text(json.dumps(client))
    seed_proxmox(work / "pve.json")
    seed_cluster(work / "talos.json")
    seeds.credentials(work / "talos")

    programs = {
        "nas": ("fake_truenas.py", "--call-log"),
        "router": ("fake_opnsense.py", "--call-log"),
        "tailnet": ("fake_tailscale_api.py", "--log"),
    }
    procs, ports = [], {}
    try:
        for system, (program, log) in programs.items():
            ports[system] = free_port()
            command = [sys.executable, HERE / program, "--port", str(ports[system]), "--cert", cert, "--key", key]
            command += ["--state", states[system], log, work / f"{system}.jsonl"]
            procs.append(subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            _wait(procs[-1], ports[system])
        pve, talos = (f"{HERE / name}{os.pathsep}{os.environ['PATH']}" for name in ("fake_pve_bin", "fake_talos_bin"))
        yield {
            "nas": {"hosts": ["127.0.0.1"], "port": ports["nas"], "key": fake_truenas.API_KEY, "cert_sha256": pin},
            "router": {
                "hosts": ["127.0.0.1"],
                "port": ports["router"],
                "key": fake_opnsense.API_KEY,
                "secret": fake_opnsense.API_SECRET,
                "cert_sha256": pin,
            },
            "tailnet": {
                "url": f"https://127.0.0.1:{ports['tailnet']}/api/v2",
                "ca": str(ca),
                "key": "contracts",
                "secret": secret,
            },
            "proxmox": {
                "env": {
                    **os.environ,
                    "PATH": pve,
                    "FAKE_PVE_STATE": str(work / "pve.json"),
                    "FAKE_PVE_PYTHON": sys.executable,
                }
            },
            "cluster": {
                "nodes": NODES,
                "talosconfig": str(work / "talos" / "talosconfig"),
                "env": {
                    **os.environ,
                    "PATH": talos,
                    "FAKE_TALOS_STATE": str(work / "talos.json"),
                    "FAKE_TALOS_PYTHON": sys.executable,
                },
            },
        }
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            proc.wait(timeout=10)


def read_all(given):
    """{system: contract_reads.shapes} of every system `given` reaches."""
    return {system: reads.shapes(system, {"validate_certs": False, **given[system]}) for system in reads.SYSTEMS}


def main():
    with tempfile.TemporaryDirectory() as work, running(work) as given:
        print(json.dumps(read_all(given)))


if __name__ == "__main__":
    main()
