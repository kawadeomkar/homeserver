"""The switches are worked out, never set, and every playbook refuses one given with -e before anything else.

A switch is a variable named *_present that group_vars/all/ defines, worked out from local.yml. Given with -e it is a
string, and "false" counts as true, so a run would act on what it was meant to leave alone: until 52c072e
(2026-11-18), `just deploy truenas -e timemachine_present=false` passed every check, since each switch had a refusal
of its own and that one had none. group_vars/all/switches.yml's switches_error refuses every variable named *_present
that is not a boolean, and every playbook asserts it as its first task. The switches and the playbooks are read from
the tree, so a new switch or playbook is checked here with nothing written for it.
"""

import json
import re
from pathlib import Path

import pytest
import yaml
from helpers import ansible_cli, example_tree, resolve_on

ROOT = Path(__file__).resolve().parents[2]
GROUP_VARS_ALL = ROOT / "group_vars" / "all"
SWITCHES = sorted(
    {
        name
        for path in GROUP_VARS_ALL.glob("*.yml")
        for name in re.findall(r"(?m)^([a-z][a-z0-9_]*_present):", path.read_text())
    }
)
PLAYBOOKS = sorted(path.name for path in ROOT.glob("*.yml"))
GUARD = {
    "name": "Refuse a switch given on the command line",
    "ansible.builtin.assert": {
        "that": "switches_error | length == 0",
        "fail_msg": "{{ switches_error | join(' ') }}",
        "quiet": True,
    },
    "tags": ["always"],
}


def first_task(playbook):
    """The first task a playbook runs: its first play's (an imported playbook's, for site.yml), pre-tasks before
    roles and roles before tasks."""
    play = yaml.safe_load((ROOT / playbook).read_text())[0]
    if "ansible.builtin.import_playbook" in play:
        return first_task(play["ansible.builtin.import_playbook"])
    tasks = play.get("pre_tasks") or ([] if play.get("roles") else play.get("tasks") or [])
    return tasks[0] if tasks else None


def test_the_switches_are_found():
    assert {"nas_present", "kubernetes_present", "haos_present", "router_present"} <= set(SWITCHES), SWITCHES


@pytest.mark.parametrize("switch", SWITCHES)
def test_each_switch_names_what_it_is_worked_out_from(switch):
    sources = yaml.safe_load((GROUP_VARS_ALL / "switches.yml").read_text())["switch_sources"]
    assert switch in sources, (
        f"group_vars/all/switches.yml: add {switch} to switch_sources, naming the local.yml setting it is worked out "
        "from, for the message that refuses it given with -e"
    )


@pytest.mark.parametrize("switch", SWITCHES)
def test_each_switch_given_with_e_is_refused(tmp_path, switch):
    """Given as the string "false", the switch is refused, by name and by the setting it follows; given as nothing,
    every switch is a boolean and nothing is refused."""
    tree = example_tree(tmp_path)
    assert resolve_on(tree, "localhost", "switches_error") == []
    errors = resolve_on(tree, "localhost", "switches_error", "-e", json.dumps({switch: "false"}))
    assert len(errors) == 1 and errors[0].startswith(f"{switch} is worked out from "), errors


@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_every_playbook_refuses_a_switch_given_with_e_first(tmp_path, playbook):
    """Every switch given as the string "false" stops the playbook at its first task, before any other check or role
    reads one: the guard, which names each."""
    rc, out = ansible_cli(
        example_tree(tmp_path),
        "ansible-playbook",
        *["-i", "inventory.example", playbook, "--tags", "__argspec_only__", "-e", "ansible_connection=local"],
        *["-e", json.dumps(dict.fromkeys(SWITCHES, "false"))],
    )
    missed = [switch for switch in SWITCHES if f"{switch} is worked out from" not in out]
    assert rc != 0 and not missed, (
        f"{playbook} did not refuse {', '.join(missed) or 'them'}, given with -e as the string 'false', in its first "
        f"task, which must be the switch guard: {GUARD['name']!r} (group_vars/all/switches.yml)\n{out[-3000:]}"
    )
    first = re.search(r"^TASK \[(.*)\]", out, re.MULTILINE)
    assert first and first.group(1) == GUARD["name"], f"{playbook} ran another task first\n{out[-3000:]}"
    assert first_task(playbook) == GUARD, (
        f"{playbook}: its first task must be the switch guard, as in every playbook: {GUARD['name']!r}, asserting "
        "switches_error (group_vars/all/switches.yml)"
    )
