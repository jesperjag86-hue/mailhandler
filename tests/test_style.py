"""Enforce the owner's style rules: one return per function, no dashes in prose."""

import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CODE = [ROOT / "hyperparams.py", *sorted((ROOT / "src").rglob("*.py"))]
SOURCES = CODE + sorted((ROOT / "tests").glob("*.py"))
DASHES = re.compile("[\u2013\u2014]" r"|(?<=\w)-(?=\w)|\s-\s|\s--\s")


def _returns(func: ast.AST) -> list[ast.Return]:
    """Return statements of func itself, not of nested functions or classes."""
    found: list[ast.Return] = []
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Return):
            found.append(node)
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            stack.extend(ast.iter_child_nodes(node))
    return found


def _bad_returns(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf8"))
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            returns = _returns(node)
            if len(returns) > 1:
                problems.append(f"{path.name}:{node.lineno} {node.name} has {len(returns)} returns")
            elif returns and node.body[-1] is not returns[0]:
                problems.append(f"{path.name}:{node.lineno} {node.name} returns before the end")
    return problems


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_single_exit_point(path: Path) -> None:
    assert _bad_returns(path) == []


def _prose(path: Path) -> list[tuple[int, str]]:
    """Comments and docstrings of a module."""
    source = path.read_text(encoding="utf8")
    found = [
        (tok.start[0], tok.string)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    ]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            doc = ast.get_docstring(node, clean=False)
            if doc:
                found.append((getattr(node, "lineno", 1), doc))
    return found


@pytest.mark.parametrize("path", CODE, ids=lambda p: p.name)
def test_no_dashes_in_comments_or_docstrings(path: Path) -> None:
    offenders = [f"{path.name}:{line} {text.strip()[:60]}" for line, text in _prose(path) if DASHES.search(text)]
    assert offenders == []


def test_no_dashes_in_readme() -> None:
    readme = ROOT / "README.md"
    in_code = False
    offenders: list[str] = []
    for number, line in enumerate(readme.read_text(encoding="utf8").splitlines(), 1):
        if line.startswith("```"):
            in_code = not in_code
            continue
        prose = re.sub(r"`[^`]*`|\]\([^)]*\)|https?://\S+", "", line)
        if not in_code and DASHES.search(prose):
            offenders.append(f"{number}: {line}")
    assert offenders == []
