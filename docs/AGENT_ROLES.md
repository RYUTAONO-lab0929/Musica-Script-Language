# Multi-role composition agent (issue #26)

`musicascript.agent.team` splits AI composition into eight roles. Each role is a system
prompt (`agent/roles.py`) plus a pydantic output model; roles exchange JSON hand-offs only.
LLM output never bypasses the deterministic stages: every MusicaScript program is compiled,
validated by the theory engine, rendered by the standalone runtime and analysed in code.

```
historian ─▶ theorist ─▶ orchestrator ─▶ sound designer ─▶ performance designer
                                                                   │ plans (JSON)
                                                                   ▼
            ┌──────── compile ◀── composer (MusicaScript) ◀────────┘
            │  errors ─▶ back to composer
            ▼
   theory validate ─▶ render ─▶ analyze ─▶ arranger (MusicaScript) ─▶ same checks
                                                     ▲                     │
                                                     └── critic (JSON) ◀───┘
```

| Role | Structured input | Output model | Deterministic check on the hand-off |
|---|---|---|---|
| historian | request, knowledge-profile claims with sources (bibliographic data, `consulted`, per-citation `consulted_at_locator`, and `read_parts` for `partial` sources, #259), status, confidence, limitations | `HistorianBrief` | claim ids not in the input are removed (`rejected_claim_ids`) |
| theorist | historian brief, registered rulesets with scope | `TheoryPlan` | unknown ruleset → `generic.ranges`; scope mismatch at validation → fallback recorded |
| orchestrator | theory plan, instrument kinds, asset search results (id, name, score, measured-descriptor explanation; never paths) | `OrchestrationPlan` | asset ids not in the search results are removed |
| sound designer | orchestration, device catalogue from `lang.stdlib.DEVICES`, chosen asset metadata | `SoundDesign` | unknown kinds/params removed, out-of-range values and unsearched assets reported |
| performance designer | theory plan, orchestration, sound design | `PerformancePlan` | — |
| composer | all plans + language guide | `CodeNotes` + program | compile → theory → render → analyze; errors fed back |
| arranger | plans, current program, IR summary, theory report, audio metrics/problems, critique | `CodeNotes` + program | same as composer |
| critic | IR summary, theory report, audio metrics, audio problems | `Critique` | confidence is only `low`/`medium`; evidence keys not in the inputs are flagged |

## Caps and stop reasons

`Budget` (CLI flags in parentheses), with hard limits that cannot be exceeded:

| Cap | Default | Hard max |
|---|---|---|
| program versions (`--max-iters`) | 4 | 8 |
| LLM calls (`--max-calls`) | 12 | 30 |
| wall time (`--max-wall-s`) | 900 s | 3600 s |
| estimated tokens (`--max-est-tokens`) | 400 000 | — |
| estimated cost | off unless both per-Mtok prices are set | — |
| critic → arranger rounds (`--review-rounds`) | 1 | 3 |
| no-improvement patience (`--patience`) | 2 | — |
| minimum deficit improvement (`--min-improvement`) | 0.05 | — |

Each call is pre-checked against the caps, using the prompt estimate plus an assumed reply
of `assumed_output_tokens` (default 4000) for the token and cost caps; a single reply can
still overshoot that assumption, and the caps then stop the run before the next call. A
provider's own timeout is shortened to the remaining wall time. Compile, theory validation,
render and analysis time count towards the wall-time cap and are checked before the next
LLM call (the renderer has its own deadline). Tokens are an estimate (`ceil(chars / 4)`),
not a tokenizer count, and with the `claude-code` provider no per-call price exists, so
cost stays `null`. Replies are cut to 60 000 characters before parsing and in the report
(`raw_output_truncated`), and every list item in a hand-off has a length limit.

`stop_reason`: `critic_accepted`, `completed` (review rounds used up), `no_improvement`,
`max_llm_calls`, `max_iterations`, `max_wall_time`, `max_est_tokens`, `max_est_cost`,
`provider_error`.

`no_improvement` (issue #27, `agent/stopping.py`): every rendered version gets an
objective-check deficit (`analysis.evaluate.objective_deficit`, 0 when all audio sanity
checks pass; not a quality score). The critic → arranger rounds stop once `patience`
versions in a row lowered the best deficit by less than `min_improvement` while it was
still above 0. Each version records `objective_deficit` and `stop_decision`; the report
has `stopping`. The audio metrics shown to roles now include integrated loudness, max
momentary / short-term loudness, loudness range and structure boundaries (evaluation v2).
On any stop, the last version that rendered without audio problems (else the rendered
version with the lowest objective-check deficit, earliest on ties) is exported as `piece.msc` / `piece.ir.json` / `piece.wav` / `stems/`.

## Report

`report.json` holds the budget, usage, stop reason, and for every role call: `input` (the
structured data), `prompt`, a hash of the system prompt, `raw_output`, parsed `output`,
`parse_error`, `checks`, timing and token estimates. `versions[]` holds each program's
diagnostics, IR summary, theory report, render report and audio analysis. Every program is
kept under `versions/vN.msc`.

## Providers

Provider-agnostic (`agent/providers.py`). `scripted-fake` (`agent/fake.py`) is a
deterministic, non-AI provider for tests and dry runs; its reports say `ai_generated: false`.
It is the default of both `compose_team()` and `musica compose-team`: a real LLM is used
only when named explicitly. The `claude-code` provider runs the local `claude` CLI, which
reads the user's local CLI configuration; that configuration can influence replies.

```bash
uv run musica compose-team "..." -o out/team --provider claude-code \
  --profile composer.bach.fugue --max-calls 12
```

## Limits

- The critic sees measurements and rule reports, not the sound; its remarks are opinions
  constrained by those numbers, never a judgement of artistic quality.
- Structured roles are not retried on malformed JSON (to keep calls bounded); the failure is
  recorded and later roles receive `null` for that hand-off.
- Asset search uses only an already existing local registry; without one the agent records
  `consulted_material_search: false` (named apart from a knowledge source's `consulted`
  reading status, #255). With a search, rendering uses the registry loader
  (`musicascript.assets.load_asset`: registered ids inside allow-listed roots, read-only),
  restricted to the ids the search returned; any other id is a render error fed back to
  the code role.
