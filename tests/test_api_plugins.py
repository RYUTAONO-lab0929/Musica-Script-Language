"""Plugin IR through the HTTP API (#48): render jobs with `plugin.*` devices go to the plugin
runtime in its confined worker process. Fake plugin hosts only; no real plugin is loaded."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_api import _make_client, _wait, _wav_from
from test_plugin_hardening import Q
from test_plugin_runtime import _ir, registry  # noqa: F401  (fixture re-export)

from musicascript.ir.models import NoteEvent

TESTS = (str(Path(__file__).parent),)


def _render(reg: dict[str, str], tmp_path: Path, ref: str, **body: Any) -> dict[str, Any]:
    ir = body.pop("ir", None) or _ir(reg["id"])
    with _make_client(tmp_path, plugin_host_ref=ref, plugin_host_paths=TESTS) as c:
        payload = {"ir": json.loads(ir.to_json()), "sample_rate": 22050, **body}
        r = c.post("/render", json=payload)
        assert r.status_code == 202, r.text
        job = _wait(c, r.json()["id"])
        if job["status"] == "completed":
            x, sr = _wav_from(c, job["files"]["mix"])
            assert sr == 22050 and x.shape[1] == 2
    return job


def test_plugin_ir_renders_through_a_fake_host(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    job = _render(registry, tmp_path, "_plugin_fakes:FakeBackend")
    assert job["status"] == "completed", job["error"]
    rep = job["result"]["render"]
    assert rep["engine"].startswith("musicascript-plugin/")
    assert [(p["device"], p["role"], p["backend"]) for p in rep["plugins"]] == [
        ("keys", "instrument", "fake"),
        ("amp", "effect", "fake"),
    ]
    assert rep["fallbacks"] == [] and rep["midi_used"] is True
    assert rep["plugin_isolation"].startswith("worker process")  # never in-process
    assert "warnings" not in rep  # a lone microtonal note needs no extra MIDI channel


def test_unavailable_plugin_fails_the_job_by_default(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    job = _render(registry, tmp_path, "_plugin_fakes:UnavailableBackend")
    assert job["status"] == "failed"
    assert job["error"]["type"] == "RenderError"
    assert "plugin instrument 'keys' unavailable" in job["error"]["message"]


def test_missing_host_library_fails_safe(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    job = _render(registry, tmp_path, "no_such_plugin_host_module:Backend")
    assert job["status"] == "failed"
    assert "plugin host backend not installed" in job["error"]["message"]


def test_fallback_is_reported_in_result_and_warnings(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    job = _render(
        registry, tmp_path, "_plugin_fakes:UnavailableBackend", plugin_fallback="standalone"
    )
    assert job["status"] == "completed", job["error"]
    rep = job["result"]["render"]
    assert [(f["device"], f["substitute"]) for f in rep["fallbacks"]] == [
        ("keys", "synth.sine"),
        ("amp", "bypass"),
    ]
    warnings = rep["warnings"]
    assert warnings[0].startswith("plugin instrument 'keys' unavailable, replaced by synth.sine")
    assert warnings[1].startswith("plugin effect 'amp' unavailable, bypassed")
    assert all("(fallback)" in w for w in warnings)
    # also as diagnostics in the job's top-level warnings, like every renderer warning (#147)
    top = [w for w in job["result"]["warnings"] if w["code"] == "render"]
    assert [w["message"] for w in top] == warnings


def test_mpe_requirement_reaches_the_job_warnings(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    events = [NoteEvent(start=0.0, dur=0.8, freq=f, velocity=1.0) for f in (440.0, Q)]
    job = _render(
        registry, tmp_path, "_plugin_fakes:FakeBackend", ir=_ir(registry["id"], events=events)
    )
    assert job["status"] == "completed", job["error"]
    rep = job["result"]["render"]
    inst = rep["plugins"][0]
    assert inst["overlapping_bent_notes"] == 1
    assert inst["requires"] == "multitimbral or MPE-capable instrument"
    (w,) = rep["warnings"]
    assert "1 overlapping microtonal note(s)" in w and "MPE-capable" in w
    assert [d["message"] for d in job["result"]["warnings"] if d["code"] == "render"] == [w]


def test_plugin_fallback_value_is_validated(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    with _make_client(tmp_path) as c:
        ir = json.loads(_ir(registry["id"]).to_json())
        r = c.post("/render", json={"ir": ir, "plugin_fallback": "unconfined"})
        assert r.status_code == 422


@pytest.mark.parametrize("field", ["plugin_host_ref", "plugin_host", "backend_ref"])
def test_a_request_cannot_choose_the_plugin_host(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
    field: str,
) -> None:
    with _make_client(tmp_path) as c:
        ir = json.loads(_ir(registry["id"]).to_json())
        r = c.post("/render", json={"ir": ir, field: "_plugin_fakes:FakeBackend"})
        assert r.status_code == 422
