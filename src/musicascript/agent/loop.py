"""Compose -> Compile -> Validate -> Render -> Analyze -> Revise.

The LLM only writes MusicaScript text. Compilation, validation and rendering are
deterministic and bounded. Iterations are capped; the loop stops as soon as the program
compiles and the rendered audio passes the objective checks, or when revisions stop
improving the objective-check deficit (see `agent.stopping`).
"""

from __future__ import annotations

import json
import re
import time
from importlib.resources import files
from pathlib import Path
from typing import Any

from musicascript.analysis.evaluate import evaluate, objective_deficit
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.runtime.standalone.renderer import RenderError, export, render

from .providers import Provider, ProviderError, get_provider
from .stopping import TOKEN_ESTIMATE, StopPolicy, StopTracker, est_tokens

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
    stop: StopPolicy | None = None,
) -> dict[str, Any]:
    """Run the loop. `max_iters` caps provider calls (compile failures included); when `stop`
    is passed, `max_iters` is ignored and `stop.max_iterations` is the cap instead. After each
    rendered version the objective-check deficit is fed to a `StopTracker`; the loop stops
    when all checks pass, when `stop.patience` versions in a row improve the best deficit by
    less than `stop.min_improvement`, or at the iteration / wall-time cap. The version with
    the lowest deficit (earliest on ties) is exported."""
    prov = get_provider(provider) if isinstance(provider, str) else provider
    if stop is None:
        stop = StopPolicy(max_iterations=max_iters, patience=2)
    tracker = StopTracker(stop)
    max_iters = max(1, min(tracker.policy.max_iterations, MAX_ITERS_HARD))
    out_dir.mkdir(parents=True, exist_ok=True)
    system = SYSTEM + language_guide()
    history: list[dict[str, Any]] = []
    user = f"Compose a piece for this request:\n{prompt}\n"
    source = ""
    best: tuple[int, str, Any, Any, list[str]] | None = None
    stop_reason = "max_iterations"
    t_start = time.monotonic()
    tok_in = tok_out = 0

    def cost() -> float | None:
        return tracker.policy.est_cost(tok_in, tok_out)

    for it in range(1, max_iters + 1):
        over = tracker.budget_exceeded(time.monotonic() - t_start, cost())
        if over is not None:
            stop_reason = over
            break
        t0 = time.monotonic()
        step: dict[str, Any] = {"iteration": it}
        tok_in += est_tokens(system) + est_tokens(user)
        try:
            reply = prov.complete(system, user)
        except ProviderError as e:
            step["provider_error"] = str(e)
            history.append(step)
            stop_reason = "provider_error"
            break
        tok_out += est_tokens(reply)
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
        a = evaluate(res.mix, res.sr)
        problems = audio_checks(a, ir.duration)
        deficit = objective_deficit(a, ir.duration)
        decision = tracker.observe(deficit["deficit"], time.monotonic() - t_start, cost())
        if tracker.best_index == tracker.iterations - 1:
            best = (it, source, ir, res, problems)
        step.update(
            {
                "analysis": a,
                "audio_problems": problems,
                "objective_deficit": deficit,
                "stop_decision": decision.to_dict(),
                "seconds": round(time.monotonic() - t0, 2),
            }
        )
        history.append(step)
        if decision.stop:
            stop_reason = decision.reason
            break
        user = (
            f"Original request:\n{prompt}\n\nProgram:\n```musicascript\n{source}```\n"
            f"It compiled, but analysis of the rendered audio found: {problems}. "
            f"Measurements: {json.dumps(_measures(a), default=float)}. "
            "Revise and return the full program."
        )
    result: dict[str, Any] = {
        "ok": False,
        "provider": prov.name,
        "ai_generated": prov.is_ai,
        "iterations": len(history),
        "stop_reason": stop_reason,
        "stopping": tracker.report(),
        "usage": {
            "est_tokens_in": tok_in,
            "est_tokens_out": tok_out,
            "est_cost_usd": cost(),
            "wall_s": round(time.monotonic() - t_start, 2),
            "token_estimate_method": TOKEN_ESTIMATE,
        },
        "history": history,
    }
    if best is not None:
        b_it, b_source, b_ir, b_res, b_problems = best
        (out_dir / "piece.msc").write_text(b_source, encoding="utf-8")
        (out_dir / "piece.ir.json").write_text(b_ir.to_json(), encoding="utf-8")
        export(b_res, out_dir / "piece.wav", out_dir / "stems")
        result["ok"] = not b_problems
        result["final_iteration"] = b_it
        # The renderer's report of the exported version, in the same place as a render job's
        # (`result.render`), so its `warnings` (e.g. the Nyquist guard, #137) reach clients (#161).
        result["render"] = b_res.report
        result["files"] = sorted(
            str(p.relative_to(out_dir)) for p in out_dir.rglob("*") if p.is_file()
        )
    else:
        result["last_source"] = source
    (out_dir / "report.json").write_text(
        json.dumps(result, indent=2, default=float), encoding="utf-8"
    )
    return result
