"""Spatial rendering for Music IR speaker layouts (schema 0.3.0).

Panning: 2-D vector base amplitude panning (VBAP), pairwise, after
V. Pulkki, "Virtual Sound Source Positioning Using Vector Base Amplitude Panning",
J. Audio Eng. Soc. 45(6), 1997.

For a source direction p between two adjacent loudspeakers with unit vectors l_a, l_b
(angle gamma = angle(l_a, l_b) < 180 deg), the gains solve g_a l_a + g_b l_b = p:

    g_a = sin(gamma - u) / sin(gamma),   g_b = sin(u) / sin(gamma)

where u is the angle of p measured from l_a. They are then normalised so that
g_a^2 + g_b^2 = 1 (constant power). Every other speaker gets 0. A direction that falls in a
gap of 180 deg or more between neighbouring speakers (e.g. behind a stereo pair) has no
valid pair; it is clamped to the nearer speaker of that gap, except within
GAP_CROSSFADE_DEG around the middle of the gap, where it moves from one edge speaker to
the other with a constant-power (cos/sin) crossfade. This is a runtime choice, not part of
VBAP: it keeps a source that travels through such a gap from switching speakers in a
single sample (an audible click).

Elevation: the layouts of schema 0.3.0 are horizontal, so the gains depend on azimuth only;
an `elevation` trajectory is carried in the IR but does not change the gains here.

Distance: inverse-distance amplitude law of a point source in the free field,
clamped inside the reference distance to avoid the 1/r singularity:

    g(r) = R_REF / max(r, R_REF),   R_REF = 1 m

i.e. unity gain up to 1 m and -6.02 dB per doubling of distance beyond it. No air
absorption, propagation delay or Doppler shift is modelled.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

F = NDArray[np.float64]

REFERENCE_DISTANCE_M = 1.0
# Width of the constant-power crossfade in the middle of a gap >= 180 deg (see above).
GAP_CROSSFADE_DEG = 30.0
_CHUNK = 1 << 16  # samples per gain computation chunk


def distance_gain(distance: F) -> F:
    """Inverse-distance amplitude gain, clamped to 1 inside REFERENCE_DISTANCE_M."""
    r = np.maximum(np.asarray(distance, dtype=np.float64), REFERENCE_DISTANCE_M)
    out: F = REFERENCE_DISTANCE_M / r
    return out


def vbap_2d_gains(speaker_azimuths: list[float], azimuth: F) -> F:
    """Pairwise constant-power VBAP gains, shape (len(azimuth), len(speakers)).

    Azimuths in degrees, 0 = front, counter-clockwise positive. Column i of the result is
    the gain of speaker i (= output channel i).
    """
    spk = np.asarray(speaker_azimuths, dtype=np.float64) % 360.0
    m = len(spk)
    if m < 2:
        raise ValueError("VBAP needs at least two speakers")
    order = np.argsort(spk)
    srt = spk[order]
    gaps = np.diff(np.append(srt, srt[0] + 360.0))  # gap from sorted[i] to sorted[i+1]
    theta = np.asarray(azimuth, dtype=np.float64) % 360.0
    # index (in sorted order) of the speaker at or counter-clockwise-before theta
    i = (np.searchsorted(srt, theta, side="right") - 1) % m
    j = (i + 1) % m
    u = (theta - srt[i]) % 360.0  # angle from speaker i, in [0, gap)
    gap = gaps[i]
    valid = gap < 180.0
    gr, ur = np.radians(gap), np.radians(u)
    # gaps >= 180 deg: nearer edge speaker, constant-power crossfade around the gap middle
    x = np.clip((u - (gap - GAP_CROSSFADE_DEG) / 2) / GAP_CROSSFADE_DEG, 0.0, 1.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        # exact 1/0 outside the crossfade (cos(pi/2) is 6e-17, not 0)
        fade_a = np.where(x <= 0, 1.0, np.where(x >= 1, 0.0, np.cos(x * np.pi / 2)))
        fade_b = np.where(x <= 0, 0.0, np.where(x >= 1, 1.0, np.sin(x * np.pi / 2)))
        ga = np.where(valid, np.sin(gr - ur) / np.sin(gr), fade_a)
        gb = np.where(valid, np.sin(ur) / np.sin(gr), fade_b)
    norm = np.sqrt(ga * ga + gb * gb)
    ga, gb = ga / norm, gb / norm
    n = len(theta)
    out = np.zeros((n, m))
    rows = np.arange(n)
    out[rows, order[i]] += ga
    out[rows, order[j]] += gb
    return out


def spatialize(
    mono: F,
    speaker_azimuths: list[float],
    azimuth: F | None,
    distance: F | None,
) -> F:
    """Pan a mono signal onto a speaker layout; returns (n, len(speakers))."""
    n = len(mono)
    x = mono if distance is None else mono * distance_gain(distance)
    m = len(speaker_azimuths)
    if azimuth is None or n == 0 or np.ptp(azimuth) == 0:
        a0 = np.zeros(1) if azimuth is None or n == 0 else azimuth[:1]
        static: F = x[:, None] * vbap_2d_gains(speaker_azimuths, a0)
        return static
    out: F = np.empty((n, m))
    for s in range(0, n, _CHUNK):  # bounded temporary memory for long pieces
        e = min(s + _CHUNK, n)
        out[s:e] = x[s:e, None] * vbap_2d_gains(speaker_azimuths, azimuth[s:e])
    return out
