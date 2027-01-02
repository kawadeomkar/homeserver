"""The roles keep the conventions roles/CLAUDE.md sets for them.

- Every role default has an entry in meta/argument_specs.yml with the same default, and every entry a default.
- Each custom module's DOCUMENTATION, with its doc fragments merged in, matches the argument spec its main()
  builds: names, types, defaults, choices, required, and the same for suboptions.
- Each custom module documents its check-mode, diff-mode and platform support as `attributes`, and the
  check-mode support it documents is what its AnsibleModule declares.
- The tracked configuration and examples pass the roles' argument specs and input checks: site.yml runs
  with only the always-tagged validation, against inventory.example, in each of the four setups two switches
  make, with and without a NAS and with and without a cluster: local.yml.example (its placeholders filled in),
  the example without its Kubernetes section, and a local.yml that names only the Proxmox host, with and
  without one, where the NAS play must end by itself. Without a NAS, the storage both VM classes use is the
  one local.yml names, which no tracked file overrides. A TrueNAS section that keeps other settings but gives
  no address stops both playbooks, and so does nas_present given on the command line; an incomplete
  Kubernetes section stops them too, with a message per problem. Deleting the truenas host from the
  inventory, which inventory.example advises against, still gives a working run without a NAS.
- Every task that calls a custom module passes only options the module accepts. ansible-lint's args rule
  cannot import a module that imports its role's module_utils (the TrueNAS and OPNsense modules), so
  nothing else checks theirs, and a task that calls one carries `# noqa: args`: the failed import stopped
  the rule for the rest of the file.
- Every option whose name looks like a secret is no_log, in the modules and in the roles' argument specs.
  The idempotence tests cannot see a missing no_log: at default verbosity Ansible prints neither a
  module's arguments nor its results.

What a module passes to AnsibleModule is captured by running its main() with AnsibleModule replaced, so
nothing connects anywhere.
"""

import contextlib
import importlib.util
import json
import re
from pathlib import Path
from unittest import mock

import ansible.module_utils
import jinja2
import pytest
import yaml
from ansible.plugins.loader import fragment_loader, init_plugin_loader
from ansible.utils.collection_loader import AnsibleCollectionConfig
from ansible.utils.plugin_docs import get_docstring
from helpers import (
    CLUSTER_ARGS,
    CLUSTER_VARS,
    PROXMOX_ONLY_CLUSTER_LOCAL_YML,
    PROXMOX_ONLY_LOCAL_YML,
    ansible_cli,
    as_local_yml,
    blank_nas_local_yml,
    example,
    example_tree,
    example_without_kubernetes,
    mac,
    resolve_on,
)

ROOT = Path(__file__).resolve().parents[2]
ROLES = sorted(path.parents[1] for path in ROOT.glob("roles/*/meta/argument_specs.yml"))
MODULES = sorted(ROOT.glob("roles/*/library/*.py"))
# The Talos release the pins name, which the ISO's file name and the nodes' version resolve to.
TALOS_VERSION = yaml.safe_load((ROOT / "group_vars" / "all" / "kubernetes.yml").read_text())["talos_version"]

# ansible-test's no-log-needed pattern: option names that look like secrets.
SECRET_NAME = re.compile(r"pass(?!ive)|secret|token|key", re.IGNORECASE)
# Options whose names match it but hold nothing secret, as (module or role, option): why.
NOT_SECRET = {
    ("truenas_resource", "key"): "the names of the fields that identify an entry",
    ("flux_bootstrap", "flux_bootstrap_age_key_file"): "the key file's path; the role reads the key, never prints it",
    ("talos", "talos_secrets_file"): "the bundle's path; the role reads the bundle under no_log, never prints it",
    ("proxmox_tailscale", "proxmox_tailscale_keyring"): "the path of Tailscale's public signing key",
    ("proxmox_tailscale", "proxmox_tailscale_keyring_sha256"): "the checksum of Tailscale's public signing key",
    ("status_read", "api_token_id"): "the Proxmox API token's name; its secret is api_token_secret, no_log",
    ("status", "status_proxmox_token_id"): "the Proxmox API token's name; its secret is status_proxmox_token_secret",
}

# The modules import their role's module_utils as ansible.module_utils.<name>, as Ansible ships them.
for _utils in sorted(ROOT.glob("roles/*/module_utils")):
    if str(_utils) not in ansible.module_utils.__path__:
        ansible.module_utils.__path__.append(str(_utils))


class _Captured(Exception):
    pass


def module_settings(path):
    """What a custom module's main() passes to AnsibleModule, captured before AnsibleModule would run."""
    spec = importlib.util.spec_from_file_location(f"_test_roles_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    captured = {}

    def capture(*args, **kwargs):
        captured.update(kwargs)
        if args:
            captured["argument_spec"] = args[0]
        raise _Captured

    with mock.patch.object(module, "AnsibleModule", capture), contextlib.suppress(_Captured):
        module.main()
    assert captured.get("argument_spec"), f"{path.name}: main() never built an AnsibleModule"
    return captured


def module_spec(path):
    """The argument spec a custom module's main() builds."""
    return module_settings(path)["argument_spec"]


def module_doc(path):
    """A custom module's DOCUMENTATION, with its role's doc fragments merged in, as ansible-doc shows it."""
    # The ansible CLIs set up the collection loader that resolves ansible.builtin.* fragments; a test has to.
    if AnsibleCollectionConfig.collection_finder is None:
        init_plugin_loader()
    fragments = path.parents[1] / "doc_fragments"
    if fragments.is_dir():
        fragment_loader.add_directory(str(fragments))
    doc = get_docstring(str(path), fragment_loader, is_module=True)[0]
    assert doc, f"{path.name}: no DOCUMENTATION"
    return doc


def mismatches(documented, spec, where=""):
    """How a module's documented options differ from its argument spec."""
    problems = []
    for name in sorted(set(documented) | set(spec)):
        if name not in spec:
            problems.append(f"{where}{name}: documented, but not in the argument spec")
            continue
        if name not in documented:
            problems.append(f"{where}{name}: in the argument spec, but not documented")
            continue
        doc, arg = documented[name] or {}, spec[name]
        for field, doc_value, arg_value in (
            ("type", doc.get("type", "str"), arg.get("type", "str")),
            ("elements", doc.get("elements"), arg.get("elements")),
            ("default", doc.get("default"), arg.get("default")),
            ("required", bool(doc.get("required")), bool(arg.get("required"))),
            ("choices", sorted(doc.get("choices") or [], key=str), sorted(arg.get("choices") or [], key=str)),
            ("aliases", sorted(doc.get("aliases") or []), sorted(arg.get("aliases") or [])),
        ):
            if doc_value != arg_value:
                problems.append(
                    f"{where}{name}: {field} is {doc_value!r} in the documentation, {arg_value!r} in the spec"
                )
        if doc.get("suboptions") or arg.get("options"):
            problems += mismatches(doc.get("suboptions") or {}, arg.get("options") or {}, f"{where}{name}.")
    return problems


def options_in(spec, prefix=""):
    """(dotted name, name, option) for every option in an argument spec, suboptions included."""
    for name, option in spec.items():
        yield f"{prefix}{name}", name, option
        yield from options_in(option.get("options") or {}, f"{prefix}{name}.")


def tasks_in(tasks):
    """Every task in a task list, including those inside blocks."""
    for task in tasks or []:
        if isinstance(task, dict):
            yield task
            for section in ("block", "rescue", "always"):
                yield from tasks_in(task.get(section))


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_role_defaults_match_argument_specs(role):
    options = yaml.safe_load((role / "meta" / "argument_specs.yml").read_text())["argument_specs"]["main"]["options"]
    defaults = yaml.safe_load((role / "defaults" / "main.yml").read_text()) or {}
    assert sorted(set(defaults) - set(options)) == [], "defaults with no argument-spec entry"
    assert sorted(set(options) - set(defaults)) == [], "argument-spec entries with no default"
    differ = {name: (value, options[name].get("default")) for name, value in defaults.items()}
    assert {name: pair for name, pair in differ.items() if pair[0] != pair[1]} == {}, (
        "defaults/main.yml and the argument spec disagree (defaults, spec)"
    )


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.stem)
def test_module_docs_match_argspec(path):
    assert mismatches(module_doc(path).get("options") or {}, module_spec(path)) == []


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.stem)
def test_module_attributes_match_ansible_module(path):
    attributes = module_doc(path).get("attributes") or {}
    assert sorted({"check_mode", "diff_mode", "platform"} - set(attributes)) == [], "attributes not documented"
    for name in ("check_mode", "diff_mode"):
        assert attributes[name].get("support") in {"full", "partial", "none"}, f"{name}: no valid support level"
    supports_check_mode = module_settings(path).get("supports_check_mode", False)
    assert (attributes["check_mode"]["support"] != "none") == supports_check_mode, (
        f"check_mode is documented as {attributes['check_mode']['support']!r}, "
        f"but AnsibleModule has supports_check_mode={supports_check_mode}"
    )


# local.yml.example without its Kubernetes section, and the line that turns on remote access through Tailscale,
# which it leaves commented.
EXAMPLE_LOCAL_YML = example_without_kubernetes()
TAILSCALE_LOCAL_YML = "tailscale_advertise_routes: [192.0.2.0/24]\ntailscale_login: you@example.com\n"
TAILSCALE_CHECK = "TASK [proxmox_tailscale : Check the role's inputs]"
# The tailnet's policy, which proxmox.yml renders first, on localhost, with Tailscale on; without, its play says why.
POLICY_CHECK = "TASK [tailscale_policy : Check the role's inputs]"
POLICY_SKIPPED = "no tailnet policy to render"


def argspec_pass(tree, playbook="site.yml", *extra):
    """Run `playbook` with only the tasks tagged `always`: the argument-spec validation Ansible adds to each
    role, and the roles' and playbooks' own input checks. truenas_info, opnsense_info and opnsense_privileges, also
    always, would connect to the NAS and the router."""
    return ansible_cli(
        tree,
        "ansible-playbook",
        *["-i", "inventory.example", playbook, "--tags", "__argspec_only__"],
        *["--skip-tags", "truenas_info,opnsense_info,opnsense_privileges", "-e", "ansible_connection=local"],
        *["-e", "vault_truenas_api_key=stub"],
        *["-e", "vault_opnsense_api_key=stub", "-e", "vault_opnsense_api_secret=stub"],
        *["-e", "vault_opnsense_backup_password=stub"],
        *["-e", "vault_truenas_mail_password=stub", "-e", "vault_haos_owner_password=stub-password", *extra],
    )


NAS_PLAY_RUNS = ["validate | Check the connection settings", "skipping: [truenas]"]
NAS_PLAY_ENDS = ["Skip the NAS when local.yml gives it no address", "ok: [truenas]"]
NAS_ROLE = ["TASK [truenas :", "validate | Check the connection settings"]
# What the Proxmox play says when a VM has no backup: without a NAS, a cluster and no vm_backup_storage.
NO_BACKUP = "are not backed up, because this setup has no NAS"


# Two switches, four setups: a NAS or not (the NAS addresses), a cluster or not (the node addresses). Each
# states how many roles validate their arguments.
@pytest.mark.parametrize(
    ("local_yml", "extra", "validations", "present", "absent"),
    [
        pytest.param(
            None, CLUSTER_ARGS, 11, [*NAS_PLAY_RUNS, TAILSCALE_CHECK], [NO_BACKUP, POLICY_CHECK], id="nas-cluster-haos"
        ),
        pytest.param(EXAMPLE_LOCAL_YML, (), 7, [*NAS_PLAY_RUNS, TAILSCALE_CHECK], [NO_BACKUP, POLICY_CHECK], id="nas"),
        pytest.param(
            EXAMPLE_LOCAL_YML + TAILSCALE_LOCAL_YML,
            (),
            8,
            [NAS_PLAY_RUNS[0], TAILSCALE_CHECK, POLICY_CHECK],
            [NO_BACKUP, POLICY_SKIPPED],
            id="nas-tailscale",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            CLUSTER_ARGS,
            10,
            [*NAS_PLAY_ENDS, NO_BACKUP, TAILSCALE_CHECK],
            NAS_ROLE,
            id="proxmox-only-cluster-haos",
        ),
        pytest.param(
            PROXMOX_ONLY_LOCAL_YML, (), 6, [*NAS_PLAY_ENDS, TAILSCALE_CHECK], [*NAS_ROLE, NO_BACKUP], id="proxmox-only"
        ),
        pytest.param(
            PROXMOX_ONLY_LOCAL_YML + f'haos_mac: "{mac(9)}"\n',
            (),
            8,
            [*NAS_PLAY_ENDS, NO_BACKUP, TAILSCALE_CHECK],
            NAS_ROLE,
            id="proxmox-only-haos",
        ),
        pytest.param(
            PROXMOX_ONLY_LOCAL_YML + TAILSCALE_LOCAL_YML,
            (),
            7,
            [NAS_PLAY_ENDS[0], TAILSCALE_CHECK, POLICY_CHECK],
            ["TASK [truenas :", NO_BACKUP, POLICY_SKIPPED],
            id="proxmox-only-tailscale",
        ),
        pytest.param(
            blank_nas_local_yml(), (), 6, NAS_PLAY_ENDS, [*NAS_ROLE, NO_BACKUP], id="proxmox-only-blank-values"
        ),
    ],
)
def test_examples_satisfy_argument_specs(tmp_path, local_yml, extra, validations, present, absent):
    """The tracked configuration passes every role's checks in each setup: with local.yml.example for
    local.yml (its MAC and repository placeholders filled in), without its Kubernetes section, and with a
    local.yml that names only the Proxmox host, with a Kubernetes section or without, or leaves every TrueNAS
    value blank, where the NAS play must end before its role runs."""
    rc, out = argspec_pass(example_tree(tmp_path, local_yml), "site.yml", *extra)
    assert rc == 0, out[-3000:]
    assert out.count("Validating arguments against arg spec 'main'") == validations, out[-3000:]
    for text in present:
        assert text in out, f"{text!r} missing\n{out[-3000:]}"
    for text in absent:
        assert text not in out, f"{text!r} present\n{out[-3000:]}"


@pytest.mark.parametrize("playbook", ["site.yml", "proxmox.yml"])
def test_nas_settings_without_an_address_are_refused(tmp_path, playbook):
    """A TrueNAS section that keeps its other settings but has no address, as a misspelt address leaves it,
    stops both playbooks before any role runs, instead of passing for a setup without a NAS."""
    example = (ROOT / "group_vars" / "all" / "local.yml.example").read_text()
    misspelt = re.sub(r"^truenas_static_address:", "truenas_static_adress:", example, flags=re.MULTILINE)
    misspelt = re.sub(r"^truenas_bootstrap_address:.*\n", "", misspelt, flags=re.MULTILINE)
    assert "\ntruenas_static_adress:" in misspelt and "\ntruenas_bootstrap_address:" not in misspelt
    rc, out = argspec_pass(example_tree(tmp_path, misspelt), playbook)
    assert rc != 0, out[-3000:]
    assert "but neither truenas_static_address nor truenas_bootstrap_address" in out, out[-3000:]
    assert "truenas_gateway" in out, out[-3000:]
    assert "TASK [truenas :" not in out and "TASK [proxmox_" not in out, out[-3000:]


def test_inventory_without_the_nas_host(tmp_path):
    """inventory.example says to keep the truenas host without a NAS, but a user who deletes it still gets a
    working run: the NAS play matches no host, and the Proxmox play runs as it does without a NAS."""
    tree = example_tree(tmp_path, PROXMOX_ONLY_LOCAL_YML)
    inventory = tree / "inventory.example"
    inventory.write_text(re.sub(r"^truenas\n", "", inventory.read_text(), flags=re.MULTILINE))
    rc, out = argspec_pass(tree)
    assert rc == 0, out[-3000:]
    assert "skipping: no hosts matched" in out, out[-3000:]
    assert out.count("Validating arguments against arg spec 'main'") == 6, out[-3000:]


@pytest.mark.parametrize(
    "playbook", ["site.yml", "talos-upgrade.yml", "etcd-snapshot.yml", "suspend.yml", "resume.yml"]
)
@pytest.mark.parametrize(
    ("local_yml", "extra", "refused"),
    [
        pytest.param(PROXMOX_ONLY_LOCAL_YML, (), False, id="no-cluster"),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            ("-e", json.dumps({k: v for k, v in CLUSTER_VARS.items() if k != "haos_mac"})),
            True,
            id="cluster",
        ),
    ],
)
def test_inventory_without_the_kubernetes_group(tmp_path, playbook, local_yml, extra, refused):
    """An inventory made before the cluster has no kubernetes group. Without a cluster it still works; with one the
    run is refused before any VM is made, rather than creating the VMs and matching no host to build Talos on, and
    an upgrade, a snapshot, just suspend or just resume is refused rather than matching no host and ending without a
    word. (Home Assistant's VM, left out here, needs no such group.)"""
    tree = example_tree(tmp_path, local_yml)
    inventory = tree / "inventory.example"
    inventory.write_text(re.sub(r"(?ms)^# The Kubernetes cluster.*\Z", "", inventory.read_text()))
    assert "kubernetes" not in inventory.read_text()
    rc, out = argspec_pass(tree, playbook, *extra)
    assert (rc != 0) == refused, out[-3000:]
    if refused:
        assert "add [kubernetes] and homeserver-k8s to" in out and "TASK [proxmox_vm" not in out, out[-3000:]


@pytest.mark.parametrize("playbook", ["talos-upgrade.yml", "etcd-snapshot.yml"])
@pytest.mark.parametrize(
    ("local_yml", "extra", "skipped"),
    [
        pytest.param(None, CLUSTER_ARGS, False, id="nas-cluster"),
        pytest.param(PROXMOX_ONLY_CLUSTER_LOCAL_YML, CLUSTER_ARGS, False, id="proxmox-only-cluster"),
        pytest.param(EXAMPLE_LOCAL_YML, (), True, id="no-cluster"),
    ],
)
def test_cluster_playbooks_pass_their_checks(tmp_path, playbook, local_yml, extra, skipped):
    """The upgrade and snapshot playbooks check the same settings as kubernetes.yml, and pass them in each setup;
    without a cluster they say so and end."""
    rc, out = argspec_pass(example_tree(tmp_path, local_yml), playbook, *extra)
    assert rc == 0, out[-3000:]
    assert ("so this setup has no cluster" in out) == skipped, out[-3000:]


@pytest.mark.parametrize("playbook", ["site.yml", "proxmox.yml"])
def test_nas_present_cannot_be_set(tmp_path, playbook):
    """nas_present is worked out from the addresses. Given with -e it is a string, and "false" would count as
    true, so each playbook's guard refuses it rather than run with the NAS it was meant to turn off. In site.yml
    the NAS play's guard stops the whole run, since that play has no host left."""
    rc, out = argspec_pass(example_tree(tmp_path), playbook, "-e", "nas_present=false")
    assert rc != 0, out[-3000:]
    assert "nas_present is worked out from the NAS addresses" in out, out[-3000:]
    assert "TASK [truenas :" not in out and "TASK [proxmox_" not in out, out[-3000:]


@pytest.mark.parametrize(
    ("local_yml", "setting", "storage"),
    [
        pytest.param(PROXMOX_ONLY_LOCAL_YML, "", "local-lvm", id="lvm-default"),
        pytest.param(
            PROXMOX_ONLY_LOCAL_YML, "proxmox_local_vm_storage: local-zfs\n", "local-zfs", id="zfs-from-local-yml"
        ),
        pytest.param(PROXMOX_ONLY_LOCAL_YML, "proxmox_local_vm_storage:\n", "local-lvm", id="blank-is-unset"),
        pytest.param(PROXMOX_ONLY_LOCAL_YML, 'proxmox_local_vm_storage: " "\n', "local-lvm", id="whitespace-is-unset"),
        pytest.param(None, "proxmox_local_vm_storage: local-zfs\n", "local-zfs", id="nas-and-a-cluster-on-zfs"),
        pytest.param(example_without_kubernetes(), "proxmox_local_vm_storage: local-zfs\n", None, id="nas-no-cluster"),
    ],
)
def test_local_yml_names_the_installer_storage(tmp_path, local_yml, setting, storage):
    """The installer's storage is local-lvm, or what local.yml names, a blank value counting as unset. Without a NAS
    every VM uses it, and with a cluster in either setup the nodes' EFI disks do, so the Proxmox play checks it
    then, and only then. A tracked group_vars file that set it too would win over local.yml, which loads first."""
    base = (ROOT / "group_vars" / "all" / "local.yml.example").read_text() if local_yml is None else local_yml
    tree = example_tree(tmp_path, base + setting)
    checked = resolve_on(tree, "homeserver", "proxmox_storage_local", *CLUSTER_ARGS)
    assert checked == ([storage] if storage else []), checked


@pytest.mark.parametrize(
    ("local_yml", "classes", "exports", "local"),
    [
        pytest.param(
            None,
            ["persistent", "ephemeral"],
            [
                {"id": "homeserver-persistent", "export": "/mnt/persistent/proxmox/vm"},
                {"id": "homeserver-ephemeral", "export": "/mnt/ephemeral/proxmox/vm"},
                {"id": "claude-on-proxmox-ephemeral", "export": "/mnt/ephemeral/proxmox/claude-on-proxmox"},
                {"id": "homeserver-backup", "content": ["backup"], "export": "/mnt/persistent/proxmox/backup"},
            ],
            ["local-lvm"],
            id="nas",
        ),
        pytest.param(PROXMOX_ONLY_LOCAL_YML, ["ephemeral"], [], ["local-lvm"], id="proxmox-only"),
    ],
)
def test_layout_resolves_per_setup(tmp_path, local_yml, classes, exports, local):
    """With a NAS both VM classes exist and each export names a storage for its owner and class, never its
    backend; the cluster's EFI disks go on the installer's storage, which is checked, and the start at boot
    waits for every export that holds VM disks. Without one only the ephemeral class exists, there is nothing to
    export or wait for, and the installer's storage is the one to check."""
    tree = example_tree(tmp_path, local_yml)
    layout = resolve_on(
        tree,
        "homeserver",
        "{'classes': vm_storage | list, 'nfs': proxmox_storage_nfs, 'local': proxmox_storage_local,"
        " 'wait': proxmox_storage_startall_wait}",
    )
    wait = [e["id"] for e in exports if "content" not in e]
    assert layout == {"classes": classes, "nfs": exports, "local": local, "wait": wait}


