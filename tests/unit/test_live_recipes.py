"""Every declaration a live run is drawn from (filter_plugins/live_recipes.py) names what the tree has: its playbooks,
the plays and roles its stages and steps are matched by, its task files, and the task that says a stage is absent."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("test_live_recipes_module", ROOT / "filter_plugins" / "live_recipes.py")
recipes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(recipes)


def plays_of(playbook):
    """Each play of a playbook, through its import_playbook entries: (file, play)."""
    out = []
    for play in yaml.safe_load((ROOT / playbook).read_text()) or []:
        imported = play.get("ansible.builtin.import_playbook") or play.get("import_playbook")
        if imported:
            out += plays_of(imported)
        else:
            out.append((playbook, play))
    return out


def task_names(items):
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if "name" in item:
            yield item["name"]
        for key in ("block", "rescue", "always", "pre_tasks", "tasks", "post_tasks"):
            yield from task_names(item.get(key))


def test_each_declaration_names_playbooks_plays_roles_files_and_tasks_the_tree_has():
    assert recipes.RECIPES, "no declaration"
    for recipe in recipes.RECIPES:
        for playbook in recipe.playbooks:
            assert (ROOT / playbook).is_file(), f"{recipe.name}: no playbook {playbook}"
            assert recipes.recipe_for(playbook) is recipe
        plays = [play for playbook in recipe.playbooks for play in plays_of(playbook)]
        named = {f"{file}:{play['name']}" for file, play in plays}
        for stage in recipe.stages:
            for given in stage.plays:
                file = given.split(":", 1)[0]
                assert file in recipe.playbooks, f"{stage.label}: {file} is not among {recipe.name}'s playbooks"
                assert ":" not in given or given in named, f"{stage.label}: no play {given}"
            stage_plays = [play for file, play in plays if file in {p.split(":", 1)[0] for p in stage.plays}]
            if stage.absent:
                found = {name for play in stage_plays for name in task_names([play])}
                assert stage.absent in found, f"{stage.label}: no task {stage.absent!r} in its plays"
            assert stage.steps, f"{stage.label} has no steps"
            for step in stage.steps:
                assert step.plays or step.roles or step.files or step.tasks, (
                    f"{stage.label} · {step.label} matches nothing"
                )
                for given in step.plays:
                    assert given in named, f"{stage.label} · {step.label}: no play {given}"
                for role in step.roles:
                    assert (ROOT / "roles" / role / "tasks" / "main.yml").is_file(), f"no role {role}"
                for file in step.files:
                    assert (ROOT / "roles" / file).is_file(), f"{stage.label} · {step.label}: no file roles/{file}"


def test_every_role_a_declared_play_runs_has_a_step():
    """A role added to a play needs a step of its stage, by the role, the play or one of the role's task files: a task
    that matches no step is drawn inside its neighbour's (Step's docstring), so the new role's work would show as the
    step before it."""
    missing = []
    for recipe in recipes.RECIPES:
        plays = {
            f"{file}:{play['name']}": (file, play) for playbook in recipe.playbooks for file, play in plays_of(playbook)
        }
        for named, (file, play) in plays.items():
            stages = [stage for stage in recipe.stages if file in stage.plays or named in stage.plays]
            for entry in play.get("roles") or []:
                role = entry["role"] if isinstance(entry, dict) else entry
                if not any(
                    role in step.roles or named in step.plays or any(f.startswith(f"{role}/tasks/") for f in step.files)
                    for stage in stages
                    for step in stage.steps
                ):
                    where = " or ".join(repr(stage.label) for stage in stages) or "no stage (add one)"
                    missing.append(
                        f"{named} runs {role}: add Step(<label>, roles=({role!r},)) to {recipe.name}'s {where}"
                    )
    assert missing == [], "filter_plugins/live_recipes.py:\n" + "\n".join(missing)


# The playbooks just deploy runs that site.yml does not import yet, each a stage after site's.
DEPLOY_ALONE = ["router.yml"]


def playbooks_run(playbook):
    """The playbooks a run of playbook goes through, in order, each once: an imported one where it is imported, so
    proxmox.yml's is tailnet.yml, then proxmox.yml itself."""
    out = []
    for entry in yaml.safe_load((ROOT / playbook).read_text()):
        target = entry.get("ansible.builtin.import_playbook")
        for name in playbooks_run(target) if target else [playbook]:
            if name not in out:
                out.append(name)
    return out


def test_every_stage_of_deploy_is_a_playbook_site_imports_in_its_order():
    deploy = recipes.recipe_for("site.yml")
    imported = [name for name in playbooks_run("site.yml") if name != "site.yml"]
    assert not set(DEPLOY_ALONE) & set(imported), "site.yml imports it now: take it out of DEPLOY_ALONE"
    assert [stage.plays[0] for stage in deploy.stages] == imported + DEPLOY_ALONE
    assert set(deploy.playbooks) == {"site.yml", *imported, *DEPLOY_ALONE}, "just deploy <playbook> draws each"


