"""LLM provider abstraction. The composition loop never depends on a specific vendor.

Providers only turn text into text. They get no tools, no file access and no network access
beyond their own API. Credentials are read from the environment and never logged.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from musicascript.confine import absolute_path, which_absolute

DEFAULT_TIMEOUT_S = 300


class ProviderError(RuntimeError):
    pass


class Provider(Protocol):
    name: str
    is_ai: bool

    def complete(self, system: str, prompt: str) -> str: ...


# Environment passed to the `claude` CLI (#192 L2); everything else in the server's
# environment (other providers' keys, MUSICASCRIPT_*, NODE_OPTIONS, editor/IDE and other
# CLAUDE_CODE_* variables) is dropped.
# - PATH: the CLI is a Node script that starts `node` from PATH; only its absolute entries
#   are passed, so `node` never resolves against the CLI's cwd (#223, #192 L8). If no
#   absolute entry is left, PATH is left out entirely, never set to "": execvp, env(1) and
#   glibc read an empty PATH as the current directory, while an unset PATH makes them use
#   their built-in default (/usr/bin:/bin). os.defpath is not used as a fallback because
#   some Python builds start it with an empty entry.
# - HOME: where the CLI finds its login and config (~/.claude.json, ~/.claude/).
# - USER: the account name; the CLI's macOS Keychain lookup of its login may use it.
# - LANG: text encoding of stdin/stdout.
# - CLAUDE_CODE_OAUTH_TOKEN: the subscription login token (`claude setup-token`) for machines
#   without an interactive login.
# - CLAUDE_CONFIG_DIR: a relocated config/credentials directory, the same role as HOME.
# Deliberately not passed: ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN. In `-p` mode the CLI
# uses an API key from the environment whenever one is set, so a key in the server's env
# would silently switch claude-code to paid API billing instead of the user's Claude plan.
# Paid API use has its own explicit opt-in: `musica serve --allow-provider anthropic`, and on
# the CLI `--provider anthropic` (`auto` never picks a paid API, #243).
# Also not passed: proxy and CA variables (HTTPS_PROXY, NODE_EXTRA_CA_CERTS) and cloud-provider
# switches (CLAUDE_CODE_USE_BEDROCK / _VERTEX and their credentials); those setups are not
# supported by this provider. Limitations: the CLI still reads its user-level files under HOME
# (it needs the login there), managed (enterprise policy) settings cannot be skipped, and
# `--bare` is not used because the CLI checked for this change (2.0.37) does not offer it.
CLAUDE_CLI_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LANG",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CONFIG_DIR",
)


def claude_cli_env() -> dict[str, str]:
    env = {k: v for k in CLAUDE_CLI_ENV if (v := os.environ.get(k)) is not None}
    if "PATH" in env:
        path = absolute_path(env["PATH"])
        if path:
            env["PATH"] = path
        else:
            del env["PATH"]
    return env


@dataclass
class ClaudeCodeProvider:
    """Uses the locally installed, user-authenticated Claude Code CLI in print mode, with all
    tools disabled. Usage counts against the user's own Claude plan/limits."""

    # Explicit model id: older CLI builds default to model ids that the API no longer serves.
    model: str | None = field(
        default_factory=lambda: os.environ.get("MUSICASCRIPT_CLAUDE_MODEL", "claude-sonnet-5-5")
    )
    timeout: int = DEFAULT_TIMEOUT_S
    name: str = "claude-code"
    is_ai: bool = True

    @staticmethod
    def available() -> bool:
        return which_absolute("claude") is not None

    def complete(self, system: str, prompt: str) -> str:
        # an absolute path from the absolute PATH entries only (#192 L8)
        exe = which_absolute("claude")
        if not exe:
            raise ProviderError("claude CLI not found")
        cmd = [
            exe,
            "-p",
            "--tools",
            "",
            "--strict-mcp-config",
            # #192 L2: load none of the user/project/local setting sources (an empty list),
            # so no hooks or permissions from them. A CLI too old for this flag exits with
            # an error (ProviderError) instead of silently loading them.
            "--setting-sources",
            "",
            "--output-format",
            "text",
            "--system-prompt",
            system,
        ]
        if self.model:
            cmd += ["--model", self.model]
        try:
            # #192 L2: an empty temporary cwd (no project CLAUDE.md, .claude/ settings or
            # project auto-memory) and an allow-listed environment (see CLAUDE_CLI_ENV).
            with tempfile.TemporaryDirectory(prefix="musicascript-claude-") as cwd:
                r = subprocess.run(
                    cmd,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    check=False,
                    cwd=cwd,
                    env=claude_cli_env(),
                )
        except subprocess.TimeoutExpired as e:
            raise ProviderError(f"claude CLI timed out after {self.timeout}s") from e
        if r.returncode != 0:
            msg = (r.stderr.strip() or r.stdout.strip())[:300]
            raise ProviderError(f"claude CLI failed ({r.returncode}): {msg}")
        if r.stdout.lstrip().startswith("API Error:"):
            raise ProviderError(f"claude CLI: {r.stdout.strip()[:300]}")
        return r.stdout