NAS_NODES = {"homeserver-cp-1": (300, 32, None, None), "homeserver-worker-1": (301, 64, 200, None)}
LOCAL_NODES = {"homeserver-cp-1": (300, 32, None, None), "homeserver-worker-1": (301, 32, 20, 100)}
ZFS = "proxmox_local_vm_storage: local-zfs\n"


@pytest.mark.parametrize(
    ("local_yml", "nodes", "system"),
    [
        pytest.param(None, NAS_NODES, "local-lvm", id="nas"),
        pytest.param(PROXMOX_ONLY_CLUSTER_LOCAL_YML, LOCAL_NODES, "local-lvm", id="proxmox-only"),
        pytest.param("nas-zfs", NAS_NODES, "local-zfs", id="nas-zfs"),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML + ZFS,
            LOCAL_NODES,
            "local-zfs",
            id="proxmox-only-zfs",
        ),
    ],
)
def test_vms_resolve_on_the_proxmox_host(tmp_path, local_yml, nodes, system):
    """The cluster's VMs and ISO resolve on the Proxmox host through the real inventory layout, from what that host's
    groups see: the version pins live in group_vars/all, since the Proxmox host never sees group_vars/kubernetes.
    Both setups have the same two VMs, and their EFI disks go on the installer's storage, local-zfs on a ZFS install.
    With a NAS every other disk is on the NAS, in qcow2: the control plane's system disk and the worker's data disk on
    the persistent storage, the worker's system disk on the ephemeral one. Without one, every disk is on the installer's
    storage and the worker's media disk is never backed up."""
    nas = local_yml in (None, "nas-zfs")
    if local_yml == "nas-zfs":
        local_yml = (ROOT / "group_vars" / "all" / "local.yml.example").read_text() + ZFS
    tree = example_tree(tmp_path, local_yml)
    isos, vms = resolve_on(tree, "homeserver", "[proxmox_vm_isos, proxmox_vm_vms]", *CLUSTER_ARGS)
    assert [iso["filename"] for iso in isos] == [f"talos-{TALOS_VERSION}-ce4c9805-metal-amd64.iso"]
    found = {}
    for vm in vms:
        disks = {d["slot"]: d for d in vm["disks"]}
        found[vm["name"]] = (
            vm["vmid"],
            disks["scsi0"]["size_gib"],
            disks.get("scsi1", {}).get("size_gib"),
            disks.get("scsi2", {}).get("size_gib"),
        )
        assert vm["net"]["mac"] == CLUSTER_VARS["kubernetes_node_macs"][vm["name"]]
        assert vm["iso"] == f"local:iso/talos-{TALOS_VERSION}-ce4c9805-metal-amd64.iso" and vm["hostpci"] == []
        assert vm["efidisk_storage"] == system
        on_nas = "homeserver-persistent" if vm["name"] == "homeserver-cp-1" else "homeserver-ephemeral"
        assert (disks["scsi0"]["storage"], disks["scsi0"].get("format")) == (
            (on_nas, "qcow2") if nas else (system, None)
        )
        assert vm["tags"] == ["talos", "k8s"]
        if "scsi1" in disks:
            assert (disks["scsi1"]["storage"], disks["scsi1"].get("format")) == (
                ("homeserver-persistent", "qcow2") if nas else (system, None)
            )
        if "scsi2" in disks:
            assert disks["scsi2"]["backup"] is False
    assert found == nodes


def test_talos_pins_match_the_justfile_and_ci():
    """The Kubernetes version Talos runs is the one kubeconform validates the manifests against, and the talosctl CI
    validates the Talos configurations with is the pinned release."""
    pins = yaml.safe_load((ROOT / "group_vars" / "all" / "kubernetes.yml").read_text())
    justfile = (ROOT / "justfile").read_text()
    version = re.escape(str(pins["talos_kubernetes_version"]))
    assert re.search(rf"^kubernetes_version := '{version}'$", justfile, re.M)
    assert pins["talos_contract"] == ".".join(pins["talos_version"].split(".")[:2])
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert "v" + ci["env"]["TALOSCTL_VERSION"] == pins["talos_version"]


@pytest.mark.parametrize(
    ("local_yml", "nodes"),
    [
        pytest.param(None, {"homeserver-cp-1": ("controlplane", 1), "homeserver-worker-1": ("worker", 2)}, id="nas"),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            {"homeserver-cp-1": ("controlplane", 1), "homeserver-worker-1": ("worker", 3)},
            id="proxmox-only",
        ),
    ],
)
def test_talos_nodes_resolve_on_the_kubernetes_host(tmp_path, local_yml, nodes):
    """The Talos nodes resolve on the kubernetes host through the real inventory layout, from what its groups see:
    the version pins and the NAS address are in group_vars/all, since this host never sees group_vars/proxmox.
    Both setups have the same two nodes, the worker with a media volume without a NAS, and the control plane keeps
    its taint in both."""
    tree = example_tree(tmp_path, local_yml)
    found = resolve_on(
        tree,
        "homeserver-k8s",
        "{'nodes': talos_nodes, 'endpoint': talos_endpoint, 'version': talos_version, "
        "'cp': talos_patches_controlplane | join('\\n'), 'patches': talos_patches_common + talos_patches_controlplane}",
        *CLUSTER_ARGS,
    )
    assert {n["name"]: (n["role"], len(n["patches"])) for n in found["nodes"]} == nodes
    assert found["endpoint"] == "https://192.0.2.30:6443" and found["version"] == TALOS_VERSION
    assert "$patch: delete" not in found["cp"] and "KubeNodeConfig" not in found["cp"]
    # Without its policy agent, Flannel would let every NetworkPolicy through unenforced.
    assert "kind: KubeFlannelCNIConfig\nkubeNetworkPoliciesEnabled: true" in found["cp"]
    # The firewall, each rule's ports and sources: the two APIs open, the rest to the nodes (and the pod network), etcd
    # to the control plane alone. Written out here too, since a wrong line can close a node to the workstation.
    docs = [yaml.safe_load(patch) for patch in found["patches"]]
    rules = {doc["name"]: doc for doc in docs if doc.get("kind") == "NetworkRuleConfig"}
    assert {"apiVersion": "v1alpha1", "kind": "NetworkDefaultActionConfig", "ingress": "block"} in docs
    nodes_32 = [{"subnet": f"192.0.2.{30 + i}/32"} for i in range(len(nodes))]
    pods = {"subnet": CLUSTER_VARS["talos_pod_subnets"][0]}
    anywhere = [{"subnet": "0.0.0.0/0"}, {"subnet": "::/0"}]
    assert {name: (*rule["portSelector"].values(), rule["ingress"]) for name, rule in rules.items()} == {
        "talos-api": ([50000], "tcp", anywhere),
        "kubelet": ([10250], "tcp", [*nodes_32, pods]),
        "node-metrics": ([9100, 10249], "tcp", [*nodes_32, pods]),
        "flannel-vxlan": ([4789], "udp", nodes_32),
        "metallb-memberlist-tcp": ([7946], "tcp", nodes_32),
        "metallb-memberlist-udp": ([7946], "udp", nodes_32),
        "kubernetes-api": ([6443], "tcp", anywhere),
        "trustd": ([50001], "tcp", nodes_32),
        "etcd": (["2379-2380"], "tcp", [{"subnet": "192.0.2.30/32"}]),
        "controlplane-metrics": ([2381, 10257, 10259], "tcp", [*nodes_32, pods]),
    }


MEDIA_ON_THE_DATA_VOLUME = (
    PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace(", media_disk_gib: 100", "") + "kubernetes_media_on_data_volume: true\n"
)


@pytest.mark.parametrize(
    ("local_yml", "path", "media"),
    [
        pytest.param(None, "k8s/clusters/nas", None, id="nas"),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            "k8s/clusters/local",
            ("/var/mnt/media/library", "/var/mnt/media/frigate"),
            id="proxmox-only-media-disk",
        ),
        pytest.param(
            MEDIA_ON_THE_DATA_VOLUME,
            "k8s/clusters/local",
            ("/var/mnt/local-path-provisioner/static/media", "/var/mnt/local-path-provisioner/static/frigate-media"),
            id="proxmox-only-media-on-the-data-volume",
        ),
    ],
)
def test_flux_settings_resolve_on_the_kubernetes_host(tmp_path, local_yml, path, media):
    """Flux's settings resolve on the kubernetes host through the real inventory layout: the NAS's address is in
    group_vars/all, since this host never sees group_vars/proxmox. Each setup syncs its own cluster directory, which
    exists and builds, and every value is a string, since Flux substitutes text. Without a NAS the media paths follow
    the Talos volume that holds the media: the media disk's, or the data volume's."""
    tree = example_tree(tmp_path, local_yml)
    settings, instance, volumes = resolve_on(
        tree,
        "homeserver-k8s",
        "[flux_bootstrap_settings, flux_bootstrap_instance, talos_nodes | map(attribute='patches') | flatten"
        " | select('search', 'kind: UserVolumeConfig') | map('regex_search', 'name: (\\S+)', '\\1') | flatten]",
        *CLUSTER_ARGS,
    )
    common = {"DOMAIN", "TZ", "LB_RANGE", "LB_TRAEFIK_IP", "LB_FRIGATE_IP", "DATA_NODE", "HOMEPAGE_SERVICES"}
    common |= {
        "GPU_I915",
        "FRIGATE_DETECTOR_DEVICE",
        "INGRESS_ALLOWED_RANGE",
        "EGRESS_DENIED_ADDRESS",
        "PROXMOX_ADDRESS",
        "CONTROL_PLANE_ADDRESS",
        "WORKER_ADDRESS",
        "POD_RANGE",
        "EGRESS_DENIED_RANGE",
    }
    common |= {"PROMETHEUS_RETENTION", "PROMETHEUS_RETENTION_SIZE"}
    storage = {"NAS_ADDRESS", "NAS_POOL_PERSISTENT", "NAS_POOL_EPHEMERAL"}
    assert set(settings) == common | (storage if media is None else {"MEDIA_LOCAL_PATH", "FRIGATE_LOCAL_PATH"})
    # Nobody until local.yml names the range: a new cluster's apps are set up through port forwards first.
    assert settings["INGRESS_ALLOWED_RANGE"] == "127.0.0.1/32"
    # The NAS with one, the Proxmox host without: the host no app pod may reach.
    assert settings["EGRESS_DENIED_ADDRESS"] == ("192.0.2.10" if local_yml is None else "192.0.2.20")
    assert settings["PROXMOX_ADDRESS"] == "192.0.2.20"
    nodes = (yaml.safe_load(local_yml) if local_yml else example())["kubernetes_node_addresses"]
    assert settings["CONTROL_PLANE_ADDRESS"] == nodes["homeserver-cp-1"]
    assert settings["WORKER_ADDRESS"] == nodes["homeserver-worker-1"]
    assert [settings["POD_RANGE"]] == CLUSTER_VARS["talos_pod_subnets"]
    # No range of the LAN's is given: the setting then repeats the address above, which a policy may.
    assert settings["EGRESS_DENIED_RANGE"] == settings["EGRESS_DENIED_ADDRESS"] + "/32"
    if media is None:
        assert settings["NAS_ADDRESS"] == "192.0.2.10" and settings["NAS_POOL_EPHEMERAL"] == "ephemeral"
        assert (settings["PROMETHEUS_RETENTION"], settings["PROMETHEUS_RETENTION_SIZE"]) == ("15d", "15GB")
    else:
        assert (settings["PROMETHEUS_RETENTION"], settings["PROMETHEUS_RETENTION_SIZE"]) == ("7d", "5GB")
    assert all(isinstance(value, str) and value for value in settings.values()), settings
    assert instance["path"] == path and instance["url"] == CLUSTER_VARS["flux_sync_url"]
    assert settings["DATA_NODE"] == "homeserver-worker-1"
    if media:
        assert (settings["MEDIA_LOCAL_PATH"], settings["FRIGATE_LOCAL_PATH"]) == media
        # Each path lies on a Talos volume the node has: /var/mnt/<volume>.
        for value in media:
            assert value.split("/")[3] in volumes, (value, volumes)
    # The directory Flux syncs is there, and everything its kustomization.yaml lists exists.
    kustomization = yaml.safe_load((ROOT / path / "kustomization.yaml").read_text())
    assert kustomization["kind"] == "Kustomization"
    assert all((ROOT / path / resource).exists() for resource in kustomization.get("resources") or []), kustomization


def test_nas_gets_a_dataset_and_share_per_vm_storage(tmp_path):
    """With a NAS, the NAS configuration derives one dataset and one share for each VM class and each project
    pool, so an export and the storage that mounts it come from one entry. A project pool gets the ephemeral
    class's properties. Without a cluster, nothing is created or exported for one."""
    tree = example_tree(tmp_path, example_without_kubernetes())
    nas = resolve_on(
        tree,
        "truenas",
        "{'datasets': truenas_datasets | map(attribute='name') | list,"
        " 'pool': (truenas_datasets | selectattr('name', 'equalto', 'ephemeral/proxmox/claude-on-proxmox')"
        " | first).properties,"
        " 'shares': truenas_nfs_shares | map(attribute='path') | list}",
    )
    assert nas["datasets"] == [
        "persistent/proxmox",
        "persistent/proxmox/vm",
        "persistent/proxmox/backup",
        "ephemeral/proxmox",
        "ephemeral/proxmox/vm",
        "ephemeral/proxmox/claude-on-proxmox",
    ]
    assert nas["pool"] == {"sync": "DISABLED", "recordsize": "64K", "quota": 0}
    assert nas["shares"] == [
        "/mnt/persistent/proxmox/vm",
        "/mnt/ephemeral/proxmox/vm",
        "/mnt/persistent/proxmox/backup",
        "/mnt/ephemeral/proxmox/claude-on-proxmox",
    ]


def test_nas_gets_a_dataset_and_share_per_cluster_volume(tmp_path):
    """With a NAS and a cluster, the datasets the cluster mounts are created with their properties, apart from
    the media dataset, which exists already and is created only when missing (a lost pool made anew), and each is
    exported to the worker alone."""
    tree = example_tree(tmp_path)
    nas = resolve_on(
        tree,
        "truenas",
        "{'datasets': truenas_datasets_kubernetes, 'shares': truenas_nfs_shares_kubernetes,"
        " 'all': truenas_datasets | map(attribute='name') | list}",
    )
    common = {"compression": "LZ4", "atime": "OFF", "acltype": "POSIX", "aclmode": "DISCARD", "recordsize": "1M"}
    assert nas["datasets"] == [
        {"name": "persistent/nextcloud", "properties": {**common, "sync": "STANDARD", "quota": 0}},
        {"name": "persistent/photoprism", "properties": {**common, "sync": "STANDARD", "quota": 0}},
        {"name": "ephemeral/frigate", "properties": {**common, "sync": "DISABLED", "quota": "500G"}},
        {"name": "ephemeral/jellyfin", "properties": {**common, "sync": "DISABLED", "quota": 0}, "create_only": True},
    ]
    assert "ephemeral/jellyfin" in nas["all"]
    worker = example()["kubernetes_node_addresses"]["homeserver-worker-1"]
    assert [(s["path"], s["hosts"]) for s in nas["shares"]] == [
        ("/mnt/persistent/nextcloud", [worker]),
        ("/mnt/persistent/photoprism", [worker]),
        ("/mnt/ephemeral/frigate", [worker]),
        ("/mnt/ephemeral/jellyfin", [worker]),
    ]


def test_vm_reservation_on_the_ephemeral_pool(tmp_path):
    """The VMs' dataset on the ephemeral pool gets a reservation when one is set, so the media dataset beside it
    cannot fill the pool under them; a reservation counts the descendants, where the VMs' disks are. Unset, it is
    sent as 0, none, so a reservation removed from the configuration is removed on the NAS too."""
    tree = example_tree(tmp_path)
    expression = "(truenas_datasets | selectattr('name', 'equalto', 'ephemeral/proxmox') | first).properties"
    assert resolve_on(tree, "truenas", expression)["reservation"] == 0
    properties = resolve_on(tree, "truenas", expression, "-e", "vm_storage_ephemeral_reservation=200G")
    assert properties["reservation"] == "200G" and "refreservation" not in properties


@pytest.mark.parametrize(
    ("local_yml", "extra", "kept_gib"),
    [
        pytest.param(None, CLUSTER_ARGS, 64, id="cluster"),
        pytest.param(
            None,
            (
                "-e",
                json.dumps(CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"system_disk_gib": 80}}}),
            ),
            80,
            id="bigger-worker",
        ),
        pytest.param(example_without_kubernetes(), (), 0, id="no-cluster"),
    ],
)
def test_the_ephemeral_vm_dataset_keeps_room_for_the_worker(tmp_path, local_yml, extra, kept_gib):
    """With a NAS and a cluster, the worker's system disk goes on the ephemeral class's dataset, which keeps its size
    for it (a refreservation): the media and the project pools share its pool and its parent's quota, and a worker
    whose disk cannot grow pauses. Without a cluster it keeps nothing, sent as 0, so it goes when the cluster does."""
    expression = "(truenas_datasets | selectattr('name', 'equalto', 'ephemeral/proxmox/vm') | first).properties"
    properties = resolve_on(example_tree(tmp_path, local_yml), "truenas", expression, *extra)
    assert properties == {"sync": "DISABLED", "recordsize": "64K", "refreservation": kept_gib * 2**30}


def test_pool_names_follow_local_yml(tmp_path):
    """The pools are named by class unless local.yml names them otherwise, and every pool, dataset, share and
    Proxmox export follows those names, so no tracked file has to name anyone's hardware."""
    pools = "truenas_pool_persistent: tank\ntruenas_pool_ephemeral: scratch\n"
    tree = example_tree(tmp_path, (ROOT / "group_vars" / "all" / "local.yml.example").read_text() + pools)
    nas = resolve_on(
        tree,
        "truenas",
        "{'pools': truenas_pools | map(attribute='name') | list,"
        " 'datasets': truenas_datasets | map(attribute='name') | list}",
    )
    assert nas == {
        "pools": ["tank", "scratch"],
        "datasets": [
            "tank/proxmox",
            "tank/proxmox/vm",
            "tank/proxmox/backup",
            "scratch/proxmox",
            "scratch/proxmox/vm",
            "scratch/proxmox/claude-on-proxmox",
            "tank/nextcloud",
            "tank/photoprism",
            "scratch/frigate",
            "scratch/jellyfin",
        ],
    }
    exports = resolve_on(tree, "homeserver", "proxmox_storage_nfs | map(attribute='export') | list")
    assert exports == [
        "/mnt/tank/proxmox/vm",
        "/mnt/scratch/proxmox/vm",
        "/mnt/scratch/proxmox/claude-on-proxmox",
        "/mnt/tank/proxmox/backup",
    ]


@pytest.mark.parametrize(
    "setting",
    [
        "truenas_pool_persistent: tank",
        "truenas_mail_server: smtp.example.org",
        "truenas_alert_email: a@b.c",
        "timemachine_backups: [{name: laptop, quota_gib: 2048, uid: 3101}]",
        "windows_backups: [{name: desktop, quota_gib: 1024, uid: 3201}]",
        "truenas_smb_closed_users: [someone]",
    ],
)
def test_nas_settings_given_without_an_address_are_refused(tmp_path, setting):
    """Pool names, the alert mail and the Macs' and PCs' backups are TrueNAS settings: given without a NAS address they
    read as a misspelt address."""
    tree = example_tree(tmp_path, PROXMOX_ONLY_LOCAL_YML + setting + "\n")
    rc, out = argspec_pass(tree, "proxmox.yml")
    assert rc != 0, out[-3000:]
    assert "but neither truenas_static_address nor truenas_bootstrap_address" in out, out[-3000:]
    assert setting.split(":")[0] in out, out[-3000:]


@pytest.mark.parametrize(
    ("local_yml", "datasets"),
    [
        pytest.param(None, ["persistent/proxmox/vm", "persistent/nextcloud", "persistent/photoprism"], id="cluster"),
        pytest.param(example_without_kubernetes(), ["persistent/proxmox/vm"], id="no-cluster"),
    ],
)
def test_snapshot_tasks_per_setup(tmp_path, local_yml, datasets):
    """The persistent VMs' disks are snapshotted hourly and daily; with a cluster, its irreplaceable datasets
    hourly, daily and weekly; nothing on the ephemeral pool, ever. Every task that keeps snapshots longer than the
    hourly ones allows empty snapshots: the daily and weekly tasks fire with an hourly one, and TrueNAS destroys a
    batch whose snapshots are all empty unless one of its tasks allows them, so an idle dataset would keep none."""
    tasks = resolve_on(example_tree(tmp_path, local_yml), "truenas", "truenas_snapshot_tasks")
    found = sorted(
        {
            (t["dataset"], t["naming_schema"].split("-")[0], t["lifetime_value"], t["lifetime_unit"], t["allow_empty"])
            for t in tasks
        }
    )
    expected = [
        ("persistent/proxmox/vm", "daily", 7, "DAY", True),
        ("persistent/proxmox/vm", "hourly", 1, "DAY", False),
    ]
    for d in datasets[1:]:
        expected += [(d, "daily", 30, "DAY", True), (d, "hourly", 2, "DAY", False), (d, "weekly", 12, "WEEK", True)]
    assert found == sorted(expected)
    assert not [t for t in tasks if t["dataset"].startswith("ephemeral/")]


@pytest.mark.parametrize(
    ("given", "message"),
    [
        (
            {"truenas_mail_server": "smtp.example.org", "truenas_mail_user": "nas"},
            "sets truenas_mail_server but no sender address",
        ),
        ({"truenas_alert_email": "a@b.c"}, "sets truenas_alert_email but no truenas_mail_server"),
    ],
)
def test_alert_mail_needs_a_sender_and_a_server(tmp_path, given, message):
    """TrueNAS refuses mail settings without a sender address, and an alert address has nothing to go through
    without a server: both are refused before the NAS play runs, and pass once completed."""
    tree = example_tree(tmp_path)
    assert message in resolve_on(tree, "truenas", "nas_section_error", "-e", json.dumps(given))
    completed = given | {"truenas_mail_server": "smtp.example.org", "truenas_mail_from": "nas@example.org"}
    assert resolve_on(tree, "truenas", "nas_section_error", "-e", json.dumps(completed)) == ""


