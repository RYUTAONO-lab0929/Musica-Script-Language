"""#188: IR that never went through the compiler cannot make a render exhaust memory.

Two layers: the IR model enforces the compiler's limits (MAX_DURATION_S, MAX_EVENTS) on every
document, and every render checks an audio-buffer byte budget, computed from the IR alone,
before it allocates anything. Each way in is covered: the model, `load_ir`, the standalone and
plugin renderers, `POST /render {ir}` and the CLI. No test here allocates a large buffer: the
over-budget cases run with numpy's allocators patched to fail.
"""

from __future__ import annotations

import json
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from musicascript.api import Settings, create_app
from musicascript.cli import main
from musicascript.ir import MusicIR, load_ir, music_ir_schema
from musicascript.ir import models as IR
from musicascript.lang import compiler
from musicascript.lang.compiler import compile_source
from musicascript.runtime.plugin import render as plugin_render
from musicascript.runtime.standalone.renderer import (
    DEFAULT_MAX_RENDER_BYTES,
    RenderError,
    estimate_render_bytes,
    render,
)

ROOT = Path(__file__).resolve().parent.parent
FINAL = {"completed", "failed", "cancelled", "timed_out", "interrupted", "expired"}

SRC = """piece "budget" {
  instrument inst = synth.sine()
  bus hall = fx.reverb(size: 0.3, mix: 0.2)
  part melody on inst -> hall { at 0s: tone 0.2s at 440hz }
}
"""


def _ir() -> dict[str, Any]:
    ir, _ = compile_source(SRC)
    data: dict[str, Any] = ir.model_dump(mode="json")
    return data


def _huge() -> dict[str, Any]:
    """Valid under the model limits, far over any sane budget: 1200 s x 16 ch x 32 tracks
    (about 975 GiB of float64 buffers at 96 kHz)."""
    data = _ir()
    data["duration"] = IR.MAX_DURATION_S
    data["channels"] = 16
    track = data["tracks"][0]
    data["tracks"] = [{**track, "id": f"t{i}"} for i in range(32)]
    return data


