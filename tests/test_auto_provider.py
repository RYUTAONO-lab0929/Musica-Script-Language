"""#243: provider `auto` never picks a paid API (anthropic, openai), even with their keys set.

It resolves to `claude-code` (the user's own Claude plan) when the `claude` CLI is on PATH,
else to the non-AI `rule-based`, and prints one stderr line on how to opt in to a paid API.
A paid API runs only when named explicitly. No network call is made: `_post_json` (the only
HTTP path of the API providers) and `urlopen` are replaced by fakes that record or refuse.
"""

from __future__ import annotations

import json
import stat
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from musicascript.agent import providers
from musicascript.agent.providers import (
    AnthropicProvider,
    ClaudeCodeProvider,
    OpenAIProvider,
    RuleBasedProvider,
    get_provider,
)
from musicascript.cli import main


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record any attempt to reach a paid API; none may happen unless a test expects it."""
    calls: list[str] = []

    def refuse_post(url: str, *a: Any, **k: Any) -> dict:
        calls.append(url)
        raise AssertionError(f"network call attempted: {url}")

    def refuse_urlopen(*a: Any, **k: Any) -> Any:
        calls.append("urlopen")
        raise AssertionError("network call attempted")

    monkeypatch.setattr(providers, "_post_json", refuse_post)
    monkeypatch.setattr(urllib.request, "urlopen", refuse_urlopen)
    return calls


@pytest.fixture
def paid_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic-key")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")


@pytest.fixture
def no_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert not ClaudeCodeProvider.available()


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text("#!/bin/sh\nexit 1\n")  # never run by these tests
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert ClaudeCodeProvider.available()


@pytest.mark.usefixtures("paid_keys", "no_claude")
def test_auto_with_paid_keys_and_no_claude_is_rule_based(
    no_network: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    prov = get_provider("auto")
    assert isinstance(prov, RuleBasedProvider) and not prov.is_ai
    err = capsys.readouterr().err.strip().splitlines()
    assert err == [
        "musica: ANTHROPIC_API_KEY and OPENAI_API_KEY are set, but provider 'auto' never uses "
        "a paid API; to use it, pass --provider anthropic or --provider openai"
    ]
    assert no_network == []


@pytest.mark.usefixtures("paid_keys", "fake_claude")
def test_auto_with_paid_keys_and_claude_is_claude_code(
    no_network: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert isinstance(get_provider("auto"), ClaudeCodeProvider)
    assert "never uses a paid API" in capsys.readouterr().err
    assert no_network == []


@pytest.mark.usefixtures("fake_claude")
def test_auto_without_keys_prints_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert isinstance(get_provider("auto"), ClaudeCodeProvider)
    assert capsys.readouterr().err == ""


@pytest.mark.usefixtures("no_claude")
def test_auto_notice_names_only_the_key_that_is_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    get_provider("auto")
    assert capsys.readouterr().err.strip() == (
        "musica: OPENAI_API_KEY is set, but provider 'auto' never uses a paid API; "
        "to use it, pass --provider openai"
    )


@pytest.mark.usefixtures("paid_keys", "no_claude")
def test_explicit_paid_names_still_resolve(no_network: list[str]) -> None:
    assert isinstance(get_provider("anthropic"), AnthropicProvider)
    assert isinstance(get_provider("openai"), OpenAIProvider)
    assert no_network == []  # resolving a provider never calls it


@pytest.mark.usefixtures("paid_keys", "no_claude")
def test_cli_compose_auto_never_calls_a_paid_api(
    tmp_path: Path, no_network: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["compose", "a waltz", "-o", str(tmp_path / "out"), "--max-iters", "1"]) == 0
    out = capsys.readouterr()
    result = json.loads(out.out)
    assert result["provider"] == "rule-based" and result["ai_generated"] is False
    assert "to use it, pass --provider anthropic" in out.err
    assert no_network == []


@pytest.mark.usefixtures("paid_keys", "no_claude")
def test_cli_repair_auto_refuses_instead_of_calling_a_paid_api(
    tmp_path: Path, no_network: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    draft = tmp_path / "broken.msc"
    draft.write_text('piece "x" {\n  part a on nowhere { at 0s: tone 1s at 440hz }\n}\n')
    assert main(["repair", str(draft), "-o", str(tmp_path / "out")]) == 2
    err = capsys.readouterr().err
    assert "never uses a paid API" in err and "'rule-based' is not an AI provider" in err
    assert no_network == []


@pytest.mark.usefixtures("paid_keys", "no_claude")
def test_cli_compose_explicit_anthropic_is_the_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Naming `--provider anthropic` is the opt-in: the (fake) API is called, with the key."""
    calls: list[tuple[str, dict[str, str]]] = []
    reply = RuleBasedProvider().complete("", "a waltz")

    def fake_post(url: str, headers: dict[str, str], body: dict, timeout: int) -> dict:
        calls.append((url, headers))
        return {"content": [{"type": "text", "text": reply}]}

    monkeypatch.setattr(providers, "_post_json", fake_post)
    out = tmp_path / "out"
    argv = ["compose", "a waltz", "-o", str(out), "--provider", "anthropic", "--max-iters", "1"]
    assert main(argv) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["provider"] == "anthropic"
    assert "never uses a paid API" not in captured.err  # no note: nothing was skipped
    assert [u for u, _ in calls] == ["https://api.anthropic.com/v1/messages"]
    assert calls[0][1]["x-api-key"] == "fake-anthropic-key"
