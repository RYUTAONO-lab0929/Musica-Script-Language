"""Job bodies. Each runs in its own child process so it can be cancelled or timed out by
killing that process; nothing here parses request data beyond the validated payload.

A job writes its files into its own directory and finishes by writing `result.json`
(or `error.json`). File names inside a job directory are fixed by this module.
"""

from __future__ import annotations

import json
import math
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any

RESULT = "result.json"
ERROR = "error.json"


def _write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=float, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def _kill_group() -> None:
    try:
        os.killpg(0, signal.SIGKILL)  # this worker and e.g. a provider's `claude` process
    finally:
        os._exit(1)


def _watchdog(parent_pid: int, deadline: float) -> None:
    """Exit with the whole process group if the server died (we were re-parented) or the
    job overran its wall-clock limit, even if the server cannot enforce it any more."""
    while True:
        if os.getppid() != parent_pid or time.monotonic() > deadline:
            _kill_group()
        time.sleep(0.25)


def run(
    kind: str,
    job_dir: str,
    payload: dict[str, Any],
    parent_pid: int,
    timeout_s: float,
    plugin_host: dict[str, Any] | None = None,
    max_render_bytes: int | None = None,
) -> None:
    """Child-process entry point. `plugin_host` (tests use it for a fake plugin host) and
    `max_render_bytes` (#188; None = the renderer's default) come from the server
    settings, never from the request."""
    if hasattr(os, "setsid"):
        os.setsid()  # own process group: cancelling also stops a provider's subprocess
    # Backstop if the watchdog thread is starved: the kernel ends this process (SIG_DFL).
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(int(math.ceil(timeout_s)) + 30)
    deadline = time.monotonic() + timeout_s + 5
    threading.Thread(target=_watchdog, args=(parent_pid, deadline), daemon=True).start()
    out = Path(job_dir)
    try:
        if kind == "render":
            result = _render(out, payload, plugin_host, max_render_bytes)
        else:
            result = _compose(out, payload, max_render_bytes)
    except Exception as e:  # reported to the client as a failed job
        from musicascript.lang.diagnostics import MusicaError

        err: dict[str, Any] = {"type": type(e).__name__, "message": str(e)[:2000]}
        if isinstance(e, MusicaError):
            err["diagnostics"] = [d.to_dict() for d in e.diagnostics]
        _write(out / ERROR, err)
        return
    _write(out / RESULT, result)


def _render(
    out: Path,
    payload: dict[str, Any],
    plugin_host: dict[str, Any] | None = None,
    max_render_bytes: int | None = None,
) -> dict[str, Any]:
    from musicascript.analysis import analyze
    from musicascript.assets import load_asset
    from musicascript.ir import load_ir
    from musicascript.lang.compiler import compile_source
    from musicascript.runtime.plugin import SubprocessExecutor, uses_plugins
    from musicascript.runtime.plugin import render as plugin_render
    from musicascript.runtime.plugin.renderer import Fallback
    from musicascript.runtime.standalone.renderer import (
        DEFAULT_MAX_RENDER_BYTES,
        check_render_budget,
        export,
        render,
    )

    warnings: list[dict[str, object]] = []
    if payload.get("source") is not None:
        source = payload["source"]
        (out / "piece.msc").write_text(source, encoding="utf-8")
        ir, diags = compile_source(source)
        warnings = [d.to_dict() for d in diags]
    else:
        ir = load_ir(payload["ir_json"])
    (out / "piece.ir.json").write_text(ir.to_json(), encoding="utf-8")
    sr = int(payload["sample_rate"])
    max_bytes = DEFAULT_MAX_RENDER_BYTES if max_render_bytes is None else max_render_bytes
    # #188: the budget covers the whole job, also `analyze` of the mix below
    check_render_budget(ir, sr, True, max_bytes, analysis=True)
    if uses_plugins(ir):
        # Same path as `musica render`: every plugin job runs in a fresh worker process with
        # an allow-listed env, a temp HOME, sandbox-exec write confinement on macOS (refused,
        # never unconfined, if that does not work) and a per-plugin timeout (ADR-0005).
        host = plugin_host or {}
        executor = SubprocessExecutor(host.get("ref"), tuple(host.get("paths") or ()))
        fallback: Fallback = (
            "standalone" if payload.get("plugin_fallback") == "standalone" else "error"
        )
        res = plugin_render(
            ir,
            sr=sr,
            load_asset=load_asset,
            executor=executor,
            fallback=fallback,
            max_bytes=max_bytes,
        )
    else:
        res = render(ir, sr=sr, load_asset=load_asset, max_bytes=max_bytes)
    export(res, out / "mix.wav", out / "stems")
    res.stems.clear()  # written; frees them before the analysis
    warnings += render_warning_dicts(res.report)
    return {"render": res.report, "analysis": analyze(res.mix, res.sr), "warnings": warnings}


# Code of a renderer warning in a render job's top-level `warnings` (#147). Not an MS code: the
# compiler did not raise it, the renderer did (e.g. the Nyquist guard, #137).
RENDER_WARNING_CODE = "render"


def render_warning_dicts(report: dict[str, Any]) -> list[dict[str, object]]:
    """The renderer's `report["warnings"]` in the shape of the compiler's diagnostics, so a
    client reading a render job's top-level `warnings` sees both (#147). `result.render.warnings`
    keeps the plain strings (the Studio's JobPanel reads them there, #149)."""
    return [
        {
            "code": RENDER_WARNING_CODE,
            "severity": "warning",
            "message": str(w),
            "line": 0,
            "column": 0,
            "hint": None,
        }
        for w in report.get("warnings", [])
    ]


def _compose(
    out: Path, payload: dict[str, Any], max_render_bytes: int | None = None
) -> dict[str, Any]:
    from musicascript.agent.loop import compose

    dossier = None
    if payload.get("dossier"):
        # Default local store only; no corpora root and no user files are read for a job,
        # so the anti-copy check reports pieces without note data as not checked (#157).
        from musicascript.agent.dossier import load_dossier_context

        dossier = load_dossier_context(str(payload["dossier"]))
    return compose(
        payload["prompt"],
        out,
        provider=payload["provider"],
        max_iters=int(payload["max_iters"]),
        sr=int(payload["sample_rate"]),
        dossier=dossier,
        max_render_bytes=max_render_bytes,
    )
