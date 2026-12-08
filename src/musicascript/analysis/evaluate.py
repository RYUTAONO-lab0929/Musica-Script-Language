"""Evaluation v2: the measurements fed back to the composition agent.

`evaluate` = the v1 `analyze` measurements + BS.1770 loudness + structural self-similarity
(+ the optional timbral-similarity hook when a reference is given and an embedder is
registered). `objective_deficit` turns the objective sanity checks into one number used by
the revise-loop stop criteria. Both are measurements of rendered audio; neither is a
judgement of artistic quality.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from . import analyze
from .loudness import loudness
from .structure import structure
from .timbre import timbral_similarity
from .validate import AudioInputError, as_frames

EVAL_VERSION = "2"
DEFICIT_LABEL = (
    "objective-check deficit: 0 when every sanity check passes, larger = further from passing; "
    "NOT a quality score"
)

# Same thresholds as agent.loop.audio_checks (kept consistent by tests).
RMS_FLOOR_DBFS = -50.0
MAX_SILENCE_RATIO = 0.6
TRUE_PEAK_CEILING_DBFS = -0.5
DURATION_TOLERANCE_S = 0.05
_COMPONENT_CAP = 5.0
# `evaluate` includes the v1 `analyze`, whose memory grows with length (about 3.7 GB extra for
# 10 min of stereo at 48 kHz), so it refuses longer input until `analyze` is bounded.
MAX_EVAL_SECONDS = 600.0


def evaluate(
    x: Any,
    sr: int,
    *,
    with_structure: bool = True,
    reference: Any | None = None,
) -> dict[str, Any]:
    """Measurements of `x` (``(samples,)`` or ``(samples, channels)``).

    Raises `AudioInputError` for unusable shapes / sample rates and for input longer than
    `MAX_EVAL_SECONDS`. NaN/Inf input is reported
    (``finite: False``) instead of measured: the loudness and structure fields are then None.
    """
    a, sr = as_frames(x, sr, allow_nonfinite=True, max_seconds=MAX_EVAL_SECONDS)
    finite = bool(np.all(np.isfinite(a)))
    out: dict[str, Any] = {"eval_version": EVAL_VERSION}
    if finite and a.shape[0] > 0:
        out.update(analyze(a, sr))
    else:
        out.update(
            {
                "duration_s": a.shape[0] / sr,
                "channels": int(a.shape[1]),
                "sample_rate": sr,
                "finite": finite,
                "peak_dbfs": None,
                "true_peak_dbfs": None,
                "rms_dbfs": None,
                "silence_ratio": 1.0,
            }
        )
    out.update(
        {
            "integrated_lufs": None,
            "momentary_max_lufs": None,
            "short_term_max_lufs": None,
            "loudness_range_lu": None,
            "loudness": None,
            "structure": None,
        }
    )
    if not finite:
        out["errors"] = ["audio contains NaN/Inf; loudness and structure not measured"]
        return out
    if a.shape[0] == 0:
        out["errors"] = ["audio is empty"]
        return out
    ld = loudness(a, sr).to_dict()
    out["loudness"] = ld
    for k in ("integrated_lufs", "momentary_max_lufs", "short_term_max_lufs", "loudness_range_lu"):
        out[k] = ld[k]
    if with_structure:
        st = structure(a, sr)
        st.pop("ssm_downsampled", None)
        out["structure"] = st
        out["structure_boundaries_s"] = st["boundaries_s"]
    if reference is not None:
        out["timbre"] = timbral_similarity(a, reference, sr)
    return out


def objective_deficit(a: dict[str, Any], expected_duration: float | None = None) -> dict[str, Any]:
    """Distance of an `evaluate`/`analyze` result from passing the objective sanity checks.

    Each component is 0 when its check passes and grows with the size of the violation
    (capped at 5): non-finite audio counts 10. The timbral similarity is never used.
    """
    comp: dict[str, float] = {}
    if not a.get("finite", False):
        comp["nonfinite"] = 10.0
    rms = a.get("rms_dbfs")
    if rms is None:
        comp["too_quiet"] = _COMPONENT_CAP
    elif rms < RMS_FLOOR_DBFS:
        comp["too_quiet"] = min(_COMPONENT_CAP, max(0.01, (RMS_FLOOR_DBFS - rms) / 10.0))
    sil = float(a.get("silence_ratio", 1.0))
    if sil > MAX_SILENCE_RATIO:
        comp["silence"] = min(_COMPONENT_CAP, max(0.01, (sil - MAX_SILENCE_RATIO) * 5.0))
    tp = a.get("true_peak_dbfs")
    if tp is not None and tp > TRUE_PEAK_CEILING_DBFS:
        comp["true_peak"] = min(_COMPONENT_CAP, max(0.01, tp - TRUE_PEAK_CEILING_DBFS))
    if expected_duration is not None:
        err = abs(float(a.get("duration_s", 0.0)) - expected_duration)
        if err > DURATION_TOLERANCE_S:
            comp["duration"] = min(_COMPONENT_CAP, max(0.01, err))
    total = sum(comp.values())
    if not math.isfinite(total):
        total = 10.0 * len(comp)
    return {
        "deficit": round(total, 4),
        "components": {k: round(v, 4) for k, v in sorted(comp.items())},
        "label": DEFICIT_LABEL,
    }


__all__ = ["AudioInputError", "DEFICIT_LABEL", "EVAL_VERSION", "evaluate", "objective_deficit"]
