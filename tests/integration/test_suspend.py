"""Runs the real suspend.yml, as just suspend and just suspend --all run it, when the cluster's API does not answer (the
control plane's address leased to another device), then the real resume.yml as just resume runs it: in a copy of the
tree with a Proxmox-only cluster's local.yml, against the fake Proxmox host (fake_pve_bin/) and fake_talos.py's
kubectl, both first on PATH. The test playbooks apps.yml and haos_power.yml cover each play's role on its own
(test_idempotence.py); this proves the plays together: that the apps' play, when it leaves the apps as they are, lets
the run go on to the VMs.

Needs the project virtualenv. Run: just test idempotence
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "tests" / "policy"))
import fake_pve  # noqa: E402
from helpers import CLUSTER_VARS, PROXMOX_ONLY_CLUSTER_LOCAL_YML, example_tree, resolve_on  # noqa: E402

PLAYBOOK = str(Path(sys.executable).parent / "ansible-playbook")
RECAP = re.compile(r"^(\S+)\s+:\s+ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)", re.MULTILINE)
# The control plane's address in PROXMOX_ONLY_CLUSTER_LOCAL_YML, and Home Assistant's VMID, group_vars/all/haos.yml's.
SERVER = "https://192.0.2.30:6443"
HAOS_VMID = "310"
REFUSED = f"The cluster's API at {SERVER} did not answer within 10 s, so no app was scaled."
REASON = "kubectl: Unable to connect to the server: dial tcp 192.0.2.30:6443: connect: network is unreachable"


def run(tmp_path, playbook, *args):
    """A playbook in the tree, with the arguments just suspend or just resume gives it (--all as
    {"cluster_vms": true}) and the variables the setup's placeholders need; return (return code, {host: changed},
    combined output)."""
    env = {k: v for k, v in os.environ.items() if k != "ANSIBLE_FORCE_COLOR"} | {
        "ANSIBLE_CONFIG": str(tmp_path / "tree" / "ansible.cfg"),
        "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_SHOW_CUSTOM_STATS": "1",
        "PATH": ":".join([str(HERE / "fake_talos_bin"), str(HERE / "fake_pve_bin"), os.environ["PATH"]]),
        "HOME": str(tmp_path / "home"),
        "FAKE_PVE_STATE": str(tmp_path / "pve.json"),
        "FAKE_PVE_PYTHON": sys.executable,
        "FAKE_TALOS_STATE": str(tmp_path / "talos.json"),
        "FAKE_TALOS_PYTHON": sys.executable,
    }
    extra = {
        "ansible_connection": "local",
        "ansible_python_interpreter": sys.executable,
        "talos_config_dir": str(tmp_path / "talos"),
        **CLUSTER_VARS,
    }
    cmd = [PLAYBOOK, "-i", "inventory.example", playbook, "--diff", "-e", json.dumps(extra), *args]
    proc = subprocess.run(cmd, cwd=tmp_path / "tree", env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    out = proc.stdout + proc.stderr
    return proc.returncode, {h: int(c) for h, _, c, _, _ in RECAP.findall(out)}, out


def next_steps(out):
    """What the run recorded as left to do, from the default callback's custom stats (test_idempotence.py's)."""
    for line in out.splitlines():
        if line.startswith("\tRUN: "):
            return json.loads(line[len("\tRUN: ") :]).get("homeserver_next", {})
    return {}


def suspend(tmp_path, *args):
    return run(tmp_path, "suspend.yml", *args)


@pytest.mark.cluster
def test_suspend_all_shuts_the_vms_down_when_the_cluster_api_does_not_answer(tmp_path):
    """Without --all, the run is refused at the apps' play, naming the server it tried and what to do, before any VM
    is touched. With --all, the apps are left as they are and the run says so, then shuts Home Assistant's VM down and
    the cluster's after it, the worker first and the control plane last, and succeeds; its dry run changes nothing,
    and a second run nothing more. Then just resume, without --all, is refused, naming just resume --all, and starts
    no VM."""
    tree = example_tree(tmp_path / "tree", PROXMOX_ONLY_CLUSTER_LOCAL_YML)
    (tmp_path / "home").mkdir()
    (tmp_path / "talos").mkdir()
    (tmp_path / "talos" / "kubeconfig").write_text(yaml.safe_dump({"clusters": [{"cluster": {"server": SERVER}}]}))
    talos = {"nodes": {}, "mutations": 0, "bootstrapped": True, "api_unreachable": True}
    (tmp_path / "talos.json").write_text(json.dumps(talos))
    order = [str(v) for v in resolve_on(tree, "homeserver", "kubernetes_power_order", "-e", json.dumps(CLUSTER_VARS))]
    assert len(order) == 2 and HAOS_VMID not in order, order
    pve = fake_pve.fresh_state()
    pve["vms"] = {vmid: {"config": {}, "pending": {}, "status": "running"} for vmid in [HAOS_VMID, *order]}
    fake_pve.store(tmp_path / "pve.json", pve)

    def host():
        return json.loads((tmp_path / "pve.json").read_text())

    def statuses():
        return {vmid: vm["status"] for vmid, vm in host()["vms"].items()}

    running = dict.fromkeys([HAOS_VMID, *order], "running")
    for check in ((), ("--check",)):
        rc, _, out = suspend(tmp_path, *check)
        assert rc != 0 and f"{REFUSED} {REASON}" in out, out[-3000:]
        assert "just suspend --all shuts them down even so, leaving the apps as they are." in out, out[-3000:]
        assert statuses() == running

    rc, changed, out = suspend(tmp_path, "-e", '{"cluster_vms": true}', "--check")
    assert rc == 0 and changed == {"localhost": 0, "homeserver-k8s": 0, "homeserver": 2}, out[-6000:]
    for line in (
        f"Would leave the apps as they are: the cluster's API at {SERVER} did not answer within 10 s.",
        f"Would shut down VM {HAOS_VMID}.",
        f"Would shut down VM {', '.join(order)}.",
    ):
        assert line in out, out[-6000:]
    assert statuses() == running

    rc, changed, out = suspend(tmp_path, "-e", '{"cluster_vms": true}')
    assert rc == 0 and changed == {"localhost": 0, "homeserver-k8s": 0, "homeserver": 2}, out[-6000:]
    for line in (
        f"Left the apps as they are: the cluster's API at {SERVER} did not answer within 10 s.",
        REASON,
        "The cluster's VMs are shut down next, each by its own orderly shutdown, which stops the apps with it.",
        f"Shut down VM {HAOS_VMID}.",
        f"Shut down VM {', '.join(order)}.",
    ):
        assert line in out, out[-6000:]
    assert host()["shutdowns"] == [HAOS_VMID, *order]
    assert statuses() == dict.fromkeys(running, "stopped")
    text = f"find out why the cluster's API at {SERVER} did not answer: the apps were left as they are"
    assert next_steps(out) == {"cluster": {"api": {"text": text}}}, out[-3000:]

    rc, changed, out = suspend(tmp_path, "-e", '{"cluster_vms": true}')
    assert rc == 0 and changed == {"localhost": 0, "homeserver-k8s": 0, "homeserver": 0}, out[-6000:]
    # The VMs already as asked, in the order Jinja's difference leaves them.
    stopped = ", ".join(sorted(order))
    assert f"VM {HAOS_VMID} already stopped." in out and f"VM {stopped} already stopped." in out, out[-6000:]
    assert host()["shutdowns"] == [HAOS_VMID, *order]

    # The VMs stopped, just resume without --all cannot reach the API either, and says how to start them.
    for check in ((), ("--check",)):
        rc, _, out = run(tmp_path, "resume.yml", *check)
        assert rc != 0 and f"{REFUSED} {REASON}" in out, out[-3000:]
        assert "just resume --all starts them first, then waits for every node." in out, out[-3000:]
        assert statuses() == dict.fromkeys(running, "stopped")
