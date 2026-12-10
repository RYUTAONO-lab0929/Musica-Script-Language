"""#250: one package version, reported by `musica --version`.

`[project].version` in pyproject.toml is the source. `musicascript.__version__` reads it from
the installed package metadata and falls back to `_SOURCE_VERSION` when the package is not
installed, so these tests keep the fallback, the metadata and pyproject in step.
"""

from __future__ import annotations

import importlib.metadata
import tomllib
from pathlib import Path

import pytest

import musicascript
from musicascript.cli import main

ROOT = Path(__file__).resolve().parents[1]


def _pyproject_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = data["project"]["version"]
    assert isinstance(version, str)
    return version


def test_source_fallback_matches_pyproject() -> None:
    assert musicascript._SOURCE_VERSION == _pyproject_version()


def test_dunder_version_matches_pyproject() -> None:
    assert musicascript.__version__ == _pyproject_version()


def test_installed_metadata_matches_pyproject() -> None:
    try:
        installed = importlib.metadata.version("musicascript")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("musicascript is not installed in this environment")
    assert installed == _pyproject_version()


def test_fallback_when_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    def _missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(musicascript, "_distribution_version", _missing)
    assert musicascript._package_version() == musicascript._SOURCE_VERSION


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"musica {musicascript.__version__}\n"