@pytest.fixture
def no_alloc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every numpy buffer allocation the renderers use fail loudly."""

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("the budget check must run before any allocation")

    for name in ("zeros", "zeros_like", "ones", "empty", "empty_like", "full", "arange"):
        monkeypatch.setattr(np, name, boom)


# ---------------------------------------------------------------- model limits
def test_compiler_uses_the_ir_limits() -> None:
    assert compiler.MAX_DURATION_S == IR.MAX_DURATION_S == 1200.0
    assert compiler.MAX_EVENTS == IR.MAX_EVENTS == 50_000


def test_schema_maximum_is_the_duration_limit() -> None:
    assert music_ir_schema()["properties"]["duration"]["maximum"] == IR.MAX_DURATION_S


@pytest.mark.parametrize("duration", [IR.MAX_DURATION_S + 0.001, 3600.0])
def test_model_rejects_duration_over_limit(duration: float) -> None:
    data = _ir()
    data["duration"] = duration
    with pytest.raises(ValidationError, match="less than or equal to 1200"):
        MusicIR.model_validate(data)
    with pytest.raises(ValueError):
        load_ir(json.dumps(data))


def test_model_accepts_duration_at_limit() -> None:
    data = _ir()
    data["duration"] = IR.MAX_DURATION_S
    assert MusicIR.model_validate(data).duration == IR.MAX_DURATION_S


def test_model_rejects_too_many_events_over_all_tracks() -> None:
    data = _ir()
    ev = data["tracks"][0]["events"][0]
    half = IR.MAX_EVENTS // 2 + 1  # each track alone is under the limit, together over it
    track = data["tracks"][0]
    data["tracks"] = [{**track, "id": f"t{i}", "events": [ev] * half} for i in range(2)]
    with pytest.raises(ValidationError, match=f"too many events \\({2 * half} > 50000\\)"):
        MusicIR.model_validate(data)
    data["tracks"][1]["events"] = [ev] * (IR.MAX_EVENTS - half)
    assert sum(len(t.events) for t in MusicIR.model_validate(data).tracks) == IR.MAX_EVENTS


def test_every_committed_ir_still_loads() -> None:
    files = [
        p
        for pattern in ("demos/*/ir.json", "tests/fixtures/**/*.json", "examples/**/*.json")
        for p in ROOT.glob(pattern)
    ]
    loaded = 0
    for p in files:
        text = p.read_text(encoding="utf-8")
        if '"schema_version"' in text and '"tracks"' in text:
            load_ir(text)
            loaded += 1
    assert loaded >= 13  # every demo at least


# ---------------------------------------------------------------- byte budget
def test_estimate_formula() -> None:
    ir = MusicIR.model_validate(_ir())
    n = int(np.ceil(ir.duration * 48000))
    t, b, c = len(ir.tracks), len(ir.buses), ir.channels
    assert estimate_render_bytes(ir, 48000) == n * 8 * (c * (2 * t + 2 * b + 4) + 16)
    assert estimate_render_bytes(ir, 48000, stems=False) == n * 8 * (c * (t + 2 * b + 4) + 16)


def test_budget_rejects_huge_ir_without_allocating(no_alloc: None) -> None:
    ir = MusicIR.model_validate(_huge())
    assert estimate_render_bytes(ir, 96000) > 900 * 1024**3
    t0 = time.monotonic()
    with pytest.raises(RenderError, match=r"GiB of audio buffers .* the limit is 8\.0 GiB"):
        render(ir, sr=96000)
    with pytest.raises(RenderError, match="the limit is 8.0 GiB"):
        plugin_render(ir.model_copy(update={"duration": 600.0}), sr=96000)
    assert time.monotonic() - t0 < 1.0


def test_budget_boundary_is_exact() -> None:
    ir = MusicIR.model_validate(_ir())
    need = estimate_render_bytes(ir, 22050, stems=False)
    with pytest.raises(RenderError, match="the limit is"):
        render(ir, sr=22050, stems=False, max_bytes=need - 1)
    assert render(ir, sr=22050, stems=False, max_bytes=need).mix.shape[1] == 2


def test_demos_fit_well_within_the_default_budget() -> None:
    demos = sorted(ROOT.glob("demos/*/ir.json"))
    assert len(demos) >= 13
    for p in demos:
        ir = load_ir(p.read_text(encoding="utf-8"))
        assert estimate_render_bytes(ir, 48000, analysis=True) <= 0.6 * DEFAULT_MAX_RENDER_BYTES, p


def test_server_default_matches_the_renderer() -> None:
    assert Settings().max_render_bytes == DEFAULT_MAX_RENDER_BYTES


# ---------------------------------------------------------------- API
@pytest.fixture
def make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    clients: list[TestClient] = []

    def make(**overrides: Any) -> TestClient:
        settings = Settings(
            jobs_dir=tmp_path / "home" / "api" / "jobs",
            allowed_hosts=("testserver",),
            min_free_bytes=0,
            **overrides,
        )
        c = TestClient(create_app(settings))
        c.__enter__()
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)


def _wait(client: TestClient, job_id: str, timeout: float = 60.0) -> dict[str, Any]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        job: dict[str, Any] = client.get(f"/jobs/{job_id}").json()
        if job["status"] in FINAL:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in {timeout}s")


def test_api_rejects_over_long_ir(make_client: Any, tmp_path: Path) -> None:
    client = make_client()
    data = _ir()
    data["duration"] = 3600.0
    r = client.post("/render", json={"ir": data})
    assert r.status_code == 422, r.text
    assert "1200" in r.json()["detail"]
    assert client.get("/jobs").json()["total"] == 0


def test_api_job_over_budget_fails_cleanly(make_client: Any, tmp_path: Path) -> None:
    client = make_client()
    t0 = time.monotonic()
    r = client.post("/render", json={"ir": _huge(), "sample_rate": 96000})
    assert r.status_code == 202, r.text
    job = _wait(client, r.json()["id"])
    # a real allocation of ~975 GiB would be killed or swap for minutes; the check is instant
    assert time.monotonic() - t0 < 30
    assert job["status"] == "failed"
    assert job["error"]["type"] == "RenderError"
    assert "the limit is 8.0 GiB" in job["error"]["message"]
    assert not list(tmp_path.rglob("*.wav"))


def test_api_budget_is_a_server_setting(make_client: Any) -> None:
    client = make_client(max_render_bytes=1024)
    r = client.post("/render", json={"ir": _ir()})
    job = _wait(client, r.json()["id"])
    assert job["status"] == "failed"
    assert "the limit is 1024 bytes" in job["error"]["message"]
    # and never a request field
    r = client.post("/render", json={"ir": _ir(), "max_render_bytes": 2**50})
    assert r.status_code == 422


# ---------------------------------------------------------------- CLI
def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    p = tmp_path / "x.ir.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_cli_rejects_over_long_ir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = _ir()
    data["duration"] = 3600.0
    rc = main(["render", str(_write(tmp_path, data)), "-o", str(tmp_path / "mix.wav")])
    assert rc == 2
    assert "invalid Music IR" in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.wav"))


def test_cli_rejects_over_budget_ir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_alloc: None
) -> None:
    f = _write(tmp_path, _huge())
    rc = main(["render", str(f), "-o", str(tmp_path / "mix.wav"), "--sr", "96000"])
    assert rc == 2
    assert "render error: render would need about" in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.wav"))


def test_cli_budget_option(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = _write(tmp_path, _ir())
    out = tmp_path / "mix.wav"
    rc = main(["render", str(f), "-o", str(out), "--max-render-gib", "0.000001"])
    assert rc == 2
    assert "the limit is 1073 bytes" in capsys.readouterr().err
    assert main(["render", str(f), "-o", str(out), "--max-render-gib", "1"]) == 0
    assert out.exists()


@pytest.mark.parametrize("bad", ["0", "-1", "nan", "inf", "x"])
def test_cli_budget_option_must_be_positive(bad: str, tmp_path: Path) -> None:
    f = _write(tmp_path, _ir())
    with pytest.raises(SystemExit) as e:
        main(["render", str(f), "-o", str(tmp_path / "m.wav"), "--max-render-gib", bad])
    assert e.value.code == 2


# ---------------------------------------------------------------- analysis after the render
WIDE_SRC = """piece "wide" {
  channels 16
  instrument inst = synth.sine()
  part melody on inst { at 0s: tone 0.2s at 440hz }
}
"""


def _wide_ir(duration: float) -> MusicIR:
    """16 channels, 1 track, no buses: the case where analysis, not the render, dominates."""
    ir, _ = compile_source(WIDE_SRC)
    assert (ir.channels, len(ir.tracks), len(ir.buses)) == (16, 1, 0)
    return ir.model_copy(update={"duration": duration})


@pytest.mark.parametrize(
    ("n", "c"),
    [(44_100, 16), (44_100, 1), (300_000, 4), (300_000, 1)],  # below / above a true-peak block
)
def test_analysis_peak_bound_holds(n: int, c: int) -> None:
    from musicascript.analysis import analysis_peak_bytes, analyze
    from musicascript.analysis.evaluate import evaluate

    x = np.random.default_rng(0).standard_normal((n, c)) * 0.1
    for fn in (analyze, evaluate):
        tracemalloc.start()
        try:
            fn(x, 22050)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak <= analysis_peak_bytes(n, c), (fn.__name__, peak)


def test_estimate_with_analysis_covers_the_analysis() -> None:
    from musicascript.analysis import analysis_peak_bytes

    ir = _wide_ir(2.0)
    n = int(np.ceil(2.0 * 22050))
    plain = estimate_render_bytes(ir, 22050)
    with_analysis = estimate_render_bytes(ir, 22050, analysis=True)
    held = n * 8 * 16 * 2  # the mix and the one stem
    assert with_analysis == max(plain, held + analysis_peak_bytes(n, 16)) > plain


@pytest.mark.parametrize("duration", [2.0, 12.5])  # 12.5 s at 22.05 kHz exceeds one block
def test_worker_render_job_peak_stays_within_budget(tmp_path: Path, duration: float) -> None:
    """The whole render job (load, render, export, analysis) at exactly the estimated budget:
    it is accepted, and its traced peak does not exceed it."""
    from musicascript.api import worker

    ir = _wide_ir(duration)
    budget = estimate_render_bytes(ir, 22050, analysis=True)
    payload = {"ir_json": ir.to_json(), "sample_rate": 22050, "source": None}
    tracemalloc.start()
    try:
        result = worker._render(tmp_path, payload, None, budget)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result["analysis"]["channels"] == 16
    assert peak <= budget, (peak, budget)
    with pytest.raises(RenderError, match="with analysis"):
        worker._render(tmp_path, payload, None, budget - 1)


# ---------------------------------------------------------------- agent (compose / team)
def test_api_compose_job_obeys_the_server_budget(make_client: Any) -> None:
    client = make_client(max_render_bytes=1024)
    body = {"prompt": "a slow waltz", "max_iters": 1, "sample_rate": 22050}
    r = client.post("/compose", json=body)
    assert r.status_code == 202, r.text
    job = _wait(client, r.json()["id"])
    assert job["status"] == "completed", job
    res = job["result"]
    assert res["ok"] is False and "files" not in res
    errors = [h.get("render_error", "") for h in res["history"]]
    assert errors and all("the limit is 1024 bytes" in e for e in errors)


def test_compose_counts_the_kept_best_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The best version the loop keeps is subtracted from the next render's budget."""
    from musicascript.agent import loop

    budgets: list[int] = []
    real = loop.render

    def spy(ir: MusicIR, **kw: Any) -> Any:
        budgets.append(kw["max_bytes"])
        return real(ir, **kw)

    monkeypatch.setattr(loop, "render", spy)
    big = 2 * 1024**3
    stop = loop.StopPolicy(max_iterations=2, patience=5, target_deficit=None)
    loop.compose("a slow waltz", tmp_path, "rule-based", sr=22050, stop=stop, max_render_bytes=big)
    assert len(budgets) == 2
    assert budgets[0] == big > budgets[1]


def test_team_obeys_the_budget(tmp_path: Path) -> None:
    from musicascript.agent.team import compose_team

    r = compose_team("a slow waltz", tmp_path, sr=22050, asset_search=False, max_render_bytes=1024)
    assert r["ok"] is False
    assert not (tmp_path / "piece.wav").exists()
    assert "the limit is 1024 bytes" in json.dumps(r, default=str)
