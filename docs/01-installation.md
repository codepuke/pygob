---
title: Installation
---

# Installation

pygob is not published on PyPI, so don't `pip install pygob`: whatever that
name installs is not this project. Install it from GitHub, pinned to a release
tag:

```bash
pip install git+https://github.com/codepuke/pygob@v0.1.0
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv add git+https://github.com/codepuke/pygob --tag v0.1.0
```

Each GitHub release also has a wheel and an sdist attached, which pip and uv
install from their URLs or from a downloaded file.

pygob has no dependencies beyond the Python standard library. Nothing needs to
be compiled, and Go does not need to be installed to use it — Go is only
required to regenerate this project's own test fixtures.
