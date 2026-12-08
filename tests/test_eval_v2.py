"""Evaluation engine v2 (issue #27): BS.1770 loudness, LRA, structure, spectrogram PNG,
timbral-similarity hook, input validation.

Loudness expectations are analytic, from the documents themselves (no reference library):
* ITU-R BS.1770-5 (11/2023) Annex 1: a 0 dBFS 997 Hz sine in one of L/C/R reads -3.01 LKFS;
  Tables 1/2 give the 48 kHz K-weighting coefficients; Table 3 the channel weights.
* EBU Tech 3341 V4 (Nov 2023) §2.9 Table 1, minimum-requirements test signals 1-6, 9, 12
  (synthesised here; cases 7/8 are authentic programme files and are not available).
* EBU Tech 3342 V4 (Nov 2023) §4 Table 1, LRA test signals 1-4.
"""

from __future__ import annotations

import struct
import time
import zlib

import numpy as np
import pytest
from scipy import signal

from musicascript.analysis import spectrogram
from musicascript.analysis import timbre as timbre_mod
from musicascript.analysis.evaluate import DEFICIT_LABEL, evaluate, objective_deficit
from musicascript.analysis.image import png_grey, spectrogram_png
from musicascript.analysis.loudness import TABLE1_48K, TABLE2_48K, k_weighting_sos, loudness
from musicascript.analysis.structure import structure
from musicascript.analysis.validate import AudioInputError, as_frames

SR = 48000


def tone(dbfs: float, dur: float, sr: int = SR, f: float = 1000.0, ch: int = 2) -> np.ndarray:
    """Sine with per-channel PEAK level `dbfs`, in phase on `ch` channels (Tech 3341 wording)."""
    t = np.arange(int(round(dur * sr))) / sr
    s = 10 ** (dbfs / 20) * np.sin(2 * np.pi * f * t)
    return np.tile(s[:, None], (1, ch))


def seq(*parts: tuple[float, float], sr: int = SR) -> np.ndarray:
    return np.concatenate([tone(d, t, sr) for d, t in parts])


# ----------------------------------------------------------------------------- filters
def test_k_weighting_reproduces_bs1770_tables_at_48k() -> None:
    sos = k_weighting_sos(48000)
    assert np.allclose(sos[0], [*TABLE1_48K["b"], *TABLE1_48K["a"]], atol=1e-8)
    assert np.allclose(sos[1], [*TABLE2_48K["b"], *TABLE2_48K["a"]], atol=1e-8)


@pytest.mark.parametrize("sr", [22050, 32000, 44100, 88200, 96000])
def test_k_weighting_response_matches_48k_at_other_rates(sr: int) -> None:
    f = np.geomspace(20, min(0.45 * sr, 20000), 200)
    ref = np.abs(signal.sosfreqz(k_weighting_sos(48000), worN=f, fs=48000)[1])
    got = np.abs(signal.sosfreqz(k_weighting_sos(sr), worN=f, fs=sr)[1])
    dev = np.abs(20 * np.log10(got / ref))
    lim = f <= 10000
    assert dev[lim].max() < 0.1  # dB, up to 10 kHz
    assert dev.max() < 1.0


# --------------------------------------------------------------------------- loudness
def test_bs1770_mono_0dbfs_997hz_reads_minus_3_01() -> None:
    ld = loudness(tone(0.0, 10, f=997.0, ch=1), SR)
    assert ld.integrated_lufs == pytest.approx(-3.01, abs=0.01)


@pytest.mark.parametrize("sr", [44100, 48000, 96000])
def test_tech3341_case1_and_2(sr: int) -> None:
    for level in (-23.0, -33.0):
        ld = loudness(tone(level, 20, sr), sr)
        for v in (ld.integrated_lufs, ld.momentary_max_lufs, ld.short_term_max_lufs):
            assert v == pytest.approx(level, abs=0.1)


def test_tech3341_cases_3_to_6_integrated() -> None:
    c3 = seq((-36, 10), (-23, 60), (-36, 10))
    c4 = seq((-72, 10), (-36, 10), (-23, 60), (-36, 10), (-72, 10))
    c5 = seq((-26, 20), (-20, 20.1), (-26, 20))
    for x in (c3, c4, c5):
        assert loudness(x, SR).integrated_lufs == pytest.approx(-23.0, abs=0.1)
    # case 6: 5.0 channels L,R -28 / C -24 / Ls,Rs -30 dBFS (surround weight 1.41)
    t = np.arange(20 * SR) / SR
    s = np.sin(2 * np.pi * 1000 * t)
    x = np.stack([10 ** (d / 20) * s for d in (-28, -28, -24, -30, -30)], axis=1)
    ld = loudness(x, SR)
    assert ld.channel_weights == [1.0, 1.0, 1.0, 1.41, 1.41]
    assert ld.integrated_lufs == pytest.approx(-23.0, abs=0.1)


