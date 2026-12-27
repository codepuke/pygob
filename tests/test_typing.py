"""pygob type-checks under ``mypy --strict``, and so does code that uses it.

The package ships ``py.typed``, so type checkers read its annotations; this
keeps them honest. The configuration is ``[tool.mypy]`` in pyproject.toml,
which checks ``pygob/`` and ``tests/typecheck/``: programs written from the
README and docs, as a user would write them (streams that are not
``BinaryIO``, bytes-like buffers, ``schema_of``). They are only type-checked,
never run.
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


def test_user_programs_are_checked():
    checked = sorted(p.name for p in (ROOT / "tests" / "typecheck").glob("*.py"))
    assert checked == ["user.py", "user2.py", "user3.py", "user4.py"]
