"""Every Python block in README.md and docs/*.md runs, each on its own.

A reader copies one block at a time, so no block may lean on names another
block defined. Each runs in a fresh namespace, in a directory holding the
files the examples open: Go-generated fixtures under the names the examples
use, and a ``container.gob`` holding what its example describes.
"""

from __future__ import annotations

import re
import shutil
import sys
import types
from pathlib import Path

import pytest

import pygob
from pygob import GOB_INT, GOB_INTERFACE, GOB_STRING, GobStruct, Schema

ROOT = Path(__file__).parent.parent
TESTDATA = Path(__file__).parent / "testdata"
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]

# The files the examples open, by the fixture each copies.
FILES = {
    "my_file.gob": "struct_simple",
    "point.gob": "struct_simple",
    "struct_simple.gob": "struct_simple",
    "data.gob": "scalar_time",
    "scalar_time.gob": "scalar_time",
}


def _blocks() -> list:
    params = []
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        for match in re.finditer(r"^```python\n(.*?)^```", text, re.DOTALL | re.MULTILINE):
            line = text[: match.start()].count("\n") + 1
            name = f"{page.relative_to(ROOT)}:{line}"
            params.append(pytest.param(name, match.group(1), id=name))
    return params


def _container() -> bytes:
    """Go's Container{Name: "box", Value: Point{X: 10, Y: 20}}, with gob.Register(Point{})."""
    point = GobStruct("Point", Schema("Point", X=GOB_INT, Y=GOB_INT), X=10, Y=20)
    point.go_name = "main.Point"
    container = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)
    return pygob.encode({"Name": "box", "Value": point}, schema=container)


@pytest.fixture
def example_dir(tmp_path, monkeypatch):
    for name, fixture in FILES.items():
        shutil.copy(TESTDATA / f"{fixture}.gob", tmp_path / name)
    (tmp_path / "container.gob").write_bytes(_container())
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_pages_have_python_blocks():
    assert len(_blocks()) > 40


@pytest.mark.parametrize("name,source", _blocks())
def test_block_runs_on_its_own(name: str, source: str, example_dir, capsys, monkeypatch):
    # A module of its own, as a reader's script would be: dataclasses look
    # their class's module up in sys.modules. dont_inherit keeps this file's
    # __future__ imports out of the block.
    module = types.ModuleType("__docs__")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(compile(source, name, "exec", dont_inherit=True), module.__dict__)  # noqa: S102
