"""just init asks for every setting local.yml can hold and every secret the playbooks read from the vault, and shows
the defaults the playbooks use.

A setting added to local.yml.example, or a vault variable added to the group_vars, fails here until it is in
scripts/init/settings.py too, and the other way round; so does a default or a node changed in the group_vars.
"""

import os
import re
import sys
from pathlib import Path

import yaml
from helpers import example_tree, resolve_on, template_names

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "init"))
import settings as cfg  # noqa: E402

EXAMPLE = ROOT / "group_vars" / "all" / "local.yml.example"
# The vault variables no run asks for: the Talos secrets bundle, which every playbook refuses in the vault.
NEVER_ASKED = {"vault_talos_secrets"}


def example_keys() -> set[str]:
    """The settings local.yml.example sets or shows commented out."""
    return set(re.findall(r"^#?\s?([a-z][a-z0-9]*_[a-z0-9_]+):", EXAMPLE.read_text(), re.M))


def test_make_init_asks_for_every_setting_in_the_example():
    asked = {s.key for s in cfg.SETTINGS if not s.secret}
    assert example_keys() == asked


def test_make_init_asks_for_every_secret_the_playbooks_read():
    read = set()
    for path in (ROOT / "group_vars").rglob("*.yml"):
        if path.name not in ("local.vault.yml", "vault.yml", "local.yml"):
            read |= set(re.findall(r"\bvault_[a-z0-9_]+\b", path.read_text()))
    assert read - NEVER_ASKED == {s.key for s in cfg.SETTINGS if s.secret}


# Documentation values: RFC 5737 addresses, <...>, made-up serials and the made-up certificate pin.
DOCUMENTATION = re.compile(r"\b(192\.0\.2|198\.51\.100|203\.0\.113)\.\d+|<[^>]*>|^SERIAL-\d+$|^AA:BB:CC:DD:EE:FF:")


