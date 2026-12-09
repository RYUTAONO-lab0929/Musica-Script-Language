"""MusicaScript: an AI-native music programming language and composition system."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _distribution_version

# `[project].version` in pyproject.toml is the single source of the package version; it reaches
# `__version__` through the installed package metadata. This copy is used only when the package
# is not installed (e.g. `PYTHONPATH=src`); tests/test_version.py fails if the two disagree.
_SOURCE_VERSION = "0.1.0"


def _package_version() -> str:
    try:
        return _distribution_version("musicascript")
    except PackageNotFoundError:
        return _SOURCE_VERSION


__version__ = _package_version()