def test_tech3341_case9_short_term_and_case12_momentary() -> None:
    c9 = np.concatenate([seq((-20, 1.34), (-30, 1.66)) for _ in range(5)])
    assert loudness(c9, SR).short_term_max_lufs == pytest.approx(-23.0, abs=0.1)
    c12 = np.concatenate([seq((-20, 0.18), (-30, 0.22)) for _ in range(25)])
    assert loudness(c12, SR).momentary_max_lufs == pytest.approx(-23.0, abs=0.1)


@pytest.mark.parametrize(
    ("levels", "lra"),
    [((-20, -30), 10), ((-20, -15), 5), ((-40, -20), 20), ((-50, -35, -20, -35, -50), 15)],
)
def test_tech3342_lra_cases_1_to_4(levels: tuple[int, ...], lra: float) -> None:
    ld = loudness(seq(*((d, 20.0) for d in levels)), SR)
    assert ld.loudness_range_lu == pytest.approx(lra, abs=1.0)


def test_gating_and_short_signals() -> None:
    assert loudness(np.zeros((SR, 2)), SR).integrated_lufs is None
    quiet = loudness(tone(-80, 5), SR)
    assert quiet.integrated_lufs is None and "absolute gate" in quiet.note
    short = loudness(tone(-20, 0.3), SR)
    assert short.integrated_lufs is None and short.total_blocks == 0
    assert loudness(np.zeros((0, 2)), SR).integrated_lufs is None
    # 6 channels = 5.1 with LFE excluded: a signal only in the LFE reads as gated out
    x = np.zeros((5 * SR, 6))
    x[:, 3] = tone(-10, 5, ch=1)[:, 0]
    assert loudness(x, SR).integrated_lufs is None


def test_channel_weights_override_and_validation() -> None:
    x = tone(-23, 5)
    assert loudness(x, SR, channel_weights=[1.0, 0.0]).integrated_lufs == pytest.approx(
        -26.01, abs=0.05
    )
    with pytest.raises(ValueError):
        loudness(x, SR, channel_weights=[1.0])
    with pytest.raises(ValueError):
        loudness(x, SR, channel_weights=[1.0, float("nan")])


def test_long_input_is_bounded() -> None:
    x = np.random.default_rng(0).standard_normal((10 * 60 * 8000, 2)) * 0.1
    t = time.monotonic()
    ld = loudness(x, 8000)
    assert time.monotonic() - t < 10.0
    assert ld.integrated_lufs is not None


# --------------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    ("x", "sr"),
    [
        (np.array([0.0, np.nan]), SR),
        (np.array([0.0, np.inf]), SR),
        (np.zeros((4, 4, 4)), SR),
        (np.zeros((10, 0)), SR),
        (np.zeros((10, 64)), SR),
        (np.array(["a"]), SR),
        (np.zeros(10), 100),
        (np.zeros(10), 48000.0),
        (np.zeros(10), True),
    ],
)
def test_invalid_inputs_raise(x: np.ndarray, sr: object) -> None:
    with pytest.raises(AudioInputError):
        as_frames(x, sr)


def test_duration_cap() -> None:
    with pytest.raises(AudioInputError):
        as_frames(np.zeros(8000 * 11), 8000, max_seconds=10)


def test_evaluate_handles_nonfinite_empty_mono_stereo_multichannel() -> None:
    bad = tone(-20, 1)
    bad[100, 0] = np.nan
    r = evaluate(bad, SR)
    assert r["finite"] is False and r["integrated_lufs"] is None and r["errors"]
    assert objective_deficit(r)["components"]["nonfinite"] == 10.0
    empty = evaluate(np.zeros(0), SR)
    assert empty["integrated_lufs"] is None and empty["duration_s"] == 0 and empty["errors"]
    assert objective_deficit(empty)["deficit"] > 0
    for ch in (1, 2, 6):
        r = evaluate(tone(-23, 5, ch=ch), SR)
        assert r["channels"] == ch and r["integrated_lufs"] is not None
        assert r["eval_version"] == "2" and r["structure"] is not None