def leaves(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from leaves(v)
    elif isinstance(value, list):
        for v in value:
            yield from leaves(v)
    else:
        yield value


def test_the_example_holds_only_documentation_values():
    """So a copy made by hand never points the playbooks at a real host or disk. just init itself writes local.yml
    with these values commented out, and comments out any an older copy still holds."""
    values = yaml.safe_load(EXAMPLE.read_text())
    assert [k for k, v in values.items() for leaf in leaves(v) if not DOCUMENTATION.search(str(leaf))] == []


def test_the_defaults_make_init_shows_are_the_ones_the_playbooks_use(tmp_path):
    """settings.py restates them, for its prompts: each is resolved here as the playbooks resolve it, with a
    local.yml that sets nothing."""
    tree = example_tree(tmp_path, "---\n")
    used = resolve_on(
        tree,
        "homeserver-k8s",
        "{'kubernetes_domain': kubernetes_domain_default, 'kubernetes_talos_config_dir': talos_config_dir,"
        " 'sops_age_key_file': flux_bootstrap_age_key_file, 'flux_sync_ref': flux_bootstrap_instance.ref,"
        " 'truenas_pool_persistent': nas_pools.persistent, 'truenas_pool_ephemeral': nas_pools.ephemeral,"
        " 'haos_owner_name': haos_owner.name, 'haos_owner_username': haos_owner.username,"
        " 'haos_vmid': haos_vm_vmid, 'haos_size': haos_vm_size, 'proxmox_local_vm_storage': vm_storage_installer,"
        " 'kubernetes_iso_storage': kubernetes_iso_storage, 'haos_import_storage': haos_import_storage,"
        " 'nodes': kubernetes_node_shape | items2dict(key_name='name', value_name='role'),"
        " 'size_keys': kubernetes_node_size_keys}",
        "-e",
        "flux_sync_url=https://example.invalid/homeserver.git",
    )
    mail = resolve_on(tree, "truenas", "truenas_mail", "-e", "truenas_mail_server=smtp.example.invalid")
    used |= {"truenas_mail_port": mail["port"], "truenas_mail_security": mail["security"]}
    used["router_backup_dir"] = resolve_on(tree, "opnsense", "opnsense_backup_dir")
    used["proxmox_token_id"] = resolve_on(tree, "homeserver", "proxmox_token.id", "-e", "proxmox_address=192.0.2.20")
    for path in ("kubernetes_talos_config_dir", "sops_age_key_file"):
        used[path] = cfg.DEFAULTS[path] if used[path] == os.path.expanduser(cfg.DEFAULTS[path]) else used[path]
    nodes, size_keys = used.pop("nodes"), used.pop("size_keys")
    assert used == cfg.DEFAULTS
    assert nodes == {cfg.CONTROL_PLANE: "controlplane", cfg.WORKER: "worker"}
    assert cfg.NODE_SIZE_FIELDS[cfg.WORKER] == tuple(size_keys)
    # The control plane takes no data or media disk, which the playbooks refuse.
    assert cfg.NODE_SIZE_FIELDS[cfg.CONTROL_PLANE] == tuple(
        k for k in size_keys if k not in ("data_disk_gib", "media_disk_gib")
    )
    assert set(cfg.OPTIONAL_DISKS) <= set(size_keys)


def test_every_setting_is_of_a_kind_make_init_can_ask():
    for s in cfg.SETTINGS:
        assert s.kind in cfg.PARSERS or s.kind in cfg.COMPOSITE, s.key
        assert s.section in cfg.SECTIONS, s.key
        assert s.need in ("required", "recommended", "optional"), s.key
        assert s.after is None or s.after in cfg.BY_KEY, s.key


# What a template may read that no file of the repo sets and local.yml does not give either: Ansible's own variables
# and Jinja's globals.
ANSIBLE_NAMES = {
    "groups",
    "group_names",
    "hostvars",
    "inventory_hostname",
    "inventory_hostname_short",
    "inventory_dir",
    "playbook_dir",
    "role_path",
    "omit",
    "lookup",
    "query",
    "q",
    "now",
    "range",
    "dict",
    "lipsum",
    "cycler",
    "joiner",
    "namespace",
}


def set_in_tasks(item) -> set[str]:
    """What plays and tasks set: their vars, set_fact's facts, register's results and loop_control's loop_var."""
    names = set()
    if isinstance(item, list):
        for inner in item:
            names |= set_in_tasks(inner)
    elif isinstance(item, dict):
        names |= set(item.get("vars") or {}) if isinstance(item.get("vars"), dict) else set()
        for key in ("ansible.builtin.set_fact", "set_fact"):
            names |= set(item.get(key) or {}) - {"cacheable"} if isinstance(item.get(key), dict) else set()
        names |= {item["register"]} if isinstance(item.get("register"), str) else set()
        names |= {(item.get("loop_control") or {}).get("loop_var") or "item"}
        for value in item.values():
            names |= set_in_tasks(value)
    return names


def set_by_the_repo() -> set[str]:
    """Every variable a tracked file sets: the group_vars, each role's options, defaults and vars, and what the
    playbooks and the roles' tasks set."""
    names = set()
    for path in (ROOT / "group_vars").glob("*/*.yml"):
        names |= set(yaml.safe_load(path.read_text()) or {})
    for role in (ROOT / "roles").iterdir():
        for part in ("defaults", "vars"):
            if (role / part / "main.yml").is_file():
                names |= set(yaml.safe_load((role / part / "main.yml").read_text()) or {})
        specs = role / "meta" / "argument_specs.yml"
        if specs.is_file():
            for entry in yaml.safe_load(specs.read_text())["argument_specs"].values():
                names |= set(entry.get("options") or {})
        for path in (role / "tasks").glob("*.yml"):
            names |= set_in_tasks(yaml.safe_load(path.read_text()))
    for path in ROOT.glob("*.yml"):
        names |= set_in_tasks(yaml.safe_load(path.read_text()))
    return names


def test_every_setting_the_group_vars_read_from_local_yml_is_in_the_example():
    """A variable the tracked group_vars read that no tracked file sets is a setting of local.yml (the vault's secrets
    are checked above): it is in local.yml.example, and so in just init's questions, or a misspelt or new setting
    would read as unset with no question asking for it."""
    read = {}
    for path in sorted((ROOT / "group_vars").glob("*/*.yml")):
        for name in sorted(template_names(yaml.safe_load(path.read_text()) or {})):
            read.setdefault(name, str(path.relative_to(ROOT)))
    unset = set(read) - set_by_the_repo() - ANSIBLE_NAMES
    missing = sorted(
        f"{name} ({read[name]})"
        for name in unset
        if not name.startswith(("ansible_", "vault_")) and name not in example_keys()
    )
    assert missing == [], (
        "the group_vars read these from local.yml, but group_vars/all/local.yml.example does not show them, so just "
        "init never asks for them: add each to the example, with its comment, and to scripts/init/settings.py: "
        + ", ".join(missing)
    )
