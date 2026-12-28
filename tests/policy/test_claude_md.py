"""The CLAUDE.md files stay small enough for Claude Code to read whole.

Claude Code loads the root CLAUDE.md into every session, and a CLAUDE.md below it once Claude works on a file under its
directory. Its limit for one file is 5% of the model's context window at three characters a token, and never less than
40,000 characters, the limit on a 200k-token window. Over it, a file loaded at launch is still read whole but warned
about, and a file loaded on demand is cut off there, so Claude never reads its end. The root file keeps under the
floor, so no model warns, and to the 200 lines Claude Code's documentation recommends, and every other one keeps a
margin under it. Each one below the root is named in the root's "Where the rest is written", so a session knows it
exists before it loads.

A rule in .claude/rules/ loads once Claude works on a file its paths match. A README loads only when Claude reads it,
which a line in a CLAUDE.md alone got done in 5 of 12 measured runs, and a rule per role, saying so in words, in 11 of
12. A rule must name its paths, or it loads in every session, and must import nothing: Claude Code loads what a rule
imports at the start of every session, whatever its paths say, which with one import per role cost more than the
163.8k-character CLAUDE.md these rules replace (measured on Claude Code 2.1.311).
"""

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]

ROOT_LIMIT = 40_000
ROOT_LINES = 200
NESTED_LIMIT = 35_000
# Its whole text is an import of filter_plugins/CLAUDE.md, which the root names.
UNNAMED = {"callback_plugins/CLAUDE.md"}
# Claude Code's own pattern for an import, which it skips in code spans and fenced blocks.
IMPORT = re.compile(r"(?:^|\s)@((?:[^\s\\]|\\ )+)")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)


def tracked(pathspec: str) -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", pathspec], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return sorted(path for path in listed.split("\0") if path)


def nested() -> list[str]:
    return tracked("*/CLAUDE.md")


def rules() -> dict[str, tuple[dict, str]]:
    """Each rule's frontmatter and body, by its path."""
    found = {}
    for path in tracked(".claude/rules/*.md"):
        text = (ROOT / path).read_text()
        parts = text.split("---\n", 2)
        framed = text.startswith("---\n") and len(parts) == 3
        found[path] = (yaml.safe_load(parts[1]) or {}, parts[2]) if framed else ({}, text)
    return found


def test_the_root_claude_md_stays_under_the_smallest_limit():
    text = (ROOT / "CLAUDE.md").read_text()
    size, lines = len(text), text.count("\n")
    assert size <= ROOT_LIMIT and lines <= ROOT_LINES, (
        f"CLAUDE.md is {size} characters and {lines} lines, over {ROOT_LIMIT} or {ROOT_LINES}: move what only one part "
        "of the tree needs into that part's README.md, CLAUDE.md or a rule"
    )


def test_every_other_claude_md_stays_under_the_limit_it_is_cut_at():
    files = nested() + list(rules())
    large = {path: size for path in files if (size := len((ROOT / path).read_text())) > NESTED_LIMIT}
    assert large == {}, f"over {NESTED_LIMIT} characters, which Claude Code would cut off on a 200k-token window"


def test_the_root_names_every_other_claude_md():
    text = (ROOT / "CLAUDE.md").read_text()
    unnamed = [path for path in nested() if path not in UNNAMED and f"`{path}`" not in text]
    assert unnamed == [], 'name it under "Where the rest is written" in CLAUDE.md'


def test_every_role_has_a_rule_that_says_to_read_its_readme():
    found = rules()
    missing = []
    for role in sorted(path.parent.name for path in (ROOT / "roles").glob("*/README.md")):
        front, body = found.get(f".claude/rules/{role}.md", ({}, ""))
        if f"`roles/{role}/README.md`" not in body or f"roles/{role}/**" not in front.get("paths", []):
            missing.append(role)
    assert missing == [], "each role needs a .claude/rules/<role>.md, on its files, that names its README"


def test_every_rule_names_paths_and_each_matches_a_file():
    stale = {}
    for path, (front, _) in rules().items():
        paths = front.get("paths")
        assert paths, f"{path} names no paths, so it would load in every session"
        unmatched = [pattern for pattern in paths if not any(ROOT.glob(pattern))]
        if unmatched:
            stale[path] = unmatched
    assert stale == {}, "these paths match nothing, so the rule never loads: a file was moved or renamed"


def test_no_rule_imports_a_file():
    imports = {}
    for path, (_, body) in rules().items():
        found = IMPORT.findall(CODE.sub("", body))
        if found:
            imports[path] = found
    assert imports == {}, "Claude Code loads what a rule imports in every session, whatever its paths: say it in words"


# The group_vars files every play reads and no role owns: local.yml's and the vault's examples, and the switch guard
# every playbook asserts first.
SHARED = {
    "group_vars/all/local.yml.example",
    "group_vars/all/local.vault.yml.example",
    "group_vars/all/switches.yml",
}
ROLE_TASKS = ("ansible.builtin.import_role", "ansible.builtin.include_role", "import_role", "include_role")


def roles_of(playbook: str) -> set[str]:
    """The roles a playbook's plays run, through their roles lists and their import_role and include_role tasks."""

    def walk(item):
        if isinstance(item, list):
            for inner in item:
                yield from walk(inner)
        elif isinstance(item, dict):
            for key in ROLE_TASKS:
                if isinstance(item.get(key), dict):
                    yield item[key]["name"]
            for entry in item.get("roles") or []:
                yield entry["role"] if isinstance(entry, dict) else entry
            for key in ("pre_tasks", "tasks", "post_tasks", "block", "rescue", "always"):
                yield from walk(item.get(key))

    return set(walk(yaml.safe_load((ROOT / playbook).read_text()) or []))


def test_every_file_of_a_role_is_in_its_rule():
    """A rule loads only on its paths. Each group_vars file is in some role's rule, and a playbook at the root or under
    tests/integration that runs one role alone is in that role's, so whoever changes it reads the role's README
    first. A playbook of several roles, and a file every play reads (SHARED), belong to no one rule."""
    matched = {
        path: {str(found.relative_to(ROOT)) for pattern in front.get("paths", []) for found in ROOT.glob(pattern)}
        for path, (front, _) in rules().items()
    }
    claimed = set().union(*matched.values())
    unclaimed = [path for path in tracked("group_vars/*/*.yml") if path not in SHARED and path not in claimed]
    # git's pathspec matches * across directories: the playbooks at the root, and the stand-ins directly in theirs.
    for playbook in tracked("*.yml"):
        if not re.fullmatch(r"(tests/integration/)?[^/]+\.yml", playbook):
            continue
        roles = roles_of(playbook)
        if len(roles) == 1 and playbook not in matched.get(f".claude/rules/{next(iter(roles))}.md", set()):
            unclaimed.append(f"{playbook} (runs {next(iter(roles))} alone)")
    assert unclaimed == [], (
        "in no role's rule, so changing it never loads the README of the role it feeds: add each to the paths of "
        ".claude/rules/<role>.md for the role it belongs to: " + ", ".join(unclaimed)
    )
