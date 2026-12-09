"""local_only (#48): render a short MusicaScript piece through installed plugins.

Plugins are found by `discover_plugins` in the standard macOS plugin folders (the ones
Ableton Live scans when no custom folder is set), registered in a temporary
MUSICASCRIPT_HOME with `system_plugins = true`, and rendered by the plugin runtime with the
default `SubprocessExecutor`: a fresh worker per plugin job, temporary HOME, allow-listed
environment and `sandbox-exec` write confinement. Nothing is copied into the sandbox
(no licence files); a plugin that needs state outside it fails or renders silence, and the
test reports exactly that.

Opt-in only: nothing is loaded unless MUSICASCRIPT_SMOKE_TARGETS names the plugins,
as comma-separated `name:format:role[:component]` items (a VST3 bundle holding several
plugins needs the component). Unset or empty: the test is skipped. There are no default
targets, so a plain `pytest -m local_only` never loads a third-party plugin. Each render's
stats (no paths) are appended as one JSON line to MUSICASCRIPT_SMOKE_EVIDENCE if set.

Run (the plugins named are loaded; only name plugins you mean to run):
    uv sync --extra au --extra plugins
    MUSICASCRIPT_SMOKE_TARGETS="CardinalSynth:vst3:instrument" \
        uv run pytest -m local_only -s tests/test_plugin_smoke_local.py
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
from musicascript.assets.discovery import discover_plugins, standard_plugin_roots
from musicascript.lang.compiler import compile_source
from musicascript.runtime.plugin import SubprocessExecutor, render

pytestmark = [
    pytest.mark.local_only,
    pytest.mark.skipif(sys.platform != "darwin", reason="plugin folders and AU are macOS only"),
]

SR = 48000
TARGETS_ENV = "MUSICASCRIPT_SMOKE_TARGETS"
ROLES = ("instrument", "effect")
HOST_MODULES = {"au": "AVFoundation", "vst3": "pedalboard"}
SILENCE_DBFS = -70.0


Target = tuple[str, str, str, str | None]


def parse_targets(raw: str | None) -> list[Target]:
    """`name:format:role[:component]` items; None/empty: no targets (nothing is loaded)."""
    out: list[Target] = []
    for item in (raw or "").split(","):
        if not item.strip():
            continue
        parts = [x.strip() for x in item.split(":")]
        if len(parts) not in (3, 4) or parts[1] not in HOST_MODULES or parts[2] not in ROLES:
            raise ValueError(f"{TARGETS_ENV}: expected name:au|vst3:instrument|effect[:component]")
        out.append((parts[0], parts[1], parts[2], parts[3] if len(parts) == 4 else None))
    return out


def _params() -> list[Any]:
    targets = parse_targets(os.environ.get(TARGETS_ENV))
    if not targets:
        skip = pytest.mark.skip(reason=f"opt-in: set {TARGETS_ENV} to the plugins to load")
        return [pytest.param(None, marks=skip, id="opt-in")]
    return [pytest.param(t, id=f"{t[0]}-{t[1]}") for t in targets]


@pytest.fixture(scope="module")
def installed(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    home = tmp_path_factory.mktemp("mshome")
    (home / "config.toml").write_text("system_plugins = true\n")
    mp = pytest.MonkeyPatch()
    mp.setenv("MUSICASCRIPT_HOME", str(home))
    roots = assets.load_roots()
    if not roots:
        pytest.skip("no standard plugin folder on this machine")
    with assets.connect() as con:
        assets.scan_all(roots, con)
    yield discover_plugins(standard_plugin_roots())
    mp.undo()


def _piece(entry: dict[str, Any], role: str, component: str | None) -> str:
    component = component or entry.get("component")
    args = f'component: "{component}"' if component else ""
    notes = "seq [C4:1b, E4:1b, G4:1b, C5:2b]"
    if role == "instrument":
        return f"""piece "plugin smoke" {{
  tempo 120
  length 3s
  instrument k = plugin.{entry["id"]}({args})
  part p on k {{
    at 0b: {notes} vel 0.8
  }}
}}"""
    return f"""piece "plugin smoke" {{
  tempo 120
  length 3s
  instrument k = synth.additive(partials: [1, 0.5, 0.33, 0.25], attack: 5ms, release: 200ms)
  bus b = plugin.{entry["id"]}({args})
  part p on k -> b {{
    at 0b: {notes} vel 0.8
  }}
}}"""


def _db(v: float) -> float | None:
    return round(20 * float(np.log10(v)), 2) if v > 0 else None


def _stats(x: np.ndarray) -> dict[str, Any]:
    mono = np.abs(x).max(axis=1)
    frame = 1024
    blocks = mono[: len(mono) // frame * frame].reshape(-1, frame).max(axis=1)
    loud = blocks > 10 ** (SILENCE_DBFS / 20)
    return {
        "duration_s": round(x.shape[0] / SR, 3),
        "channels": int(x.shape[1]),
        "finite": bool(np.all(np.isfinite(x))),
        "peak_dbfs": _db(float(np.max(np.abs(x)))),
        "rms_dbfs": _db(float(np.sqrt(np.mean(np.square(x))))),
        "non_silent_fraction": round(float(loud.mean()) if loud.size else 0.0, 3),
    }


def _evidence(record: dict[str, Any]) -> None:
    line = json.dumps(record, default=float, ensure_ascii=False)
    print("EVIDENCE plugin-smoke:", line)
    out = os.environ.get("MUSICASCRIPT_SMOKE_EVIDENCE")
    if out:
        with Path(out).open("a", encoding="utf-8") as f:
            f.write(line + "\n")


@pytest.mark.parametrize("target", _params())
def test_render_piece_through_installed_plugin(
    installed: list[dict[str, Any]], target: Target
) -> None:
    name, fmt, role, component = target
    pytest.importorskip(HOST_MODULES[fmt], reason=f"install the {fmt} host extra")
    want_type = {"instrument": {"aumu"}, "effect": {"aufx", "aumf"}}[role]
    matches = [
        p
        for p in installed
        if p["name"] == name and p["format"] == fmt and (fmt != "au" or p["type"] in want_type)
    ]
    if not matches:
        pytest.skip(f"{name} ({fmt}) is not installed")
    entry = matches[0]
    record: dict[str, Any] = {
        "plugin": name,
        "format": fmt,
        "vendor": entry["vendor"],
        "role": role,
    }
    ir, _ = compile_source(_piece(entry, role, component))
    ex = SubprocessExecutor()
    record["confinement"] = ex.isolation
    try:
        res = render(ir, sr=SR, executor=ex, stems=False)
    except Exception as e:  # report what happened, then fail: no workaround is attempted
        record.update(outcome="error", error=f"{type(e).__name__}: {e}"[:500])
        _evidence(record)
        raise
    plugins = [
        {k: v for k, v in p.items() if k not in ("asset_id", "device")}
        for p in res.report["plugins"]  # type: ignore[union-attr]
    ]
    stats = _stats(res.mix)
    record.update(
        outcome="rendered",
        stats=stats,
        plugin_report=plugins,
        fallbacks=res.report["fallbacks"],
        warnings=res.report.get("warnings", []),
        render_seconds=res.report["render_seconds"],
    )
    _evidence(record)
    assert res.report["fallbacks"] == []
    assert str(res.report["plugin_isolation"]).startswith("worker process; sandbox-exec")
    assert stats["finite"] and stats["peak_dbfs"] is not None
    assert stats["peak_dbfs"] <= -1.0 + 1e-6
    assert stats["rms_dbfs"] > SILENCE_DBFS, "plugin rendered silence (see EVIDENCE line)"