def test_backup_storage_is_for_a_setup_without_a_nas(tmp_path):
    """vm_backup_storage names where the backup goes without a NAS; with one it goes to the NAS, so the setting
    would be ignored: it is refused."""
    tree = example_tree(tmp_path)
    given = {"vm_backup_storage": "usb-backup"}
    assert "sets vm_backup_storage, which is for a setup without a NAS" in resolve_on(
        tree, "truenas", "nas_section_error", "-e", json.dumps(given)
    )
    assert resolve_on(tree, "truenas", "nas_section_error") == ""


@pytest.mark.parametrize("address", ["pve.example.org", "192.0.2.20\n", ""])
def test_a_proxmox_address_that_is_no_ipv4_is_refused_with_a_nas(tmp_path, address):
    """The NAS exports the VM and backup shares to the Proxmox host's address alone and every SMB share refuses it, and
    TrueNAS matches no host name: a host name is refused with a NAS, by every playbook, Macs and PCs listed or not, and
    so is an address that ends in a newline, as a YAML block scalar gives it, the check holding to the very end.
    Without a NAS it is left to the roles that read it."""
    message = "proxmox_address must be an IPv4 address with a NAS"
    given = json.dumps({"proxmox_address": address})
    tree = example_tree(tmp_path / "nas")
    assert message in resolve_on(tree, "truenas", "nas_section_error", "-e", given)
    assert resolve_on(tree, "truenas", "nas_section_error", "-e", json.dumps({"proxmox_address": "192.0.2.20"})) == ""
    alone = example_tree(tmp_path / "alone", PROXMOX_ONLY_LOCAL_YML)
    assert resolve_on(alone, "truenas", "nas_section_error", "-e", given) == ""


def test_alert_mail_follows_local_yml(tmp_path):
    """No mail server in local.yml, no mail settings and no alert service; with one, both, with authentication
    only when a user is given. The password comes from the vault."""
    tree = example_tree(tmp_path, example_without_kubernetes())
    assert resolve_on(tree, "truenas", "[truenas_mail, truenas_alert_services]") == [{}, []]
    given = {
        "truenas_mail_server": "smtp.example.org",
        "truenas_mail_user": "nas@example.org",
        "truenas_alert_email": "a@b.c",
    }
    mail, alerts = resolve_on(tree, "truenas", "[truenas_mail, truenas_alert_services]", "-e", json.dumps(given))
    assert mail == {
        "outgoingserver": "smtp.example.org",
        "port": 587,
        "security": "TLS",
        "smtp": True,
        "user": "nas@example.org",
        "fromemail": "nas@example.org",
    }
    assert alerts == [
        {"name": "Email", "attributes": {"type": "Mail", "email": "a@b.c"}, "level": "WARNING", "enabled": True}
    ]


# A Mac that backs up to the NAS with Time Machine, and an SMB password long enough, built at run time.
MAC = {"name": "laptop", "quota_gib": 2048, "uid": 3101}
SMB_PASSWORD = "-".join(["smb", "password", "for", "the", "test"])
OTHER_PASSWORD = "-".join(["another", "password", "of", "the", "test"])


def check_backup_section(tmp_path, check, given, machines, passwords, expected):
    """What `check` says of the settings given holds each expected text, or is nothing when none is expected, and shows
    no password of the machines', not one typed as a name or a key either."""
    errors = resolve_on(example_tree(tmp_path), "truenas", check, "-e", json.dumps(given))
    if not expected:
        assert errors == []
    for text in expected:
        assert any(text in error for error in errors), f"{text!r} not in {errors}"
    secrets = [*passwords.values(), *passwords] if isinstance(passwords, dict) else [passwords]
    for machine in machines if isinstance(machines, list) else []:
        secrets += [str(v) for v in (*machine, machine.get("name"))] if isinstance(machine, dict) else []
    assert not [p for p in secrets if isinstance(p, str) and len(p) >= 20 and p in json.dumps(errors)], errors