# ---------------------------------------------------------------------------- deficit
def test_deficit_is_zero_iff_audio_checks_pass() -> None:
    from musicascript.agent.loop import audio_checks

    base = {
        "finite": True,
        "rms_dbfs": -20.0,
        "silence_ratio": 0.1,
        "true_peak_dbfs": -3.0,
        "duration_s": 4.0,
    }
    variants = [
        {},
        {"rms_dbfs": -55.0},
        {"rms_dbfs": None},
        {"silence_ratio": 0.7},
        {"true_peak_dbfs": -0.2},
        {"duration_s": 4.2},
        {"finite": False},
    ]
    for v in variants:
        a = {**base, **v}
        d = objective_deficit(a, 4.0)
        assert (d["deficit"] == 0) == (not audio_checks(a, 4.0)), v
        assert d["label"] == DEFICIT_LABEL and "NOT a quality score" in d["label"]
    # monotone in violation size
    assert (
        objective_deficit({**base, "rms_dbfs": -70.0}, 4.0)["deficit"]
        > objective_deficit({**base, "rms_dbfs": -55.0}, 4.0)["deficit"]
    )


# --------------------------------------------------------------------------- structure
def test_structure_finds_aba_boundaries() -> None:
    sr = 22050
    rng = np.random.default_rng(1)
    t = np.arange(8 * sr) / sr
    a = 0.3 * np.sin(2 * np.pi * 220 * t) + 0.2 * np.sin(2 * np.pi * 440 * t)
    b = 0.2 * rng.standard_normal(8 * sr)
    b = signal.sosfilt(signal.butter(4, 3000, "hp", fs=sr, output="sos"), b)
    st = structure(np.concatenate([a, b, a]), sr)
    bounds = st["boundaries_s"]
    assert len(bounds) == 2
    assert bounds[0] == pytest.approx(8.0, abs=0.5) and bounds[1] == pytest.approx(16.0, abs=0.5)
    assert len(st["ssm_downsampled"]) <= 32


def test_structure_bounds_frames_for_long_files_and_short_input() -> None:
    x = np.random.default_rng(2).standard_normal(20 * 60 * 8000) * 0.1
    st = structure(x, 8000, max_frames=5000)
    assert st["frames"] <= 1024
    assert structure(np.zeros(100), 8000)["boundaries_s"] == []
    with pytest.raises(AudioInputError):
        structure(np.array([np.nan] * 5000), 8000)


# ------------------------------------------------------------------------------- PNG
def _read_png(data: bytes) -> tuple[int, int, bytes]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, size = 8, b"", (0, 0)
    while pos < len(data):
        (n,) = struct.unpack(">I", data[pos : pos + 4])
        kind, body = data[pos + 4 : pos + 8], data[pos + 8 : pos + 8 + n]
        (crc,) = struct.unpack(">I", data[pos + 8 + n : pos + 12 + n])
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF
        if kind == b"IHDR":
            w, h, depth, colour = struct.unpack(">IIBB", body[:10])
            assert (depth, colour) == (8, 0)
            size = (w, h)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    return size[0], size[1], zlib.decompress(idat)


