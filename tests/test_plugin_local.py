"""local_only: render through a real AU instrument and a real AU effect on this Mac.

Plugins are discovered at run time from an allow-listed root (default: the macOS system
components folder, overridable with MUSICASCRIPT_TEST_AU_ROOT) in a temporary registry.
Nothing about the plugins found (names, parameters) is stored in the repository.
Override the choice with MUSICASCRIPT_TEST_AU_INSTRUMENT / MUSICASCRIPT_TEST_AU_EFFECT
(component names). Run: uv sync --extra au && uv run pytest -m local_only -s
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from musicascript import assets
from musicascript.ir.models import (
    Bus,
    ControlCurve,
    DeviceDef,
    MusicIR,
    NoteEvent,
    Provenance,
    TempoSegment,
    Track,
    Tuning,
)
from musicascript.runtime.plugin import PluginError, SubprocessExecutor, render
from musicascript.runtime.plugin.executor import Job
from musicascript.runtime.plugin.resolve import resolve_spec

pytestmark = [
    pytest.mark.local_only,
    pytest.mark.skipif(sys.platform != "darwin", reason="AU host is macOS only"),
]

SR = 48000
DEFAULT_ROOT = "/System/Library/Components"  # OS-standard location, present on every Mac


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x))))


@pytest.fixture(scope="module")
def au_registry(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    pytest.importorskip("AVFoundation", reason="install musicascript[au]")
    root = Path(os.environ.get("MUSICASCRIPT_TEST_AU_ROOT", DEFAULT_ROOT))
    if not root.is_dir():
        pytest.skip("no AU root on this machine")
    home = tmp_path_factory.mktemp("mshome")
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "au"\npath = "{root}"\n')
    mp = pytest.MonkeyPatch()
    mp.setenv("MUSICASCRIPT_HOME", str(home))
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
        found = assets.list_assets(con, "au")
    yield found
    mp.undo()


def _candidates(found: list[dict[str, Any]], types: set[str], env: str) -> list[tuple[str, str]]:
    want = os.environ.get(env)
    out = []
    for a in found:
        for c in a["meta"].get("components", []):
            name = c.get("name") or ""
            if c.get("type") not in types:
                continue
            short = name.split(": ", 1)[-1]
            if want and want not in (name, short):
                continue
            if not want and c.get("manufacturer") != "appl":  # bundled with macOS
                continue
            out.append((a["id"], short))
    return out


def _ir(inst: tuple[str, str], fx: tuple[str, str], fx_params: dict[str, float]) -> MusicIR:
    freqs = [261.6256, 329.6276, 391.9954, 440.0 * 2 ** (0.5 / 12)]  # last one microtonal
    notes = [NoteEvent(start=i * 0.5, dur=0.45, freq=f, velocity=0.8) for i, f in enumerate(freqs)]
    return MusicIR(
        title="plugin smoke",
        duration=3.0,
        tempo=[TempoSegment(start_beat=0, start_time=0, bpm=120, bpm_end=120)],
        tuning=Tuning(kind="edo", reference_hz=440, divisions=12),
        instruments=[DeviceDef(id="inst", kind=f"plugin.{inst[0]}", params={"component": inst[1]})],
        buses=[
            Bus(
                id="b",
                effects=[
                    DeviceDef(
                        id="fx", kind=f"plugin.{fx[0]}", params={"component": fx[1], **fx_params}
                    )
                ],
            )
        ],
        tracks=[Track(id="t", instrument="inst", bus="b", events=notes)],
        provenance=Provenance(compiler="test", source_sha256="0"),
    )


def _job(dev: tuple[str, str], role: str, **kw: Any) -> Job:
    spec = resolve_spec(dev[0], role, dev[1])
    base: dict[str, Any] = {"params": {}, "curves": [], "sr": SR, "n": SR}
    base.update(kw)
    return Job(spec, role, dev[1], **base)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def chosen(au_registry: list[dict[str, Any]]) -> dict[str, Any]:
    """First instrument that sounds, first effect with an audible writable parameter."""
    ex = SubprocessExecutor()
    tone = np.zeros((SR, 2))
    tone[: SR // 2] = 0.3 * np.sin(2 * np.pi * 330 * np.arange(SR // 2) / SR)[:, None]
    inst = None
    for c in _candidates(au_registry, {"aumu"}, "MUSICASCRIPT_TEST_AU_INSTRUMENT"):
        from musicascript.runtime.plugin.midi import NoteSpec

        try:
            r = ex.run(_job(c, "instrument", notes=[NoteSpec(0.0, 0.5, 440.0, 0.8)]), 60)
        except PluginError as e:
            print(f"skipped an instrument candidate: {e}")
            continue
        if r.audio is not None and _rms(r.audio) > 1e-4:
            inst = c
            break
    if inst is None:
        pytest.skip("no AU instrument produced sound")
    for c in _candidates(au_registry, {"aufx"}, "MUSICASCRIPT_TEST_AU_EFFECT"):
        try:
            infos = ex.run(_job(c, "effect", audio=tone, enumerate_only=True), 60).parameters
            dry = ex.run(_job(c, "effect", audio=tone), 60).audio
        except PluginError as e:
            print(f"skipped an effect candidate: {e}")
            continue
        assert dry is not None
        if _rms(dry) < 1e-4:
            continue
        for p in [p for p in infos if p.writable and p.max > p.min][:4]:
            lo = ex.run(_job(c, "effect", audio=tone, params={p.key: p.min}), 60).audio
            hi = ex.run(_job(c, "effect", audio=tone, params={p.key: p.max}), 60).audio
            assert lo is not None and hi is not None
            if _rms(lo - hi) > 1e-3:
                return {"inst": inst, "fx": c, "param": p, "lo": lo, "hi": hi, "tone": tone}
    pytest.skip("no AU effect with an audible parameter")


def test_render_real_instrument_and_effect(chosen: dict[str, Any]) -> None:
    p = chosen["param"]
    mid = p.min + 0.5 * (p.max - p.min)
    res = render(_ir(chosen["inst"], chosen["fx"], {p.key: mid}), sr=SR)
    x = res.mix
    peak_dbfs = 20 * np.log10(np.max(np.abs(x)))
    print(
        "EVIDENCE render:",
        json.dumps(
            {
                "frames": x.shape[0],
                "channels": x.shape[1],
                "finite": bool(np.all(np.isfinite(x))),
                "peak_dbfs": round(float(peak_dbfs), 2),
                "rms_dbfs": round(float(20 * np.log10(_rms(x))), 2),
                "pre_ceiling_peak_dbfs": res.report["pre_ceiling_peak_dbfs"],
                "render_seconds": res.report["render_seconds"],
                "plugins": [
                    {k: v for k, v in e.items() if k not in ("asset_id", "device")}
                    for e in res.report["plugins"]  # type: ignore[union-attr]
                ],
            },
            default=float,
        ),
    )
    assert np.all(np.isfinite(x))
    assert _rms(x) > 1e-4
    assert peak_dbfs <= -1.0 + 1e-6
    assert res.report["fallbacks"] == [] and res.report["midi_used"] is True
    assert str(res.report["plugin_isolation"]).startswith("worker process; sandbox-exec")
    # parameters come from the plugin and were stored in the local (temp) registry
    with assets.connect() as con:
        stored = assets.get_asset(con, chosen["fx"][0])["parameters"]  # type: ignore[index]
    assert any(s["key"] == p.key for s in stored)


def test_effect_param_automation(chosen: dict[str, Any]) -> None:
    """A min->max curve: start of output tracks the min render, end tracks the max render."""
    p = chosen["param"]
    curve = ControlCurve(target=p.key, points=[(0.0, p.min), (0.05, p.min), (0.45, p.max)])
    ex = SubprocessExecutor()
    res = ex.run(_job(chosen["fx"], "effect", audio=chosen["tone"], curves=[curve]), 60)
    y, lo, hi = res.audio, chosen["lo"], chosen["hi"]
    assert y is not None and res.automated == [p.key]
    a, b = slice(0, int(0.04 * SR)), slice(int(0.46 * SR), int(0.5 * SR))
    ev = {
        "start_vs_min": _rms(y[a] - lo[a]),
        "start_vs_max": _rms(y[a] - hi[a]),
        "end_vs_min": _rms(y[b] - lo[b]),
        "end_vs_max": _rms(y[b] - hi[b]),
    }
    print("EVIDENCE automation:", json.dumps({k: round(v, 6) for k, v in ev.items()}))
    assert np.all(np.isfinite(y))
    assert ev["start_vs_min"] < ev["start_vs_max"]
    assert ev["end_vs_max"] < ev["end_vs_min"]


def test_ceiling_applies_to_loud_plugin_output(chosen: dict[str, Any]) -> None:
    """Drive the chosen effect parameter to both ends; the mix never exceeds -1 dBFS."""
    p = chosen["param"]
    for v in (p.min, p.max):
        res = render(_ir(chosen["inst"], chosen["fx"], {p.key: v}), sr=SR, stems=False)
        x = res.mix
        peak = 20 * np.log10(np.max(np.abs(x))) if np.any(x) else -np.inf
        print(
            "EVIDENCE ceiling:",
            json.dumps(
                {
                    "param_at": "min" if v == p.min else "max",
                    "pre_ceiling_peak_dbfs": res.report["pre_ceiling_peak_dbfs"],
                    "safety_gain_db": res.report["safety_gain_db"],
                    "peak_dbfs": round(float(peak), 2),
                },
                default=float,
            ),
        )
        assert np.all(np.isfinite(x)) and peak <= -1.0 + 1e-6
