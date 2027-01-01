"""Lists kept by hand beside the tree: each one checked against what it lists, so a change that adds a role or a file
fails here, naming the list, until the list has it too.

The stand-ins under tests/integration load the group_vars their roles read: vars_files does not expand a glob, and a
role run without a file of its options runs on its neutral defaults, against the fakes, without a word. The rebuild
runbook names every role site.yml runs, so a role's prerequisites reach the page read after a hardware failure.
Elsewhere: the steps of the live drawing (tests/unit/test_live_recipes.py), the settings just init asks for
(test_make_init_settings.py), the rules' paths (test_claude_md.py) and just init's settings checks
(tests/unit/test_make_init.py).
"""

import re
from pathlib import Path

import yaml
from helpers import template_names

ROOT = Path(__file__).resolve().parents[2]
REBUILD = ROOT / "scripts" / "runbooks" / "REBUILD.md"
TASK_LISTS = ("pre_tasks", "tasks", "post_tasks", "block", "rescue", "always")
ROLE_TASKS = ("ansible.builtin.import_role", "ansible.builtin.include_role", "import_role", "include_role")


def load(path):
    return yaml.safe_load(path.read_text()) or []


def roles_run(play):
    """The roles a play runs, in order, as (role, entry point, the vars given with it): its roles list, then each
    import_role or include_role among its tasks. An entry point given by a template counts as main."""
    out = []
    for entry in play.get("roles") or []:
        entry = entry if isinstance(entry, dict) else {"role": entry}
        out.append((entry["role"], "main", entry.get("vars") or {}))

    def tasks(items):
        for task in items or []:
            for key in ROLE_TASKS:
                if key in task:
                    entry = task[key].get("tasks_from") or "main"
                    out.append((task[key]["name"], "main" if "{{" in entry else entry, task.get("vars") or {}))
            for key in TASK_LISTS:
                tasks(task.get(key))

    for key in TASK_LISTS:
        tasks(play.get(key))
    return out


def options(role, entry):
    """A role entry point's options, from its argument spec."""
    specs = load(ROOT / "roles" / role / "meta" / "argument_specs.yml")["argument_specs"]
    return set((specs.get(entry) or specs["main"]).get("options") or {})


def group_vars(groups):
    """Each variable group_vars/all and the groups' own directories set, mapped to (its file, its value); a group's
    own file wins over all's, as in a run."""
    found = {}
    for directory in ["all", *groups]:
        for path in sorted((ROOT / "group_vars" / directory).glob("*.yml")):
            data = load(path)
            # The encrypted vault, local.vault.yml, reads as a string: its names are local.vault.yml.example's.
            if not isinstance(data, dict):
                continue
            for name, value in data.items():
                found[name] = (str(path.relative_to(ROOT)), value)
    return found


def task_names(tasks):
    """The variables a play's own tasks read: their templates, and their conditionals (when, an assert's that), which
    are templates without the braces."""
    names = set()
    for task in tasks or []:
        names |= template_names(task)
        bare = [task.get(key) for key in ("when", "failed_when", "changed_when")]
        bare += [(task.get(name) or {}).get("that") for name in ("assert", "ansible.builtin.assert")]
        for condition in bare:
            for item in condition if isinstance(condition, list) else [condition]:
                if isinstance(item, str):
                    names |= template_names("{{ " + item + " }}")
    return names


# How Ansible reaches a group: a stand-in reaches a fake instead, with a connection of its own.
CONNECTION = "connection.yml"


def test_each_stand_in_loads_the_group_vars_its_roles_read():
    """A stand-in that loads the repo's group_vars loads each file that sets an option of a role it runs, unless the
    play gives that option itself, or that its pre-tasks read (the guards it asserts), and each file a value it loads
    reads in turn. A play with no vars_files runs on
    variables of its own (truenas_defaults.yml, truenas_smb.yml, proxmox_local.yml) and is left alone.

    A file that also sets a variable the play's own vars give cannot be loaded at all: vars_files outranks a play's
    vars, where group_vars rank below them, so it would replace them. homeassistant.yml's stand-in is one: it leaves
    group_vars/proxmox/vms.yml out, which gives the cluster's VMs under the names the play gives Home Assistant's, and
    so runs proxmox_vm's host budget and pending-storage hint on the role's defaults."""
    missing = []
    for path in sorted((ROOT / "tests" / "integration").glob("*.yml")):
        for play in load(path):
            files = play.get("vars_files") or []
            if not files:
                continue
            loaded = {str((path.parent / file).resolve().relative_to(ROOT)) for file in files}
            given = play.get("vars") or {}
            known = group_vars(re.split(r"[:,]", play["hosts"]))
            wanted = template_names(given) | task_names(play.get("pre_tasks"))
            for role, entry, role_vars in roles_run(play):
                wanted |= (options(role, entry) - set(given) - set(role_vars)) | template_names(role_vars)
            seen, needed = set(), {}
            while wanted:
                name = wanted.pop()
                if name in seen or name not in known:
                    continue
                seen.add(name)
                file, value = known[name]
                needed.setdefault(file, set()).add(name)
                wanted |= template_names(value)
            replaces = {file for name, (file, _) in known.items() if name in given}
            for file in sorted(set(needed) - loaded - replaces):
                if Path(file).name != CONNECTION:
                    names = ", ".join(sorted(needed[file]))
                    missing.append(f"{path.relative_to(ROOT)}, {play['name']!r}: add ../../{file} ({names})")
    assert missing == [], (
        "a stand-in runs without a group_vars file its roles read, so the fakes run on defaults the real run never "
        "has (vars_files does not expand a glob):\n" + "\n".join(missing)
    )


def test_the_rebuild_runbook_names_every_role_site_yml_runs():
    """REBUILD.md is what is read after a hardware failure: each role a machine's playbook runs is named there as
    roles/<role>, in its machine's section, with what it restores and what it needs first (CLAUDE.md, Conventions)."""
    text = REBUILD.read_text()
    missing = []

    def plays(playbook):
        """(the playbook a play is written in, the play) for every play a run of playbook goes through, an imported
        playbook's (tailnet.yml, which proxmox.yml imports) where it is imported."""
        for entry in load(ROOT / playbook):
            target = entry.get("ansible.builtin.import_playbook")
            yield from plays(target) if target else [(playbook, entry)]

    for playbook, play in plays("site.yml"):
        for role, _, _ in roles_run(play):
            if not re.search(rf"`roles/{role}`", text) and f"{role} ({playbook})" not in missing:
                missing.append(f"{role} ({playbook})")
    assert missing == [], (
        "scripts/runbooks/REBUILD.md never names these roles as `roles/<role>`: say in the section of the machine "
        "each runs on what it restores and what it needs before it can run: " + ", ".join(missing)
    )