@pytest.mark.parametrize(
    ("macs", "passwords", "expected"),
    [
        pytest.param([MAC], {"laptop": SMB_PASSWORD}, [], id="one-mac"),
        pytest.param([{**MAC, "retired": True}], {}, [], id="retired-needs-no-password"),
        pytest.param("laptop", {}, ["timemachine_backups is a list of Macs"], id="not-a-list"),
        pytest.param(MAC, {"laptop": SMB_PASSWORD}, ["timemachine_backups is a list of Macs"], id="a-mapping"),
        pytest.param(["laptop"], {}, ["each entry of timemachine_backups is a Mac"], id="entry-not-a-mapping"),
        pytest.param(
            [{**MAC, "name": "Laptop!"}],
            {"Laptop!": SMB_PASSWORD},
            ["timemachine_backups: Laptop!: the name must be 1 to 16 lower-case letters, digits and hyphens"],
            id="bad-name",
        ),
        # A YAML block scalar (name: |) ends the name in a newline, which a regular expression's $ lets through.
        pytest.param(
            [{**MAC, "name": "laptop\n"}],
            {"laptop\n": SMB_PASSWORD},
            ["the name must be 1 to 16 lower-case letters, digits and hyphens"],
            id="name-ends-in-a-newline",
        ),
        pytest.param(
            [MAC, {**MAC, "uid": 3102}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop is given twice."],
            id="name-twice",
        ),
        pytest.param(
            [{**MAC, "quota_gib": 10}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop: quota_gib must be a whole number of GiB, 64 or more"],
            id="quota-too-small",
        ),
        pytest.param(
            [{**MAC, "quota_gib": True}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop: quota_gib must be a whole number of GiB, 64 or more"],
            id="quota-a-boolean",
        ),
        pytest.param(
            [{"name": "laptop", "quota_gib": 2048}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop: uid must be a whole number, 3000 or more"],
            id="uid-missing",
        ),
        pytest.param(
            [{**MAC, "uid": 950}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop: uid must be a whole number, 3000 or more"],
            id="uid-too-low",
        ),
        pytest.param(
            [MAC, {**MAC, "name": "studio"}],
            {"laptop": SMB_PASSWORD, "studio": SMB_PASSWORD},
            ["timemachine_backups: studio: uid 3101 is another Mac's too."],
            id="uid-twice",
        ),
        pytest.param(
            [{**MAC, "retired": "yes"}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop: retired must be true or false."],
            id="retired-not-a-boolean",
        ),
        pytest.param(
            [MAC],
            {},
            ["timemachine_backups: laptop: the vault has no SMB password of 20 characters or more"],
            id="no-password",
        ),
        pytest.param(
            [MAC],
            {"laptop": "short"},
            ["timemachine_backups: laptop: the vault has no SMB password of 20 characters or more"],
            id="short-password",
        ),
        pytest.param(
            [MAC],
            {"laptop": SMB_PASSWORD, "old": SMB_PASSWORD},
            ["vault_timemachine_passwords has a password for old, which timemachine_backups does not list"],
            id="password-for-no-mac",
        ),
        pytest.param(
            [{**MAC, "retierd": True}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop: unknown key(s) retierd; an entry has name, quota_gib, uid and, if it is"],
            id="misspelt-key",
        ),
        # The password typed inside the template's braces without its name: YAML reads it as a key with no value.
        pytest.param(
            [MAC],
            {SMB_PASSWORD: None},
            [
                "timemachine_backups: laptop: the vault has no SMB password of 20 characters or more",
                "vault_timemachine_passwords has a key that is no Mac's name, not shown here in case it is a password",
            ],
            id="password-typed-as-a-key",
        ),
        pytest.param(
            [MAC],
            {"laptop": None},
            ["timemachine_backups: laptop: the vault has no SMB password of 20 characters or more"],
            id="password-null",
        ),
        pytest.param(
            [MAC],
            {"laptop": {"password": SMB_PASSWORD}},
            ["timemachine_backups: laptop: the vault has no SMB password of 20 characters or more"],
            id="password-not-a-string",
        ),
        pytest.param(
            [MAC],
            f"laptop: {SMB_PASSWORD}",
            ["vault_timemachine_passwords must be a mapping of each Mac's name to its SMB password"],
            id="passwords-not-a-mapping",
        ),
        pytest.param(True, {}, ["timemachine_backups is a list of Macs"], id="a-boolean-not-a-list"),
        # A password pasted into a Mac's entry without its key: YAML reads it as a key with no value.
        pytest.param(
            [{**MAC, SMB_PASSWORD: None}],
            {"laptop": SMB_PASSWORD},
            ["timemachine_backups: laptop: unknown key(s) one too long to show"],
            id="password-typed-as-an-entry-key",
        ),
        pytest.param(
            [{**MAC, "name": 1234}],
            {"1234": SMB_PASSWORD},
            ["the name must be text, such as laptop: quoted, if it is all digits"],
            id="name-not-text",
        ),
        pytest.param(
            [{**MAC, "name": SMB_PASSWORD}],
            {SMB_PASSWORD: OTHER_PASSWORD},
            ["timemachine_backups: an entry whose name is too long to show: the name must be 1 to 16"],
            id="password-typed-as-the-name",
        ),
        # Time Machine turned off keeps its passwords in the vault, which nothing reads then.
        pytest.param([], {"laptop": SMB_PASSWORD}, [], id="no-mac-left-passwords"),
        # The key as the template leaves it, "" (and {}, as the template left it until 2026-12-28): unset.
        pytest.param([], "", [], id="no-mac-passwords-unset"),
        pytest.param([], {}, [], id="no-mac-passwords-an-older-templates-unset"),
        pytest.param(
            [MAC],
            "",
            ["timemachine_backups: laptop: the vault has no SMB password of 20 characters or more"],
            id="passwords-unset",
        ),
        pytest.param([{**MAC, "retired": True}], "", [], id="retired-mac-passwords-unset"),
    ],
)
def test_time_machine_settings_are_checked(tmp_path, macs, passwords, expected):
    """What truenas.yml refuses in the Time Machine section before the role runs, a PC beside it, whose list the same
    program makes; no message carries a password."""
    given = {"timemachine_backups": macs, "vault_timemachine_passwords": passwords}
    given |= {"windows_backups": [PC], "vault_windowsbackup_passwords": {"desktop": SMB_PASSWORD}}
    check_backup_section(tmp_path, "timemachine_settings_error", given, macs, passwords, expected)


def test_timemachine_present_given_with_e_is_refused(tmp_path):
    """The switch is worked out from timemachine_backups; given with -e it is a string, true whatever it says."""
    tree = example_tree(tmp_path)
    errors = resolve_on(
        tree, "truenas", "timemachine_settings_error", "-e", json.dumps({"timemachine_present": "false"})
    )
    assert any("timemachine_present is worked out from timemachine_backups" in error for error in errors), errors


# A Mac's Tailscale address, built: the leak checks refuse a CGNAT address written out.
MAC_TAILNET = ".".join(["100", "64", "0", "30"])
NOT_TAILNET = "Mac's own Tailscale address, an IPv4 address in Tailscale's 100.64/10 range"


@pytest.mark.parametrize(
    ("macs", "routes", "expected"),
    [
        pytest.param([{**MAC, "tailnet_address": MAC_TAILNET}], ["192.0.2.0/24"], [], id="over-the-tailnet"),
        pytest.param([{**MAC, "tailnet_address": MAC_TAILNET, "retired": True}], ["192.0.2.0/24"], [], id="retired"),
        pytest.param(
            [{**MAC, "tailnet_address": "192.0.2.30"}],
            ["192.0.2.0/24"],
            [f"timemachine_backups: laptop: tailnet_address must be the {NOT_TAILNET}"],
            id="lan-address",
        ),
        pytest.param(
            [{**MAC, "tailnet_address": MAC_TAILNET + "\n"}],
            ["192.0.2.0/24"],
            [f"timemachine_backups: laptop: tailnet_address must be the {NOT_TAILNET}"],
            id="ends-in-a-newline",
        ),
        pytest.param(
            [{**MAC, "tailnet_address": [MAC_TAILNET]}],
            ["192.0.2.0/24"],
            [f"timemachine_backups: laptop: tailnet_address must be the {NOT_TAILNET}"],
            id="a-list",
        ),
        pytest.param(
            [
                {**MAC, "tailnet_address": MAC_TAILNET},
                {**MAC, "name": "studio", "uid": 3102, "tailnet_address": MAC_TAILNET},
            ],
            ["192.0.2.0/24"],
            ["timemachine_backups: studio: its tailnet_address is another Mac's too."],
            id="twice",
        ),
        pytest.param(
            [{**MAC, "tailnet_address": MAC_TAILNET}],
            [],
            ["timemachine_backups: laptop: tailnet_address needs the Proxmox host to be the LAN's Tailscale subnet"],
            id="no-subnet-router",
        ),
        # A retired Mac's address is used by nothing: kept after Tailscale is gone, or by the Mac now taking it over.
        pytest.param(
            [
                {**MAC, "tailnet_address": MAC_TAILNET, "retired": True},
                {**MAC, "name": "studio", "uid": 3102, "tailnet_address": MAC_TAILNET},
            ],
            ["192.0.2.0/24"],
            [],
            id="retired-one-passes-its-address-on",
        ),
        pytest.param(
            [{**MAC, "tailnet_address": MAC_TAILNET, "retired": True}],
            [],
            [],
            id="retired-without-a-subnet-router",
        ),
    ],
)
def test_a_macs_tailnet_address_is_checked(tmp_path, macs, routes, expected):
    """What truenas.yml and proxmox.yml refuse in a Mac's tailnet_address: an address Tailscale would not give, matched
    to its very end, and, for a Mac still backing up, one another such Mac has, and one without the subnet router that
    would carry it."""
    given = {
        "timemachine_backups": macs,
        "vault_timemachine_passwords": {mac["name"]: SMB_PASSWORD for mac in macs if not mac.get("retired")},
        "tailscale_advertise_routes": routes,
    }
    errors = resolve_on(example_tree(tmp_path), "truenas", "timemachine_settings_error", "-e", json.dumps(given))
    assert len(errors) == len(expected), errors
    for text in expected:
        assert any(text in error for error in errors), f"{text!r} not in {errors}"


def test_a_mac_over_the_tailnet_needs_tailscale_on(tmp_path):
    """Routes listed with tailscale_enabled: false, which proxmox.yml refuses as a contradiction: truenas.yml refuses
    the Mac's tailnet_address as well, rather than open its share to the Proxmox host's address with no guard
    deployed for it."""
    given = {
        "timemachine_backups": [{**MAC, "tailnet_address": MAC_TAILNET}],
        "vault_timemachine_passwords": {"laptop": SMB_PASSWORD},
        "tailscale_advertise_routes": ["192.0.2.0/24"],
        "tailscale_enabled": False,
    }
    errors = resolve_on(example_tree(tmp_path), "truenas", "timemachine_settings_error", "-e", json.dumps(given))
    assert len(errors) == 1 and "tailnet_address needs the Proxmox host to be the LAN's Tailscale subnet" in errors[0]
    assert "with tailscale_enabled true or unset" in errors[0], errors


def test_a_mac_backs_up_over_the_tailnet(tmp_path):
    """A Mac with a tailnet_address: the Proxmox host's guard lets that address alone through to the NAS's SMB, at
    every address the NAS is given, and the Mac's share stops refusing the Proxmox host's address, which its
    connections carry once masqueraded. Another Mac's share still refuses it, and a retired Mac gets nothing."""
    tree = example_tree(tmp_path, EXAMPLE_LOCAL_YML + TAILSCALE_LOCAL_YML)
    other = {**MAC, "name": "studio", "uid": 3102}
    old = {**MAC, "name": "old", "uid": 3103, "retired": True, "tailnet_address": ".".join(["100", "64", "0", "31"])}
    given = {
        "timemachine_backups": [{**MAC, "tailnet_address": MAC_TAILNET}, other, old],
        "vault_timemachine_passwords": {"laptop": SMB_PASSWORD, "studio": SMB_PASSWORD},
    }
    pve = resolve_on(tree, "truenas", "proxmox_address")
    denied = "truenas_smb_shares_timemachine | map(attribute='options') | map(attribute='hostsdeny') | list"
    assert resolve_on(tree, "truenas", denied, "-e", json.dumps(given)) == [[], [pve], [pve]]
    assert resolve_on(tree, "homeserver", "proxmox_tailscale_guard_allow_from", "-e", json.dumps(given)) == [
        {"source": MAC_TAILNET, "host": "192.0.2.10", "port": "tcp/445"},
        {"source": MAC_TAILNET, "host": "192.0.2.50", "port": "tcp/445"},
    ]
    assert resolve_on(tree, "homeserver", "proxmox_tailscale_guard_allow", "-e", json.dumps(given)) == ["tcp/443"]
    # Without a Mac over the tailnet, nothing.
    without = {**given, "timemachine_backups": [MAC]}
    assert resolve_on(tree, "homeserver", "proxmox_tailscale_guard_allow_from", "-e", json.dumps(without)) == []
    assert resolve_on(tree, "truenas", denied, "-e", json.dumps(without)) == [[pve]]


# What the NAS is handed for Time Machine, from group_vars/nas/timemachine.yml: the passwords by name alone, since a
# debug message would print them.
TIME_MACHINE_INPUTS = (
    "{'datasets': truenas_datasets_timemachine, 'tasks': truenas_snapshot_tasks_timemachine,"
    " 'smb': truenas_smb_settings, 'users': truenas_users, 'passwords': truenas_user_passwords | list,"
    " 'api_user_smb': truenas_api_user_smb, 'permissions': truenas_permissions, 'shares': truenas_smb_shares,"
    " 'smb_service': truenas_smb_service, 'cifs': truenas_services.cifs | default(none),"
    " 'network': truenas_network_settings, 'all_datasets': truenas_datasets | map(attribute='name') | list,"
    " 'all_tasks': truenas_snapshot_tasks | map(attribute='dataset') | list}"
)


def test_time_machine_gives_each_mac_a_dataset_login_and_share(tmp_path):
    """Per Mac a dataset with its quota under one of their own, a weekly task, an SMB-only login with its uid, its
    directory's owner and a Time Machine share, and the SMB service started by the SMB stage, never the services
    stage; a retired Mac's login, share and task closed and its password not wanted; nothing without a Mac."""
    tree = example_tree(tmp_path)
    old = {"name": "old", "quota_gib": 512, "uid": 3102, "retired": True}
    given = {"timemachine_backups": [MAC, old], "vault_timemachine_passwords": {"laptop": SMB_PASSWORD}}
    got = resolve_on(tree, "truenas", TIME_MACHINE_INPUTS, "-e", json.dumps(given))
    assert [d["name"] for d in got["datasets"]] == [
        "persistent/timemachine",
        "persistent/timemachine/laptop",
        "persistent/timemachine/old",
    ]
    assert {d.get("share_type") for d in got["datasets"]} == {"SMB"}
    assert got["datasets"][1]["properties"] == {"quota": 2048 * 2**30, "refquota": 1536 * 2**30, "sync": "STANDARD"}
    assert got["datasets"][2]["properties"]["refquota"] == 384 * 2**30
    assert set(got["all_datasets"]) >= {d["name"] for d in got["datasets"]}
    assert [(t["dataset"], t["lifetime_value"], t["lifetime_unit"], t["enabled"]) for t in got["tasks"]] == [
        ("persistent/timemachine/laptop", 8, "WEEK", True),
        ("persistent/timemachine/old", 8, "WEEK", False),
    ]
    assert set(got["all_tasks"]) >= {"persistent/timemachine/laptop", "persistent/timemachine/old"}
    assert got["smb"] == {
        "aapl_extensions": True,
        "encryption": "REQUIRED",
        "enable_smb1": False,
        "ntlmv1_auth": False,
        "multichannel": False,
        "localmaster": False,
        "smb_options": "",
        "admin_group": None,
    }
    # The parent's quota is every Mac's together, so TrueNAS alerts as the backups and their snapshots near it.
    assert got["datasets"][0]["properties"] == {"quota": (2048 + 512) * 2**30}
    assert got["users"] == [
        {
            "username": "tm-laptop",
            "uid": 3101,
            "full_name": "Time Machine, laptop",
            "smb": True,
            "shell": "/usr/sbin/nologin",
            "locked": False,
            "password_disabled": False,
        },
        {
            "username": "tm-old",
            "uid": 3102,
            "full_name": "Time Machine, old",
            "smb": False,
            "shell": "/usr/sbin/nologin",
            "locked": True,
            "password_disabled": True,
        },
    ]
    assert got["passwords"] == ["tm-laptop"] and got["api_user_smb"] is False
    assert got["permissions"][0] == {
        "path": "/mnt/persistent/timemachine/laptop",
        "user": "tm-laptop",
        "group": "tm-laptop",
        "mode": "700",
    }
    assert [(sh["name"], sh["path"], sh["purpose"], sh["enabled"]) for sh in got["shares"]] == [
        ("tm-laptop", "/mnt/persistent/timemachine/laptop", "TIMEMACHINE_SHARE", True),
        ("tm-old", "/mnt/persistent/timemachine/old", "TIMEMACHINE_SHARE", False),
    ]
    vuid = got["shares"][0]["options"].pop("vuid")
    assert got["shares"][0]["options"] == {
        "auto_snapshot": True,
        "auto_dataset_creation": False,
        "timemachine_quota": 0,
        "hostsallow": [],
        "hostsdeny": [resolve_on(tree, "truenas", "proxmox_address")],
    }
    # The volume's id is derived from the Mac's name, so a rebuilt NAS makes it again; another Mac's is another. Pinned:
    # a change to the derivation would give every Mac a new volume.
    assert vuid == "f5f5fae1-df50-596e-bb02-2cec2937615f" and vuid != got["shares"][1]["options"]["vuid"]
    assert resolve_on(tree, "truenas", "truenas_smb_shares[0].options.vuid", "-e", json.dumps(given)) == vuid
    assert got["smb_service"] == {"enabled": True, "state": "started"} and got["cifs"] is None
    assert got["network"]["service_announcement"] == {"netbios": False, "mdns": True, "wsd": False}

    # Every Mac retired: the service is stopped by the SMB stage, with no login check, and no password is wanted.
    retired = {"timemachine_backups": [{**MAC, "retired": True}, old], "vault_timemachine_passwords": {}}
    got = resolve_on(tree, "truenas", TIME_MACHINE_INPUTS, "-e", json.dumps(retired))
    assert got["smb_service"] == {"enabled": False, "state": "stopped"} and got["cifs"] is None
    assert got["passwords"] == [] and not [sh for sh in got["shares"] if sh["enabled"]]

    # The passwords as the template leaves them, "": unset. Retired Macs want none; an active Mac's is empty, which
    # truenas.yml's check refuses before the role runs.
    unset = {**retired, "vault_timemachine_passwords": ""}
    assert resolve_on(tree, "truenas", TIME_MACHINE_INPUTS, "-e", json.dumps(unset))["passwords"] == []
    unset = {"timemachine_backups": [MAC], "vault_timemachine_passwords": ""}
    assert resolve_on(tree, "truenas", "truenas_user_passwords", "-e", json.dumps(unset)) == {"tm-laptop": ""}

    # No Mac: nothing for the SMB stage, the API key's user and the announcements left alone, SMB stopped.
    got = resolve_on(tree, "truenas", TIME_MACHINE_INPUTS)
    assert (got["datasets"], got["tasks"], got["smb"], got["users"], got["shares"]) == ([], [], {}, [], [])
    assert got["api_user_smb"] is None and got["smb_service"] == {"enabled": False, "state": "stopped"}
    assert got["cifs"] is None
    assert "service_announcement" not in got["network"]


# A PC that backs up to the NAS with Veeam Agent.
PC = {"name": "desktop", "quota_gib": 1024, "uid": 3201}


@pytest.mark.parametrize(
    ("pcs", "passwords", "macs", "expected"),
    [
        pytest.param([PC], {"desktop": SMB_PASSWORD}, [], [], id="one-pc"),
        pytest.param("desktop", {}, [], ["windows_backups is a list of PCs"], id="not-a-list"),
        pytest.param(
            [{**PC, "name": 1234}],
            {"1234": SMB_PASSWORD},
            [],
            ["the name must be text, such as desktop: quoted, if it is all digits"],
            id="name-not-text",
        ),
        pytest.param(
            [{**PC, "uid": 3101}],
            {"desktop": SMB_PASSWORD},
            [MAC],
            ["windows_backups: desktop: uid 3101 is another PC's or a Mac's too."],
            id="uid-of-a-mac",
        ),
        pytest.param(
            [{**PC, "uid": 3101}],
            {"desktop": SMB_PASSWORD},
            [{**MAC, "retired": True}],
            ["windows_backups: desktop: uid 3101 is another PC's or a Mac's too."],
            id="uid-of-a-retired-mac",
        ),
        pytest.param([PC], {"desktop": SMB_PASSWORD}, [MAC], [], id="beside-a-mac"),
        pytest.param(
            [{**PC, "retierd": True}],
            {"desktop": SMB_PASSWORD},
            [],
            ["windows_backups: desktop: unknown key(s) retierd; an entry has name, quota_gib, uid and"],
            id="misspelt-key",
        ),
        # The password typed inside the template's braces without its name: YAML reads it as a key with no value.
        pytest.param(
            [PC],
            {SMB_PASSWORD: None},
            [],
            [
                "20 characters or more for it under vault_windowsbackup_passwords (just vault)",
                "vault_windowsbackup_passwords has a key that is no PC's name, not shown here in case it is a password",
            ],
            id="password-typed-as-a-key",
        ),
        # A password pasted into a PC's entry without its key: YAML reads it as a key with no value.
        pytest.param(
            [{**PC, SMB_PASSWORD: None}],
            {"desktop": SMB_PASSWORD},
            [],
            ["windows_backups: desktop: unknown key(s) one too long to show"],
            id="password-typed-as-an-entry-key",
        ),
        pytest.param(
            [PC],
            f"desktop: {SMB_PASSWORD}",
            [],
            ["vault_windowsbackup_passwords must be a mapping of each PC's name to its SMB password"],
            id="passwords-not-a-mapping",
        ),
    ],
)
def test_windows_backup_settings_are_checked(tmp_path, pcs, passwords, macs, expected):
    """What truenas.yml refuses in the Windows backups section before the role runs, by the same rules as the Macs',
    whose cases are above: these are what is the PCs' own, their setting's, vault key's and example's names and their
    uids, checked against the Macs' too, since both are logins on the one NAS."""
    given = {"windows_backups": pcs, "vault_windowsbackup_passwords": passwords, "timemachine_backups": macs}
    check_backup_section(tmp_path, "windowsbackup_settings_error", given, pcs, passwords, expected)


def test_windowsbackup_present_given_with_e_is_refused(tmp_path):
    """The switch is worked out from windows_backups; given with -e it is a string, true whatever it says."""
    tree = example_tree(tmp_path)
    given = json.dumps({"windowsbackup_present": "false"})
    errors = resolve_on(tree, "truenas", "windowsbackup_settings_error", "-e", given)
    assert any("windowsbackup_present is worked out from windows_backups" in error for error in errors), errors
    assert "windowsbackup_present is worked out from windows_backups" in " ".join(
        resolve_on(tree, "truenas", "switches_error", "-e", given)
    )


@pytest.mark.parametrize("playbook", ["truenas.yml", "proxmox.yml"])
def test_a_complete_pc_without_a_nas_address_is_refused(tmp_path, playbook):
    """A PC listed with its password but no NAS address is what a misspelt address looks like: refused by both
    playbooks before anything runs, as a Mac is, never taken for a setup without a NAS and its backups dropped."""
    tree = example_tree(
        tmp_path, PROXMOX_ONLY_LOCAL_YML + "windows_backups: [{name: desktop, quota_gib: 1024, uid: 3201}]\n"
    )
    passwords = json.dumps({"vault_windowsbackup_passwords": {"desktop": SMB_PASSWORD}})
    rc, out = argspec_pass(tree, playbook, "-e", passwords)
    assert rc != 0, out[-3000:]
    assert "sets windows_backups but neither truenas_static_address nor truenas_bootstrap_address" in out, out[-3000:]
    assert SMB_PASSWORD not in out


@pytest.mark.parametrize(
    "name", ["Refuse an incomplete Time Machine section", "Refuse an incomplete Windows backups section"]
)
def test_the_nas_test_playbook_runs_the_real_pre_tasks(name):
    """tests/integration/truenas.yml asserts the Time Machine and Windows backups sections as truenas.yml does, so the
    integration tests run the checks just deploy truenas runs."""
    real = next(play for play in yaml.safe_load((ROOT / "truenas.yml").read_text()) if play.get("pre_tasks"))
    (test,) = yaml.safe_load((ROOT / "tests" / "integration" / "truenas.yml").read_text())
    ours = [t for t in real["pre_tasks"] if t["name"] == name]
    assert ours and [t for t in test["pre_tasks"] if t["name"] == name] == ours, "the pre-task is missing or differs"
    assert test["roles"] == real["roles"]


# What the NAS is handed for the PCs, from group_vars/nas/windowsbackup.yml and group_vars/nas/smb.yml: Time Machine's,
# each feature's own lists the PCs'.
WINDOWS_BACKUP_INPUTS = TIME_MACHINE_INPUTS.replace("_timemachine", "_windowsbackup")


def test_windows_backups_give_each_pc_a_dataset_login_and_share(tmp_path):
    """Per PC a dataset with its quota and no refquota under one of their own, a daily and a weekly task, an SMB-only
    login with its uid, its directory's owner and a plain share that refuses the Proxmox host, and the SMB service
    started by the SMB stage; a retired PC's login, share and tasks closed and its password not wanted; nothing
    without a PC; and a Mac beside a PC, each with its own."""
    tree = example_tree(tmp_path)
    pve = resolve_on(tree, "truenas", "proxmox_address")
    old = {"name": "old", "quota_gib": 512, "uid": 3202, "retired": True}
    given = {"windows_backups": [PC, old], "vault_windowsbackup_passwords": {"desktop": SMB_PASSWORD}}
    got = resolve_on(tree, "truenas", WINDOWS_BACKUP_INPUTS, "-e", json.dumps(given))
    assert [(d["name"], d["share_type"], d["properties"]) for d in got["datasets"]] == [
        ("persistent/windowsbackup", "SMB", {"quota": (1024 + 512) * 2**30}),
        ("persistent/windowsbackup/desktop", "SMB", {"quota": 1024 * 2**30, "sync": "STANDARD"}),
        ("persistent/windowsbackup/old", "SMB", {"quota": 512 * 2**30, "sync": "STANDARD"}),
    ]
    assert set(got["all_datasets"]) >= {d["name"] for d in got["datasets"]}
    # Daily for 14 days and weekly for four weeks, both at 06:00; the weekly task keeps the name it was deployed with,
    # so the NAS updates it in place.
    daily = {"minute": "00", "hour": "06", "dom": "*", "month": "*", "dow": "*"}
    weekly = {**daily, "dow": "7"}
    assert got["tasks"] == [
        {
            "dataset": f"persistent/windowsbackup/{name}",
            "allow_empty": True,
            "recursive": False,
            "enabled": enabled,
            "naming_schema": schema,
            "lifetime_value": value,
            "lifetime_unit": unit,
            "schedule": schedule,
        }
        for name, enabled in (("desktop", True), ("old", False))
        for schema, value, unit, schedule in (
            ("daily-%Y-%m-%d_%H-%M", 14, "DAY", daily),
            ("weekly-%Y-%m-%d_%H-%M", 4, "WEEK", weekly),
        )
    ]
    assert set(got["all_tasks"]) >= {"persistent/windowsbackup/desktop", "persistent/windowsbackup/old"}
    assert got["smb"] == {
        "aapl_extensions": True,
        "encryption": "REQUIRED",
        "enable_smb1": False,
        "ntlmv1_auth": False,
        "multichannel": False,
        "localmaster": False,
        "smb_options": "",
        "admin_group": None,
    }
    assert got["users"] == [
        {
            "username": "wb-desktop",
            "uid": 3201,
            "full_name": "Windows backups, desktop",
            "smb": True,
            "shell": "/usr/sbin/nologin",
            "locked": False,
            "password_disabled": False,
        },
        {
            "username": "wb-old",
            "uid": 3202,
            "full_name": "Windows backups, old",
            "smb": False,
            "shell": "/usr/sbin/nologin",
            "locked": True,
            "password_disabled": True,
        },
    ]
    assert got["passwords"] == ["wb-desktop"] and got["api_user_smb"] is False
    assert resolve_on(tree, "truenas", "truenas_user_passwords", "-e", json.dumps(given)) == {
        "wb-desktop": SMB_PASSWORD
    }
    assert got["permissions"] == [
        {"path": f"/mnt/persistent/windowsbackup/{name}", "user": f"wb-{name}", "group": f"wb-{name}", "mode": "700"}
        for name in ("desktop", "old")
    ]
    assert got["shares"] == [
        {
            "name": f"wb-{name}",
            "path": f"/mnt/persistent/windowsbackup/{name}",
            "purpose": "DEFAULT_SHARE",
            "comment": f"Windows backups, {name}",
            "enabled": enabled,
            "options": {"aapl_name_mangling": False, "hostsallow": [], "hostsdeny": [pve]},
        }
        for name, enabled in (("desktop", True), ("old", False))
    ]
    assert got["smb_service"] == {"enabled": True, "state": "started"} and got["cifs"] is None
    assert got["network"]["service_announcement"] == {"netbios": False, "mdns": True, "wsd": False}

    # Every PC retired: the service is stopped by the SMB stage, with no login check, and no password is wanted, the
    # passwords as the template leaves them, "", too.
    for passwords in ({}, ""):
        retired = {"windows_backups": [{**PC, "retired": True}, old], "vault_windowsbackup_passwords": passwords}
        got = resolve_on(tree, "truenas", WINDOWS_BACKUP_INPUTS, "-e", json.dumps(retired))
        assert got["smb_service"] == {"enabled": False, "state": "stopped"} and got["cifs"] is None
        assert got["passwords"] == [] and not [sh for sh in got["shares"] if sh["enabled"]]
        assert not [t for t in got["tasks"] if t["enabled"]] and len(got["datasets"]) == 3
    # An active PC's password unset is empty, which truenas.yml's check refuses before the role runs.
    unset = {"windows_backups": [PC], "vault_windowsbackup_passwords": ""}
    assert resolve_on(tree, "truenas", "truenas_user_passwords", "-e", json.dumps(unset)) == {"wb-desktop": ""}

    # No PC: nothing of the PCs', and with no Mac either nothing for the SMB stage, SMB stopped.
    got = resolve_on(tree, "truenas", WINDOWS_BACKUP_INPUTS)
    assert (got["datasets"], got["tasks"], got["smb"], got["users"], got["shares"]) == ([], [], {}, [], [])
    assert got["api_user_smb"] is None and got["smb_service"] == {"enabled": False, "state": "stopped"}
    assert "service_announcement" not in got["network"]

    # A Mac and a PC: each its own login, password, owner and share, the Mac's first, and one SMB service.
    both = {
        **given,
        "timemachine_backups": [MAC],
        "vault_timemachine_passwords": {"laptop": OTHER_PASSWORD},
    }
    got = resolve_on(tree, "truenas", WINDOWS_BACKUP_INPUTS, "-e", json.dumps(both))
    assert [u["username"] for u in got["users"]] == ["tm-laptop", "wb-desktop", "wb-old"]
    assert [(sh["name"], sh["purpose"]) for sh in got["shares"]] == [
        ("tm-laptop", "TIMEMACHINE_SHARE"),
        ("wb-desktop", "DEFAULT_SHARE"),
        ("wb-old", "DEFAULT_SHARE"),
    ]
    assert [p["user"] for p in got["permissions"]] == ["tm-laptop", "wb-desktop", "wb-old"]
    assert resolve_on(tree, "truenas", "truenas_user_passwords", "-e", json.dumps(both)) == {
        "tm-laptop": OTHER_PASSWORD,
        "wb-desktop": SMB_PASSWORD,
    }
    assert {"persistent/timemachine/laptop", "persistent/windowsbackup/desktop"} <= set(got["all_datasets"])
    assert got["smb_service"] == {"enabled": True, "state": "started"}
    # The Mac retired beside an active PC: SMB stays up for the PC.
    mac_retired = {**both, "timemachine_backups": [{**MAC, "retired": True}], "vault_timemachine_passwords": ""}
    got = resolve_on(tree, "truenas", WINDOWS_BACKUP_INPUTS, "-e", json.dumps(mac_retired))
    assert got["smb_service"] == {"enabled": True, "state": "started"} and got["passwords"] == ["wb-desktop"]


def without(settings, *names):
    return {name: value for name, value in settings.items() if name not in names}


# Each problem with local.yml's Kubernetes section, and what the message says. Most are checked by resolving
# kubernetes_settings_error; the playbooks' assert on it is checked below.
@pytest.mark.parametrize(
    ("local_yml", "extra", "expected"),
    [
        pytest.param(None, CLUSTER_VARS, [], id="example-filled-in"),
        pytest.param(
            as_local_yml(example() | {"kubernetes_node_addresses": {"homeserver-cp-1": "192.0.2.30"}}),
            CLUSTER_VARS,
            [
                "kubernetes_node_addresses must give an address to each node of the cluster, with a NAS or without",
                "It gives none to homeserver-worker-1.",
            ],
            id="nas-without-the-worker",
        ),
        pytest.param(
            as_local_yml(
                {"proxmox_address": "192.0.2.20", "kubernetes_node_addresses": {"homeserver-cp-1": "192.0.2.30"}}
                | {"kubernetes_node_sizes": {"homeserver-cp-1": {"cores": 4, "data_disk_gib": 20}}}
            ),
            CLUSTER_VARS,
            [
                "It gives none to homeserver-worker-1.",
                "homeserver-cp-1 runs the control plane alone and takes no data or media disk",
                "kubernetes_node_sizes must give homeserver-worker-1, which runs the apps, cores, memory_mib",
            ],
            id="proxmox-only-single-node-as-before",
        ),
        pytest.param(
            None,
            CLUSTER_VARS
            | {
                "kubernetes_node_macs": {
                    "homeserver-cp-1": mac(0xAB).upper(),
                    "homeserver-worker-1": "00:" + mac(2)[3:],
                }
            },
            [
                "kubernetes_node_macs must give each node a locally administered MAC",
                "Missing or not of that form: homeserver-cp-1, homeserver-worker-1.",
            ],
            id="mac-upper-case-or-universal",
        ),
        pytest.param(
            None,
            without(CLUSTER_VARS, "flux_sync_url"),
            ["flux_sync_url must name the Git repository this cluster syncs"],
            id="flux-url-placeholder",
        ),
        pytest.param(
            as_local_yml(without(example(), "flux_sync_url", "kubernetes_lb_frigate_ip")),
            without(CLUSTER_VARS, "flux_sync_url"),
            ["flux_sync_url must name the Git repository", "set kubernetes_lb_frigate_ip in group_vars/all/local.yml"],
            id="flux-url-and-an-lb-address-missing",
        ),
        pytest.param(PROXMOX_ONLY_CLUSTER_LOCAL_YML, CLUSTER_VARS, [], id="proxmox-only-sized"),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace("kubernetes_node_sizes:", "unused_sizes:"),
            CLUSTER_VARS,
            [
                "kubernetes_node_sizes must give homeserver-worker-1, which runs the apps, cores, memory_mib, "
                "system_disk_gib, data_disk_gib, media_disk_gib"
            ],
            id="proxmox-only-unsized",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace("media_disk_gib: 100", "media_disk_gib: 0"),
            CLUSTER_VARS,
            [
                "set media_disk_gib for homeserver-worker-1 in kubernetes_node_sizes above 0, or set "
                "kubernetes_media_on_data_volume"
            ],
            id="proxmox-only-no-media-disk",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace("media_disk_gib: 100", "media_disk_gib: 0")
            + "kubernetes_media_on_data_volume: true\n",
            CLUSTER_VARS,
            [],
            id="proxmox-only-media-on-the-data-volume",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace(
                "homeserver-worker-1: 192.0.2.31}", "homeserver-worker-1: 192.0.2.31, homeserver-worker-2: 192.0.2.32}"
            ).replace("cores: 4", "cores: four"),
            CLUSTER_VARS,
            [
                "It names homeserver-worker-2, which the cluster does not have.",
                "kubernetes_node_sizes: homeserver-worker-1: cores must be a whole number.",
            ],
            id="proxmox-only-a-third-node-and-a-bad-size",
        ),
        pytest.param(
            PROXMOX_ONLY_LOCAL_YML + "kubernetes_node_adresses: {homeserver-cp-1: 192.0.2.30}\n"
            "flux_sync_url: https://example.invalid/homeserver.git\n",
            {},
            ["group_vars/all/local.yml sets flux_sync_url but no kubernetes_node_addresses"],
            id="misspelt-addresses",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_api_sans": "k8s-api.home.arpa"},
            ["kubernetes_api_sans must be a list of names, not a string."],
            id="api-sans-a-string",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": ["homeserver-worker-1"]},
            ["kubernetes_node_sizes must map node names to their sizes."],
            id="sizes-not-a-mapping",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"disk_gib": 10, "cores": -1}}},
            [
                "homeserver-worker-1: disk_gib is not a size (cores, memory_mib",
                "homeserver-worker-1: cores must be a whole number",
            ],
            id="unknown-and-negative-sizes",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"cores": 0, "memory_mib": 0}}},
            ["homeserver-worker-1: cores must be at least 1; homeserver-worker-1: memory_mib must be at least 1"],
            id="no-cores-or-memory",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"data_disk_gib": 5}}},
            ["homeserver-worker-1: data_disk_gib must be 0 or at least 11: its Talos volume takes 10 GiB"],
            id="data-disk-under-the-volume-minimum",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace("data_disk_gib: 20", "data_disk_gib: 0"),
            CLUSTER_VARS,
            ["homeserver-worker-1 runs the apps, and their data lives on its data disk"],
            id="proxmox-only-no-data-disk",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"data_disk_gib": 0}}},
            [
                "homeserver-worker-1 runs the apps, and their data lives on its data disk: its data_disk_gib in "
                "kubernetes_node_sizes must be at least 11, not 0."
            ],
            id="nas-worker-without-a-data-disk",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-cp-1": {"media_disk_gib": 50}}},
            ["homeserver-cp-1 runs the control plane alone and takes no data or media disk"],
            id="control-plane-with-a-media-disk",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-cp-1": {"memory_mib": 1024, "system_disk_gib": 8}}},
            [
                "homeserver-cp-1 needs at least 2048 MiB of memory",
                "homeserver-cp-1's system_disk_gib in kubernetes_node_sizes must be at least 10",
                "kubernetes_node_sizes must give homeserver-worker-1",
            ],
            id="control-plane-too-small",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            CLUSTER_VARS
            | {
                "kubernetes_node_sizes": {
                    "homeserver-cp-1": {"cores": 2, "memory_mib": 2048, "system_disk_gib": 10},
                    "homeserver-worker-1": {
                        "cores": 2,
                        "memory_mib": 6144,
                        "system_disk_gib": 32,
                        "data_disk_gib": 11,
                        "media_disk_gib": 11,
                    },
                },
                # What such a worker holds: the platform, Homepage and Nextcloud (scripts/runbooks/talos.md).
                "kubernetes_apps": ["homepage", "nextcloud"],
            },
            [],
            id="proxmox-only-smallest-sizes",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"data_disk_gib": 705}}},
            [
                "With a NAS, homeserver-worker-1's data disk, homeserver-cp-1's system disk and Home Assistant's disk "
                "(769 GiB together) go on the NAS's persistent VM dataset, whose quota of 1024 GiB "
                "(vm_storage_persistent_quota_gib in group_vars/all/storage.yml) also holds their snapshots and any "
                "other persistent VM: before the VMs exist, keep their sizes in kubernetes_node_sizes and haos_size to "
                "at most 768 GiB together; once they do, since a disk is never shrunk, raise the quota instead"
            ],
            id="nas-persistent-disks-above-the-quota",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"data_disk_gib": 704}}},
            [],
            id="nas-persistent-disks-within-the-quota",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace(", media_disk_gib: 100", "")
            + "kubernetes_media_on_data_volume: true\n",
            CLUSTER_VARS,
            [],
            id="proxmox-only-media-on-the-data-volume-no-media-size",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML + "kubernetes_media_on_data_volume: true\n",
            CLUSTER_VARS,
            [
                "kubernetes_node_sizes gives homeserver-worker-1 a media disk, and kubernetes_media_on_data_volume "
                "keeps the media on the data volume instead: choose one"
            ],
            id="proxmox-only-media-disk-and-media-on-the-data-volume",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"media_disk_gib": 100}}},
            ["With a NAS the media live on the NAS, not on a disk of homeserver-worker-1's"],
            id="nas-worker-with-a-media-disk",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_media_on_data_volume": True},
            ["kubernetes_media_on_data_volume is for a setup without a NAS"],
            id="nas-media-on-the-data-volume",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML.replace("homeserver-worker-1: 192.0.2.31}", "homeserver-worker-1: }"),
            CLUSTER_VARS,
            ["It gives none to homeserver-worker-1."],
            id="worker-line-left-blank",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_addresses": ["192.0.2.30", "192.0.2.31"]},
            ["kubernetes_node_addresses must map each node to its address"],
            id="addresses-a-list",
        ),
        pytest.param(
            None,
            CLUSTER_VARS
            | {"kubernetes_node_addresses": {"homeserver-cp-1": "192.0.2.30", "homeserver-worker-1": "192.0.2.30"}},
            ["kubernetes_node_addresses gives two nodes the same address."],
            id="one-address-twice",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_macs": {"homeserver-cp-1": mac(1), "homeserver-worker-1": mac(1)}},
            ["kubernetes_node_macs gives two nodes the same MAC"],
            id="one-mac-twice",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"flux_sync_ref": "small-host"},
            ["flux_sync_ref must be a full reference, such as refs/heads/small-host"],
            id="flux-ref-a-branch-name",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"flux_sync_ref": "refs/heads/small-host"},
            ["flux_sync_ref names refs/heads/small-host, not refs/heads/main", "flux_sync_ref_unprotected: true"],
            id="flux-ref-unprotected",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"flux_sync_ref": "refs/heads/small-host", "flux_sync_ref_unprotected": True},
            [],
            id="flux-ref-unprotected-said-so",
        ),
        pytest.param(None, CLUSTER_VARS | {"kubernetes_ingress_allowed_range": "192.0.2.0/24"}, [], id="ingress-range"),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_ingress_allowed_range": "192.0.2.0"},
            ["kubernetes_ingress_allowed_range must be one IPv4 range in CIDR form"],
            id="ingress-range-an-address",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_ingress_allowed_range": "192.0.256.0/24"},
            ["kubernetes_ingress_allowed_range must be one IPv4 range in CIDR form"],
            id="ingress-range-out-of-bounds",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_ingress_allowed_range": "0.0.0.0/0"},
            ["keep them off 0.0.0.0/0, which is kubernetes_ingress_allowed_range, while kubernetes_egress_denied"],
            id="ingress-range-everyone-and-no-egress-range",
        ),
        *(
            pytest.param(
                None,
                CLUSTER_VARS | {"kubernetes_ingress_allowed_range": given},
                [f"kubernetes_ingress_allowed_range, {given}, leaves out {left_out}, the Proxmox host or a node"],
                id=f"ingress-range-{why}-and-no-egress-range",
            )
            for why, given, left_out in [
                ("another-vlan", "198.51.100.0/24", "192.0.2.20, 192.0.2.30, 192.0.2.31"),
                # The address the tailnet's clients arrive with.
                ("the-proxmox-host", "192.0.2.20/32", "192.0.2.30, 192.0.2.31"),
                ("the-nodes", "192.0.2.28/30", "192.0.2.20"),
            ]
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_ingress_allowed_range": "0.0.0.0/0", "kubernetes_egress_denied_range": ""},
            [],
            id="egress-range-none",
        ),
        pytest.param(
            None,
            CLUSTER_VARS
            | {"kubernetes_ingress_allowed_range": "198.51.100.0/24", "kubernetes_egress_denied_range": "127.0.0.0/8"},
            [],
            id="egress-range-of-its-own-as-wide-as-it-may-be",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_ingress_allowed_range": "192.0.2.0/27"},
            [],
            id="egress-range-the-clients-with-the-cluster",
        ),
        *(
            pytest.param(
                None,
                CLUSTER_VARS | {"kubernetes_egress_denied_range": given},
                [f"cannot keep them off {given}, which is kubernetes_egress_denied_range: set"],
                id=f"egress-range-{why}",
            )
            for why, given in {
                "not-its-first-address": "192.0.2.7/24",
                "zeros-in-front": "192.0.2.000/24",
                "too-wide": "0.0.0.0/7",
            }.items()
        ),
        *(
            pytest.param(
                None,
                CLUSTER_VARS | {"kubernetes_egress_denied_range": given},
                ["kubernetes_egress_denied_range must be one IPv4 range in CIDR form"],
                id=f"egress-range-{why}",
            )
            for why, given in {"an-address": "192.0.2.0", "a-name": "lan", "a-list": ["192.0.2.0/24"]}.items()
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"vault_talos_secrets": "certs: {}\n"},
            ["The vault holds vault_talos_secrets", "secrets.yaml in the cluster's credentials directory"],
            id="talos-bundle-in-the-vault",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"flux_sync_url": "git@github.com:someone/homeserver.git"},
            ["flux_sync_url must name the Git repository this cluster syncs, over HTTPS"],
            id="flux-url-over-ssh",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"truenas_static_address": ""},
            ["gives only truenas_bootstrap_address, a DHCP lease the NAS play replaces"],
            id="nas-bootstrap-address-only",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            CLUSTER_VARS | {"proxmox_address": "pve.home.arpa"},
            ["proxmox_address in group_vars/all/local.yml is pve.home.arpa: give the host's IPv4 address there"],
            id="proxmox-only-host-name",
        ),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML,
            CLUSTER_VARS | {"proxmox_address": "192.0.2.256"},
            ["proxmox_address in group_vars/all/local.yml is 192.0.2.256"],
            id="proxmox-only-address-out-of-bounds",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"proxmox_address": "pve.home.arpa"},
            ["proxmox_address in group_vars/all/local.yml is pve.home.arpa"],
            id="nas-proxmox-host-name",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_node_sizes": {"homeserver-worker-1": {"system_disk_gib": 20}}},
            ["homeserver-worker-1's system_disk_gib in kubernetes_node_sizes must be at least 32"],
            id="worker-system-disk-too-small",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_traefik_ip": "192.0.2.50"},
            ["kubernetes_lb_traefik_ip 192.0.2.50 is outside kubernetes_lb_range 192.0.2.40-192.0.2.49"],
            id="lb-address-outside-the-range",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_frigate_ip": "192.0.2.40"},
            ["kubernetes_lb_traefik_ip and kubernetes_lb_frigate_ip must differ"],
            id="lb-address-twice",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_range": "192.0.2.24/28"},
            ["kubernetes_lb_range 192.0.2.24/28 includes node addresses 192.0.2.30"],
            id="lb-range-over-a-node-cidr",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_range": "192.0.2.40/29"},
            [],
            id="lb-range-a-cidr",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_range": "pool-a"},
            ["kubernetes_lb_range must be IPv4 addresses as first-last"],
            id="lb-range-not-addresses",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_range": "192.0.2.40-192.0.2.400"},
            ["kubernetes_lb_range must be IPv4 addresses as first-last"],
            id="lb-range-address-out-of-bounds",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_range": "192.0.2.40/33"},
            ["kubernetes_lb_range must be IPv4 addresses as first-last"],
            id="lb-range-prefix-out-of-bounds",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_lb_traefik_ip": "192.0.2.400"},
            ["kubernetes_lb_traefik_ip must be an IPv4 address, such as 192.0.2.40, not 192.0.2.400."],
            id="lb-address-out-of-bounds",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_apps": "media"},
            ["kubernetes_apps must be a list of the app groups this host runs, such as [media, homepage]. The groups:"],
            id="apps-not-a-list",
        ),
        pytest.param(
            None,
            CLUSTER_VARS | {"kubernetes_apps": ["media", "medias", "jellyfin"]},
            [
                "kubernetes_apps must be a list of the app groups this host runs, such as [media, homepage], and "
                "there is no group medias, jellyfin. The groups: media, nextcloud, photoprism, frigate, homepage."
            ],
            id="apps-that-are-no-group",
        ),
        # talos_config_dir is the cluster's own group's: the host's play, which lacks it, reads the setting as unset.
        pytest.param(
            as_local_yml(example() | {"sops_age_key_file": "{{ talos_config_dir }}/age.agekey"}),
            CLUSTER_VARS,
            [],
            id="a-template-of-another-groups-variable",
        ),
    ],
)
def test_kubernetes_settings_are_checked(tmp_path, local_yml, extra, expected):
    errors = resolve_on(
        example_tree(tmp_path, local_yml), "homeserver", "kubernetes_settings_error", "-e", json.dumps(extra)
    )
    if not expected:
        assert errors == []
    for text in expected:
        assert any(text in error for error in errors), f"{text!r} not in {errors}"
    # The clients' range is what the apps are kept off while local.yml names no other, and is refused once.
    if expected and "kubernetes_ingress_allowed_range" in extra:
        assert len(errors) == 1, errors


