"""Runs just contracts' real playbook, contracts.yml, with a second set of the fakes as the machines.

The fakes' side is the playbook's own: contract_fakes.py, run as the owner's run does. The machines' side is the same
fakes started again by this test, reached as the machines are: the NAS and the router through their APIs with their
certificates pinned, the Proxmox host's commands and talosctl from PATH, Tailscale's API with its CA. So the fakes
against themselves must show nothing, and what a test then alters in a machine's state is all a run may show. No real
machine is reached: every address is loopback's or the fakes'.

Run: just test idempotence
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tests" / "policy")]
import contract_fakes  # noqa: E402
import fake_opnsense  # noqa: E402
import fake_truenas  # noqa: E402
from helpers import CLUSTER_VARS, example_tree  # noqa: E402

BIN = Path(sys.executable).parent
SYSTEMS = ["nas", "proxmox", "router", "tailnet", "cluster"]


@pytest.fixture
def tree(tmp_path):
    """The repository's playbooks, roles and group_vars with local.yml.example, a NAS and a cluster, its ansible.cfg's
    module_utils, and the fakes, which contracts.yml starts from the tree."""
    root = example_tree(tmp_path / "tree")
    setting = re.search(r"(?m)^module_utils = .*$", (ROOT / "ansible.cfg").read_text())[0]
    (root / "ansible.cfg").write_text(f"[defaults]\nretry_files_enabled = false\n{setting}\n")
    (root / "tests").symlink_to(ROOT / "tests")
    (tmp_path / "home").mkdir()
    return root


@pytest.fixture
def machines(tmp_path):
    """The second set of fakes: how each is reached, and the directory their states are in."""
    work = tmp_path / "machines"
    work.mkdir()
    with contract_fakes.running(work) as given:
        yield given, work


def contracts(tree, machines, *args, **more):
    """contracts.yml against the second set of fakes: (exit code, output)."""
    given, work = machines
    nas, router, tailnet = given["nas"], given["router"], given["tailnet"]
    fakes = [str(HERE / "fake_talos_bin"), str(HERE / "fake_pve_bin")]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANSIBLE_", "FAKE_"))} | {
        "ANSIBLE_CONFIG": str(tree / "ansible.cfg"),
        "ANSIBLE_STDOUT_CALLBACK": "default",
        "ANSIBLE_NOCOLOR": "1",
        "HOME": str(tree.parent / "home"),
        "PATH": ":".join([*fakes, str(BIN), os.environ["PATH"]]),
        "FAKE_PVE_STATE": str(work / "pve.json"),
        "FAKE_PVE_PYTHON": sys.executable,
        "FAKE_TALOS_STATE": str(work / "talos.json"),
        "FAKE_TALOS_PYTHON": sys.executable,
    }
    extra = {
        "ansible_connection": "local",
        "ansible_python_interpreter": sys.executable,
        **CLUSTER_VARS,
        "opnsense_address": "127.0.0.1",
        "truenas_api_hosts": nas["hosts"],
        "truenas_api_port": nas["port"],
        "truenas_api_key": nas["key"],
        "truenas_api_cert_sha256": nas["cert_sha256"],
        "opnsense_api_port": router["port"],
        "opnsense_api_key": router["key"],
        "opnsense_api_secret": router["secret"],
        "opnsense_api_cert_sha256": router["cert_sha256"],
        "tailscale_enabled": True,
        "vault_tailscale_policy_client_id": tailnet["key"],
        "vault_tailscale_policy_client_secret": tailnet["secret"],
        "tailscale_policy_api": tailnet["url"],
        "tailscale_policy_api_ca": tailnet["ca"],
        "talos_config_dir": str(work / "talos"),
        **more,
    }
    command = [str(BIN / "ansible-playbook"), "-i", "inventory.example", "contracts.yml", "--check", *args]
    done = subprocess.run(
        [*command, "-e", json.dumps(extra)], cwd=tree, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    return done.returncode, done.stdout + done.stderr


def reported(out):
    """The report's lines, as the debug task printed them."""
    found = re.search(r'TASK \[contracts : report \| Say how the answers differ\].*?"msg": (\[.*?\n    \])', out, re.S)
    assert found, out[-4000:]
    return json.loads(found[1])


def altered(path, change):
    state = json.loads(path.read_text())
    change(state)
    path.write_text(json.dumps(state))


