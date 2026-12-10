"""Multi-role composition agent (issue #26) with the deterministic, non-AI scripted provider."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from musicascript.agent.context import knowledge_input
from musicascript.agent.fake import CANNED_PROGRAM, ScriptedRoleProvider, canned
from musicascript.agent.providers import ProviderError, get_provider
from musicascript.agent.roles import ROLE_NAMES, Critique, parse_output, role_of, role_spec
from musicascript.agent.team import Budget, compose_team, program_text
from musicascript.cli import main

SR = 22050
PIPELINE = [
    "historian",
    "theorist",
    "orchestrator",
    "sound_designer",
    "performance_designer",
    "composer",
    "arranger",
    "critic",
]


def _j(obj: object) -> str:
    return "```json\n" + json.dumps(obj) + "\n```"


def _code(src: str) -> str:
    return _j({"summary": "x", "changes": []}) + "\n```musicascript\n" + src + "```"


BROKEN = 'piece "x" { instrument s = synth.sine() part p on wrong { at 0s: seq [A4:1s] } }\n'


def _fake_search(query: str) -> dict[str, Any]:
    return {
        "terms": ["dark"],
        "unknown_terms": [],
        "results": [
            {
                "id": "a1b2c3d4e5f6a7b8",
                "name": "drone.wav",
                "score": 0.8,
                "matched": ["spectral_centroid_hz"],
                "explanation": "dark 0.80",
                "abs_path": "/Users/someone/secret/drone.wav",  # must never reach a role
            }
        ],
    }


def _run(tmp: Path, prov: ScriptedRoleProvider, **kw: Any) -> dict[str, Any]:
    kw.setdefault("asset_search", None)
    return compose_team("a short dark fugal sketch", tmp, provider=prov, sr=SR, **kw)


def _roles(rep: dict[str, Any]) -> list[str]:
    return [e["role"] for e in rep["roles"]]


def test_full_pipeline_handoffs_and_report(tmp_path: Path) -> None:
    prov = ScriptedRoleProvider()
    rep = _run(tmp_path, prov, profiles=["composer.bach.fugue"], asset_search=_fake_search)
    assert rep["ok"] and rep["stop_reason"] == "critic_accepted"
    assert _roles(rep) == PIPELINE
    assert rep["ai_generated"] is False and rep["provider"] == "scripted-fake"
    assert rep["usage"]["llm_calls"] == 8 == len(prov.calls)
    by = {e["role"]: e for e in rep["roles"]}
    for e in rep["roles"]:  # every role's input and output is stored
        assert e["input"] and e["raw_output"] and e["output"] is not None
        assert e["parse_error"] is None and e["est_tokens_in"] > 0
    # historian gets claims with sources and confidence
    claims = by["historian"]["input"]["knowledge"]["profiles"][0]["claims"]
    assert claims and all(c["sources"] and c["confidence"] for c in claims)
    assert all("title" in s for c in claims for s in c["sources"])
    # theorist sees the available rulesets; orchestrator sees asset metadata only
    assert "generic.ranges" in {r["name"] for r in by["theorist"]["input"]["rulesets"]}
    assets = by["orchestrator"]["input"]["asset_search"]
    assert assets["consulted_material_search"] and assets["results"][0]["id"] == "a1b2c3d4e5f6a7b8"
    # one meaning per key (#255): `consulted` is only the per-source reading status
    assert "consulted" not in assets
    assert all(
        s["consulted"] in {"full", "partial", "record-only", "unknown"}
        for c in claims
        for s in c["sources"]
    )
    assert all(isinstance(s["consulted_at_locator"], bool) for c in claims for s in c["sources"])
    assert "secret" not in json.dumps(rep)
    # composer receives every plan; arranger receives the compiled draft and its reports
    assert {"historian", "theory_plan", "orchestration", "sound_design", "performance"} <= set(
        by["composer"]["input"]
    )
    arr = by["arranger"]["input"]
    assert arr["current_program"].startswith("piece") and arr["theory_report"]["passed"]
    assert "rms_dbfs" in arr["audio_metrics"]
    # critic consumes theory report + audio metrics
    assert {"theory_report", "audio_metrics", "ir_summary"} <= set(by["critic"]["input"])
    # deterministic stage results per program version
    assert [v["role"] for v in rep["versions"]] == ["composer", "arranger"]
    assert all(v["compiled"] and v["theory_report"]["ruleset"] for v in rep["versions"])
    assert rep["final"]["midi_used"] is False and rep["final"]["version"] == 2
    on_disk = json.loads((tmp_path / "report.json").read_text())
    assert on_disk["roles"][0]["role"] == "historian"
    assert {"piece.wav", "piece.msc", "piece.ir.json", "report.json"} <= set(rep["files"])
    assert str(tmp_path) not in (tmp_path / "report.json").read_text()


def test_handoff_checks_reject_invented_items(tmp_path: Path) -> None:
    prov = ScriptedRoleProvider(
        {
            "historian": [
                _j(
                    {
                        "context": "c",
                        "claims_used": [
                            {"claim_id": "composer.bach.fugue#invertible-counterpoint"},
                            {"claim_id": "composer.bach#made-up-claim"},
                        ],
                    }
                )
            ],
            "theorist": [_j({"ruleset": "no.such.ruleset"})],
            "orchestrator": [_j({"parts": [], "asset_ids": ["a1b2c3d4e5f6a7b8", "ffffffffffff"]})],
            "sound_designer": [
                _j(
                    {
                        "instruments": [
                            {"name": "a", "kind": "synth.fm", "params": {"ratio": 2, "warp": 3}},
                            {"name": "b", "kind": "plugin.fantasy", "params": {}},
                            {"name": "c", "kind": "sampler", "params": {"asset": "deadbeef"}},
                        ],
                        "buses": [
                            {
                                "name": "r",
                                "effects": [
                                    {"name": "x", "kind": "fx.reverb", "params": {"mix": 3}}
                                ],
                            }
                        ],
                    }
                )
            ],
            "critic": [
                _j(
                    {
                        "observations": [{"aspect": "loudness", "evidence": ["rms_dbfs", "vibes"]}],
                        "verdict": "accept",
                        "confidence": "certain",
                    }
                )
            ],
        }
    )
    rep = _run(tmp_path, prov, profiles=["composer.bach.fugue"], asset_search=_fake_search)
    by = {e["role"]: e for e in rep["roles"]}
    h = by["historian"]
    assert h["checks"]["rejected_claim_ids"] == ["composer.bach#made-up-claim"]
    assert [c["claim_id"] for c in h["output"]["claims_used"]] == [
        "composer.bach.fugue#invertible-counterpoint"
    ]
    assert by["theorist"]["checks"]["fallback"] == "generic.ranges"
    assert by["orchestrator"]["checks"]["rejected_asset_ids"] == ["ffffffffffff"]
    sd = by["sound_designer"]
    assert [i["name"] for i in sd["output"]["instruments"]] == ["a"]
    assert sd["output"]["instruments"][0]["params"] == {"ratio": 2}
    probs = " ".join(sd["checks"]["problems"])
    assert "warp" in probs and "plugin.fantasy" in probs and "deadbeef" in probs
    assert "mix=3" in probs
    crit = by["critic"]
    assert crit["output"]["confidence"] == "medium"  # never certainty
    assert crit["checks"]["evidence_not_in_inputs"] == [{"aspect": "loudness", "evidence": "vibes"}]


def test_compile_errors_flow_back_for_revision(tmp_path: Path) -> None:
    prov = ScriptedRoleProvider({"composer": [_code(BROKEN)]})
    rep = _run(tmp_path, prov)
    assert rep["ok"]
    assert _roles(rep) == PIPELINE[:6] + ["composer"] + PIPELINE[6:]
    v1 = rep["versions"][0]
    assert v1["compiled"] is False and v1["diagnostics"][0]["code"] == "MS202"
    retry = [p for r, p in prov.calls if r == "composer"][1]
    assert "MS202" in retry and BROKEN.strip() in retry
    first = next(e for e in rep["roles"] if e["role"] == "composer")
    assert first["revision_needed"]["compile_diagnostics"]


def test_arranger_errors_also_flow_back(tmp_path: Path) -> None:
    prov = ScriptedRoleProvider({"arranger": [_code(BROKEN)]})
    rep = _run(tmp_path, prov)
    assert [v["role"] for v in rep["versions"]] == ["composer", "arranger", "arranger"]
    assert rep["ok"] and rep["final"]["version"] == 3


def test_critic_revision_round(tmp_path: Path) -> None:
    prov = ScriptedRoleProvider(
        {"critic": [_j({"verdict": "revise", "revision_requests": ["vary the dynamics"]})]}
    )
    rep = _run(tmp_path, prov, budget=Budget(review_rounds=1))
    assert _roles(rep) == PIPELINE + ["arranger"]
    assert rep["stop_reason"] == "completed"
    last = rep["roles"][-1]["input"]
    assert last["critique"]["revision_requests"] == ["vary the dynamics"]
    assert rep["final"]["version"] == 3


def test_cap_llm_calls(tmp_path: Path) -> None:
    prov = ScriptedRoleProvider()
    rep = _run(tmp_path, prov, budget=Budget(max_llm_calls=3))
    assert rep["stop_reason"] == "max_llm_calls"
    assert len(prov.calls) == 3 == rep["usage"]["llm_calls"]
    assert rep["final"] is None and rep["ok"] is False


def test_cap_iterations_keeps_last_rendered_version(tmp_path: Path) -> None:
    prov = ScriptedRoleProvider({"arranger": [_code(BROKEN)] * 5})
    rep = _run(tmp_path, prov, budget=Budget(max_iterations=3))
    assert rep["stop_reason"] == "max_iterations"
    assert rep["usage"]["program_versions"] == 3
    assert rep["final"]["version"] == 1  # the composer's draft is the last one that rendered
    assert (tmp_path / "piece.wav").exists()


def test_cap_tokens_and_cost(tmp_path: Path) -> None:
    rep = _run(tmp_path / "t", ScriptedRoleProvider(), budget=Budget(max_est_tokens=50))
    assert rep["stop_reason"] == "max_est_tokens" and rep["usage"]["llm_calls"] == 0
    rep = _run(
        tmp_path / "c",
        ScriptedRoleProvider(),
        budget=Budget(max_est_cost_usd=0.001, usd_per_mtok_in=3.0, usd_per_mtok_out=15.0),
    )
    assert rep["stop_reason"] == "max_est_cost"
    assert rep["usage"]["est_cost_usd"] <= 0.001


def test_cap_wall_time(tmp_path: Path) -> None:
    class Slow(ScriptedRoleProvider):
        def complete(self, system: str, prompt: str) -> str:
            time.sleep(1.05)
            return super().complete(system, prompt)

    rep = _run(tmp_path, Slow(), budget=Budget(max_wall_s=1.0))
    assert rep["stop_reason"] == "max_wall_time" and rep["usage"]["llm_calls"] == 1


def test_budget_hard_limits_are_clamped() -> None:
    b = Budget(max_iterations=99, max_llm_calls=999, max_wall_s=1e9, review_rounds=50).clamped()
    assert (b.max_iterations, b.max_llm_calls, b.max_wall_s, b.review_rounds) == (8, 30, 3600, 3)


def test_provider_error_stops_cleanly(tmp_path: Path) -> None:
    class Failing(ScriptedRoleProvider):
        def complete(self, system: str, prompt: str) -> str:
            if role_of(system) == "theorist":
                raise ProviderError("boom")
            return super().complete(system, prompt)

    rep = _run(tmp_path, Failing())
    assert rep["stop_reason"] == "provider_error" and rep["stop_detail"] == "boom"
    assert rep["roles"][-1]["error"] == "boom"


def test_unparseable_role_output_is_recorded(tmp_path: Path) -> None:
    rep = _run(tmp_path, ScriptedRoleProvider({"historian": ["no json here"]}))
    h = rep["roles"][0]
    assert h["output"] is None and "invalid JSON" in h["parse_error"]
    assert rep["roles"][1]["input"]["historian"] is None
    assert rep["ok"]


def test_role_specs_and_parsing() -> None:
    for r in ROLE_NAMES:
        spec = role_spec(r, "GUIDE")
        assert role_of(spec.system) == r
        assert ("GUIDE" in spec.system) == (r in ("composer", "arranger"))
        assert parse_output(r, canned(r))[1] is None
    c, err = parse_output("critic", 'Sure! {"verdict": "revise", "confidence": "high"}')
    assert err is None and isinstance(c, Critique) and c.confidence == "medium"
    assert parse_output("theorist", '{"tempo_bpm": -3}')[1] is not None
    assert program_text(canned("composer")) == CANNED_PROGRAM


def test_scripted_provider_by_name_is_non_ai() -> None:
    p = get_provider("scripted-fake")
    assert p.is_ai is False


def test_cli_compose_team(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "o"
    rc = main(["compose-team", "a sketch", "-o", str(out), "--no-assets", "--sample-rate", "22050"])
    assert rc == 0
    s = json.loads(capsys.readouterr().out)
    assert s["ok"] and s["ai_generated"] is False and s["usage"]["llm_calls"] == 8


def test_descriptive_fields_accept_long_text() -> None:
    # The real run (docs/evidence/26-multi-role-compose.md) lost an orchestration hand-off
    # because a 100-char limit on `pitch_register` was too tight for a descriptive field.
    long = "MIDI 60-88, preferred 57-81 (A3-A5). " * 4
    plan, err = parse_output(
        "orchestrator", _j({"parts": [{"name": "k", "pitch_register": long, "function": long}]})
    )
    assert err is None and plan is not None


@pytest.fixture
def tiny_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Temp MUSICASCRIPT_HOME with one generated 0.5 s WAV registered (no real libraries)."""
    import numpy as np
    import soundfile as sf

    from musicascript import assets

    home, root = tmp_path / "mshome", tmp_path / "lib"
    home.mkdir()
    root.mkdir()
    t = np.arange(SR // 2) / SR
    sf.write(str(root / "tone.wav"), 0.5 * np.sin(2 * np.pi * 440 * t), SR)
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "lib"\npath = "{root}"\n')
    monkeypatch.setenv(assets.config.ENV_HOME, str(home))
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
        (aid,) = [a["id"] for a in assets.list_assets(con, "audio")]
    return str(aid)


def _sampler_program(aid: str) -> str:
    return (
        'piece "s" { length 3s '
        f'instrument smp = sampler(asset: "{aid}", root: 440hz, release: 50ms) '
        "part p on smp { at 0s: seq [A4:500ms, E5:500ms, A3:500ms] } }\n"
    )


def test_sampler_asset_renders_on_first_version(tmp_path: Path, tiny_registry: str) -> None:
    aid = tiny_registry

    def search(query: str) -> dict[str, Any]:
        return {"terms": [], "results": [{"id": aid, "name": "tone.wav", "score": 1.0}]}

    prov = ScriptedRoleProvider(
        {
            "orchestrator": [_j({"parts": [{"name": "p"}], "asset_ids": [aid]})],
            "sound_designer": [
                _j({"instruments": [{"name": "smp", "kind": "sampler", "params": {"asset": aid}}]})
            ],
            "composer": [_code(_sampler_program(aid))],
        }
    )
    out = tmp_path / "out"
    rep = _run(out, prov, asset_search=search)
    v1 = rep["versions"][0]
    assert v1["role"] == "composer" and v1["render_error"] is None and v1["compiled"]
    assert v1["analysis"]["rms_dbfs"] > -40
    assert {"id": "smp", "kind": "sampler"} in v1["ir_summary"]["instruments"]
    assert rep["ok"] and rep["usage"]["program_versions"] == 2
    assert "lib/tone.wav" not in (out / "report.json").read_text()  # no paths in the report
    assert all(p.is_relative_to(out) for p in out.rglob("*"))


def test_unsearched_registered_asset_is_refused(tmp_path: Path, tiny_registry: str) -> None:
    def search(query: str) -> dict[str, Any]:
        return {"terms": [], "results": []}  # registered, but never shown to the roles

    prov = ScriptedRoleProvider({"composer": [_code(_sampler_program(tiny_registry))]})
    rep = _run(tmp_path / "out", prov, asset_search=search)
    v1 = rep["versions"][0]
    assert v1["compiled"] and "not among the searched assets" in v1["render_error"]
    assert rep["versions"][1]["render_error"] is None  # the error went back; v2 renders


def test_bounded_provider_shrinks_timeout_to_remaining_wall_time(tmp_path: Path) -> None:
    from musicascript.agent.providers import ClaudeCodeProvider
    from musicascript.agent.team import TeamRun

    prov = ClaudeCodeProvider(timeout=300)
    run = TeamRun("x", tmp_path, prov, Budget(max_wall_s=20), [], None, None, SR)
    bounded = run._bounded_provider()
    assert isinstance(bounded, ClaudeCodeProvider)
    assert 1 <= bounded.timeout <= 20 and prov.timeout == 300  # original untouched
    roomy = TeamRun("x", tmp_path, ClaudeCodeProvider(timeout=5), Budget(), [], None, None, SR)
    assert roomy._bounded_provider().timeout == 5


def test_reply_size_is_bounded(tmp_path: Path) -> None:
    from musicascript.agent.roles import MAX_REPLY_CHARS

    huge = "{" * (MAX_REPLY_CHARS * 2)
    t = time.monotonic()
    assert parse_output("historian", huge)[1] is not None
    assert time.monotonic() - t < 2.0
    rep = _run(tmp_path, ScriptedRoleProvider({"historian": [huge]}))
    h = rep["roles"][0]
    assert len(h["raw_output"]) == MAX_REPLY_CHARS and h["raw_output_truncated"] is True
    assert parse_output("critic", _j({"revision_requests": ["x" * 3000]}))[1] is not None


def test_assumed_output_counts_in_token_precheck(tmp_path: Path) -> None:
    # The first prompt alone fits; prompt + assumed reply does not.
    budget = Budget(max_est_tokens=3000, assumed_output_tokens=5000)
    rep = _run(tmp_path, ScriptedRoleProvider(), budget=budget)
    assert rep["stop_reason"] == "max_est_tokens" and rep["usage"]["llm_calls"] == 0


def test_compose_team_default_provider_is_not_a_real_llm(tmp_path: Path) -> None:
    rep = compose_team("x", tmp_path, asset_search=None, sr=SR)
    assert rep["provider"] == "scripted-fake" and rep["ai_generated"] is False


def test_partial_sources_carry_read_parts_and_per_citation_status() -> None:
    """#259: a `partial` source is never handed to the model without the parts read, and every
    citation says whether the text was read where it points."""
    k = knowledge_input(["culture.hindustani"])
    cites = {
        (c["claim_id"], s["id"]): s
        for p in k["profiles"]
        for c in p["claims"]
        for s in c["sources"]
    }
    partial = [s for s in cites.values() if s["consulted"] == "partial"]
    assert partial and all("read_parts" in s for s in partial)
    assert all("read_parts" not in s for s in cites.values() if s["consulted"] != "partial")
    clarke = cites[("culture.hindustani#tal-cycle", "SRC-CLARKE-2024")]
    assert clarke["read_parts"] == ["§1", "§2", "§4"] and clarke["consulted_at_locator"] is True
    # a mixed locator cannot be checked against the parts read
    mixed = cites[("culture.hindustani#common-tals", "SRC-CLARKE-2024")]
    assert mixed["locator"] == "§1.4, Figs 1.4.1-1.4.2" and mixed["consulted_at_locator"] is False
    # Midya records no parts, so it is record-only wherever it is cited
    midya = cites[("culture.hindustani#shruti-theory-vs-practice", "SRC-MIDYA-2015")]
    assert midya["read_parts"] == [] and midya["consulted_at_locator"] is False
    full = cites[("culture.hindustani#common-tals", "SRC-SRINIVASAMURTHY-2017")]
    assert full["consulted"] == "full" and full["consulted_at_locator"] is True
