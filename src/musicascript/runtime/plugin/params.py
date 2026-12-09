"""Bind IR device parameters and control curves to parameters reported by a real plugin.

Parameter keys are derived from the names the plugin reports at runtime; nothing is invented.
An IR parameter that the plugin did not report is an error, as is a value outside the range
the plugin reported.
"""

from __future__ import annotations

import math
import re

import numpy as np

from musicascript.ir.models import ControlCurve, ParamValue, is_trajectory

from .base import CONTROL_STEP, Binding, ParamInfo, PluginParamError

# Device params with a meaning for the runtime itself, never forwarded to the plugin.
RESERVED_KEYS = frozenset({"component"})
# Track-level controls handled by the mixer, never forwarded to the plugin (reserved keys).
# lang.compiler keeps its own copies of MIXER_TARGETS and RESERVED_KEYS (lang never imports
# the runtime); tests/test_spatial.py asserts they stay equal.
MIXER_TARGETS = frozenset({"gain", "pan", "azimuth"})


def is_mixer_control(c: ControlCurve) -> bool:
    """Handled by the mixer: gain/pan/azimuth, and (IR 0.3.0) the `elevation` / `distance`
    trajectory. A device-qualified `elevation` / `distance` is a plugin parameter."""
    return c.target in MIXER_TARGETS or is_trajectory(c)


_NON_ID = re.compile(r"[^a-z0-9]+")


def param_key(name: str) -> str:
    """'Dry/Wet Mix' -> 'dry_wet_mix'. Keys always start with a letter."""
    k = _NON_ID.sub("_", name.strip().lower()).strip("_")
    if not k:
        k = "param"
    if not k[0].isalpha():
        k = f"p_{k}"
    return k


def unique_keys(names: list[str]) -> list[str]:
    """Deterministic, collision-free keys (reserved keys are never produced).

    Suffixes (`_2`, `_3`, ...) depend on the order in which the plugin reports its
    parameters: if a plugin update reorders duplicate names, suffixed keys can change.
    """
    used: set[str] = set(RESERVED_KEYS) | MIXER_TARGETS
    out = []
    for nm in names:
        base = param_key(nm)
        k, i = base, 2
        while k in used:
            k, i = f"{base}_{i}", i + 1
        used.add(k)
        out.append(k)
    return out


def _check_range(p: ParamInfo, v: float, what: str) -> None:
    if not math.isfinite(v):
        raise PluginParamError(f"{what}: value must be finite")
    lo, hi = min(p.min, p.max), max(p.min, p.max)
    tol = 1e-9 * max(1.0, abs(lo), abs(hi))
    if v < lo - tol or v > hi + tol:
        raise PluginParamError(
            f"{what}: {v:g} outside the range {lo:g}..{hi:g} the plugin reported"
        )


def _lookup(infos: dict[str, ParamInfo], key: str, device: str) -> ParamInfo:
    p = infos.get(key)
    if p is None:
        avail = ", ".join(sorted(infos)) or "(none)"
        raise PluginParamError(
            f"{device}: the plugin reported no parameter '{key}'. Reported parameters: {avail}"
        )
    if not p.writable:
        raise PluginParamError(f"{device}: parameter '{key}' is read-only in the plugin")
    return p


def grid_values(c: ControlCurve, sr: int, n: int, step: int = CONTROL_STEP) -> np.ndarray:
    """Sample a curve at the control grid (frame 0, step, 2*step, ...)."""
    from musicascript.runtime.standalone.renderer import curve_values

    m = max(1, -(-n // step))
    full = curve_values(c, m * step, sr)
    return np.asarray(full[::step][:m], dtype=np.float64)


def bind(
    infos: list[ParamInfo],
    params: dict[str, ParamValue],
    curves: list[ControlCurve],
    device: str,
    sr: int,
    n: int,
) -> Binding:
    by_key = {p.key: p for p in infos}
    b = Binding()
    for key, raw in params.items():
        if key in RESERVED_KEYS:
            continue
        p = _lookup(by_key, key, device)
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            raise PluginParamError(f"{device}.{key}: plugin parameters take numbers")
        v = float(raw)
        _check_range(p, v, f"{device}.{key}")
        b.values[p.identifier] = v
    for c in curves:
        if is_mixer_control(c):
            continue
        p = _lookup(by_key, c.target, device)
        vals = grid_values(c, sr, n)
        for _, v in c.points:
            _check_range(p, float(v), f"{device}.{c.target} (curve)")
        b.automation[p.identifier] = vals
        b.automated_keys.append(c.target)
    return b