def test_the_fakes_against_themselves_show_nothing(tree, machines):
    """Every read of every system is made on both sides and none differs: the report says so and the run passes."""
    rc, out = contracts(tree, machines)
    lines = reported(out)
    assert rc == 0, out[-4000:]
    # Every read compares something: a fake that answers an empty list proves nothing, and its seed needs filling in.
    assert re.fullmatch(r"0 differences in \d+ reads", lines[0]), lines
    assert len(lines) == 1 + len(SYSTEMS) and all(": the same in " in line for line in lines[1:]), lines
    listed = sum(len(listed) for listed in contract_fakes.reads.READS.values())
    assert lines[0].split()[3] == str(listed), "a read of the list was not made"
    assert (machines[1] / "nas.jsonl").exists(), "the NAS's stand-in logs its calls here"
    assert "homeserver_next" not in out or "differ" not in out.split("PLAY RECAP")[1], out[-2000:]


def test_a_field_renamed_a_type_changed_and_a_key_removed_are_the_three_paths_shown(tree, machines):
    """Three changes a release might make, in the NAS's answers: exactly their three paths are said, with the read, its
    role and both sides' types, the run fails, and no secret, address or value of the machines' is in the output."""

    def change(state):
        state["smb"]["work_group"] = state["smb"].pop("workgroup")
        state["nfs"]["servers"] = str(state["nfs"]["servers"])
        del state["mail"]["fromname"]

    altered(machines[1] / "nas.json", change)
    rc, out = contracts(tree, machines, "-e", '{"types": "nas,tailnet"}')
    lines = reported(out)
    assert rc != 0, out[-4000:]
    assert lines[0].startswith("3 differences in "), lines
    assert [line for line in lines if line.startswith("  ")] == [
        "  mail.config (roles: truenas): fromname: string in the fake, missing on the machine",
        "  nfs.config (roles: truenas): servers: number in the fake, string on the machine",
        "  smb.config (roles: truenas): workgroup: string in the fake, missing on the machine",
    ]
    assert len(lines) == 6 and "work_group" not in out, "only the machines named, and never the machine's own key"
    secrets = [fake_truenas.API_KEY, fake_opnsense.API_SECRET, machines[0]["tailnet"]["secret"]]
    assert not [secret for secret in secrets if secret in out]
    assert "WORKGROUP" not in out and "3 answers differ" in out, out[-3000:]


def test_a_machine_that_does_not_answer_is_said_and_fails_the_run(tree, machines):
    """The router's port closed, and a NAS that presents another certificate, which is sent no key: each said once, in
    this role's words, and the others compared all the same."""
    rc, out = contracts(
        tree, machines, opnsense_api_port=contract_fakes.free_port(), truenas_api_cert_sha256=":".join(["00"] * 32)
    )
    lines = reported(out)
    assert rc != 0, out[-4000:]
    assert "the NAS and fake_truenas.py: not compared: no login (TrueNASCertificateError)" in lines, lines
    assert "the router and fake_opnsense.py: not compared: no answer (OPNsenseConnectionError)" in lines, lines
    assert any(line.startswith("the Proxmox host and fake_pve.py: the same") for line in lines), lines
    assert not (machines[1] / "nas.jsonl").exists(), "the NAS's stand-in was called"


def test_a_read_the_machine_answers_with_nothing_is_said_and_never_counted_the_same(tree, machines):
    """A host with no container answers the containers' read with an empty list, which proves nothing either way: the
    read is named as having nothing to compare, the host is not called the same in it, and the run passes."""
    altered(machines[1] / "pve.json", lambda state: state.update(containers=[]))
    rc, out = contracts(tree, machines, "-e", '{"types": "proxmox"}')
    lines = reported(out)
    assert rc == 0, out[-4000:]
    assert re.fullmatch(r"0 differences in \d+ reads, 1 with nothing to compare", lines[0]), lines
    assert lines[1].startswith("the Proxmox host and fake_pve.py: the same in ") and lines[1].endswith(
        ", 1 with nothing to compare"
    ), lines
    assert lines[2:] == ["  /nodes/{node}/lxc (roles: proxmox_vm): nothing to compare: the machine answered nothing"]


def test_asking_for_a_machine_the_setup_lacks_fails_the_run(tree, machines):
    """just contracts tailnet with no policy client in the vault reads nothing, which is no pass."""
    rc, out = contracts(tree, machines, "-e", '{"types": "tailnet"}', vault_tailscale_policy_client_id="")
    assert reported(out) == ["No machine was read."]
    assert rc != 0 and "this setup has none of the machines asked for" in out, out[-3000:]


def test_just_contracts_refuses_a_system_it_does_not_know(tmp_path):
    """In a checkout of its own, as every test runs just, which holds no vault or local.yml should the refusal break."""
    if shutil.which("just") is None:
        pytest.skip("just is not on PATH")
    shutil.copy(ROOT / "justfile", tmp_path / "justfile")
    env = {k: v for k, v in os.environ.items() if k not in {"VENV", "SETUPS"}} | {"VENV": sys.prefix}
    done = subprocess.run(
        ["just", "contracts", "printer"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 3, done.stdout + done.stderr
    assert "just contracts knows no printer: it takes nas proxmox router tailnet cluster" in done.stderr