def imported_task_files(role):
    """The task files a role's main.yml imports, blocks included, in its order, as role/tasks/<file>."""

    def imports(items):
        for item in items or []:
            target = item.get("ansible.builtin.import_tasks")
            if target:
                yield f"{role}/tasks/{target}"
            yield from imports(item.get("block"))

    return list(imports(yaml.safe_load((ROOT / "roles" / role / "tasks" / "main.yml").read_text())))


def test_the_nas_steps_are_the_files_the_truenas_role_imports_in_its_order():
    deploy = recipes.recipe_for("truenas.yml")
    declared = [file for step in deploy.stages[0].steps for file in step.files]
    assert declared == imported_task_files("truenas")


def test_the_router_steps_are_the_files_the_opnsense_role_imports_in_its_order():
    (stage,) = [stage for stage in recipes.recipe_for("router.yml").stages if stage.plays == ("router.yml",)]
    declared = [file for step in stage.steps for file in step.files]
    assert declared == imported_task_files("opnsense")
    # Each play of the playbook is the stage's, so none is drawn as a stage of its own.
    plays = {play for step in stage.steps for play in step.plays}
    for file, play in plays_of("router.yml"):
        assert play["hosts"] == "router" or f"{file}:{play['name']}" in plays, f"{play['name']!r} is no step's"


def role_tasks(path):
    """Every task of a task file and of the files it imports or includes by a literal name, as (file, task)."""
    out = []
    for task in yaml.safe_load(path.read_text()) or []:
        out.append((path, task))
        for key in ("block", "rescue", "always"):
            for inner in task.get(key) or []:
                out.append((path, inner))
        target = task.get("ansible.builtin.import_tasks") or task.get("ansible.builtin.include_tasks")
        if isinstance(target, str) and "{{" not in target and (path.parent / target).is_file():
            out += role_tasks(path.parent / target)
    return out


def test_options_whole_reports_steps_by_item_and_tasks_by_name_name_what_the_tree_has():
    for recipe in recipes.RECIPES:
        variables = {variable for variable, _option in recipe.options}
        for stage in recipe.stages:
            assert not stage.when or stage.when in variables, f"{stage.label}: {stage.when} is no option of its"
            files = [ROOT / "roles" / file for step in stage.steps for file in step.files]
            files += [ROOT / "roles" / role / "tasks" / "main.yml" for step in stage.steps for role in step.roles]
            tasks = [task for file in files for _path, task in role_tasks(file)]
            plays = [play for file, play in plays_of_recipe(recipe) if any(p.startswith(file) for p in stage.plays)]
            found = {name for play in plays for name in task_names([play])} | {t.get("name") for t in tasks}
            found |= {str(name).split(" | ", 1)[-1] for name in found if name}
            for report in stage.reports:
                assert report in found, f"{stage.label}: no task {report!r} to report whole"
            names = {str(task.get("name", "")).split(" | ", 1)[-1] for task in tasks}
            for step in stage.steps:
                for name in step.tasks:
                    assert name in names, f"{stage.label} · {step.label}: no task {name!r} in its stage's files"
                if not step.each:
                    assert not step.names, f"{stage.label} · {step.label}: names without each"
                    continue
                # The step's file comes from an include with a loop, whose label gives the names it renames.
                includes = [
                    task
                    for task in tasks
                    if any(
                        str(task.get("ansible.builtin.include_tasks", "")).endswith(Path(file).name)
                        for file in step.files
                    )
                ]
                assert includes and all("loop" in task for task in includes), f"{step.label}: no looped include"
                labels = " ".join(str((task.get("loop_control") or {}).get("label", "")) for task in includes)
                for name in step.names:
                    assert f"'{name}'" in labels, f"{stage.label} · {step.label}: no item is labelled {name!r}"


def plays_of_recipe(recipe):
    return [entry for playbook in recipe.playbooks for entry in plays_of(playbook)]


def test_suspend_and_resume_draw_their_plays_in_their_order():
    for name, order in (
        ("suspend", ["apps", "Home Assistant", "cluster VMs"]),
        ("resume", ["cluster VMs", "apps", "Home Assistant"]),
    ):
        recipe = recipes.recipe_for(f"{name}.yml")
        assert [stage.label for stage in recipe.stages] == order
        # Each play of the playbook is a stage's, so none is drawn as a stage of its own.
        declared = {play for stage in recipe.stages for play in stage.plays}
        for file, play in plays_of(f"{name}.yml"):
            assert f"{file}:{play['name']}" in declared, f"{name}: the play {play['name']!r} is no stage's"


def test_talos_upgrade_and_etcd_snapshot_name_the_talos_roles_entry_points():
    for playbook, entry in (("talos-upgrade.yml", "upgrade"), ("etcd-snapshot.yml", "etcd-snapshot")):
        recipe = recipes.recipe_for(playbook)
        (stage,) = recipe.stages
        files = {file for step in stage.steps for file in step.files}
        assert f"talos/tasks/{entry}.yml" in files and "talos/tasks/snapshot.yml" in files, files
        included = [
            task["ansible.builtin.include_role"]
            for _file, play in plays_of(playbook)
            for task in play.get("tasks") or []
            if "ansible.builtin.include_role" in task
        ]
        assert included == [{"name": "talos", "tasks_from": entry}], f"{playbook} includes {included}"