@pytest.mark.parametrize(
    ("given", "denied"),
    [
        pytest.param({"kubernetes_ingress_allowed_range": "192.0.2.0/24"}, "192.0.2.0/24", id="the-clients-range"),
        pytest.param(
            {"kubernetes_ingress_allowed_range": "192.0.2.0/24", "kubernetes_egress_denied_range": "198.51.100.0/24"},
            "198.51.100.0/24",
            id="its-own",
        ),
        pytest.param(
            {"kubernetes_ingress_allowed_range": "192.0.2.0/24", "kubernetes_egress_denied_range": ""},
            "192.0.2.10/32",
            id="none",
        ),
        pytest.param(
            {"kubernetes_ingress_allowed_range": "192.0.2.0/24", "kubernetes_egress_denied_range": None},
            "192.0.2.0/24",
            id="blank-is-the-clients-range",
        ),
    ],
)
def test_the_apps_are_kept_off_the_range_traefik_serves(tmp_path, given, denied):
    """Opening the apps to the LAN also closes the LAN to them, with nothing more to set; local.yml, here a file read
    after the tracked ones as on a workstation, can name another range or none."""
    tree = example_tree(tmp_path)
    local = tree / "group_vars" / "all" / "local.yml"
    local.write_text(local.read_text() + "\n" + yaml.safe_dump(given))
    settings = resolve_on(tree, "homeserver-k8s", "flux_bootstrap_settings", *CLUSTER_ARGS)
    assert settings["EGRESS_DENIED_RANGE"] == denied


def test_the_age_key_must_be_one_sops_yaml_names(tmp_path):
    """Every recipient of every rule, several in one rule too, as sops writes them, and none from a comma left at the
    end, which a key nobody could read would match; or local.yml's own list, for a cluster that syncs another branch."""
    tree = example_tree(tmp_path)
    rules = [{"path_regex": "a", "age": "age1one, age1two,"}, {"path_regex": "b", "age": "age1one"}]
    (tree / ".sops.yaml").write_text(yaml.safe_dump({"creation_rules": rules}))
    given = ("--playbook-dir", str(tree), *CLUSTER_ARGS)
    assert resolve_on(tree, "homeserver-k8s", "flux_bootstrap_age_recipients", *given) == ["age1one", "age1two"]
    with (tree / "group_vars/all/local.yml").open("a") as local:
        local.write("\nsops_age_recipients: [age1lab]\n")
    assert resolve_on(tree, "homeserver-k8s", "flux_bootstrap_age_recipients", *given) == ["age1lab"]


@pytest.mark.parametrize("playbook", ["site.yml", "truenas.yml", "proxmox.yml"])
def test_example_left_unchanged_is_refused(tmp_path, playbook):
    """local.yml.example copied as it is: its <mac> and <you> placeholders stop every playbook before any role
    runs, naming the variables, and never reach a VM's configuration."""
    rc, out = argspec_pass(example_tree(tmp_path), playbook)
    assert rc != 0, out[-3000:]
    assert "kubernetes_node_macs must give each node" in out and "flux_sync_url must name" in out, out[-3000:]
    assert "TASK [truenas :" not in out and "TASK [proxmox_" not in out, out[-3000:]


@pytest.mark.parametrize("playbook", ["site.yml", "proxmox.yml"])
def test_kubernetes_present_cannot_be_set(tmp_path, playbook):
    """kubernetes_present is worked out from the node addresses; given with -e, "false" would count as true."""
    tree = example_tree(tmp_path, example_without_kubernetes())
    rc, out = argspec_pass(tree, playbook, "-e", "kubernetes_present=false")
    assert rc != 0, out[-3000:]
    assert "kubernetes_present is worked out from kubernetes_node_addresses" in out, out[-3000:]
    assert "TASK [truenas :" not in out and "TASK [proxmox_" not in out, out[-3000:]


# local.yml's router section, with an RFC 5737 address and the example's made-up pin.
ROUTER_LOCAL_YML = (
    'opnsense_address: 192.0.2.1\nopnsense_api_cert_sha256: "'
    + ":".join(["AA", "BB", "CC", "DD", "EE", "FF", "00", "11", "22", "33", "44", "55", "66", "77", "88", "99"] * 2)
    + '"\n'
)


# local.yml's DHCP lines: the pool and the Proxmox host's MAC, with the cluster's nodes and their MACs.
DHCP_LOCAL_YML = f'router_dhcp_range: 192.0.2.100-192.0.2.199\nproxmox_mac: "{mac(9)}"\n'
CLUSTER_PART_MACS = (
    PROXMOX_ONLY_CLUSTER_LOCAL_YML.removeprefix(PROXMOX_ONLY_LOCAL_YML)
    + f'kubernetes_node_macs: {{homeserver-cp-1: "{mac(1)}", homeserver-worker-1: "{mac(2)}"}}\n'
)


def test_router_play_passes_its_checks(tmp_path):
    """With the router section, router.yml's role validates its arguments and passes its own input checks; the
    connection itself (opnsense_info) is left out here."""
    rc, out = argspec_pass(example_tree(tmp_path, PROXMOX_ONLY_LOCAL_YML + ROUTER_LOCAL_YML), "router.yml")
    assert rc == 0, out[-3000:]
    assert out.count("Validating arguments against arg spec 'main'") == 1, out[-3000:]
    assert "validate | Check the role's inputs" in out, out[-3000:]


@pytest.mark.parametrize(
    ("local_yml", "records"),
    [
        pytest.param(
            None,
            [
                {
                    "hostname": "*",
                    "domain": "homeserver.internal",
                    "address": "192.0.2.40",
                    "description": "the apps' domain, to Traefik",
                }
            ],
            id="cluster",
        ),
        pytest.param(example_without_kubernetes(), [], id="no-cluster"),
    ],
)
def test_the_routers_dns_records_follow_the_cluster(tmp_path, local_yml, records):
    """With a cluster, the router answers every name under the apps' domain with Traefik's address
    (group_vars/router/dns.yml); without one, it keeps no record of its own, which deletes one a cluster left."""
    assert resolve_on(example_tree(tmp_path, local_yml), "opnsense", "opnsense_dns_records") == records


def test_the_routers_dhcp_follows_the_machines(tmp_path):
    """With router_dhcp_range, the router's Dnsmasq gets the pool and a host entry for each machine this repo knows:
    the nodes and the Proxmox host at their addresses, Home Assistant by name (group_vars/router/dhcp.yml)."""
    local_yml = PROXMOX_ONLY_LOCAL_YML + ROUTER_LOCAL_YML + DHCP_LOCAL_YML + CLUSTER_PART_MACS
    local_yml += f'haos_mac: "{mac(3)}"\n'
    dhcp = resolve_on(example_tree(tmp_path, local_yml), "opnsense", "opnsense_dhcp")
    assert {k: v for k, v in dhcp.items() if k != "hosts"} == {
        "interface": "lan",
        "range_start": "192.0.2.100",
        "range_end": "192.0.2.199",
        "domain": "lan.internal",
        "lease_time": 86400,
        "host_lease_time": 604800,
    }
    assert [(h["name"], h["mac"], h["address"]) for h in dhcp["hosts"]] == [
        ("homeserver-cp-1", mac(1), "192.0.2.30"),
        ("homeserver-worker-1", mac(2), "192.0.2.31"),
        ("homeassistant", mac(3), ""),
        ("pve", mac(9), "192.0.2.20"),
    ]
    tree = example_tree(tmp_path / "none", PROXMOX_ONLY_LOCAL_YML + ROUTER_LOCAL_YML)
    assert resolve_on(tree, "opnsense", "opnsense_dhcp is none") is True


def test_router_play_ends_without_an_address(tmp_path):
    rc, out = argspec_pass(example_tree(tmp_path, PROXMOX_ONLY_LOCAL_YML), "router.yml")
    assert rc == 0, out[-3000:]
    assert "so this setup leaves the router alone" in out and "TASK [opnsense :" not in out, out[-3000:]


@pytest.mark.parametrize(
    ("local_yml", "extra", "message"),
    [
        pytest.param(
            ROUTER_LOCAL_YML,
            ("-e", "router_present=false"),
            "router_present is worked out from opnsense_address",
            id="switch-given",
        ),
        pytest.param(
            ROUTER_LOCAL_YML.replace("192.0.2.1", "router.example"),
            (),
            "must be the router's IPv4 address, not router.example",
            id="not-an-address",
        ),
        pytest.param(
            ROUTER_LOCAL_YML.replace("opnsense_address", "opnsense_adress"),
            (),
            "sets opnsense_api_cert_sha256 but no opnsense_address",
            id="misspelt-address",
        ),
        pytest.param(
            "",
            ("-e", "opnsense_restore=latest"),
            "This run asks for opnsense_restore, but group_vars/all/local.yml gives no opnsense_address",
            id="restore-without-address",
        ),
        pytest.param(
            "",
            ("-e", "opnsense_backup_accept=true", "-e", "opnsense_bootstrap_cert_sha256=AA:BB"),
            "asks for opnsense_backup_accept and opnsense_bootstrap_cert_sha256, but",
            id="backup-options-without-address",
        ),
        pytest.param(
            ROUTER_LOCAL_YML
            + PROXMOX_ONLY_CLUSTER_LOCAL_YML.removeprefix(PROXMOX_ONLY_LOCAL_YML).replace(
                "kubernetes_node_addresses", "kubernetes_node_adresses"
            ),
            (),
            "but no kubernetes_node_addresses, which usually means it is misspelt",
            id="misspelt-cluster",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + "truenas_mail_server: smtp.example.org\n",
            (),
            "sets truenas_mail_server but neither truenas_static_address nor truenas_bootstrap_address",
            id="nas-settings-without-a-nas",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + "haos_vmid: 310\n",
            (),
            "sets haos_vmid but no haos_mac, which usually means it is misspelt",
            id="misspelt-home-assistant",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + DHCP_LOCAL_YML.replace("192.0.2.100-192.0.2.199", "192.0.2.100"),
            (),
            "router_dhcp_range in group_vars/all/local.yml must be the pool as two IPv4 addresses",
            id="dhcp-range-not-a-range",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + DHCP_LOCAL_YML.replace("192.0.2.100-192.0.2.199", "198.51.100.100-198.51.100.199"),
            (),
            "The router would reserve 192.0.2.20 for pve, outside router_dhcp_range's /24",
            id="dhcp-reserved-outside",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + DHCP_LOCAL_YML + f'truenas_mac: "{mac(8)}"\ntruenas_static_address: 192.0.2.20/24\n',
            (),
            "The router would reserve 192.0.2.20 for both",
            id="dhcp-address-twice",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + DHCP_LOCAL_YML + CLUSTER_PART_MACS.replace(mac(1), mac(9)),
            (),
            f"homeserver-cp-1 and pve have the same MAC, {mac(9)}",
            id="dhcp-mac-twice",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + DHCP_LOCAL_YML.replace(mac(9), "nope"),
            (),
            "proxmox_mac must be a MAC written as six pairs of hex digits joined by colons, not nope",
            id="dhcp-mac-format",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + DHCP_LOCAL_YML,
            ("-e", "router_dhcp_domain=homeserver.internal"),
            "router_dhcp_domain is homeserver.internal, the apps' domain too",
            id="dhcp-domain-is-the-apps",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + DHCP_LOCAL_YML,
            ("-e", "router_dhcp_domain=lan.homeserver.internal"),
            "router_dhcp_domain is lan.homeserver.internal, under the apps' domain homeserver.internal",
            id="dhcp-domain-under-the-apps",
        ),
        pytest.param(
            ROUTER_LOCAL_YML
            + DHCP_LOCAL_YML.replace("192.0.2.100-192.0.2.199", "192.0.2.35-192.0.2.199")
            + CLUSTER_PART_MACS,
            (),
            "router_dhcp_range 192.0.2.35-192.0.2.199 shares addresses with kubernetes_lb_range 192.0.2.40-192.0.2.49",
            id="dhcp-pool-over-metallb",
        ),
        pytest.param(
            ROUTER_LOCAL_YML
            + DHCP_LOCAL_YML.replace("192.0.2.100-192.0.2.199", "192.0.2.45-192.0.2.199")
            + CLUSTER_PART_MACS.replace("192.0.2.40-192.0.2.49", "192.0.2.40/29"),
            (),
            "router_dhcp_range 192.0.2.45-192.0.2.199 shares addresses with kubernetes_lb_range 192.0.2.40/29",
            id="dhcp-pool-over-metallb-cidr",
        ),
        pytest.param(
            ROUTER_LOCAL_YML + f'proxmox_mac: "{mac(9)}"\n',
            (),
            "sets proxmox_mac but no router_dhcp_range, which usually means it is misspelt",
            id="dhcp-mac-without-range",
        ),
        # Given with -e, a string, which the Proxmox host's play refuses: this one would read it as Tailscale off and
        # turn the router's rule for direct tailnet connections off.
        pytest.param(
            ROUTER_LOCAL_YML + "tailscale_enabled: true\n",
            ("-e", "tailscale_enabled=false"),
            'tailscale_enabled must be true or false, not "false": given with -e it is a string',
            id="tailscale-string",
        ),
    ],
)
def test_router_settings_that_make_no_sense_are_refused(tmp_path, local_yml, extra, message):
    """Refused before the role runs, by the play on localhost, so an inventory without the router group cannot hide
    them. The cluster's, the NAS's and Home Assistant's settings are refused too: the DNS record and the DHCP hosts
    follow them, and a misspelt kubernetes_node_addresses would read as no cluster and delete the record."""
    rc, out = argspec_pass(example_tree(tmp_path, PROXMOX_ONLY_LOCAL_YML + local_yml), "router.yml", *extra)
    assert rc != 0, out[-3000:]
    assert message in out and "TASK [opnsense :" not in out, out[-3000:]


