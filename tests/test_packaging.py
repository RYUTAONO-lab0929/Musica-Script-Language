"""#250: the sdist ships source for users, not agent/loop state, CI config or the UI app.

Builds the sdist with `uv build` into a pytest temp folder (never inside the repo) and checks
its members against `[tool.hatch.build.targets.sdist]` in pyproject.toml.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Top-level paths that must never be in the sdist. (hatchling always adds .gitignore itself.)
FORBIDDEN_TOP = {
    ".claude",
    ".github",
    ".git",
    ".python-version",
    ".venv",
    "AGENTS.md",
    "CLAUDE.md",
    "HANDOFF.md",
    "DEVELOPMENT_STATE.json",
    "ui",
}
# Path parts that must not appear at any depth (worktrees, scratch and local state).
FORBIDDEN_PARTS = {
    ".claude",
    "worktrees",
    "scratch",
    "scratchpad",
    "HANDOFF.md",
    "DEVELOPMENT_STATE.json",
    "__pycache__",
    ".env",
}
REQUIRED = {
    "PKG-INFO",
    "pyproject.toml",
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
    "uv.lock",
    "src/musicascript/__init__.py",
    "src/musicascript/cli.py",
}


@pytest.fixture(scope="module")
def sdist_members(tmp_path_factory: pytest.TempPathFactory) -> list[str]:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    out = tmp_path_factory.mktemp("sdist")
    proc = subprocess.run(
        [uv, "build", "--sdist", "--out-dir", str(out), str(ROOT)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        # e.g. offline with no hatchling in the uv cache. CI sets the env var, so a real build
        # failure there still fails the test.
        tail = "\n".join(proc.stderr.strip().splitlines()[-10:])
        message = f"`uv build --sdist` failed (exit {proc.returncode}):\n{tail}"
        if os.environ.get("MUSICASCRIPT_REQUIRE_SDIST_BUILD") == "1":
            pytest.fail(message)
        pytest.skip(message)
    (archive,) = out.glob("musicascript-*.tar.gz")
    with tarfile.open(archive) as tf:
        names = tf.getnames()
    # Drop the `musicascript-<version>/` root folder from each member.
    return sorted(n.split("/", 1)[1] for n in names if "/" in n)


def test_sdist_has_no_dev_only_paths(sdist_members: list[str]) -> None:
    tops = {m.split("/", 1)[0] for m in sdist_members}
    assert not tops & FORBIDDEN_TOP, sorted(tops & FORBIDDEN_TOP)
    bad = [m for m in sdist_members if FORBIDDEN_PARTS & set(m.split("/"))]
    assert not bad, bad[:20]


def test_sdist_has_the_package_source(sdist_members: list[str]) -> None:
    members = set(sdist_members)
    assert members >= REQUIRED, sorted(REQUIRED - members)
    assert any(m.startswith("tests/") for m in members)
    assert any(m.startswith("schemas/") for m in members)
