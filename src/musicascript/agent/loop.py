"""Compose -> Compile -> Validate -> Render -> Analyze -> Revise.

The LLM only writes MusicaScript text. Compilation, validation and rendering are
deterministic and bounded. Iterations are capped; the loop stops as soon as the program
compiles and the rendered audio passes the objective checks.
"""

from __future__ import annotations

import json
import re
import time
from importlib.resources import files
from pathlib import Path
from typing import Any

from musicascript.analysis import analyze
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.runtime.standalone.renderer import RenderError, export, render

from .providers import Provider, ProviderError, get_provider

MAX_ITERS_HARD = 6

SYSTEM = (
    "You are the composer role of MusicaScript, an AI-native music programming language. "
    "Write ONE complete MusicaScript program in a ```musicascript fenced block and nothing "
    "else of substance. Create original music based on compositional principles; never "
    "reproduce existing works. Use only constructs from the language guide.\n\n"
)


def language_guide() -> str:
    return files("musicascript.agent").joinpath("language_guide.md").read_text(encoding="utf-8")


def extract_code(text: str) -> str:
    m = re.search(r"```(?:musicascript|msc)?\s*\n(.*?)```", text, re.S)
    code = m.group(1) if m else text
    start = code.find("piece ")
    return code[start:].strip() + "\n" if start >= 0 else code.strip() + "\n"


def audio_checks(a: dict[str, Any], expected_duration: float) -> list[str]:
    """Objective sanity checks on rendered audio. Not an artistic judgement."""
    problems = []
    if not a["finite"]:
        problems.append("audio contains NaN/Inf")
    if a["rms_dbfs"] is None or a["rms_dbfs"] < -50:
        problems.append(f"audio is nearly silent (RMS {a['rms_dbfs']} dBFS); raise gain/velocity")
    if a["silence_ratio"] > 0.6:
        problems.append(f"{a['silence_ratio']:.0%} of the piece is silent")
    if a["true_peak_dbfs"] is not None and a["true_peak_dbfs"] > -0.5:
        problems.append("true peak too close to 0 dBFS")
    if abs(a["duration_s"] - expected_duration) > 0.05:
        problems.append("rendered duration differs from IR duration")
    return problems


def _measures(a: dict[str, Any]) -> dict[str, Any]:
    return {k: a[k] for k in ("rms_dbfs", "silence_ratio", "true_peak_dbfs")}


def compose(
    prompt: str,
    out_dir: Path,
    provider: str | Provider = "auto",
    max_iters: int = 3,
    sr: int = 48000,
) -> dict[str, Any]:
    prov = get_provider(provider) if isinstance(provider, str) else provider
    max_iters = max(1, min(max_iters, MAX_ITERS_HARD))
    out_dir.mkdir(parents=True, exist_ok=True)
    system = SYSTEM + language_guide()
    history: list[dict[str, Any]] = []
    user = f"Compose a piece for this request:\n{prompt}\n"
    source = ""
    for it in range(1, max_iters + 1):
        t0 = time.monotonic()
        step: dict[str, Any] = {"iteration": it}
        try:
            reply = prov.complete(system, user)
        except ProviderError as e:
            step["provider_error"] = str(e)
            history.append(step)
            break
        source = extract_code(reply)
        (out_dir / f"iter{it}.msc").write_text(source, encoding="utf-8")
        try:
            ir, warnings = compile_source(source)
        except MusicaError as e:
            diags = [d.to_dict() for d in e.diagnostics]
            step["compile_errors"] = diags
            history.append(step)
            user = (
                f"Original request:\n{prompt}\n\nYour program:\n```musicascript\n{source}```\n"
                f"The compiler returned these diagnostics (JSON):\n{json.dumps(diags, indent=1)}\n"
                "Fix every error and return the full corrected program."
            )
            continue
        step["warnings"] = [w.to_dict() for w in warnings]
        try:
            res = render(ir, sr=sr)
        except RenderError as e:
            step["render_error"] = str(e)
            history.append(step)
            user = (
                f"Original request:\n{prompt}\n\nProgram:\n```musicascript\n{source}```\n"
                f"Rendering failed: {e}. Return a corrected full program."
            )
            continue
        a = analyze(res.mix, res.sr)
        problems = audio_checks(a, ir.duration)
        step.update(
            {"analysis": a, "audio_problems": problems, "seconds": round(time.monotonic() - t0, 2)}
        )
        history.append(step)
        if not problems or it == max_iters:
            (out_dir / "piece.msc").write_text(source, encoding="utf-8")
            (out_dir / "piece.ir.json").write_text(ir.to_json(), encoding="utf-8")
            export(res, out_dir / "piece.wav", out_dir / "stems")
            result = {
                "ok": not problems,
                "provider": prov.name,
                "ai_generated": prov.is_ai,
                "iterations": it,
                "history": history,
                "files": sorted(
                    str(p.relative_to(out_dir)) for p in out_dir.rglob("*") if p.is_file()
                ),
            }
            (out_dir / "report.json").write_text(
                json.dumps(result, indent=2, default=float), encoding="utf-8"
            )
            return result
        user = (
            f"Original request:\n{prompt}\n\nProgram:\n```musicascript\n{source}```\n"
            f"It compiled, but analysis of the rendered audio found: {problems}. "
            f"Measurements: {json.dumps(_measures(a), default=float)}. "
            "Revise and return the full program."
        )
    result = {
        "ok": False,
        "provider": prov.name,
        "ai_generated": prov.is_ai,
        "iterations": len(history),
        "history": history,
        "last_source": source,
    }
    (out_dir / "report.json").write_text(
        json.dumps(result, indent=2, default=float), encoding="utf-8"
    )
    return result