def _post_json(url: str, headers: dict[str, str], body: dict[str, object], timeout: int) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers={"content-type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https URLs)
            return json.loads(resp.read())
    except Exception as e:  # noqa: BLE001
        raise ProviderError(f"HTTP provider error: {type(e).__name__}") from None


@dataclass
class AnthropicProvider:
    model: str = "claude-sonnet-5-5"
    max_tokens: int = 4000
    timeout: int = DEFAULT_TIMEOUT_S
    name: str = "anthropic"
    is_ai: bool = True

    @staticmethod
    def available() -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    def complete(self, system: str, prompt: str) -> str:
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise ProviderError("ANTHROPIC_API_KEY not set")
        d = _post_json(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": key, "anthropic-version": "2023-06-01"},
            {
                "model": self.model,
                "max_tokens": self.max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": prompt}],
            },
            self.timeout,
        )
        return "".join(b.get("text", "") for b in d.get("content", []))


@dataclass
class OpenAIProvider:
    model: str = "gpt-4.1"
    timeout: int = DEFAULT_TIMEOUT_S
    name: str = "openai"
    is_ai: bool = True

    @staticmethod
    def available() -> bool:
        return bool(os.environ.get("OPENAI_API_KEY"))

    def complete(self, system: str, prompt: str) -> str:
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("OPENAI_API_KEY not set")
        d = _post_json(
            "https://api.openai.com/v1/chat/completions",
            {"authorization": f"Bearer {key}"},
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
            },
            self.timeout,
        )
        return str(d["choices"][0]["message"]["content"])


@dataclass
class RuleBasedProvider:
    """Deterministic, non-AI fallback used for offline runs and tests.

    It does NOT understand the prompt beyond a few keywords; results are labelled
    `is_ai = False` everywhere so they are never reported as AI composition.
    """

    name: str = "rule-based"
    is_ai: bool = False

    def complete(self, system: str, prompt: str) -> str:
        p = prompt.lower()
        if "fix" in p and "diagnostic" in p:
            # cannot repair arbitrary code; return the safe template
            pass
        waltz = "waltz" in p or "ワルツ" in p or "3/4" in p
        noise = any(k in p for k in ("granular", "グラニュラー", "noise", "texture"))
        tempo = 132 if waltz else 72
        meter = "meter 3/4\n  " if waltz else ""
        body = (
            "part tex on grain -> space {\n    at 0s: tone 12s at 330hz\n"
            "    gain: curve(0s: -60dB, 4s: -18dB, 12s: -60dB)\n"
            "    pan: curve(0s: -0.8, 12s: 0.8)\n  }"
            if noise
            else "part a on bell -> space {\n    at 0b: motif vel 0.7\n"
            "    at 6b: transpose(motif, 5st) vel 0.6\n    at 12b: retrograde(motif) vel 0.5\n  }"
        )
        return (
            "```musicascript\n"
            f'piece "Rule-based sketch" {{\n  meta {{ seed: 1, generator: "rule-based" }}\n'
            f"  tempo {tempo}\n  {meter}tuning edo(12, a4: 440hz)\n"
            "  let motif = seq [D4:1b, F4:1b, A4:1b, G4:2b, rest:1b]\n"
            "  instrument bell = synth.additive(partials: [1, 0.4, 0.2], decay: 2s, release: 800ms)\n"
            '  instrument grain = synth.granular(source: "sine", grain: 80ms, density: 60, jitter: 0.5)\n'
            "  bus space = fx.reverb(size: 0.75, mix: 0.3)\n"
            f"  {body}\n}}\n```"
        )


# Providers billed per call to an API key, with the variable holding the key. `auto` never
# picks one (#243): they run only when named explicitly (`musica compose --provider
# anthropic`), the CLI's counterpart of `musica serve --allow-provider anthropic`.
PAID_PROVIDERS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}


def auto_skip_notice() -> str | None:
    """The one line `auto` prints on stderr when it leaves a configured API key unused."""
    skipped = [n for n, var in PAID_PROVIDERS.items() if os.environ.get(var)]
    if not skipped:
        return None
    keys = " and ".join(PAID_PROVIDERS[n] for n in skipped)
    verb = "is" if len(skipped) == 1 else "are"
    opt_in = " or ".join(f"--provider {n}" for n in skipped)
    return (
        f"musica: {keys} {verb} set, but provider 'auto' never uses a paid API; "
        f"to use it, pass {opt_in}"
    )


def get_provider(name: str = "auto") -> Provider:
    """`auto` resolves only to providers with no per-call bill: `claude-code` (the user's own
    Claude plan) when the `claude` CLI is on PATH, else the non-AI `rule-based`. The paid API
    providers in PAID_PROVIDERS are returned only when named explicitly."""
    if name == "auto":
        if (note := auto_skip_notice()) is not None:
            print(note, file=sys.stderr)
        if ClaudeCodeProvider.available():
            return ClaudeCodeProvider()
        return RuleBasedProvider()
    if name == "scripted-fake":
        from .fake import ScriptedRoleProvider  # deterministic, non-AI; for dry runs/tests

        return ScriptedRoleProvider()
    table: dict[str, type] = {
        "claude-code": ClaudeCodeProvider,
        "anthropic": AnthropicProvider,
        "openai": OpenAIProvider,
        "rule-based": RuleBasedProvider,
    }
    if name not in table:
        raise ProviderError(
            f"unknown provider {name!r}; choose from {', '.join(table)}, scripted-fake"
        )
    return table[name]()
