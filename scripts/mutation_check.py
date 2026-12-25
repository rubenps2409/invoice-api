"""Do the tests notice when the code is wrong? Mutation testing, without a dependency.

    uv run python -m scripts.mutation_check                     # the modules listed below
    uv run python -m scripts.mutation_check normalization.py    # one of them

Changes one operator or constant at a time in a COPY of the package, runs that module's tests
against the copy and lists the changes that no test noticed ("survivors"). A survivor is a
missing test, or a change that makes no difference. (`mutmut` does not run on Windows.)
"""

import argparse
import ast
import copy
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

ROOT = Path(__file__).parent.parent
PACKAGE = ROOT / "src" / "invoice_api"
# Module -> the tests that must catch its mutants. They need no database.
TARGETS = {
    "schemas/invoice.py": ["test_properties.py", "test_amount_rules.py"],
    "services/review.py": ["test_review.py"],
    "normalization.py": ["test_normalization.py", "test_properties.py"],
    "services/totp.py": ["test_two_factor.py"],
}
WORKERS = 8
TIMEOUT_SECONDS = 60

_COMPARE: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}
_BINARY: dict[type[ast.operator], type[ast.operator]] = {
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.FloorDiv,
    ast.Div: ast.Mult,
    ast.FloorDiv: ast.Mult,
    ast.Mod: ast.Add,
}


def _mutate(node: ast.AST) -> str | None:
    """Change the node in place and say how, or None if there is nothing to change."""
    match node:
        case ast.Compare(ops=[op, *_]) if type(op) in _COMPARE:
            node.ops[0] = _COMPARE[type(op)]()
            return f"{type(op).__name__} -> {type(node.ops[0]).__name__}"
        case ast.BinOp(op=op) if type(op) in _BINARY:
            node.op = _BINARY[type(op)]()
            return f"{type(op).__name__} -> {type(node.op).__name__}"
        case ast.BoolOp(op=ast.And()):
            node.op = ast.Or()
            return "and -> or"
        case ast.BoolOp(op=ast.Or()):
            node.op = ast.And()
            return "or -> and"
        case ast.Constant(value=bool() as value):
            node.value = not value
            return f"{value} -> {node.value}"
        case ast.Constant(value=int() as value):
            node.value = value + 1
            return f"{value} -> {node.value}"
        case ast.If(test=test):
            node.test = ast.UnaryOp(ast.Not(), test)
            return "if x -> if not x"
    return None


def mutants(source: str) -> Iterator[tuple[int, str, str]]:
    """(line, what changed, the new source) for every possible change."""
    tree = ast.parse(source)
    for index, node in enumerate(ast.walk(tree)):
        if _mutate(copy.deepcopy(node)) is None:
            continue
        changed = copy.deepcopy(tree)
        target = next(n for i, n in enumerate(ast.walk(changed)) if i == index)
        what = _mutate(target)
        assert what is not None
        code = ast.unparse(ast.fix_missing_locations(changed))
        yield getattr(node, "lineno", 0), what, code


def _tests_pass(copy_root: Path, tests: list[str]) -> bool:
    command = [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider"]
    env = {
        **os.environ,
        "PYTHONPATH": str(copy_root),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    try:
        done = subprocess.run(
            [*command, "-m", "not eval and not db", *(f"tests/{t}" for t in tests)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False  # it hung: noticed
    return done.returncode == 0


def check(module: str, tests: list[str]) -> tuple[int, list[str]]:
    source = (PACKAGE / module).read_text(encoding="utf-8")
    found = list(mutants(source))
    with tempfile.TemporaryDirectory() as folder:
        free: Queue[Path] = Queue()
        for number in range(WORKERS):
            shutil.copytree(
                PACKAGE,
                Path(folder, str(number), "invoice_api"),
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            free.put(Path(folder, str(number)))
        if not _tests_pass(Path(folder, "0"), tests):
            raise SystemExit(f"The tests of {module} already fail without any change.")

        def survives(mutant: tuple[int, str, str]) -> str | None:
            line, what, code = mutant
            root = free.get()
            path = root / "invoice_api" / module
            try:
                path.write_text(code, encoding="utf-8")
                return f"{module}:{line}: {what}" if _tests_pass(root, tests) else None
            finally:
                path.write_text(source, encoding="utf-8")
                free.put(root)

        with ThreadPoolExecutor(WORKERS) as pool:
            survivors = [s for s in pool.map(survives, found) if s]
    return len(found), survivors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("modules", nargs="*", help=f"any of: {', '.join(TARGETS)}")
    for name in parser.parse_args().modules or TARGETS:
        total, survivors = check(name, TARGETS[name])
        print(f"{name}: {total - len(survivors)} of {total} changes noticed")
        print("".join(f"  not noticed: {s}\n" for s in survivors), end="")
