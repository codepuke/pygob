"""pygob type-checks under ``mypy --strict``.

The package ships ``py.typed``, so type checkers read its annotations; this
keeps them honest. The configuration is ``[tool.mypy]`` in pyproject.toml.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


def test_mypy_strict(monkeypatch):
    api = pytest.importorskip("mypy.api")
    monkeypatch.chdir(ROOT)  # where pyproject.toml supplies the configuration
    stdout, stderr, status = api.run([])
    assert status == 0, f"mypy reported:\n{stdout}{stderr}"


def test_package_is_marked_typed():
    assert (ROOT / "pygob" / "py.typed").is_file()
