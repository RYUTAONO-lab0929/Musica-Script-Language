# ADR-0003: LLM access through a provider abstraction, tools disabled

Date: 2026-12-08 · Status: accepted

## Decision
`musicascript.agent.providers.Provider` has one method, `complete(system, prompt) -> str`. Implementations: `claude-code` (the user's installed, logged-in Claude Code CLI in print mode with `--tools ""`), `anthropic` (`ANTHROPIC_API_KEY`), `openai` (`OPENAI_API_KEY`), and `rule-based` (deterministic, labelled `is_ai = False`, used offline/in CI and never reported as AI composition).

## Rationale
Vendor independence (§4I), no credential reuse or limit circumvention (uses only the user's own login/keys), and the LLM never gets tools: its only output is MusicaScript text that the deterministic compiler checks.

## Consequences
CI tests the loop with scripted/rule-based providers; real-LLM runs are local and recorded with evidence. Current blocker: the local `claude` CLI login was revoked (401) — user must run `claude` and `/login`.
