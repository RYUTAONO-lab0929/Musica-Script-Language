"""Revise-loop stop criteria (issue #27). Fake providers only; no real LLM calls."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from musicascript.agent.fake import ScriptedRoleProvider
from musicascript.agent.loop import compose
from musicascript.agent.stopping import StopPolicy, StopTracker
from musicascript.agent.team import Budget, compose_team

SR = 22050


def _prog(vel: float) -> str:
    return (
        '```\npiece "x" { instrument s = synth.sine() part p on s { at 0s: seq [A4:1s] vel '
        f"{vel} }} }}\n```"
    )


class _Seq:
    """Test double: replies from a fixed list (last one repeated). Not an AI."""

    name = "scripted"
    is_ai = False

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls = 0

    def complete(self, system: str, prompt: str) -> str:
        self.calls += 1
        return self.replies[min(self.calls, len(self.replies)) - 1]


# ----------------------------------------------------------------------------- tracker
def test_tracker_target_patience_threshold_and_caps() -> None:
    t = StopTracker(StopPolicy(max_iterations=8, min_improvement=0.5, patience=2))
    assert t.observe(3.0).reason == "continue"
    assert t.observe(2.0).reason == "continue"  # improved by 1.0
    d = t.observe(1.8)  # improved by 0.2 < 0.5 -> stale 1
    assert d.reason == "continue" and d.improvement == pytest.approx(0.2)
    d = t.observe(2.5)  # worse -> stale 2
    assert d.stop and d.reason == "no_improvement" and d.best_deficit == 1.8
    assert t.report()["best_iteration"] == 3

    t = StopTracker(StopPolicy(max_iterations=3, patience=5))
    assert [t.observe(v).reason for v in (3.0, 2.0, 1.0)][-1] == "max_iterations"
    assert StopTracker(StopPolicy()).observe(0.0).reason == "target_reached"

    t = StopTracker(StopPolicy(max_iterations=8, max_wall_s=10.0, max_est_cost_usd=0.5))
    assert t.observe(3.0, elapsed_s=11.0).reason == "max_wall_time"
    assert t.observe(2.0, elapsed_s=1.0, est_cost_usd=0.6).reason == "max_est_cost"
    assert t.budget_exceeded(1.0, 0.1) is None


def test_tracker_is_deterministic_and_clamped() -> None:
    seq = [5.0, 4.0, 4.0, 3.99, 2.0, 2.0, 2.0]
    runs = []
    for _ in range(2):
        t = StopTracker(StopPolicy(max_iterations=99, min_improvement=0.1, patience=2))
        runs.append([t.observe(v).to_dict() for v in seq])
    assert runs[0] == runs[1]
    assert StopTracker(StopPolicy(max_iterations=99)).policy.max_iterations == 8
    p = StopPolicy(min_improvement=-1, patience=0, target_deficit=-3).clamped()
    assert (p.min_improvement, p.patience, p.target_deficit) == (0.0, 1, 0.0)


def test_no_improvement_not_counted_once_all_checks_pass() -> None:
    t = StopTracker(StopPolicy(max_iterations=8, patience=1, target_deficit=None))
    assert [t.observe(0.0).reason for _ in range(4)] == ["continue"] * 4


# --------------------------------------------------------------------------- compose loop
def test_compose_stops_on_no_improvement_and_exports_best(tmp_path: Path) -> None:
    prov = _Seq([_prog(0.003), _prog(0.001), _prog(0.001)])
    res = compose("x", tmp_path, provider=prov, max_iters=6, sr=SR)
    assert res["stop_reason"] == "no_improvement"
    assert prov.calls == 3 and res["iterations"] == 3
    assert res["ok"] is False and res["final_iteration"] == 1  # lowest deficit
    assert "vel 0.003" in (tmp_path / "piece.msc").read_text()
    decisions = res["stopping"]["decisions"]
    assert [d["reason"] for d in decisions] == ["continue", "continue", "no_improvement"]
    rep = json.loads((tmp_path / "report.json").read_text())
    assert rep["history"][0]["objective_deficit"]["deficit"] > 0
    assert rep["history"][0]["analysis"]["integrated_lufs"] is not None


def test_compose_improving_revisions_reach_target(tmp_path: Path) -> None:
    prov = _Seq([_prog(0.001), _prog(0.003), _prog(0.5)])
    res = compose("x", tmp_path, provider=prov, max_iters=6, sr=SR)
    assert res["stop_reason"] == "target_reached" and res["ok"]
    assert res["final_iteration"] == 3 and prov.calls == 3


def test_compose_iteration_cost_and_time_caps(tmp_path: Path) -> None:
    quiet = [_prog(0.001)]
    res = compose("x", tmp_path / "i", provider=_Seq(quiet), sr=SR, stop=StopPolicy(2, patience=5))
    assert res["stop_reason"] == "max_iterations" and res["iterations"] == 2

    prov = _Seq(quiet)
    pol = StopPolicy(
        max_iterations=5,
        patience=5,
        max_est_cost_usd=1e-9,
        usd_per_mtok_in=3.0,
        usd_per_mtok_out=15.0,
    )
    res = compose("x", tmp_path / "c", provider=prov, sr=SR, stop=pol)
    assert res["stop_reason"] == "max_est_cost" and prov.calls == 1
    assert res["usage"]["est_cost_usd"] > 1e-9

    prov = _Seq(quiet)
    res = compose("x", tmp_path / "w", provider=prov, sr=SR, stop=StopPolicy(max_wall_s=0.0))
    assert res["stop_reason"] == "max_wall_time" and prov.calls == 0 and not res["ok"]


# ----------------------------------------------------------------------------- team loop
def _j(obj: object) -> str:
    return "```json\n" + json.dumps(obj) + "\n```"


def _code(vel: float) -> str:
    src = (
        'piece "x" { instrument s = synth.sine() part p on s { at 0s: seq [A4:1s] vel '
        f"{vel} }} }}\n"
    )
    return _j({"summary": "x", "changes": []}) + "\n```musicascript\n" + src + "```"


def _team(tmp: Path, prov: ScriptedRoleProvider, **kw: Any) -> dict[str, Any]:
    return compose_team("x", tmp, provider=prov, sr=SR, asset_search=None, **kw)


def test_team_stops_review_rounds_without_improvement(tmp_path: Path) -> None:
    revise = _j({"verdict": "revise", "revision_requests": ["louder"]})
    prov = ScriptedRoleProvider(
        {"composer": [_code(0.001)], "arranger": [_code(0.001)] * 4, "critic": [revise] * 4}
    )
    rep = _team(tmp_path, prov, budget=Budget(review_rounds=3, patience=1))
    assert rep["stop_reason"] == "no_improvement"
    assert [e["role"] for e in rep["roles"]][-1] == "arranger"  # critic skipped
    assert rep["versions"][-1]["stop_decision"]["reason"] == "no_improvement"
    assert rep["stopping"]["decisions"][0]["deficit"] > 0


def test_team_review_rounds_continue_while_improving(tmp_path: Path) -> None:
    revise = _j({"verdict": "revise", "revision_requests": ["louder"]})
    prov = ScriptedRoleProvider(
        {
            "composer": [_code(0.001)],
            "arranger": [_code(0.002), _code(0.003), _code(0.5)],
            "critic": [revise, revise],
        }
    )
    rep = _team(tmp_path, prov, budget=Budget(review_rounds=2, patience=1))
    assert rep["stop_reason"] == "completed" and rep["ok"]
    deficits = [v["objective_deficit"]["deficit"] for v in rep["versions"]]
    assert deficits == sorted(deficits, reverse=True) and deficits[-1] == 0


def test_team_default_run_still_reaches_critic(tmp_path: Path) -> None:
    rep = _team(tmp_path, ScriptedRoleProvider())
    assert rep["stop_reason"] == "critic_accepted"
    assert rep["report_version"] == "0.2.0"
    assert rep["final"]["analysis"]["integrated_lufs"] is not None


def test_tracker_nan_and_equal_deficits_are_not_progress() -> None:
    t = StopTracker(StopPolicy(max_iterations=8, min_improvement=0.0, patience=2))
    assert t.observe(2.0).reason == "continue"
    assert t.observe(2.0).reason == "continue"  # equal: stale 1 even with threshold 0
    assert t.observe(2.0).reason == "no_improvement"
    t = StopTracker(StopPolicy(max_iterations=8, patience=1))
    t.observe(2.0)
    d = t.observe(float("nan"))
    assert d.reason == "no_improvement" and d.best_deficit == 2.0 and t.best_index == 0
    t = StopTracker(StopPolicy(max_iterations=8, patience=1))
    assert t.observe(float("nan")).reason == "no_improvement" and t.best is None


def test_team_no_improvement_exports_lowest_deficit_version(tmp_path: Path) -> None:
    revise = _j({"verdict": "revise", "revision_requests": ["louder"]})
    prov = ScriptedRoleProvider(
        {"composer": [_code(0.003)], "arranger": [_code(0.001)] * 3, "critic": [revise] * 3}
    )
    rep = _team(tmp_path, prov, budget=Budget(review_rounds=3, patience=1))
    assert rep["stop_reason"] == "no_improvement" and rep["ok"] is False
    deficits = [v["objective_deficit"]["deficit"] for v in rep["versions"]]
    assert deficits[0] < deficits[-1]
    assert rep["final"]["version"] == 1
    assert "vel 0.003" in (tmp_path / "piece.msc").read_text()


def _prog_alias(vel: float) -> str:
    """A4 plus a 20 kHz voice, which the Nyquist guard drops (and reports) at 22.05 kHz."""
    return (
        '```\npiece "x" { instrument s = synth.sine() part p on s { at 0s: seq [A4:1s] vel '
        f"{vel} at 0s: seq [20000hz:1s] }} }}\n```"
    )


ALIAS_WARNING = (
    "1 voice(s) of synth.sine at or above the Nyquist frequency (11025 Hz at 22050 Hz) were "
    "not synthesised (they would alias to a wrong pitch)"
)


def test_compose_result_carries_the_render_report_and_its_warnings(tmp_path: Path) -> None:
    """#161: the renderer's warnings were dropped; now `result.render` is the exported
    version's render report, where a render job keeps it."""
    res = compose("x", tmp_path, provider=_Seq([_prog_alias(0.5)]), max_iters=1, sr=SR)
    assert res["final_iteration"] == 1
    assert res["render"]["sample_rate"] == SR and res["render"]["engine"]
    assert res["render"]["warnings"] == [ALIAS_WARNING]
    rep = json.loads((tmp_path / "report.json").read_text())
    assert rep["render"]["warnings"] == [ALIAS_WARNING]


def test_compose_render_report_is_the_exported_versions(tmp_path: Path) -> None:
    """The report belongs to the version that was exported (lowest deficit), not the last."""
    prov = _Seq([_prog(0.003), _prog_alias(0.001)])  # the second one is quieter: worse
    res = compose("x", tmp_path, provider=prov, max_iters=2, sr=SR)
    assert res["iterations"] == 2 and res["final_iteration"] == 1
    assert res["history"][1]["audio_problems"]  # the aliasing version did render
    assert "warnings" not in res["render"]  # like a render job's report without warnings


def test_compose_without_a_rendered_version_has_no_render_report(tmp_path: Path) -> None:
    res = compose("x", tmp_path, provider=_Seq(["```\nnot a program\n```"]), max_iters=1, sr=SR)
    assert res["ok"] is False and "render" not in res
