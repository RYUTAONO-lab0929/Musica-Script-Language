"""#192 L2: the `claude-code` provider runs the CLI in an empty temporary cwd with an
allow-listed environment and without user/project/local setting sources.

No LLM is called: a fake `claude` executable records its cwd, environment and argv.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from musicascript.agent import providers
from musicascript.agent.providers import CLAUDE_CLI_ENV, ClaudeCodeProvider, ProviderError

FAKE = """#!{python}
import json, os, sys
with open({record!r}, "w") as f:
    json.dump({{
        "cwd": os.getcwd(),
        "listing": sorted(os.listdir(".")),
        "env": dict(os.environ),
        "argv": sys.argv[1:],
        "stdin": sys.stdin.read(),
    }}, f)
print("fake reply")
"""

# Variables the OS or the Python runtime may add to the fake's own environment by itself.
RUNTIME_ADDED = {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "record.json"
    exe = bin_dir / "claude"
    exe.write_text(FAKE.format(python=sys.executable, record=str(record)))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    # the server's cwd: a project with its own CLAUDE.md and Claude Code settings/hooks
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / "CLAUDE.md").write_text("project instructions that must not reach the prompt\n")
    hooks = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "x"}]}]}}
    (project / ".claude" / "settings.json").write_text(json.dumps(hooks))
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fake-oauth-token")
    # server-side values the CLI must not see; the API credentials would switch the CLI to
    # paid API billing instead of the user's Claude plan
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake-api-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "fake-bearer-token")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-openai")
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "msc"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("NODE_OPTIONS", "--require /tmp/evil.js")
    return record


def _run(record: Path) -> dict[str, Any]:
    out = ClaudeCodeProvider(model="test-model", timeout=30).complete("SYSTEM", "PROMPT")
    assert out.strip() == "fake reply"
    return json.loads(record.read_text())


def test_runs_in_an_empty_temporary_cwd(fake_claude: Path, tmp_path: Path) -> None:
    rec = _run(fake_claude)
    cwd = Path(rec["cwd"])
    assert rec["listing"] == []
    assert cwd.name.startswith("musicascript-claude-")
    assert tmp_path / "project" not in (cwd, *cwd.parents)
    assert not cwd.exists()  # removed after the call
    assert Path.cwd() == tmp_path / "project"  # the server's own cwd is unchanged


def test_environment_is_allow_listed(fake_claude: Path, tmp_path: Path) -> None:
    env = _run(fake_claude)["env"]
    assert set(env) - RUNTIME_ADDED <= set(CLAUDE_CLI_ENV)
    assert env["HOME"] == str(tmp_path / "home")
    assert env["LANG"] == "en_US.UTF-8"
    assert env["PATH"].startswith(str(tmp_path / "bin"))
    assert env["USER"] == "tester"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "fake-oauth-token"
    assert "ANTHROPIC_API_KEY" not in CLAUDE_CLI_ENV
    assert "ANTHROPIC_AUTH_TOKEN" not in CLAUDE_CLI_ENV
    for dropped in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "OPENAI_API_KEY",
        "MUSICASCRIPT_HOME",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDECODE",
        "NODE_OPTIONS",
    ):
        assert dropped not in env


def test_argv_disables_tools_mcp_and_setting_sources(fake_claude: Path) -> None:
    rec = _run(fake_claude)
    argv = rec["argv"]
    assert argv[0] == "-p"
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--system-prompt") + 1] == "SYSTEM"
    assert argv[argv.index("--model") + 1] == "test-model"
    assert rec["stdin"] == "PROMPT"  # the prompt goes through stdin, not argv


def test_path_keeps_only_absolute_entries(
    fake_claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#223: relative and empty PATH entries are dropped, so the CLI's `#!/usr/bin/env node`
    never resolves `node` against its cwd."""
    bin_dir = str(tmp_path / "bin")
    monkeypatch.setenv(
        "PATH", os.pathsep.join(["rel", "", bin_dir, "./node_modules/.bin", "/usr/bin", "/bin"])
    )
    env = _run(fake_claude)["env"]
    assert env["PATH"].split(os.pathsep) == [bin_dir, "/usr/bin", "/bin"]


RELATIVE_ONLY = os.pathsep.join(["bin", "", "./x"])


def test_relative_only_path_is_left_out_not_emptied(
    fake_claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#223: with no absolute entry left, PATH is not passed at all. PATH="" would be read as
    the current directory by execvp and env(1); an unset PATH means their built-in default."""
    exe = str(tmp_path / "bin" / "claude")
    monkeypatch.setattr(providers, "which_absolute", lambda name: exe)
    monkeypatch.setenv("PATH", RELATIVE_ONLY)
    assert "PATH" not in providers.claude_cli_env()
    env = _run(fake_claude)["env"]
    assert env.get("PATH") != ""
    assert all(os.path.isabs(d) for d in env.get("PATH", "/").split(os.pathsep))


@pytest.mark.skipif(not os.access("/usr/bin/env", os.X_OK), reason="needs /usr/bin/env")
def test_env_node_shebang_never_runs_node_from_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#223: a CLI starting with `#!/usr/bin/env node`, a fake `node` in the CLI's cwd and a
    relative-only PATH: the fake `node` is never run."""
    marker = tmp_path / "cwd-node-ran"
    cwd = tmp_path / "cli-cwd"
    cwd.mkdir()
    node = cwd / "node"
    node.write_text(f'#!/bin/sh\n: > "{marker}"\n')
    node.chmod(node.stat().st_mode | stat.S_IXUSR)
    exe = tmp_path / "claude"
    exe.write_text("#!/usr/bin/env node\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)

    # control: this setup does run the fake `node` when PATH is "" (so the test can fail)
    subprocess.run([str(exe)], cwd=cwd, env={"PATH": ""}, capture_output=True, check=False)
    assert marker.exists(), "PATH='' did not resolve through the cwd here; test is moot"
    marker.unlink()

    @contextmanager
    def prepared_cwd(prefix: str = "") -> Iterator[str]:
        yield str(cwd)

    monkeypatch.setattr(providers.tempfile, "TemporaryDirectory", prepared_cwd)
    monkeypatch.setattr(providers, "which_absolute", lambda name: str(exe))
    monkeypatch.setenv("PATH", RELATIVE_ONLY)
    try:
        ClaudeCodeProvider(model=None, timeout=30).complete("SYSTEM", "PROMPT")
    except ProviderError:
        pass  # no real `node` on the default PATH: the CLI fails, which is fine here
    assert not marker.exists()
