---
title: Installation
---

# Installation

pygob needs Python 3.10 or later.

pygob is not published on PyPI, so don't `pip install pygob`: whatever that
name installs is not this project. Install it from GitHub, pinned to a release
tag:

```bash
pip install git+https://github.com/codepuke/pygob@v0.2.0
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv add git+https://github.com/codepuke/pygob --tag v0.2.0
```

Each [GitHub release](https://github.com/codepuke/pygob/releases) also has a
wheel and an sdist attached. pip and uv install either one from its URL, or
from a downloaded file:

```bash
pip install https://github.com/codepuke/pygob/releases/download/v0.2.0/pygob-0.2.0-py3-none-any.whl
```

pygob has no dependencies beyond the Python standard library. Nothing needs to
be compiled, and Go does not need to be installed to use it. Go is only
required to regenerate this project's own test fixtures.

pygob is typed: the package ships a `py.typed` marker, and its annotations pass
`mypy --strict`, so a type checker checks your calls into it.