@pytest.mark.parametrize(("local_yml", "refused"), [("", False), (ROUTER_LOCAL_YML, True)])
def test_inventory_without_the_router_group(tmp_path, local_yml, refused):
    """An inventory made before the router group has none: without a router it still works, and with one the run is
    refused rather than matching no host and ending without a word."""
    tree = example_tree(tmp_path, PROXMOX_ONLY_LOCAL_YML + local_yml)
    inventory = tree / "inventory.example"
    inventory.write_text(re.sub(r"(?ms)^# The LAN's router.*?^opnsense\n", "", inventory.read_text()))
    assert "[router]" not in inventory.read_text()
    rc, out = argspec_pass(tree, "router.yml")
    assert (rc != 0) == refused, out[-3000:]
    if refused:
        assert "add [router] and opnsense to inventory" in out, out[-3000:]


def test_tailnet_test_playbook_runs_the_real_plays_roles():
    """tests/integration/tailnet.yml runs tailnet.yml's role with tailnet.yml's pre-tasks, so the integration tests
    run what just deploy tailnet, and proxmox.yml's first play, do."""
    (real,) = yaml.safe_load((ROOT / "tailnet.yml").read_text())
    (test,) = yaml.safe_load((ROOT / "tests" / "integration" / "tailnet.yml").read_text())
    assert test["roles"] == real["roles"] and test["pre_tasks"] == real["pre_tasks"]


def test_router_test_playbook_runs_the_real_plays_roles():
    """tests/integration/router.yml runs router.yml's role with router.yml's pre-tasks, so the integration tests run
    what just deploy router does."""
    real = next(play for play in yaml.safe_load((ROOT / "router.yml").read_text()) if play["hosts"] == "router")
    (test,) = yaml.safe_load((ROOT / "tests" / "integration" / "router.yml").read_text())
    assert test["roles"] == real["roles"] and test["pre_tasks"] == real["pre_tasks"]


def test_task_arguments_match_module_specs():
    specs = {path.stem: module_spec(path) for path in MODULES}
    accepted = {
        name: set(spec) | {alias for option in spec.values() for alias in option.get("aliases") or []}
        for name, spec in specs.items()
    }
    problems, called = [], set()
    for tasks_file in sorted(ROOT.glob("roles/*/tasks/*.yml")):
        where = tasks_file.relative_to(ROOT)
        for task in tasks_in(yaml.safe_load(tasks_file.read_text())):
            # module_defaults supplies arguments as well.
            calls = [(name, args, "module_defaults") for name, args in (task.get("module_defaults") or {}).items()]
            calls += [(name, args, task.get("name", "?")) for name, args in task.items()]
            for name, args, context in calls:
                module = name.removeprefix("ansible.legacy.")
                if module not in specs:
                    continue
                if context != "module_defaults":
                    called.add(module)
                if not isinstance(args, dict):
                    problems.append(f"{where}: {context}: {module} takes its options as a mapping")
                    continue
                for option in sorted(set(args) - accepted[module]):
                    problems.append(f"{where}: {context}: {module} has no option {option!r}")
    assert problems == []
    assert called == set(specs), f"modules no task calls: {sorted(set(specs) - called)}"


def task_nodes(node):
    """Every task's node in a task list's, including those inside blocks: a node knows the line it was read from."""
    for task in node.value if isinstance(node, yaml.SequenceNode) else []:
        if isinstance(task, yaml.MappingNode):
            yield task
            for key, value in task.value:
                if key.value in ("block", "rescue", "always"):
                    yield from task_nodes(value)


def test_tasks_calling_a_module_with_role_module_utils_skip_the_args_rule():
    """ansible-lint's args rule runs a module's main() to check a task's options, and cannot import a role's
    module_utils (only a collection's, ansible-lint#3891): the import failed at the first task calling a TrueNAS or
    OPNsense module, and the rule skipped the rest of that file with a warning. Each such task carries # noqa: args,
    so the rule checks every other task; test_task_arguments_match_module_specs checks its options."""
    own = {path.stem for path in ROOT.glob("roles/*/module_utils/*.py")}
    unimportable = {
        path.stem for path in MODULES if set(re.findall(r"ansible\.module_utils\.(\w+)", path.read_text())) & own
    }
    assert unimportable, "no module imports its role's module_utils: remove the noqa comments and this test"
    missing = []
    for tasks_file in sorted(ROOT.glob("roles/*/tasks/*.yml")):
        text = tasks_file.read_text()
        lines = text.splitlines()
        for task in task_nodes(yaml.compose(text, Loader=yaml.SafeLoader)):
            for key, _ in task.value:
                line = key.start_mark.line
                if key.value.removeprefix("ansible.legacy.") in unimportable and "# noqa: args" not in lines[line]:
                    missing.append(f"{tasks_file.relative_to(ROOT)}:{line + 1}: {key.value}")
    assert missing == [], "each needs # noqa: args on the module's line"


def test_secret_options_are_no_log():
    """An option that looks like a secret is no_log, so Ansible masks its value wherever it would print it."""
    specs = [(path.stem, module_spec(path)) for path in MODULES]
    for role in ROLES:
        argument_specs = yaml.safe_load((role / "meta" / "argument_specs.yml").read_text())["argument_specs"]
        specs += [(role.name, entry.get("options") or {}) for entry in argument_specs.values()]
    flagged, excepted = [], set()
    for owner, spec in specs:
        for dotted, name, option in options_in(spec):
            if not SECRET_NAME.search(name) or option.get("no_log") is True:
                continue
            if (owner, dotted) in NOT_SECRET:
                excepted.add((owner, dotted))
            else:
                flagged.append(f"{owner}: {dotted}")
    assert flagged == [], "options that look like secrets but are not no_log"
    assert excepted == set(NOT_SECRET), "NOT_SECRET names an option that no longer exists or is now no_log"


@pytest.mark.parametrize(
    ("apps", "excluded", "sections"),
    [
        pytest.param(None, [], "media nextcloud photoprism frigate", id="every-group"),
        pytest.param(
            ["media", "nextcloud", "homepage"], ["apps-photoprism", "apps-frigate"], "media nextcloud", id="some"
        ),
        pytest.param(
            [], [f"apps-{g}" for g in ("media", "nextcloud", "photoprism", "frigate", "homepage")], "", id="none"
        ),
    ],
)
def test_apps_this_host_runs(tmp_path, apps, excluded, sections):
    """local.yml's kubernetes_apps, the groups this host runs, becomes the Flux Kustomizations the sync leaves out and
    Homepage's sections. Unset, every group runs and nothing is left out; empty, the platform runs alone."""
    given = CLUSTER_VARS | ({"kubernetes_apps": apps} if apps is not None else {})
    got = resolve_on(
        example_tree(tmp_path),
        "homeserver-k8s",
        "[flux_bootstrap_sync_exclude, flux_bootstrap_settings.HOMEPAGE_SERVICES, kubernetes_settings_error]",
        "-e",
        json.dumps(given),
    )
    assert got == [excluded, sections, []]


def test_home_assistant_url_is_a_setting_only_when_given(tmp_path):
    """Homepage's tile reads ${HAOS_URL:=}: the setting exists only when local.yml names Home Assistant OS's address,
    which is never tracked."""
    tree = example_tree(tmp_path)
    assert "HAOS_URL" not in resolve_on(tree, "homeserver-k8s", "flux_bootstrap_settings", *CLUSTER_ARGS)
    given = json.dumps({**CLUSTER_VARS, "haos_url": "http://homeassistant.home.arpa/"})
    settings = resolve_on(tree, "homeserver-k8s", "flux_bootstrap_settings", "-e", given)
    assert settings["HAOS_URL"] == "http://homeassistant.home.arpa/"
    # Homepage shows its section then, last.
    assert settings["HOMEPAGE_SERVICES"].endswith(" frigate home")


@pytest.mark.parametrize("local_yml", [None, PROXMOX_ONLY_CLUSTER_LOCAL_YML], ids=["nas", "proxmox-only"])
@pytest.mark.parametrize("mapping", ["", "igpu"], ids=["no-gpu", "gpu"])
def test_gpu_follows_local_yml(tmp_path, local_yml, mapping):
    """Whether the host passes an iGPU through is per host: local.yml's kubernetes_gpu_mapping. The worker alone gets
    the PCI device, the GPU schematic and its label, in both setups, and the apps' settings ask for the device or for
    none; the manifests stay the same either way."""
    tree = example_tree(tmp_path, local_yml)
    given = json.dumps({**CLUSTER_VARS, "kubernetes_gpu_mapping": mapping})
    vms = resolve_on(tree, "homeserver", "proxmox_vm_vms", "-e", given)
    worker = "homeserver-worker-1"
    assert {vm["name"]: vm["hostpci"] for vm in vms} == {
        vm["name"]: ([{"mapping": "igpu", "pcie": True}] if mapping and vm["name"] == worker else []) for vm in vms
    }
    nodes = resolve_on(tree, "homeserver-k8s", "talos_nodes", "-e", given)
    assert {n["name"]: n["schematic"] for n in nodes} == {
        n["name"]: ("gpu" if mapping and n["name"] == worker else "base") for n in nodes
    }
    labelled = [n["name"] for n in nodes if any("homeserver.internal/gpu: intel" in p for p in n["patches"])]
    assert labelled == ([worker] if mapping else [])
    settings = resolve_on(tree, "homeserver-k8s", "flux_bootstrap_settings", "-e", given)
    assert (settings["GPU_I915"], settings["FRIGATE_DETECTOR_DEVICE"]) == (("1", "GPU") if mapping else ("0", "CPU"))


HAOS_ONLY_ARGS = ("-e", json.dumps({"haos_mac": mac(9)}))
# just's --all.
ALL_ARGS = ("-e", json.dumps({"cluster_vms": True}))


@pytest.mark.parametrize("playbook", ["suspend.yml", "resume.yml"])
@pytest.mark.parametrize(
    ("local_yml", "extra", "only", "validations", "says"),
    [
        pytest.param(None, CLUSTER_ARGS, "", 2, None, id="cluster-and-haos"),
        # Apps' names leave Home Assistant alone, and its name alone leaves the cluster unasked.
        pytest.param(None, CLUSTER_ARGS, "jellyfin, media", 1, "Leave Home Assistant alone", id="apps-only"),
        pytest.param(None, CLUSTER_ARGS, "homeassistant", 1, None, id="haos-only"),
        pytest.param(example_without_kubernetes(), HAOS_ONLY_ARGS, "", 1, "so this setup has no cluster", id="haos"),
        pytest.param(example_without_kubernetes(), (), "", 0, "so this setup has no Home Assistant VM", id="neither"),
        # --all adds the cluster's VMs, through the power entry point once more.
        pytest.param(None, (*CLUSTER_ARGS, *ALL_ARGS), "", 3, None, id="all"),
        pytest.param(
            example_without_kubernetes(), (*HAOS_ONLY_ARGS, *ALL_ARGS), "", 1, "no cluster", id="all-no-cluster"
        ),
    ],
)
def test_down_and_up_pass_the_argument_specs(tmp_path, playbook, local_yml, extra, only, validations, says):
    """just suspend and just resume pass roles/app_scale's and the proxmox_vm role's power entry point's checks with the
    tracked configuration and just's --only, and each play ends by itself in a setup without its part."""
    tree = example_tree(tmp_path, local_yml)
    rc, out = argspec_pass(tree, playbook, *extra, "-e", json.dumps({"only": only}))
    assert rc == 0, out[-3000:]
    assert out.count("Validating arguments against arg spec") == validations, out[-3000:]
    assert says is None or says in out, out[-3000:]


@pytest.mark.parametrize(
    ("extra", "only", "refused"),
    [
        pytest.param(HAOS_ONLY_ARGS, "jellyfin", "just suspend knows no jellyfin: only homeassistant", id="haos"),
        pytest.param((), "homeassistant", "knows no homeassistant, nor any other name", id="neither"),
    ],
)
def test_down_without_a_cluster_refuses_an_app(tmp_path, extra, only, refused):
    """Without a cluster no play checks app names, so Home Assistant's refuses every name but its own."""
    tree = example_tree(tmp_path, example_without_kubernetes())
    rc, out = argspec_pass(tree, "suspend.yml", *extra, "-e", json.dumps({"only": only}))
    assert rc != 0 and refused in out, out[-3000:]


@pytest.mark.parametrize("playbook", ["suspend.yml", "resume.yml"])
def test_all_takes_no_only(tmp_path, playbook):
    """--all stops or starts everything, so it refuses --only before any play changes anything."""
    tree = example_tree(tmp_path)
    rc, out = argspec_pass(tree, playbook, *CLUSTER_ARGS, *ALL_ARGS, "-e", json.dumps({"only": "jellyfin"}))
    assert rc != 0 and "so it takes no --only" in out, out[-3000:]
    assert out.count("Validating arguments against arg spec") == 0, out[-3000:]


@pytest.mark.parametrize(
    ("local_yml", "order"),
    [
        pytest.param(None, [301, 300], id="nas"),
        pytest.param(PROXMOX_ONLY_CLUSTER_LOCAL_YML, [301, 300], id="proxmox-only"),
    ],
)
def test_the_cluster_goes_down_worker_first(tmp_path, local_yml, order):
    """just suspend --all shuts the worker's VM down before the control plane's, whose API answers until the end, in
    both setups; just resume --all starts them the other way round."""
    tree = example_tree(tmp_path, local_yml)
    assert resolve_on(tree, "homeserver", "kubernetes_power_order", *CLUSTER_ARGS) == order


def test_down_and_up_read_only_alike(tmp_path):
    """Every play of both playbooks, and the test playbooks, read --only the same way: names, blanks and spaces
    dropped, and without it no names (everything)."""
    tree = example_tree(tmp_path)
    expressions = set()
    for playbook in ("suspend.yml", "resume.yml"):
        plays = yaml.safe_load((tree / playbook).read_text())
        apps = next(play for play in plays if play.get("roles"))
        haos = next(play for play in plays if "Home Assistant" in play["name"])
        expressions |= {play["vars"]["only_names"] for play in plays if "only_names" in play.get("vars", {})}
        role = apps["roles"][0]
        assert role["vars"]["app_scale_state"] == {"suspend.yml": "down", "resume.yml": "up"}[playbook]
        assert role["vars"]["app_scale_only"] == "{{ only_names }}"
        expressions |= {apps["vars"]["only_names"], haos["vars"]["only_names"]}
        power = haos["tasks"][0]["vars"]
        assert power["proxmox_vm_power"] == {"suspend.yml": "stopped", "resume.yml": "running"}[playbook]
        tests = yaml.safe_load((ROOT / "tests" / "integration" / "haos_power.yml").read_text())[0]["tasks"][0]
        assert tests["vars"]["proxmox_vm_power_vmids"] == power["proxmox_vm_power_vmids"]
    (expression,) = expressions
    tests = yaml.safe_load((ROOT / "tests" / "integration" / "apps.yml").read_text())[0]["roles"][0]["vars"]
    assert tests["app_scale_only"] == expression, "tests/integration/apps.yml reads --only as the playbooks do"
    inner = expression.strip().removeprefix("{{").removesuffix("}}")
    assert resolve_on(tree, "homeserver-k8s", inner, "-e", json.dumps({"only": " jellyfin,, media "})) == [
        "jellyfin",
        "media",
    ]
    assert resolve_on(tree, "homeserver-k8s", inner) == []


def test_only_suspend_all_goes_on_without_the_cluster_api():
    """just suspend --all alone leaves the apps as they are and goes on to the VMs when the cluster's API does not
    answer; just suspend without it, and just resume, are refused, just resume naming --all, which starts the
    cluster's VMs. tests/integration/apps.yml stands in for suspend.yml's play with the same expressions."""

    def role_vars(path):
        return next(play for play in yaml.safe_load(path.read_text()) if play.get("roles"))["roles"][0]["vars"]

    suspend, resume = role_vars(ROOT / "suspend.yml"), role_vars(ROOT / "resume.yml")
    tests = role_vars(ROOT / "tests" / "integration" / "apps.yml")
    assert suspend["app_scale_skip_unanswered"] == "{{ cluster_vms | default(false) | bool }}"
    assert "app_scale_skip_unanswered" not in resume, "resume.yml skips the API: just resume needs it"
    assert "just resume --all" in resume["app_scale_unanswered_note"]
    for name in ("app_scale_skip_unanswered", "app_scale_unanswered_note"):
        assert tests[name] == suspend[name], f"tests/integration/apps.yml sets {name} as suspend.yml does"


def test_flux_is_new_enough_to_substitute_strictly(tmp_path):
    """Strict substitution, which fails a manifest naming a setting that does not exist rather than giving it an empty
    string, is kustomize-controller's default from Flux 2.9; roles/flux_bootstrap sets no feature gate for it."""
    tree = example_tree(tmp_path)
    version = resolve_on(tree, "homeserver-k8s", "flux_bootstrap_instance.version", *CLUSTER_ARGS)
    major, minor = (int(part) for part in str(version).split(".")[:2])
    assert (major, minor) >= (2, 9), version


@pytest.mark.parametrize(("where", "refused"), [("homeserver/.talos", True), ("homeserver-talos", False)])
def test_talos_config_dir_must_be_outside_the_repository(tmp_path, where, refused):
    """talosconfig and kubeconfig never go inside the repository; a sibling directory whose name merely starts with
    the repository's is outside it."""
    tree = tmp_path / "homeserver"
    tree.mkdir()
    example_tree(tree)
    rc, out = argspec_pass(
        tree, "kubernetes.yml", *CLUSTER_ARGS, "-e", f"kubernetes_talos_config_dir={tmp_path / where}"
    )
    assert ("talos_config_dir must be outside the repository" in out) == refused, out[-3000:]
    assert (rc != 0) == refused, out[-3000:]


@pytest.mark.parametrize(("given", "expected"), [(None, ".talos/homeserver"), ("~/.talos/test", ".talos/test")])
def test_talos_config_dir_follows_local_yml(tmp_path, given, expected):
    """Where the cluster's credentials live comes from local.yml's kubernetes_talos_config_dir, with ~ expanded, and
    is ~/.talos/homeserver otherwise. A talos_config_dir written in local.yml would lose to group_vars/kubernetes,
    which outranks group_vars/all, hence a setting of its own: a test host must never share the home cluster's."""
    local_yml = (ROOT / "group_vars" / "all" / "local.yml.example").read_text()
    if given:
        local_yml += f"kubernetes_talos_config_dir: {given}\n"
    tree = example_tree(tmp_path, local_yml)
    assert resolve_on(tree, "homeserver-k8s", "talos_config_dir", *CLUSTER_ARGS) == str(Path.home() / expected)
    assert resolve_on(tree, "homeserver-k8s", "flux_bootstrap_kubeconfig", *CLUSTER_ARGS) == str(
        Path.home() / expected / "kubeconfig"
    )


@pytest.mark.parametrize(
    ("local_yml", "extra", "scrapers"),
    [
        pytest.param(None, CLUSTER_ARGS, ["192.0.2.30", "192.0.2.31"], id="nas-cluster"),
        pytest.param(EXAMPLE_LOCAL_YML, (), [], id="nas"),
        pytest.param(
            PROXMOX_ONLY_CLUSTER_LOCAL_YML, CLUSTER_ARGS, ["192.0.2.30", "192.0.2.31"], id="proxmox-only-cluster"
        ),
        pytest.param(PROXMOX_ONLY_LOCAL_YML, (), [], id="proxmox-only"),
    ],
)
def test_node_exporter_follows_the_cluster(tmp_path, local_yml, extra, scrapers):
    """The Proxmox host's exporter answers the cluster's nodes, where Prometheus runs, in both setups; without a
    cluster there is no Prometheus, and the role installs nothing."""
    tree = example_tree(tmp_path, local_yml)
    assert resolve_on(tree, "homeserver", "proxmox_node_exporter_scrapers", *extra) == scrapers


@pytest.mark.parametrize(
    ("given", "refusal"),
    [
        pytest.param("192.0.2.31", "proxmox_node_exporter_scrapers must be a list, not a string.", id="string"),
        pytest.param(
            ["homeserver-worker-1", "192.0.2.0/24"],
            "proxmox_node_exporter_scrapers takes IPv4 addresses; these are not: homeserver-worker-1, 192.0.2.0/24.",
            id="not-ipv4",
        ),
    ],
)
def test_node_exporter_inputs_are_checked(tmp_path, given, refusal):
    """Each refusal names the variable, before anything runs."""
    tree = example_tree(tmp_path, EXAMPLE_LOCAL_YML)
    rc, out = argspec_pass(tree, "proxmox.yml", "-e", json.dumps({"proxmox_node_exporter_scrapers": given}))
    assert rc != 0 and refusal in out, out[-3000:]


