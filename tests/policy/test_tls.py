"""Every TLS context the repo makes refuses TLS older than 1.2, and says so where it is made.

Python's defaults already refuse SSL 3 and TLS 1.0 and 1.1 on the versions this repo runs, but code scanning reads
only the code: CodeQL flagged a context with no minimum version (py/insecure-protocol) on #110, #131, #132 and twice on
#147, each found after the push and fixed by a later commit. This check runs in `just test policy`, before the push.
A context is made with ssl's SSLContext or create_default_context, assigned to a name, and one of the few statements
after it sets that name's minimum_version to TLS 1.2 or 1.3.
"""

import ast
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MAKERS = {"SSLContext", "create_default_context"}
FLOORS = {"TLSv1_2", "TLSv1_3"}
# How many statements after the one that makes a context may set its minimum version.
WITHIN = 3


def makes_context(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr in MAKERS and isinstance(func.value, ast.Name) and func.value.id == "ssl"
    return isinstance(func, ast.Name) and func.id in MAKERS


def sets_floor(statement: ast.stmt, target: ast.expr) -> bool:
    """`<target>.minimum_version = ssl.TLSVersion.TLSv1_2`, or TLSv1_3."""
    if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
        return False
    where, value = statement.targets[0], statement.value
    return (
        isinstance(where, ast.Attribute)
        and where.attr == "minimum_version"
        and ast.unparse(where.value) == ast.unparse(target)
        and isinstance(value, ast.Attribute)
        and value.attr in FLOORS
    )


def problems(source: str, name: str) -> list[str]:
    """Each context made in `source` without a minimum version of TLS 1.2 or later, as `name:line: what to add`."""
    tree = ast.parse(source, filename=name)
    checked, found = set(), []
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            statements = getattr(node, field, None)
            if not isinstance(statements, list):
                continue
            for i, statement in enumerate(statements):
                if not (
                    isinstance(statement, ast.Assign) and len(statement.targets) == 1 and makes_context(statement.value)
                ):
                    continue
                checked.add(id(statement.value))
                target = statement.targets[0]
                if not any(sets_floor(after, target) for after in statements[i + 1 : i + 1 + WITHIN]):
                    found.append(
                        f"{name}:{statement.lineno}: add `{ast.unparse(target)}.minimum_version ="
                        f" ssl.TLSVersion.TLSv1_2` right after it"
                    )
    for node in ast.walk(tree):
        if makes_context(node) and id(node) not in checked:
            found.append(
                f"{name}:{node.lineno}: assign the context to a name, then set its minimum_version ="
                " ssl.TLSVersion.TLSv1_2 on the next line"
            )
    return found


def tracked_python() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [ROOT / name for name in listed.stdout.split()]


def test_every_tls_context_sets_a_minimum_version_of_tls_1_2():
    found = [
        problem
        for path in tracked_python()
        if path.exists()
        for problem in problems(path.read_text(), str(path.relative_to(ROOT)))
    ]
    assert not found, "a TLS context without TLS 1.2 as its floor, which code scanning flags:\n" + "\n".join(found)


@pytest.mark.parametrize(
    ("source", "refused"),
    [
        pytest.param("c = ssl.create_default_context()\nc.minimum_version = ssl.TLSVersion.TLSv1_2\n", False, id="set"),
        pytest.param(
            "c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\nc.load_cert_chain(a, b)\n"
            "c.minimum_version = ssl.TLSVersion.TLSv1_3\n",
            False,
            id="set-two-statements-later",
        ),
        pytest.param(
            "if secure:\n    self.c = ssl.create_default_context()\n    # a comment\n"
            "    self.c.minimum_version = ssl.TLSVersion.TLSv1_2\n",
            False,
            id="set-on-an-attribute-in-a-block",
        ),
        pytest.param("c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\nc.load_cert_chain(a, b)\n", True, id="not-set"),
        pytest.param(
            "c = ssl.create_default_context()\nc.minimum_version = ssl.TLSVersion.TLSv1_1\n", True, id="too-old"
        ),
        pytest.param(
            "c = ssl.create_default_context()\nd.minimum_version = ssl.TLSVersion.TLSv1_2\n", True, id="another-name"
        ),
        pytest.param(
            "c = ssl.create_default_context()\na()\nb()\nd()\nc.minimum_version = ssl.TLSVersion.TLSv1_2\n",
            True,
            id="too-far-after",
        ),
        pytest.param("connect(context=ssl.create_default_context())\n", True, id="never-assigned"),
        pytest.param("from ssl import SSLContext\nc = SSLContext(PROTOCOL_TLS_CLIENT)\n", True, id="imported-by-name"),
    ],
)
def test_the_check_refuses_a_context_without_its_floor(source, refused):
    assert bool(problems(source, "sample.py")) is refused, problems(source, "sample.py")