def test_spectrogram_png_roundtrip(tmp_path: object) -> None:
    from pathlib import Path

    spec = spectrogram(tone(-6, 2, sr=22050, f=1000.0, ch=1), 22050, max_frames=40, n_bands=24)
    out = Path(str(tmp_path)) / "s.png"
    data = spectrogram_png(spec, out, scale=2)
    assert out.read_bytes() == data and len(data) < 50_000
    w, h, raw = _read_png(data)
    assert (w, h) == (len(spec["db"]) * 2, 24 * 2)
    rows = [raw[i * (w + 1) + 1 : (i + 1) * (w + 1)] for i in range(h)]
    # the 1 kHz band is brightest; it sits above the bottom (low bands are at the bottom)
    band = int(np.argmax(spec["db"][len(spec["db"]) // 2]))
    assert max(rows[(24 - 1 - band) * 2]) > 200
    with pytest.raises(ValueError):
        spectrogram_png({"db": []})
    with pytest.raises(ValueError):
        png_grey([[0] * 4000])


# ------------------------------------------------------------------------------ timbre
def test_timbre_hook_disabled_by_default_and_never_a_quality_score() -> None:
    x = tone(-20, 1, ch=1)
    rec = timbre_mod.timbral_similarity(x, x, SR)
    assert rec["enabled"] is False and rec["similarity"] is None
    assert rec["is_quality_score"] is False and "NOT a quality score" in rec["label"]
    assert "timbre" not in evaluate(x, SR)


def test_timbre_hook_pluggable_and_ignored_by_deficit() -> None:
    def emb(m: np.ndarray, sr: int) -> np.ndarray:
        p = np.abs(np.fft.rfft(m[:4096])) ** 2
        return np.log1p(np.add.reduceat(p, np.arange(0, p.size, 128)))

    x, y = tone(-20, 1, ch=1), tone(-20, 1, f=3000.0, ch=1)
    try:
        timbre_mod.register_embedder("test-bands", emb)
        same = timbre_mod.timbral_similarity(x, x, SR)
        other = timbre_mod.timbral_similarity(x, y, SR)
        assert same["enabled"] and same["similarity"] == pytest.approx(1.0)
        assert other["similarity"] < same["similarity"]
        assert other["is_quality_score"] is False and "NOT a quality score" in other["label"]
        with_ref = evaluate(x, SR, reference=y)
        assert with_ref["timbre"]["embedder"] == "test-bands"
        without = evaluate(x, SR)
        assert objective_deficit(with_ref, 1.0) == objective_deficit(without, 1.0)
    finally:
        timbre_mod.register_embedder("none", None)
    assert not timbre_mod.enabled()


def test_blockwise_true_peak_matches_one_shot() -> None:
    from musicascript.analysis import true_peak

    x = np.random.default_rng(3).standard_normal((5000, 2)) * 0.3
    x[2047, 1] = 0.99  # a peak right at a block edge
    assert true_peak(x, block=1024) == pytest.approx(true_peak(x), rel=1e-9)
    assert true_peak(np.zeros((0, 2))) == 0.0


def test_cli_analyze_v2_and_png(tmp_path: object, capsys: pytest.CaptureFixture[str]) -> None:
    import json
    from pathlib import Path

    import soundfile as sf

    from musicascript.cli import main

    d = Path(str(tmp_path))
    sf.write(d / "t.wav", tone(-23, 5, sr=22050), 22050)
    assert main(["analyze", str(d / "t.wav"), "--v2", "--png", str(d / "t.png")]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["eval_version"] == "2"
    assert rep["integrated_lufs"] == pytest.approx(-23.0, abs=0.1)  # PCM_16 quantisation
    assert (d / "t.png").read_bytes()[:4] == b"\x89PNG"


def test_integer_pcm_is_scaled_and_unsigned_rejected() -> None:
    f = tone(-23, 5)
    i16 = np.round(f * 32767).astype(np.int16)
    i32 = np.round(f * (2**31 - 1)).astype(np.int32)
    ref = loudness(f, SR).integrated_lufs
    assert loudness(i16, SR).integrated_lufs == pytest.approx(ref, abs=0.01)
    assert loudness(i32, SR).integrated_lufs == pytest.approx(ref, abs=0.01)
    with pytest.raises(AudioInputError):
        as_frames(np.zeros(10, dtype=np.uint8), SR)


def test_evaluate_length_cap_and_cli_check(
    tmp_path: object, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path

    import soundfile as sf

    from musicascript.analysis import evaluate as ev
    from musicascript.cli import main

    with pytest.raises(AudioInputError):
        evaluate(np.zeros(int(ev.MAX_EVAL_SECONDS * 8000) + 8, dtype=np.float32), 8000)
    p = Path(str(tmp_path)) / "t.wav"
    sf.write(p, tone(-23, 2, sr=8000), 8000)
    monkeypatch.setattr(ev, "MAX_EVAL_SECONDS", 1.0)
    assert main(["analyze", str(p), "--v2"]) == 1
    assert "limit" in capsys.readouterr().err


def test_spectrogram_png_clamps_nonfinite() -> None:
    spec = {"db": [[float("nan"), float("inf"), float("-inf"), -50.0]] * 3}
    w, h, raw = _read_png(spectrogram_png(spec))
    assert (w, h) == (3, 4)
    rows = [raw[i * (w + 1) + 1 : (i + 1) * (w + 1)] for i in range(h)]
    # top row = highest band (-50 dB), bottom row = band 0 (NaN -> floor)
    assert [r[0] for r in rows] == [128, 0, 255, 0]