@pytest.mark.parametrize(
    ("local_yml", "guarded"),
    [
        pytest.param(EXAMPLE_LOCAL_YML + TAILSCALE_LOCAL_YML, ["192.0.2.10", "192.0.2.50"], id="nas"),
        pytest.param(
            re.sub(r"^truenas_static_address:.*\n", "", EXAMPLE_LOCAL_YML, flags=re.MULTILINE) + TAILSCALE_LOCAL_YML,
            ["192.0.2.50"],
            id="nas-bootstrap-only",
        ),
        pytest.param(PROXMOX_ONLY_LOCAL_YML + TAILSCALE_LOCAL_YML, [], id="proxmox-only"),
    ],
)
def test_tailscale_guard_follows_the_setup(tmp_path, local_yml, guarded):
    """The guard protects the hosts that trust the Proxmox host's address: with a NAS, every address local.yml gives
    it, since NFS answers on each, including a NAS known only by its bootstrap address, whose shares are exported though
    no storage mounts them; without one, nothing. The routes come from local.yml."""
    tree = example_tree(tmp_path, local_yml)
    assert resolve_on(tree, "homeserver", "proxmox_tailscale_guard_hosts") == guarded
    assert resolve_on(tree, "homeserver", "proxmox_tailscale_advertise_routes") == ["192.0.2.0/24"]
    # The policy, rendered on localhost, which sees group_vars/all alone, keeps tailnet clients from the same NAS.
    assert resolve_on(tree, "localhost", "tailscale_policy_nas") == guarded
    assert resolve_on(tree, "localhost", "tailscale_policy_routes") == ["192.0.2.0/24"]


@pytest.mark.parametrize(
    ("local_yml", "enabled", "routes"),
    [
        pytest.param(PROXMOX_ONLY_LOCAL_YML, False, [], id="neither"),
        pytest.param(PROXMOX_ONLY_LOCAL_YML + "tailscale_enabled: true\n", True, [], id="flag-alone"),
        pytest.param(PROXMOX_ONLY_LOCAL_YML + TAILSCALE_LOCAL_YML, True, ["192.0.2.0/24"], id="routes-alone"),
    ],
)
def test_tailscale_turns_on_with_its_flag_or_routes(tmp_path, local_yml, enabled, routes):
    """tailscale_enabled in local.yml turns Tailscale on, the host then joining the tailnet alone, and routes without
    it turn it on too, the host then also the subnet router; with neither, it stays off. The router's rule for direct
    tailnet connections names the host's address as the Tailscale node while it is on, and none while it is off, so
    the NAT stage turns the rule off."""
    tree = example_tree(tmp_path, local_yml)
    assert resolve_on(tree, "homeserver", "proxmox_tailscale_enabled") is enabled
    assert resolve_on(tree, "homeserver", "proxmox_tailscale_advertise_routes") == routes
    assert resolve_on(tree, "opnsense", "opnsense_tailscale_address") == ("192.0.2.20" if enabled else "")


@pytest.mark.parametrize(
    ("given", "refusal"),
    [
        # tailnet.yml, proxmox.yml's first play, refuses local.yml's setting before the role reads it.
        pytest.param(
            {"tailscale_enabled": "false"},
            'tailscale_enabled in group_vars/all/local.yml must be true or false, not "false"',
            id="enabled-string",
        ),
        pytest.param(
            {"proxmox_tailscale_enabled": "false"},
            'proxmox_tailscale_enabled must be true or false, not "false"',
            id="role-enabled-string",
        ),
        pytest.param(
            {"tailscale_enabled": False},
            "proxmox_tailscale_advertise_routes lists routes, but proxmox_tailscale_enabled is false",
            id="routes-while-off",
        ),
        pytest.param(
            {"tailscale_enabled": True, "tailscale_advertise_routes": [], "proxmox_tailscale_tags": []},
            "proxmox_tailscale_tags must name at least one tag",
            id="no-tag-without-routes",
        ),
        # Given to the role itself: local.yml's routes are refused first by the policy's play (below).
        pytest.param(
            {"proxmox_tailscale_advertise_routes": "192.0.2.0/24"},
            "proxmox_tailscale_advertise_routes must be a list, not a string.",
            id="routes-string",
        ),
        pytest.param(
            {"proxmox_tailscale_advertise_routes": ["2001:db8::/32"]},
            "IPv6 routes are not advertised",
            id="routes-ipv6",
        ),
        pytest.param(
            {"proxmox_tailscale_advertise_routes": ["192.0.2.0"]},
            "proxmox_tailscale_advertise_routes takes IPv4 networks in CIDR form",
            id="routes-not-cidr",
        ),
        pytest.param(
            {"proxmox_tailscale_advertise_routes": ["192.0.2.5/24"]},
            "proxmox_tailscale_advertise_routes takes IPv4 networks in CIDR form (network/prefix length), with no host "
            'bits set; these are not: "192.0.2.5/24".',
            id="routes-host-bits",
        ),
        pytest.param(
            {"proxmox_tailscale_tags": []},
            "proxmox_tailscale_tags must name at least one tag",
            id="no-tag",
        ),
        pytest.param(
            {"proxmox_tailscale_tags": ["homeserver"]},
            "Each of proxmox_tailscale_tags is tag:<name>",
            id="tag-without-prefix",
        ),
        pytest.param(
            {"proxmox_tailscale_settings": {"advertise-tags": "tag:other"}},
            "proxmox_tailscale_settings must not hold advertise-tags",
            id="settings-tags",
        ),
        pytest.param(
            {"proxmox_tailscale_settings": {"accept-dns": ["no"]}},
            "proxmox_tailscale_settings takes tailscale set flag names, each with a boolean or a string",
            id="settings-value",
        ),
        pytest.param(
            {"proxmox_tailscale_guard_hosts": ["nas.home.arpa"]},
            "proxmox_tailscale_guard_hosts takes IPv4 addresses",
            id="guard-host-name",
        ),
        pytest.param(
            {"proxmox_tailscale_guard_allow": ["https", "tcp/70000"]},
            "Each of proxmox_tailscale_guard_allow is tcp/<port> or udp/<port>",
            id="guard-port",
        ),
        pytest.param(
            {"proxmox_tailscale_guard_allow_from": [{"source": "192.0.2.30", "host": "192.0.2.99", "port": "tcp/445"}]},
            "Each of proxmox_tailscale_guard_allow_from is {source, host, port}",
            id="guard-allow-from-unguarded-host",
        ),
        pytest.param(
            {"proxmox_tailscale_guard_allow_from": [{"source": "192.0.2.30", "host": "192.0.2.10", "port": "smb"}]},
            "Each of proxmox_tailscale_guard_allow_from is {source, host, port}",
            id="guard-allow-from-port",
        ),
        pytest.param(
            {
                "proxmox_tailscale_guard_allow_from": [
                    {"source": "192.0.2.30\n", "host": "192.0.2.10", "port": "tcp/445"}
                ]
            },
            "Each of proxmox_tailscale_guard_allow_from is {source, host, port}",
            id="guard-allow-from-source-ends-in-a-newline",
        ),
        pytest.param(
            {
                "proxmox_tailscale_guard_allow_from": [
                    {"source": "192.0.2.30", "host": "192.0.2.10", "port": "tcp/445", "until": "tomorrow"}
                ]
            },
            "Each of proxmox_tailscale_guard_allow_from is {source, host, port}",
            id="guard-allow-from-extra-key",
        ),
        pytest.param(
            {"proxmox_tailscale_advertise_wider": -1},
            "proxmox_tailscale_advertise_wider must be a whole number of bits, 0 or more, not -1.",
            id="wider-negative",
        ),
        pytest.param(
            {"proxmox_tailscale_advertise_wider": 25},
            "proxmox_tailscale_advertise_wider is 25 bits, more than the prefix length of 192.0.2.0/24",
            id="wider-than-the-route",
        ),
        # proxmox.yml reads the Time Machine section too, since the guard lets a Mac's tailnet address through.
        pytest.param(
            {
                "timemachine_backups": [{**MAC, "tailnet_address": "192.0.2.30"}],
                "vault_timemachine_passwords": {"laptop": SMB_PASSWORD},
            },
            "timemachine_backups: laptop: tailnet_address must be the Mac's own Tailscale address",
            id="mac-tailnet-address",
        ),
    ],
)
def test_tailscale_settings_are_checked(tmp_path, given, refusal):
    """Each setting the Tailscale role cannot use stops proxmox.yml with its own sentence, before the role does
    anything."""
    tree = example_tree(tmp_path, EXAMPLE_LOCAL_YML + TAILSCALE_LOCAL_YML)
    rc, out = argspec_pass(tree, "proxmox.yml", "-e", json.dumps(given))
    assert rc != 0, out[-3000:]
    assert refusal in out, out[-3000:]


def test_tailnet_play_passes_its_checks(tmp_path):
    """With Tailscale on, tailnet.yml's role validates its arguments and renders the policy, here without writing it;
    without Tailscale the play says why and ends before the role."""
    rc, out = argspec_pass(example_tree(tmp_path / "on", EXAMPLE_LOCAL_YML + TAILSCALE_LOCAL_YML), "tailnet.yml")
    assert rc == 0 and out.count("Validating arguments against arg spec 'main'") == 1, out[-3000:]
    assert POLICY_CHECK in out and POLICY_SKIPPED not in out, out[-3000:]
    rc, out = argspec_pass(example_tree(tmp_path / "off", EXAMPLE_LOCAL_YML), "tailnet.yml")
    assert rc == 0 and POLICY_SKIPPED in out and POLICY_CHECK not in out, out[-3000:]


def test_local_yml_s_routes_are_refused_first_by_the_policy_s_play(tmp_path):
    """Every route the host's play refuses, the policy's play, proxmox.yml's first, refuses first: a policy is never
    rendered, or written to the tailnet, for a route the host cannot advertise."""
    netmask = "192.0.2.0/" + ".".join(["255"] * 3 + ["0"])
    routes = ["192.0.2.20", netmask, " 192.0.2.0/24", "192.0.2.0/024", "192.0.2.5/24"]
    tree = example_tree(tmp_path, EXAMPLE_LOCAL_YML + TAILSCALE_LOCAL_YML)
    rc, out = argspec_pass(tree, "proxmox.yml", "-e", json.dumps({"tailscale_advertise_routes": routes}))
    assert rc != 0 and POLICY_CHECK in out, out[-3000:]
    assert "tailscale_policy_routes takes the LAN's IPv4 networks in CIDR form" in out, out[-3000:]
    assert all(json.dumps(route).replace('"', '\\"') in out for route in routes), out[-3000:]
    assert TAILSCALE_CHECK not in out, "the host's play never starts"


@pytest.mark.parametrize(
    ("tailscale", "given", "refusal"),
    [
        pytest.param(
            True,
            {"tailscale_login": ""},
            "Tailscale is on, but group_vars/all/local.yml gives no tailscale_login",
            id="no-login",
        ),
        pytest.param(
            True,
            {"tailscale_login": "you at example.com"},
            "tailscale_login in group_vars/all/local.yml must be your Tailscale login",
            id="login",
        ),
        pytest.param(
            False,
            {"tailscale_login": "you@example.com"},
            "sets tailscale_login but neither tailscale_enabled nor tailscale_advertise_routes, so Tailscale is off",
            id="login-without-tailscale",
        ),
        pytest.param(
            False,
            {"tailscale_policy_extra": {"groups": {}}},
            "sets tailscale_policy_extra but neither tailscale_enabled nor tailscale_advertise_routes",
            id="extra-without-tailscale",
        ),
        pytest.param(
            True,
            {"tailscale_advertise_routes": "192.0.2.0/24"},
            'tailscale_policy_routes must be a list, not "192.0.2.0/24".',
            id="routes-string",
        ),
        pytest.param(
            True,
            {"tailscale_advertise_routes": ["2001:db8::/32"]},
            "tailscale_policy_routes takes the LAN's IPv4 networks in CIDR form",
            id="routes-ipv6",
        ),
        pytest.param(
            True,
            {"tailscale_advertise_routes": ["192.0.2.0"]},
            "tailscale_policy_routes takes the LAN's IPv4 networks in CIDR form, with no host bits set (192.0.2.0/24); "
            'these are not: "192.0.2.0".',
            id="routes-not-cidr",
        ),
        pytest.param(
            True,
            {"tailscale_policy_extra": {"TagOwners": {"tag:homeserver": []}}},
            "tailscale_policy_extra names TagOwners, which Tailscale may read as tagOwners",
            id="extra-in-another-case",
        ),
        pytest.param(
            True,
            {"tailscale_policy_extra": {"tagOwners": {"tag:homeserver": []}}},
            "tailscale_policy_extra sets tagOwners tag:homeserver, which the project's entries set to",
            id="extra-replaces-the-base",
        ),
        pytest.param(
            True,
            {"tailscale_policy_dir": "policy"},
            "tailscale_policy_dir must be an absolute path, or begin with ~/",
            id="relative-dir",
        ),
        pytest.param(
            True,
            {"tailscale_policy_dir": "{{ playbook_dir }}/.policy"},
            "tailscale_policy_dir must be outside the repository",
            id="dir-in-the-repository",
        ),
        pytest.param(
            True,
            {"vault_tailscale_policy_client_id": "id-without-its-secret"},
            "The vault gives one of vault_tailscale_policy_client_id and vault_tailscale_policy_client_secret",
            id="half-a-client",
        ),
        pytest.param(
            True,
            {"tailscale_policy_restore": "latest"},
            "tailscale_policy_restore writes a backup back through Tailscale's API, which needs the policy client",
            id="restore-without-a-client",
        ),
        pytest.param(
            True,
            {
                "vault_tailscale_policy_client_id": "id",
                "vault_tailscale_policy_client_secret": "secret",
                "tailscale_policy_api": "http://api.tailscale.com/api/v2",
            },
            "tailscale_policy_api must be Tailscale's API over HTTPS",
            id="api-over-http",
        ),
    ],
)
def test_tailnet_settings_are_checked(tmp_path, tailscale, given, refusal):
    """Each setting the policy cannot use stops tailnet.yml, and so proxmox.yml, with its own sentence, before
    anything is written."""
    tree = example_tree(tmp_path, EXAMPLE_LOCAL_YML + (TAILSCALE_LOCAL_YML if tailscale else ""))
    rc, out = argspec_pass(tree, "tailnet.yml", "-e", json.dumps(given))
    assert rc != 0 and refusal in out, out[-3000:]


def test_tailscale_turned_off_keeps_its_login(tmp_path):
    """tailscale_enabled: false turns Tailscale off on purpose, so the login it keeps is no misspelling."""
    given = {"tailscale_enabled": False, "tailscale_advertise_routes": [], "tailscale_login": "you@example.com"}
    rc, out = argspec_pass(example_tree(tmp_path, EXAMPLE_LOCAL_YML), "tailnet.yml", "-e", json.dumps(given))
    assert rc == 0 and POLICY_SKIPPED in out and "tailscale_enabled is false in" in out, out[-3000:]


# ------------------------------------------------------------------------------------------ Home Assistant ---


# Each problem with local.yml's Home Assistant section, and what the message says.
@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        pytest.param({}, [], id="example-filled-in"),
        pytest.param({"haos_mac": "<mac>"}, ["haos_mac must be a locally administered MAC"], id="placeholder"),
        pytest.param(
            {"haos_mac": "00:" + mac(9)[3:]}, ["haos_mac must be a locally administered MAC"], id="universal-mac"
        ),
        pytest.param({"haos_mac": mac(1)}, ["haos_mac is a cluster node's MAC too"], id="a-node-mac"),
        pytest.param({"haos_vmid": 301}, ["haos_vmid 301 is a cluster node's VMID"], id="a-node-vmid"),
        pytest.param({"haos_vmid": 50}, ["haos_vmid must be a number from 100"], id="vmid-too-low"),
        pytest.param({"haos_size": {"disk_gib": 16}}, ["disk_gib must be at least 32"], id="disk-below-the-image"),
        pytest.param({"haos_size": {"gpus": 1}}, ["haos_size: gpus is not a size"], id="unknown-size"),
        pytest.param({"haos_size": {"cores": "two"}}, ["cores must be a whole number"], id="size-not-a-number"),
        pytest.param({"haos_size": [2]}, ["haos_size must map cores"], id="size-a-list"),
        pytest.param({"haos_usb": "10c4:ea60"}, ["haos_usb must be a list of devices"], id="usb-a-string"),
        pytest.param({"haos_usb": [{"port": 1}]}, ["haos_usb must be a list of devices"], id="usb-unknown-key"),
        pytest.param({"haos_usb": [{"host": "10c4:ea60"}, {"mapping": "zwave"}]}, [], id="usb-by-id-and-mapping"),
        pytest.param({"haos_owner_username": "Owner"}, ["haos_owner_username must be lower case"], id="username"),
        pytest.param(
            {"vm_backup_extra_vmids": [320, 310]},
            ["vm_backup_extra_vmids names 310, Home Assistant's VM"],
            id="extra-backup-names-haos",
        ),
        pytest.param({"vm_backup_extra_vmids": [320]}, [], id="extra-backup-other-vm"),
    ],
)
def test_haos_settings_are_checked(tmp_path, extra, expected):
    errors = resolve_on(
        example_tree(tmp_path), "homeserver", "haos_settings_error", "-e", json.dumps(CLUSTER_VARS | extra)
    )
    if not expected:
        assert errors == []
    for text in expected:
        assert any(text in error for error in errors), f"{text!r} not in {errors}"


def test_haos_settings_without_a_mac_are_refused(tmp_path):
    """A section that sets the VM's size but no MAC: what a misspelt haos_mac looks like."""
    local_yml = as_local_yml(without(example(), "haos_mac") | {"haos_size": {"cores": 4}})
    errors = resolve_on(
        example_tree(tmp_path, local_yml),
        "homeserver",
        "haos_settings_error",
        "-e",
        json.dumps(without(CLUSTER_VARS, "haos_mac")),
    )
    assert any("sets haos_size but no haos_mac" in error for error in errors), errors


@pytest.mark.parametrize("playbook", ["homeassistant.yml", "proxmox.yml", "site.yml"])
def test_haos_present_cannot_be_set(tmp_path, playbook):
    rc, out = argspec_pass(example_tree(tmp_path), playbook, *CLUSTER_ARGS, "-e", "haos_present=false")
    assert rc != 0 and "haos_present is worked out from haos_mac" in out, out[-3000:]


@pytest.mark.parametrize(
    ("local_yml", "storage", "fmt"),
    [
        pytest.param(None, "homeserver-persistent", "qcow2", id="nas"),
        pytest.param(PROXMOX_ONLY_LOCAL_YML + f'haos_mac: "{mac(9)}"\n', "local-lvm", None, id="proxmox-only"),
    ],
)
def test_haos_vm_resolves_on_the_proxmox_host(tmp_path, local_yml, storage, fmt):
    """The VM, the OVA it is imported from and the backup that covers it, through the real inventory layout: its disk
    on the NAS's persistent storage with a NAS (qcow2), on local-lvm without one; the OVA always checked."""
    vms, imports, backed_up = resolve_on(
        example_tree(tmp_path, local_yml), "homeserver", "[haos_vms, haos_imports, vm_backup_vmids]", *CLUSTER_ARGS
    )
    (vm,) = vms
    (disk,) = vm["disks"]
    assert (vm["vmid"], vm["name"], vm["bios"], vm["boot"]) == (310, "homeassistant", "ovmf", "order=scsi0")
    assert (vm["net"]["mac"], vm["usb"], vm["watchdog"]["model"]) == (mac(9), [], "i6300esb")
    assert (disk["storage"], disk.get("format"), disk["size_gib"]) == (storage, fmt, 32)
    assert disk["import_from"] == "local:import/haos_ova-18.3.ova/home-assistant.vmdk"
    (image,) = imports
    assert image["filename"] == "haos_ova-18.3.ova" and re.fullmatch(r"[0-9a-f]{64}", image["sha256"])
    assert image["url"] == "https://github.com/home-assistant/operating-system/releases/download/18.3/haos_ova-18.3.ova"
    assert 310 in backed_up


def test_haos_placeholder_stops_the_plays_that_read_it(tmp_path):
    """local.yml.example's <mac> for Home Assistant stops proxmox.yml and homeassistant.yml before any role runs."""
    for playbook in ("proxmox.yml", "homeassistant.yml"):
        rc, out = argspec_pass(
            example_tree(tmp_path / playbook), playbook, "-e", json.dumps(without(CLUSTER_VARS, "haos_mac"))
        )
        assert rc != 0 and "haos_mac must be a locally administered MAC" in out, out[-3000:]
        assert "TASK [proxmox_" not in out and "TASK [haos_onboard" not in out, out[-3000:]


def test_haos_test_playbook_runs_the_real_plays_roles():
    """tests/integration/homeassistant.yml runs homeassistant.yml's roles with homeassistant.yml's own vars, and its
    pre-tasks are homeassistant.yml's, so the idempotence tests run what just deploy homeassistant does."""
    (real,) = yaml.safe_load((ROOT / "homeassistant.yml").read_text())
    (test,) = yaml.safe_load((ROOT / "tests" / "integration" / "homeassistant.yml").read_text())
    assert test["vars"] == real["vars"] and test["roles"] == real["roles"]
    by_name = {task["name"]: task for task in real["pre_tasks"]}
    assert all(by_name.get(task["name"]) == task for task in test["pre_tasks"]), "a pre-task differs"


# just status, in each setup the two switches make, with and without Home Assistant.
STATUS_SETUPS = [
    pytest.param(None, CLUSTER_ARGS, id="nas-cluster"),
    pytest.param(example_without_kubernetes(), HAOS_ONLY_ARGS, id="nas"),
    pytest.param(PROXMOX_ONLY_CLUSTER_LOCAL_YML, CLUSTER_ARGS, id="proxmox-only-cluster"),
    pytest.param(PROXMOX_ONLY_LOCAL_YML, (), id="proxmox-only"),
    pytest.param(PROXMOX_ONLY_LOCAL_YML + ROUTER_LOCAL_YML + DHCP_LOCAL_YML, (), id="proxmox-only-router"),
]


@pytest.mark.parametrize(("local_yml", "extra"), STATUS_SETUPS)
def test_status_passes_the_argument_specs(tmp_path, local_yml, extra):
    """just status passes roles/status's checks with the tracked configuration and the sections it names, in each setup:
    the main entry point's on the Proxmox host, the cluster's host, the NAS's and the router's (which read nothing
    without a cluster, a NAS or a router), roles/truenas's status entry point's on the NAS's and roles/opnsense's on
    the router's when there is one, the report's on the controller."""
    types = ("-e", json.dumps({"types": " vms,, storage,apps,nas,router "}))
    rc, out = argspec_pass(example_tree(tmp_path, local_yml), "status.yml", *extra, *types)
    assert rc == 0, out[-3000:]

    def validated(entry):
        return {
            host
            for section in out.split(f"Validating arguments against arg spec '{entry}'")[1:]
            for host in re.findall(r"^ok: \[([^\]]+)\]", section.split("TASK [", 1)[0], re.M)
        }

    assert validated("main") == {"homeserver", "homeserver-k8s", "truenas", "opnsense"}, out[-3000:]
    nas = local_yml is None or "truenas_static_address" in (local_yml or "")
    router = "opnsense_address" in (local_yml or "")
    expected = ({"truenas"} if nas else set()) | ({"opnsense"} if router else set())
    assert validated("status") == expected, out[-3000:]
    assert out.count("Validating arguments against arg spec 'report'") == 1, out[-3000:]


