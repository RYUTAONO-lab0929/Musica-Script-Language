"""Job bodies. Each runs in its own child process so it can be cancelled or timed out by
killing that process; nothing here parses request data beyond the validated payload.

A job writes its files into its own directory and finishes by writing `result.json`
(or `error.json`). File names inside a job directory are fixed by this module.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

RESULT = "result.json"
ERROR = "error.json"


def _write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=float, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def run(kind: str, job_dir: str, payload: dict[str, Any]) -> None:
    """Child-process entry point."""
    if hasattr(os, "setsid"):
        os.setsid()  # own process group: cancelling also stops a provider's subprocess
    out = Path(job_dir)
    try:
        result = _render(out, payload) if kind == "render" else _compose(out, payload)
    except Exception as e:  # reported to the client as a failed job
        from musicascript.lang.diagnostics import MusicaError

        err: dict[str, Any] = {"type": type(e).__name__, "message": str(e)[:2000]}
        if isinstance(e, MusicaError):
            err["diagnostics"] = [d.to_dict() for d in e.diagnostics]
        _write(out / ERROR, err)
        return
    _write(out / RESULT, result)


def _render(out: Path, payload: dict[str, Any]) -> dict[str, Any]:
    from musicascript.analysis import analyze
    from musicascript.assets import load_asset
    from musicascript.ir import load_ir
    from musicascript.lang.compiler import compile_source
    from musicascript.runtime.standalone.renderer import export, render

    warnings: list[dict[str, object]] = []
    if payload.get("source") is not None:
        source = payload["source"]
        (out / "piece.msc").write_text(source, encoding="utf-8")
        ir, diags = compile_source(source)
        warnings = [d.to_dict() for d in diags]
    else:
        ir = load_ir(payload["ir_json"])
    (out / "piece.ir.json").write_text(ir.to_json(), encoding="utf-8")
    res = render(ir, sr=int(payload["sample_rate"]), load_asset=load_asset)
    export(res, out / "mix.wav", out / "stems")
    return {"render": res.report, "analysis": analyze(res.mix, res.sr), "warnings": warnings}


def _compose(out: Path, payload: dict[str, Any]) -> dict[str, Any]:
    from musicascript.agent.loop import compose

    return compose(
        payload["prompt"],
        out,
        provider=payload["provider"],
        max_iters=int(payload["max_iters"]),
        sr=int(payload["sample_rate"]),
    )
