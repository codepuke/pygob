"""Every example in pygob's docstrings runs.

``help()`` shows the docstrings, and readers copy from them, so each literal
block (the indented block after a line ending in a colon) of every docstring
in the package runs, module, class, function and attribute docstrings alike.
The blocks of one docstring run in order in one namespace, as a reader would
follow them, after the imports a reader would have: pygob's public names,
``io``, ``enum`` and ``dataclass``. They run in a directory holding the
``data.gob`` the examples open (a Go ``time.Time``).
"""

from __future__ import annotations

import ast
import shutil
import sys
import textwrap
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
TESTDATA = Path(__file__).parent / "testdata"
PRELUDE = "import enum\nimport io\nfrom dataclasses import dataclass\nimport pygob\nfrom pygob import *\n"


def _literal_blocks(doc: str) -> list[str]:
    """The literal blocks of *doc*: each indented block after a line ending in ':'."""
    lines = doc.splitlines()
    blocks = []
    for i, line in enumerate(lines):
        if not line.rstrip().endswith(":") or i + 2 >= len(lines) or lines[i + 1].strip():
            continue
        indent = len(line) - len(line.lstrip())
        body = []
        for following in lines[i + 2:]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        first = next((b for b in body if b.strip()), None)
        if first is not None and len(first) - len(first.lstrip()) > indent:
            blocks.append(textwrap.dedent("\n".join(body)).strip() + "\n")
    return blocks


def _docstrings() -> list:
    """Every docstring in pygob with examples, as (name, blocks)."""
    params = []
    for path in sorted((ROOT / "pygob").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                blocks = _literal_blocks(node.value.value)
                if blocks:
                    name = f"{path.relative_to(ROOT)}:{node.lineno}"
                    params.append(pytest.param(name, blocks, id=name))
    return params


def test_docstrings_have_examples():
    assert len(_docstrings()) >= 14


@pytest.mark.parametrize("name,blocks", _docstrings())
def test_docstring_examples_run(name: str, blocks: list[str], tmp_path, monkeypatch, capsys):
    shutil.copy(TESTDATA / "scalar_time.gob", tmp_path / "data.gob")
    monkeypatch.chdir(tmp_path)
    module = types.ModuleType("__docstring__")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(compile(PRELUDE, "<prelude>", "exec", dont_inherit=True), module.__dict__)  # noqa: S102
    for index, block in enumerate(blocks):
        exec(compile(block, f"{name} block {index + 1}", "exec", dont_inherit=True), module.__dict__)  # noqa: S102


def test_status_example_sends_active():
    """The SemanticType example's Status.active reaches Go as "active": its
    zero is Status.unset, so only the zero value is left out."""
    import pygob

    namespace: dict = {}
    doc = pygob.SemanticType.__doc__
    assert doc is not None
    exec(compile(PRELUDE, "<prelude>", "exec", dont_inherit=True), namespace)  # noqa: S102
    for block in _literal_blocks(doc):
        exec(compile(block, "SemanticType", "exec", dont_inherit=True), namespace)  # noqa: S102
    status, schema = namespace["Status"], namespace["MySchema"]
    user = pygob.decode(pygob.encode({"Name": "a", "Status": status.active}, schema=schema))
    assert user.Status == "active"
    assert pygob.decode(pygob.encode({"Name": "a", "Status": status.unset}, schema=schema)).Status == ""