def test_status_commands_name_every_command_the_report_raises():
    """Each thing to do the report raises takes its command from status_commands (group_vars/all/status.yml) by key: a
    key the filter asks for that the group_vars lack leaves its item without a command, and one the group_vars give
    that no item asks for is a command no one sees."""
    source = (ROOT / "roles" / "status" / "filter_plugins" / "status.py").read_text()
    raised = set(re.findall(r'commands\.get\("([a-z_]+)"', source))
    # And by BACKUP_WORDS, whose "command" and "quota" each kind of backup to the NAS hands commands.get.
    raised |= set(re.findall(r'"(?:command|quota)": "([a-z_]+)"', source))
    given = set(yaml.safe_load((ROOT / "group_vars" / "all" / "status.yml").read_text())["status_commands"])
    assert raised and raised == given, (sorted(raised - given), sorted(given - raised))


def test_status_refuses_a_section_it_does_not_have(tmp_path):
    types = json.dumps({"types": "vms,disks"})
    rc, out = argspec_pass(example_tree(tmp_path), "status.yml", *CLUSTER_ARGS, "-e", types)
    assert rc != 0, out[-3000:]
    message = "The report has no section disks: its sections are admin, vms, nas, router, storage, cluster, apps, "
    message += "tailscale, backups."
    assert message in out, out[-3000:]


def test_status_refuses_a_backup_job_it_cannot_check(tmp_path):
    """A backup job without its schedule would end the reading play with a template error and no report."""
    jobs = json.dumps({"status_backup_jobs": [{"id": "vm-nightly", "storage": "homeserver-backup", "vmid": [300]}]})
    rc, out = argspec_pass(example_tree(tmp_path), "status.yml", *CLUSTER_ARGS, "-e", jobs)
    assert rc != 0 and "status_backup_jobs must each have an id, a schedule and a storage." in out, out[-3000:]


def test_status_refuses_a_kept_upgrade_answer_at_a_relative_path(tmp_path):
    """A relative path would make the lookup search the role's files/ and the report's write fail: refused first."""
    kept = json.dumps({"status_upgrades_kept_file": ".cache/status/upgrades.json"})
    rc, out = argspec_pass(example_tree(tmp_path), "status.yml", *CLUSTER_ARGS, "-e", kept)
    assert rc != 0 and "status_upgrades_kept_file must be an absolute path, or empty." in out, out[-3000:]


def reading_play_hosts(play, groups):
    """status.yml's reading play's host pattern, rendered for an inventory with `groups`, as its parts."""
    return jinja2.Template(play["hosts"]).render(groups={group: [] for group in groups}).split(":")


@pytest.mark.parametrize(("local_yml", "source"), [(None, "nas"), (PROXMOX_ONLY_LOCAL_YML, "")])
def test_status_reads_the_nas_as_its_play_reaches_it(tmp_path, local_yml, source):
    """just status reads the NAS through roles/truenas's status entry point, with the NAS play's own connection
    settings (the static address, then the bootstrap one; the pinned certificate), and only with a NAS; it judges each
    Time Machine share by local.yml's Macs, each PC's share by its PCs, each service by the NAS play's configuration,
    and each NFS client by the machines local.yml gives addresses."""
    tree = example_tree(tmp_path, local_yml)
    names = (
        "{'status_source': status_source, 'truenas_api_hosts': truenas_api_hosts, 'static': status_nas_static_address,"
        " 'veeam': truenas_status_veeam_shares}"
    )
    found = resolve_on(tree, "truenas", names)
    assert found["status_source"] == source
    assert found["veeam"] == [], "no PC, no file read"
    if source:
        assert found["truenas_api_hosts"] == ["192.0.2.10", "192.0.2.50"]
    # The NAS's static address, the first it is tried at, which status compares with the one that answered.
    assert found["static"] == ("192.0.2.10" if source else "")
    play = next(p for p in yaml.safe_load((ROOT / "status.yml").read_text()) if p["name"] == "Read the machines")
    assert "nas" in reading_play_hosts(play, ["proxmox", "kubernetes", "nas", "router"])
    imports = [t for t in play["pre_tasks"] if "ansible.builtin.import_role" in t]
    assert [t["ansible.builtin.import_role"] for t in imports] == [
        {"name": "truenas", "tasks_from": "status"},
        {"name": "opnsense", "tasks_from": "status"},
        {"name": "proxmox_tailscale", "tasks_from": "status"},
        {"name": "tailscale_policy", "tasks_from": "status"},
    ]
    # Only with a NAS, and only when a section shown needs it.
    assert imports[0]["when"] == ["'nas' in group_names and nas_present", "'nas' in status_types | status_sources"]
    nas_vars = yaml.safe_load((ROOT / "group_vars" / "nas" / "status.yml").read_text())
    assert "truenas_status" in nas_vars["status_nas_state"]
    assert "truenas_supported_version" in nas_vars["status_nas_release"]
    if source:
        # Each Mac by the share the NAS is handed for it, and retired as local.yml says, which the NAS knows only as a
        # disabled share.
        macs = [MAC, {**MAC, "name": "desk", "uid": 3102}, {**MAC, "name": "old", "uid": 3103, "retired": True}]
        names = "{'macs': status_nas_macs, 'shares': truenas_smb_shares}"
        found = resolve_on(tree, "truenas", names, "-e", json.dumps({"timemachine_backups": macs}))
        assert found["macs"] == [{"share": s["name"], "retired": not s["enabled"]} for s in found["shares"]]
        assert [mac["share"] for mac in found["macs"]] == ["tm-laptop", "tm-desk", "tm-old"]
        # Each PC likewise, beside a Mac, and the read handed its share by name, since TrueNAS cannot tell a PC's
        # share from any other plain share.
        pcs = [PC, {**PC, "name": "office", "uid": 3202, "retired": True}]
        names = "{'pcs': status_nas_pcs, 'shares': truenas_smb_shares, 'veeam': truenas_status_veeam_shares}"
        given = {"windows_backups": pcs, "timemachine_backups": [MAC]}
        found = resolve_on(tree, "truenas", names, "-e", json.dumps(given))
        handed = [s for s in found["shares"] if s["purpose"] == "DEFAULT_SHARE"]
        assert found["pcs"] == [{"share": s["name"], "retired": not s["enabled"]} for s in handed]
        assert [pc["share"] for pc in found["pcs"]] == found["veeam"] == ["wb-desktop", "wb-office"]
    # The services as the NAS play keeps them, SMB's as its SMB stage does, without a Mac and with one; and the
    # machines of this setup by address, by which the report names who has the NFS shares mounted.
    names = "{'services': status_nas_services, 'truenas': truenas_services, 'known': status_nas_known_clients}"
    nodes = {"192.0.2.30": "homeserver-cp-1", "192.0.2.31": "homeserver-worker-1"} if source else {}
    for macs, smb in (([], {"enabled": False, "state": "stopped"}), ([MAC], {"enabled": True, "state": "started"})):
        found = resolve_on(tree, "truenas", names, "-e", json.dumps({"timemachine_backups": macs}))
        assert found["services"] == found["truenas"] | {"cifs": smb}, found
        assert found["services"]["ssh"] == {"enabled": False, "state": "stopped"}, found
        assert found["known"] == {"192.0.2.20": "the Proxmox host", **nodes}, found


@pytest.mark.parametrize(
    ("local_yml", "source", "dhcp"),
    [
        (PROXMOX_ONLY_LOCAL_YML, "", False),
        (PROXMOX_ONLY_LOCAL_YML + ROUTER_LOCAL_YML, "router", False),
        (PROXMOX_ONLY_LOCAL_YML + ROUTER_LOCAL_YML + DHCP_LOCAL_YML, "router", True),
    ],
    ids=["no-router", "router", "router-dhcp"],
)
def test_status_reads_the_router_as_its_play_reaches_it(tmp_path, local_yml, source, dhcp):
    """just status reads the router through roles/opnsense's status entry point, with the router play's own connection
    settings (the address, the pinned certificate), only with a router and only when a section shown needs it; it
    judges the DHCP's service and leases only when the setup gives the LAN's DHCP to the router, and its release
    against the series roles/opnsense was tested on, the role's own default, which the play's import brings in."""
    tree = example_tree(tmp_path, local_yml)
    names = "{'source': status_source, 'dhcp': status_router_dhcp, 'host': opnsense_api_host}"
    found = resolve_on(tree, "opnsense", names)
    assert found == {"source": source, "dhcp": dhcp, "host": "192.0.2.1" if source else ""}
    play = next(p for p in yaml.safe_load((ROOT / "status.yml").read_text()) if p["name"] == "Read the machines")
    assert reading_play_hosts(play, ["proxmox", "kubernetes", "nas", "router"]) == [
        "proxmox",
        "kubernetes",
        "nas",
        "router",
    ]
    # An inventory made before the router group has none, and the pattern leaves it out rather than have Ansible warn.
    assert reading_play_hosts(play, ["proxmox", "kubernetes", "nas"]) == ["proxmox", "kubernetes", "nas"]
    (read,) = [t for t in play["pre_tasks"] if t.get("ansible.builtin.import_role", {}).get("name") == "opnsense"]
    assert read["ansible.builtin.import_role"] == {"name": "opnsense", "tasks_from": "status"}
    assert read["when"] == ["'router' in group_names and router_present", "'router' in status_types | status_sources"]
    # The router play's guards, as status.yml asserts the NAS's and the cluster's.
    assert any("router_settings_error" in str(t.get("ansible.builtin.assert", {})) for t in play["pre_tasks"])
    router_vars = yaml.safe_load((ROOT / "group_vars" / "router" / "status.yml").read_text())
    assert "opnsense_status" in router_vars["status_router_state"]
    assert "opnsense_tested_series" in router_vars["status_router_series"]
    # The reserved machines go to the read with their MACs, which it alone sees, and the report never.
    (task,) = yaml.safe_load((ROOT / "roles" / "opnsense" / "tasks" / "status.yml").read_text())
    assert task["failed_when"] is False and task["register"] == "opnsense_status"
    assert "opnsense_dhcp" in task["opnsense_status"]["reserved"]


@pytest.mark.parametrize(
    ("more", "enabled", "port"),
    [
        ("", False, 0),
        ("tailscale_enabled: true\n", True, 0),
        ("tailscale_advertise_routes: [192.0.2.0/24]\n", True, 0),
        (ROUTER_LOCAL_YML + "tailscale_enabled: true\n", True, 41641),
        (ROUTER_LOCAL_YML + "tailscale_enabled: true\ntailscale_port: 41642\n", True, 41642),
        (ROUTER_LOCAL_YML + "tailscale_enabled: true\nopnsense_tailscale_direct: false\n", True, 0),
        (ROUTER_LOCAL_YML, False, 0),
    ],
    ids=["off", "host-only", "routes", "router", "router-own-port", "router-direct-off", "router-tailscale-off"],
)
def test_status_reads_tailscale_as_the_proxmox_play_keeps_it(tmp_path, more, enabled, port):
    """just status reads the Proxmox host's Tailscale through roles/proxmox_tailscale's status entry point, with the
    variables proxmox.yml gives the role (group_vars/proxmox/tailscale.yml), and only when the setup turns it on; then
    the tailnet's policy through roles/tailscale_policy's, which the host's Tailscale carries to the report. The port
    tailscaled must listen on is tailscale_port only while the router keeps its rule for direct tailnet connections (a
    managed router, Tailscale on and opnsense_tailscale_direct): otherwise no rule names one, 0, and neither the host's
    play nor just status compares it."""
    tree = example_tree(tmp_path, PROXMOX_ONLY_LOCAL_YML + more)
    names = "{'enabled': proxmox_tailscale_enabled, 'tags': proxmox_tailscale_tags, 'port': proxmox_tailscale_port}"
    assert resolve_on(tree, "homeserver", names) == {"enabled": enabled, "tags": ["tag:homeserver"], "port": port}
    play = next(p for p in yaml.safe_load((ROOT / "status.yml").read_text()) if p["name"] == "Read the machines")
    reads = next(
        t for t in play["pre_tasks"] if t.get("ansible.builtin.import_role", {}).get("name") == "proxmox_tailscale"
    )
    policy = next(
        t for t in play["pre_tasks"] if t.get("ansible.builtin.import_role", {}).get("name") == "tailscale_policy"
    )
    for task in (reads, policy):
        assert task["when"] == [
            "'proxmox' in group_names and proxmox_tailscale_enabled is true",
            "'tailscale' in status_types | status_sources",
        ]
    # The policy under the node's state, and nothing when Tailscale is off or the policy was not read.
    node, said = {"installed": True}, {"state": "render", "path": "~/.tailscale/homeserver/2d459f9e8eb3/policy.hujson"}
    for given, expected in [
        ({"proxmox_tailscale_status_state": node, "tailscale_policy_status_state": said}, node | {"policy": said}),
        ({"proxmox_tailscale_status_state": node}, node),
        ({"tailscale_policy_status_state": said}, {}),
    ]:
        assert resolve_on(tree, "homeserver", "status_tailscale_state", "-e", json.dumps(given)) == expected
    admin = resolve_on(tree, "homeserver", "status_admin")
    assert admin[0] == {"name": "Proxmox VE", "url": "https://192.0.2.20:8006", "tailscale_node": True}


@pytest.mark.parametrize(
    ("local_yml", "storage"),
    [(None, "homeserver-backup"), (PROXMOX_ONLY_CLUSTER_LOCAL_YML, None)],
    ids=["nas", "proxmox-only"],
)
def test_status_checks_the_backup_job_the_proxmox_play_makes(tmp_path, local_yml, storage):
    """just status checks the host's backup job against roles/proxmox_backup's own (none without a NAS and without
    vm_backup_storage, which it reports), and finds the etcd snapshots where roles/talos takes them."""
    tree = example_tree(tmp_path, local_yml)
    jobs = resolve_on(tree, "homeserver", "status_backup_jobs == proxmox_backup_jobs", *CLUSTER_ARGS)
    assert jobs is True
    found = resolve_on(tree, "homeserver", "status_backup_jobs", *CLUSTER_ARGS)
    assert [j["storage"] for j in found] == ([storage] if storage else [])
    if storage:
        assert found[0]["vmid"] == [300, 301, 310] and found[0]["schedule"] == "02:00"
    snapshots = resolve_on(
        tree, "homeserver-k8s", "status_cluster_snapshot_dir == talos_config_dir ~ '/etcd'", *CLUSTER_ARGS
    )
    assert snapshots is True


def test_status_reads_the_cluster_as_it_is_built(tmp_path):
    """just status reads the cluster with roles/talos's credentials and endpoint, finds the apps as just suspend does,
    shows every Talos user volume the nodes declare by its mount, and reads Alertmanager's pod by the name
    kube-prometheus-stack gives it."""
    tree = example_tree(tmp_path, PROXMOX_ONLY_CLUSTER_LOCAL_YML)
    names = [
        "status_source",
        "status_cluster_kubeconfig",
        "status_cluster_server",
        "status_cluster_nodes",
        "status_cluster_apps_path",
        "status_cluster_annotation",
        "status_cluster_database_label",
        "status_cluster_volumes",
        "status_cluster_settings",
        "status_cluster_alertmanager",
        "status_cluster_pins",
        "talos_config_dir",
        "talos_endpoint",
        "app_scale_path",
        "app_scale_annotation",
        "app_scale_late_label",
        "talos_nodes",
        "kubernetes_nodes",
        "flux_bootstrap_settings",
        "talos_version",
        "talos_kubernetes_version",
    ]
    found = resolve_on(tree, "homeserver-k8s", "{" + ", ".join(f"'{n}': {n}" for n in names) + "}", *CLUSTER_ARGS)
    assert found["status_source"] == "cluster"
    assert found["status_cluster_kubeconfig"] == found["talos_config_dir"] + "/kubeconfig"
    assert found["status_cluster_server"] == found["talos_endpoint"]
    assert found["status_cluster_nodes"] == [{"name": n["name"], "role": n["role"]} for n in found["kubernetes_nodes"]]
    assert [found[f"status_cluster_{k}"] for k in ("apps_path", "annotation", "database_label")] == [
        found["app_scale_path"],
        found["app_scale_annotation"],
        found["app_scale_late_label"],
    ]
    declared = {
        re.search(r"^name: (\S+)$", patch, re.M).group(1)
        for n in found["talos_nodes"]
        for patch in n["patches"]
        if "kind: UserVolumeConfig" in patch
    }
    assert declared == {"local-path-provisioner", "media"}
    assert set(found["status_cluster_volumes"]) == {f"/var/mnt/{name}" for name in declared}
    assert found["status_cluster_settings"]["allowlist"] in found["flux_bootstrap_settings"]
    assert found["status_cluster_pins"] == {
        "talos": found["talos_version"],
        "kubernetes": found["talos_kubernetes_version"],
    }
    release = yaml.safe_load((ROOT / "k8s" / "infrastructure" / "monitoring" / "release.yaml").read_text())
    values = release["spec"].get("values") or {}
    assert not values.get("fullnameOverride") and not values.get("nameOverride")
    alertmanager = found["status_cluster_alertmanager"]
    assert alertmanager == {
        "namespace": release["metadata"]["namespace"],
        "pod": f"alertmanager-{release['metadata']['name']}-alertmanager-0",
    }
    without = resolve_on(
        example_tree(tmp_path / "local", PROXMOX_ONLY_LOCAL_YML),
        "homeserver-k8s",
        "[status_source, status_cluster_server]",
    )
    assert without == ["", ""]


@pytest.mark.parametrize(
    ("local_yml", "extra"),
    [
        pytest.param(None, CLUSTER_ARGS, id="cluster-and-home-assistant"),
        pytest.param(
            None, ("-e", json.dumps({**CLUSTER_VARS, "vm_backup_extra_vmids": [320, 301]})), id="with-extra-vms"
        ),
        pytest.param(PROXMOX_ONLY_LOCAL_YML, ("-e", json.dumps({"vm_backup_extra_vmids": [320]})), id="extra-alone"),
        pytest.param(PROXMOX_ONLY_LOCAL_YML, (), id="none"),
    ],
)
def test_status_reports_on_the_vms_the_backup_covers(tmp_path, local_yml, extra):
    """The VMs just status judges are this repo's own, the same the nightly backup covers; any other VM on the host is
    only shown."""
    tree = example_tree(tmp_path, local_yml)
    reported = resolve_on(tree, "homeserver", "status_vms | map(attribute='vmid') | list", *extra)
    assert reported == resolve_on(tree, "homeserver", "vm_backup_vmids", *extra)


# What a task may name besides its module.
TASK_KEYWORDS = {
    "name",
    "when",
    "vars",
    "register",
    "tags",
    "block",
    "rescue",
    "always",
    "loop",
    "loop_control",
    "check_mode",
    "changed_when",
    "failed_when",
    "ignore_errors",
    "ignore_unreachable",
    "no_log",
    "until",
    "retries",
    "delay",
    "delegate_to",
}


def test_status_reads_only_through_status_read():
    """No task of roles/status runs a command, or anything that could change a host, but through status_read, whose
    read list refuses everything else; it writes only its own report and the upgrade simulation's kept answer, on the
    controller."""
    allowed = {
        "status_read",
        # The report entry point's questions to the apps, from this machine: a GET each, no certificate checked.
        "status_probe",
        "ansible.builtin.assert",
        "ansible.builtin.set_fact",
        "ansible.builtin.include_tasks",
        "ansible.builtin.debug",
        # The report entry point's own file, written on the controller by the role's action plugin.
        "status_write_json",
    }
    used = {}
    for tasks_file in sorted((ROOT / "roles" / "status" / "tasks").glob("*.yml")):
        for task in tasks_in(yaml.safe_load(tasks_file.read_text())):
            for module in set(task) - TASK_KEYWORDS:
                used.setdefault(module, []).append(f"{tasks_file.name}: {task.get('name')}")
    assert {module: where for module, where in used.items() if module not in allowed} == {}
    # What the Proxmox host's play asks from this machine (its apps' addresses, this machine's Tailscale), and nothing
    # delegated elsewhere.
    delegated = {
        task.get("delegate_to")
        for tasks_file in (ROOT / "roles" / "status" / "tasks").glob("*.yml")
        for task in tasks_in(yaml.safe_load(tasks_file.read_text()))
        if "delegate_to" in task
    }
    assert delegated == {"localhost"}
    report = yaml.safe_load((ROOT / "roles" / "status" / "tasks" / "report.yml").read_text())
    writes = [t for t in tasks_in(report) if "status_write_json" in t]
    assert [t["status_write_json"]["path"] for t in writes] == [
        "{{ status_report_file }}",
        "{{ status_upgrades_kept_file }}",
    ], "the report entry point writes elsewhere"
    used_elsewhere = {f.name for f in (ROOT / "roles" / "status" / "tasks").glob("*.yml") if f.name != "report.yml"}
    assert not any(
        "status_write_json" in task
        for name in used_elsewhere
        for task in tasks_in(yaml.safe_load((ROOT / "roles" / "status" / "tasks" / name).read_text()))
    ), "only the report entry point writes"


def test_the_nas_is_read_with_truenas_info_alone():
    """roles/truenas's status entry point, which just status runs on the NAS, calls truenas_info alone, the module
    that only reads, with its status option, without the pool scan, each address tried once, and never fails."""
    tasks = list(tasks_in(yaml.safe_load((ROOT / "roles" / "truenas" / "tasks" / "status.yml").read_text())))
    assert [sorted(set(t) - TASK_KEYWORDS) for t in tasks] == [["truenas_info"]]
    args = tasks[0]["truenas_info"]
    assert args["status"] is True and args["api_connect_wait"] == 0
    assert tasks[0]["register"] == "truenas_status" and tasks[0]["failed_when"] is False
