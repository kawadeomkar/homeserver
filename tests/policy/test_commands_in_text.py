"""Every just command written in tracked text names a recipe the justfile has, and nothing tracked still names a make
command or runs make as a program. A message, a comment or a page that tells a person to run a recipe that is gone, or
one that never was, sends them nowhere, and no other check reads them: the review of the move to just found CLAUDE.md
still naming make targets that had been removed (85b1254).

The recipes, their aliases and the justfile's variables are read from the justfile itself, so a renamed recipe fails
every line that still names the old one, and the test needs no just binary.

A just command is the word just, standing alone (not part of a path or a name such as install-just.sh), then a blank,
then a word, on one line of any tracked text file: Markdown, YAML, Python, shell, the justfile, its comments and its
messages alike, since commands are written in all of them. What follows just passes when it is:

- a recipe or an alias, private ones included, since `just lint-python` runs too;
- one of just's own flags (`just --list`, `just -n deploy`): it begins with -;
- a placeholder (`just <recipe>`, `just {goal}`, `just $recipe`);
- an override of one of the justfile's variables (`just VENV=<path> <recipe>`); any other NAME= is make's syntax;
- not a word at all (`just (checksum verified)`, `just    # every recipe`);
- one of PROSE, the words that follow just where the text speaks of the tool or uses the English adverb ("just reads
  every word", "just before the rename"). A line of prose about just that fails here gets its word added to PROSE;
  a command never does.

A recipe's arguments are its own business, and are not checked here.

A make command is make followed by one of the justfile's recipes, -k or TYPE=, so the English verb passes. Running
make is the word as an argument list's first item, or a git hook's entry. docs/ is git-ignored, so never read here.
"""

import re
import subprocess
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# This file, which spells the patterns out.
EXEMPT = {"tests/policy/test_commands_in_text.py"}

# The words that follow just in prose, never a command. Sorted; add one only for a line that speaks of just in English.
PROSE = frozenset(
    {
        "a",
        "always",
        "at",
        "before",
        "beside",
        "cannot",
        "comes",
        "created",
        "did",
        "does",
        "exits",
        "exports",
        "finds",
        "found",
        "from",
        "gives",
        "in",
        "is",
        "it",
        "made",
        "names",
        "never",
        "on",
        "once",
        "passes",
        "pin",
        "read",
        "reads",
        "recipe",
        "recipes",
        "refuses",
        "running",
        "runs",
        "scales",
        "started",
        "starts",
        "takes",
        "that",
        "the",
        "through",
        "uses",
        "whose",
        "with",
        "writes",
    }
)

RECIPE = re.compile(r"^@?([A-Za-z_][A-Za-z0-9_-]*)(?![ \t]*:=)[^:\n#]*:(?!=)", re.MULTILINE)
ALIAS = re.compile(r"^alias[ \t]+([A-Za-z_][A-Za-z0-9_-]*)[ \t]*:=", re.MULTILINE)
VARIABLE = re.compile(r"^(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_-]*)[ \t]*:=", re.MULTILINE)
JUST = re.compile(r"(?<![\w./-])just[ \t]+(\S+)")
WORD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
OVERRIDE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")
PROGRAM = re.compile(r"""\[\s*["']make["']|\bentry:\s*make\b""")


@cache
def justfile() -> tuple[frozenset[str], frozenset[str]]:
    """The justfile's recipes and aliases, then its variables."""
    text = (ROOT / "justfile").read_text()
    keywords = {"alias", "export", "import", "mod", "set", "unexport"}
    recipes = {name for name in RECIPE.findall(text) if name not in keywords} | set(ALIAS.findall(text))
    variables = {name for name in VARIABLE.findall(text) if name not in keywords}
    return frozenset(recipes), frozenset(variables)


def tracked() -> list[tuple[str, str]]:
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    texts = []
    for path in listed.split("\0"):
        if not path or path in EXEMPT:
            continue
        try:
            texts.append((path, (ROOT / path).read_text()))
        except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
            continue
    return texts


def unknown(after: str) -> str | None:
    """What a just command names that the justfile does not have, or None when it passes."""
    recipes, variables = justfile()
    override = OVERRIDE.match(after)
    if override:
        return None if override[1] in variables else after
    word = WORD.match(after)
    if not word or (word.end() < len(after) and after[word.end()] in "<{$"):
        return None
    name = word[0]
    return None if name in recipes or name in PROSE else name


def test_the_justfile_is_read():
    recipes, variables = justfile()
    assert {"help", "install", "lint", "test", "deploy", "status", "lint-python", "talos-upgrade"} <= recipes, recipes
    assert not {"set", "export", "alias", "chosen_python", "VENV"} & recipes, recipes
    assert {"VENV", "bin", "playbooks"} <= variables, variables


def test_every_just_command_names_a_recipe():
    found = []
    for path, text in tracked():
        for number, line in enumerate(text.splitlines(), 1):
            for match in JUST.finditer(line):
                name = unknown(match[1])
                if name:
                    found.append(f"{path}:{number}: just {name}")
    recipes, _ = justfile()
    assert not found, (
        "these name no recipe of the justfile; name the one that does it now (just help lists them: "
        + ", ".join(sorted(r for r in recipes if not r.startswith("_")))
        + "). A line of prose about just, not a command, adds its word to PROSE in this test:\n"
        + "\n".join(found)
    )


def test_nothing_names_a_make_command_or_runs_make():
    recipes, _ = justfile()
    command = re.compile(rf"\bmake (-k |TYPE=|({'|'.join(map(re.escape, sorted(recipes)))})\b)")
    found = []
    for path, text in tracked():
        for number, line in enumerate(text.splitlines(), 1):
            if command.search(line) or PROGRAM.search(line):
                found.append(f"{path}:{number}: {line.strip()}")
    assert not found, "make is gone, and the repo runs through just; name the just recipe instead:\n" + "\n".join(found)
