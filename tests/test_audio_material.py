"""Audio material processing (MS-042, Music IR 0.4.0): region, slicing, reverse, loops,
crossfades, phase-vocoder stretch and pitch-shift. Generated fixtures only: synthetic signals
in memory or as WAVs in a temporary, allow-listed registry (MUSICASCRIPT_HOME = tmp)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from pydantic import ValidationError

from musicascript import assets
from musicascript.assets.analysis import detect_onsets
from musicascript.ir import SCHEMA_VERSION, MigrationError, MusicIR, load_ir, migrate
from musicascript.ir.models import AudioEvent, AudioSlice
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.runtime.standalone import material as M
from musicascript.runtime.standalone.renderer import RenderError, render

SR = 48000
CEIL = 10 ** (-1 / 20)


# ---------------------------------------------------------------- synthetic material
def _t(sec: float, sr: int = SR) -> np.ndarray:
    return np.arange(int(round(sec * sr))) / sr


def sine(f: float, sec: float, amp: float = 0.5, sr: int = SR) -> np.ndarray:
    return amp * np.sin(2 * np.pi * f * _t(sec, sr))


BURST_ONSETS = (0.1, 0.35, 0.62, 0.9, 1.3)


def bursts(sr: int = SR, onsets: tuple[float, ...] = BURST_ONSETS) -> np.ndarray:
    """Decaying tone bursts with abrupt attacks at known times."""
    t = _t(1.8, sr)
    x = np.zeros_like(t)
    for i, t0 in enumerate(onsets):
        m = t >= t0
        x[m] += 0.5 * np.sin(2 * np.pi * (300 + 100 * i) * (t[m] - t0)) * np.exp(-(t[m] - t0) * 12)
    return x


GAUSS_CENTRES = (0.3, 0.8, 1.4, 2.1)


def gauss_bursts(sr: int = SR) -> np.ndarray:
    """Smooth (Gaussian-envelope) tone bursts: their energy centroids are well defined."""
    t = _t(2.6, sr)
    x = np.zeros_like(t)
    for i, c in enumerate(GAUSS_CENTRES):
        x += 0.4 * np.exp(-0.5 * ((t - c) / 0.04) ** 2) * np.sin(2 * np.pi * (330 + 110 * i) * t)
    return x


def _cache(x: np.ndarray, sr: int = SR) -> M.MaterialCache:
    return M.MaterialCache(lambda _id, _sr: x, sr)


def _ev(**kw: Any) -> AudioEvent:
    base: dict[str, Any] = {"start": 0.0, "dur": 30.0, "asset": "audio_test", "velocity": 1.0}
    return AudioEvent(**{**base, **kw})


def _play(x: np.ndarray, sr: int = SR, **kw: Any) -> np.ndarray:
    return M.render_audio_event(_ev(**kw), sr, _cache(x, sr))


def f0_hz(y: np.ndarray, sr: int = SR) -> float:
    """Frequency of the strongest partial: Hann window, 2^22-point FFT, parabolic
    interpolation of the log magnitude. Uses the middle half of the signal."""
    seg = y[len(y) // 4 : 3 * len(y) // 4]
    n = 1 << 22
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n))
    k = int(np.argmax(spec))
    a, b, c = np.log(spec[k - 1 : k + 2])
    return float((k + 0.5 * (a - c) / (a - 2 * b + c)) * sr / n)


def max_step(y: np.ndarray) -> float:
    return float(np.max(np.abs(np.diff(y))))


# ---------------------------------------------------------------- plain playback
def test_plain_region_playback_is_sample_exact() -> None:
    x = bursts()
    y = _play(x, offset=0.25, length=0.5, fade_in=0, fade_out=0, velocity=0.5, gain_db=-6)
    a = round(0.25 * SR)
    assert len(y) == round(0.5 * SR)
    assert np.allclose(y, x[a : a + len(y)] * 0.5 * 10 ** (-6 / 20), atol=1e-15)


def test_dur_truncates_and_material_end_shortens() -> None:
    x = sine(440, 1.0)
    assert len(_play(x, dur=0.25)) == round(0.25 * SR)
    assert len(_play(x, dur=5.0)) == len(x)  # no loop: material runs out
    assert len(M.render_audio_event(_ev(dur=5.0), SR, _cache(x), max_len=1000)) == 1000


# ---------------------------------------------------------------- time-stretch
@pytest.mark.parametrize("stretch", [0.5, 0.8, 1.5, 2.0, 3.0])
@pytest.mark.parametrize("pitch", [0.0, 350.0])
def test_stretch_duration_accuracy(stretch: float, pitch: float) -> None:
    """Energy centroids of Gaussian bursts land at stretch x their source time (< 0.1 ms;
    measured <= 0.003 ms), and the output length is stretch x the source length."""
    x = gauss_bursts()
    y = _play(x, stretch=stretch, pitch=pitch)
    assert abs(len(y) - len(x) * stretch) <= 1
    tt = np.arange(len(y)) / SR
    e = y**2
    exp = np.array(GAUSS_CENTRES) * stretch
    bounds = np.concatenate([[0.0], (exp[:-1] + exp[1:]) / 2, [tt[-1] + 1]])
    got = []
    for lo, hi in zip(bounds[:-1], bounds[1:], strict=True):
        m = (tt >= lo) & (tt < hi)
        got.append(float(np.sum(tt[m] * e[m]) / np.sum(e[m])))
    err_ms = np.abs(np.array(got) - exp) * 1000
    assert err_ms.max() < 0.1, err_ms
    # energy is roughly kept: within 2 % on this four-burst signal (measured <= 1.2 %); it
    # depends on the material (4.3 % was measured for a single Gaussian burst at 0.5x)
    assert np.sum(y**2) / stretch == pytest.approx(np.sum(x**2), rel=0.02)


def test_stretch_keeps_pitch_and_steady_amplitude() -> None:
    x = sine(440, 2.0) + sine(660, 2.0, 0.3)
    y = _play(x, stretch=1.37)
    assert abs(1200 * np.log2(f0_hz(y) / 440.0)) < 0.01
    frames = y[SR // 4 : -SR // 4]
    frames = frames[: len(frames) // 480 * 480].reshape(-1, 480)
    rms = np.sqrt(np.mean(frames**2, axis=1))
    assert 20 * np.log10(rms.max() / rms.min()) < 1.0  # measured 0.71 dB (beating partials)


# ---------------------------------------------------------------- pitch-shift
@pytest.mark.parametrize(
    "cents",
    [350.0, -500.0, 701.955, 1200.0, -1731.0, 3.86],  # 3/2, non-12-EDO steps
)
def test_pitch_shift_cents_accuracy(cents: float) -> None:
    """f0 after pitch-shift within 0.05 cents of the target (measured < 1e-6 c), duration
    unchanged (pitch-shift = varispeed + phase-vocoder stretch)."""
    x = sine(440.0, 2.0)
    y = _play(x, pitch=cents)
    assert abs(len(y) - len(x)) <= 1
    err = 1200 * np.log2(f0_hz(y) / (440.0 * 2 ** (cents / 1200)))
    assert abs(err) < 0.05, err


def test_pitch_and_stretch_are_independent() -> None:
    x = sine(220.0, 2.0) + sine(440.0, 2.0, 0.2)
    y = _play(x, pitch=-386.3137, stretch=1.6)  # 5/4 down (just major third)
    assert abs(len(y) - 1.6 * len(x)) <= 1
    assert abs(1200 * np.log2(f0_hz(y) / (220 * 0.8))) < 0.05


def test_varispeed_rate_changes_pitch_and_duration_together() -> None:
    x = sine(300.0, 2.0)
    y = _play(x, rate=1.5)
    assert abs(len(y) - len(x) / 1.5) <= 1
    assert abs(1200 * np.log2(f0_hz(y) / 450.0)) < 0.05


def test_varispeed_up_is_band_limited() -> None:
    """A 15 kHz partial read 2x faster would alias to 18 kHz; the anti-alias low-pass
    removes it (>= 60 dB down vs the kept 1 kHz partial at 2 kHz)."""
    x = sine(1000.0, 1.0) + sine(15000.0, 1.0)
    y = _play(x, rate=2.0)
    spec = np.abs(np.fft.rfft(y[1000:-1000] * np.hanning(len(y) - 2000)))
    freqs = np.fft.rfftfreq(len(y) - 2000, 1 / SR)
    keep = spec[np.argmin(np.abs(freqs - 2000))]
    alias = spec[(freqs > 17000) & (freqs < 19000)].max()
    assert 20 * np.log10(alias / keep) < -60


# ---------------------------------------------------------------- reverse / loop / fades
def test_reverse_is_exact_and_continuous() -> None:
    x = bursts()
    y = _play(x, offset=0.2, length=1.0, reverse=True, fade_in=0, fade_out=0)
    a = round(0.2 * SR)
    assert np.array_equal(y, x[a : a + SR][::-1])
    s = sine(220.0, 1.0)
    yr = _play(s, offset=0.1234, length=0.5, reverse=True)  # starts mid-cycle: faded in
    assert max_step(yr) <= 1.01 * max_step(s)


@pytest.mark.parametrize("shape", ["equal_power", "linear"])
def test_loop_crossfade_has_no_click(shape: str) -> None:
    """A region that is not a whole number of periods loops without a step at the seam
    when crossfaded; without the crossfade the seam is a click (> 5 x the source's own max
    sample step). Linear crossfades keep the step within the source's own (correlated,
    tonal material); equal-power ones can raise the level of correlated material by up to
    3 dB in the crossfade (bound sqrt(2)), but never step."""
    s = sine(220.0, 1.0)
    region = dict(offset=0.0, length=0.2345, loop=True, dur=2.0, fade_shape=shape)
    y = _play(s, loop_xfade=0.02, **region)
    assert len(y) == 2 * SR
    assert max_step(y) <= (1.01 if shape == "linear" else 1.42) * max_step(s)
    hard = _play(s, loop_xfade=0.0, **region)
    assert max_step(hard) > 5 * max_step(s)


def test_loop_with_stretch_and_reverse_stays_continuous() -> None:
    s = sine(330.0, 1.0)
    y = _play(
        s,
        offset=0.05,
        length=0.3,
        loop=True,
        loop_xfade=0.03,
        reverse=True,
        dur=3.0,
        stretch=1.3,
        pitch=200,
        fade_shape="linear",
    )
    assert len(y) == 3 * SR
    expected = max_step(s) * 2 ** (200 / 1200)
    assert max_step(y) <= 1.02 * expected  # measured 1.0045


def test_long_loop_is_bounded_and_continuous() -> None:
    """A 120 s event from a 0.25 s region: the loop body is read lazily (no 120 s source
    buffer), and every seam is continuous."""
    s = sine(220.0, 1.0, sr=22050)
    y = M.render_audio_event(
        _ev(length=0.25, loop=True, loop_xfade=0.02, dur=120.0), 22050, _cache(s, 22050)
    )
    assert len(y) == 120 * 22050
    assert max_step(y) <= 1.25 * max_step(s)


def test_linear_crossfade_between_events_reconstructs_the_source() -> None:
    """Two events of the same material overlapping by 100 ms with linear fades sum back to
    the original exactly: a sample-accurate crossfade between events."""
    x = bursts()
    ir = _piece(
        [
            _ev(start=0.0, dur=1.0, fade_in=0, fade_out=0.1, fade_shape="linear"),
            _ev(start=0.9, dur=0.7, offset=0.9, fade_in=0.1, fade_out=0, fade_shape="linear"),
        ],
        duration=1.6,
        channels=1,
    )
    y = render(ir, sr=SR, load_asset=lambda _a, _s: x).mix[:, 0]
    n = round(1.6 * SR)
    ref = x[:n] * (CEIL / np.max(np.abs(x[:n])) if np.max(np.abs(x[:n])) > CEIL else 1.0)
    assert np.max(np.abs(y[:n] - ref)) < 1e-12


def test_equal_power_crossfade_keeps_noise_level() -> None:
    rng = np.random.default_rng(7)
    a = rng.standard_normal(2 * SR) * 0.1
    b = rng.standard_normal(2 * SR) * 0.1
    loads = {"audio_a": a, "audio_b": b}
    ir = _piece(
        [
            _ev(asset="audio_a", start=0.0, dur=1.0, fade_out=0.2),
            _ev(asset="audio_b", start=0.8, dur=1.0, fade_in=0.2),
        ],
        duration=1.8,
        channels=1,
    )
    y = render(ir, sr=SR, load_asset=lambda i, _s: loads[i]).mix[:, 0]
    level = lambda seg: 20 * np.log10(np.sqrt(np.mean(seg**2)))  # noqa: E731
    outside = level(y[int(0.2 * SR) : int(0.7 * SR)])
    inside = level(y[int(0.82 * SR) : int(0.98 * SR)])
    assert abs(inside - outside) < 0.5


# ---------------------------------------------------------------- slicing
@pytest.mark.parametrize("sr", [22050, 48000, 96000])
def test_detect_onsets_finds_known_onsets(sr: int) -> None:
    """Measured error: -0.5 ms (48/96 kHz), -1.0..-1.3 ms (22.05 kHz); always <= 1.5 ms,
    and never late (a slice never cuts into its own attack)."""
    on = detect_onsets(bursts(sr), float(sr)) / sr
    assert len(on) == len(BURST_ONSETS)
    err = on - np.array(BURST_ONSETS)
    assert np.all(err <= 0.0001) and np.all(err >= -0.0015), err * 1000


def test_slice_at_onsets_plays_one_burst() -> None:
    x = bursts()
    on = detect_onsets(x, SR)
    y = _play(x, slice=AudioSlice(by="onsets", index=2), fade_in=0, fade_out=0)
    assert len(y) == on[3] - on[2]
    assert np.array_equal(y, x[on[2] : on[3]])
    last = _play(x, slice=AudioSlice(by="onsets", index=4), fade_in=0, fade_out=0)
    assert len(last) == len(x) - on[4]
    with pytest.raises(M.MaterialError, match="5 onsets were detected"):
        _play(x, slice=AudioSlice(by="onsets", index=5))


def test_onsets_are_detected_inside_the_region() -> None:
    x = bursts()
    a, b = round(0.2 * SR), round(1.0 * SR)
    y = _play(
        x, offset=0.2, length=0.8, slice=AudioSlice(by="onsets", index=1), fade_in=0, fade_out=0
    )
    on = detect_onsets(x[a:b], SR)
    # the region starts inside a decaying burst: like the descriptor detector, the region is
    # preceded by silence, so its first sample is onset 0
    assert on[0] == 0
    assert np.array_equal(y, x[a + on[1] : a + on[2]])
    assert abs((a + on[1]) / SR - 0.35) < 0.0015
    # an onset closer than ~50 ms to the region start merges with that start onset
    late = detect_onsets(x[round(0.3 * SR) : b], SR) / SR + 0.3
    assert len(late) == 3 and abs(late[1] - 0.62) < 0.0015


def test_slice_by_count_and_times() -> None:
    x = sine(100.0, 1.0)
    y = _play(x, slice=AudioSlice(by="count", index=3, count=8), fade_in=0, fade_out=0)
    assert np.array_equal(y, x[round(3 * SR / 8) : round(4 * SR / 8)])
    y = _play(
        x,
        offset=0.1,
        slice=AudioSlice(by="times", index=1, times=[0.2, 0.45]),
        fade_in=0,
        fade_out=0,
    )
    a = round(0.1 * SR)
    assert np.array_equal(y, x[a + round(0.2 * SR) : a + round(0.45 * SR)])
    with pytest.raises(M.MaterialError, match="beyond the region"):
        _play(x, length=0.3, slice=AudioSlice(by="times", index=0, times=[0.5]))


def test_bad_region_and_ratios_raise() -> None:
    x = sine(100.0, 1.0)
    with pytest.raises(M.MaterialError, match="beyond the asset end"):
        _play(x, offset=1.0)
    with pytest.raises(M.MaterialError, match="rate x pitch"):
        _play(x, rate=8.0, pitch=2400)


def test_processing_is_deterministic() -> None:
    x = bursts()
    kw = dict(pitch=-233.0, stretch=1.7, slice=AudioSlice(by="onsets", index=1), loop=True, dur=2.0)
    assert np.array_equal(_play(x, **kw), _play(x, **kw))


# ---------------------------------------------------------------- IR
def _piece(events: list[AudioEvent], duration: float, channels: int = 2, **extra: Any) -> MusicIR:
    return MusicIR.model_validate(
        {
            "title": "t",
            "duration": duration,
            "channels": channels,
            "tempo": [{"start_beat": 0, "start_time": 0, "bpm": 60, "bpm_end": 60}],
            "tuning": {"kind": "edo", "divisions": 12, "reference_hz": 440},
            "instruments": [{"id": "smp", "kind": "sampler", "params": {}}],
            "tracks": [
                {
                    "id": "a",
                    "instrument": "smp",
                    "events": [e.model_dump() for e in events],
                    **extra,
                }
            ],
            "provenance": {"compiler": "test", "source_sha256": "0"},
        }
    )


@pytest.mark.parametrize(
    "bad", ["/Users/x/a.wav", "~/a.wav", "../a.wav", "C:\\a.wav", "a/b", "", "file:a"]
)
def test_ir_rejects_path_like_asset_references(bad: str) -> None:
    with pytest.raises(ValidationError):
        _ev(asset=bad)


def test_audio_slice_validation() -> None:
    for kw in (
        {"by": "count", "index": 0},
        {"by": "count", "index": 4, "count": 4},
        {"by": "times", "index": 0},
        {"by": "times", "index": 0, "times": [0.5, 0.2]},
        {"by": "times", "index": 3, "times": [0.1, 0.2]},
        {"by": "onsets", "index": 0, "count": 3},
    ):
        with pytest.raises(ValidationError):
            AudioSlice(**kw)


def test_migrate_030_to_040() -> None:
    root = Path(__file__).resolve().parent / "fixtures" / "ir"
    data = json.loads((root / "spatial_ring.json").read_text("utf-8"))
    ev = {"kind": "audio", "start": 0, "dur": 1, "asset": "audio_x", "offset": 0.5, "rate": 2}
    data["tracks"][0]["events"].append(ev)
    out = migrate(data)
    assert out["schema_version"] == SCHEMA_VERSION == "0.4.0"
    ir = MusicIR.model_validate(out)
    aev = [e for e in ir.tracks[0].events if e.kind == "audio"][0]
    assert (aev.offset, aev.rate, aev.stretch, aev.pitch, aev.slice) == (0.5, 2.0, 1.0, 0.0, None)
    with pytest.raises(MigrationError, match="0.3.0 AudioEvent has no reverse"):
        migrate({**data, "tracks": [{**data["tracks"][0], "events": [{**ev, "reverse": True}]}]})
    path_doc = json.loads(json.dumps(data))
    path_doc["tracks"][0]["events"][-1]["asset"] = "/Users/someone/a.wav"
    with pytest.raises(ValidationError):
        load_ir(json.dumps(path_doc))


# ---------------------------------------------------------------- language
def _src(
    body: str, inst: str = 'sampler(asset: "audio_00000000000000000001")', extra: str = ""
) -> str:
    return f'piece "a" {{ tempo 120 {extra} instrument s = {inst} part p on s {{ {body} }} }}'


def test_compile_audio_events() -> None:
    ir, _ = compile_source(
        _src(
            "at 0b: audio(onset: 3, dur: 1b) "
            'at 1b: audio("audio_00000000000000000002", offset: 0.5s, length: 250ms, '
            "stretch: 2, pitch: 1.5, gain: -6dB, reverse: true, fade: linear) vel 0.5 "
            "at 2b: audio(slice: 1, of: 4, dur: 2b, loop: true, xfade: 20ms, pitch: -3st, "
            "rate: 1.25, fade_in: 5ms, fade_out: 50ms) "
            "at 4b: audio(slice: 0, cuts: [0.1s, 300ms], length: 1s, dur: 0.5s)"
        )
    )
    ev = [e for e in ir.tracks[0].events if isinstance(e, AudioEvent)]
    assert [e.asset for e in ev] == [
        "audio_00000000000000000001",
        "audio_00000000000000000002",
        "audio_00000000000000000001",
        "audio_00000000000000000001",
    ]
    assert ev[0].slice == AudioSlice(by="onsets", index=3) and ev[0].dur == 0.5
    assert ev[1].dur == pytest.approx(0.5)  # length x stretch / rate
    assert ev[1].pitch == pytest.approx(701.955, abs=1e-3) and ev[1].reverse
    assert (ev[1].gain_db, ev[1].velocity, ev[1].fade_shape) == (-6.0, 0.5, "linear")
    assert ev[2].slice == AudioSlice(by="count", index=1, count=4)
    assert (ev[2].loop, ev[2].loop_xfade, ev[2].pitch, ev[2].rate) == (True, 0.02, -300.0, 1.25)
    assert (ev[2].fade_in, ev[2].fade_out, ev[2].dur) == (0.005, 0.05, 1.0)
    assert ev[3].slice == AudioSlice(by="times", index=0, times=[0.1, 0.3])
    assert ev[0].source.beat == 0.0 and ev[1].source.beat == 1.0


def test_audio_via_let_and_repeat() -> None:
    ir, _ = compile_source(
        _src("repeat 4 every 1b from 0b: hit", extra="let hit = audio(onset: 0, dur: 1b)")
    )
    assert [e.start for e in ir.tracks[0].events] == [0.0, 0.5, 1.0, 1.5]


@pytest.mark.parametrize(
    ("body", "inst", "code"),
    [
        ('at 0s: audio("/Users/x/a.wav", dur: 1s)', "synth.sine()", "MS291"),
        ('at 0s: audio("../a.wav", dur: 1s)', "synth.sine()", "MS291"),
        ("at 0s: audio(dur: 1s)", "synth.sine()", "MS291"),
        ("at 0s: audio(onset: 1)", None, "MS293"),
        ("at 0s: audio(loop: true, length: 1s)", None, "MS293"),
        ("at 0s: audio(dur: 1s, bogus: 1)", None, "MS290"),
        ("at 0s: audio(dur: 1s, stretch: 100)", None, "MS290"),
        ("at 0s: audio(dur: 1s, pitch: 6000c)", None, "MS290"),
        ("at 0s: audio(dur: 1s, rate: 8, pitch: 2400c)", None, "MS290"),
        ("at 0s: audio(dur: 1s, reverse: yes)", None, "MS290"),
        ("at 0s: audio(dur: 1s, offset: 1b)", None, "MS290"),
        ("at 0s: audio(dur: 1s, onset: 1, slice: 2, of: 4)", None, "MS292"),
        ("at 0s: audio(dur: 1s, slice: 4, of: 4)", None, "MS292"),
        ("at 0s: audio(dur: 1s, slice: 1)", None, "MS292"),
        ("at 0s: audio(dur: 1s, slice: 0, cuts: [0.5, 0.2])", None, "MS292"),
        ("at 0s: audio(dur: 1s, of: 4)", None, "MS292"),
        ("at 0s: seq [audio(dur: 1s)]", None, "MS290"),
        ("at 0s: audio(dur: 1s)", "plugin.audio_0123()", "MS294"),
    ],
)
def test_audio_compile_errors(body: str, inst: str | None, code: str) -> None:
    src = _src(body) if inst is None else _src(body, inst)
    with pytest.raises(MusicaError) as ei:
        compile_source(src)
    assert code in {d.code for d in ei.value.diagnostics}, ei.value.diagnostics


# ---------------------------------------------------------------- rendering: safety, space
def test_loud_material_respects_ceiling() -> None:
    x = sine(200.0, 1.0, amp=0.99)
    ir = _piece([_ev(dur=1.0, gain_db=24)], duration=1.0)
    mix = render(ir, sr=SR, load_asset=lambda _a, _s: x).mix
    assert np.max(np.abs(mix)) <= CEIL + 1e-9
    assert np.max(np.abs(mix)) > 0.5


def test_event_longer_than_piece_is_cut() -> None:
    x = sine(200.0, 1.0)
    ir = _piece([_ev(start=0.5, dur=5.0, loop=True)], duration=1.0)
    res = render(ir, sr=22050, load_asset=lambda _a, _s: x)
    assert res.mix.shape == (22050, 2)


def test_missing_loader_and_bad_slices_are_render_errors() -> None:
    ir = _piece([_ev(dur=1.0)], duration=1.0)
    with pytest.raises(RenderError, match="needs an asset loader"):
        render(ir, sr=22050)
    ir = _piece([_ev(dur=1.0, slice=AudioSlice(by="onsets", index=9))], duration=1.0)
    with pytest.raises(RenderError, match="track a: .*onset slice 9"):
        render(ir, sr=22050, load_asset=lambda _a, sr: bursts(sr))


def test_audio_events_spatialize_on_a_layout() -> None:
    x = sine(300.0, 1.0)
    data = _piece([_ev(dur=1.0)], duration=1.0, channels=8).model_dump()
    data["speakers"] = {"name": "ring8", "speakers": [{"azimuth": k * 45.0} for k in range(8)]}
    data["tracks"][0]["controls"] = [
        {"target": "azimuth", "points": [[0, 90]]},
        {"target": "distance", "points": [[0, 2.0]]},
    ]
    ir = MusicIR.model_validate(data)
    mix = render(ir, sr=SR, load_asset=lambda _a, _s: x).mix
    peaks = np.max(np.abs(mix), axis=0)
    assert peaks[2] == pytest.approx(0.5 * 0.5, rel=1e-3)  # vel 1, distance 2 m -> -6 dB
    assert np.all(np.delete(peaks, 2) < 1e-9)


def test_audio_events_pan_without_layout() -> None:
    x = sine(300.0, 1.0)
    ir = _piece([_ev(dur=1.0)], duration=1.0, controls=[{"target": "pan", "points": [[0, -1]]}])
    mix = render(ir, sr=SR, load_asset=lambda _a, _s: x).mix
    assert np.max(np.abs(mix[:, 1])) < 1e-9 and np.max(np.abs(mix[:, 0])) > 0.4


# ---------------------------------------------------------------- registry end-to-end
@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Temporary MUSICASCRIPT_HOME with one allow-listed root holding generated WAVs."""
    home = tmp_path / "mshome"
    home.mkdir()
    lib = tmp_path / "library"
    (lib / "loops").mkdir(parents=True)
    sf.write(str(lib / "loops" / "bursts.wav"), bursts(44100), 44100, subtype="PCM_24")
    sf.write(str(lib / "loops" / "tone.wav"), sine(440.0, 2.0, sr=44100), 44100, subtype="FLOAT")
    monkeypatch.setenv(assets.config.ENV_HOME, str(home))
    (home / "config.toml").write_text(f'[[roots]]\nlabel = "lib"\npath = "{lib}"\n', "utf-8")
    with assets.connect() as con:
        assets.scan_all(assets.load_roots(), con)
        return {a["name"]: a["id"] for a in assets.list_assets(con, "audio")}


def test_registry_audio_end_to_end(registry: dict[str, str]) -> None:
    hits, tone = registry["bursts"], registry["tone"]
    src = (
        'piece "reg" { tempo 120 channels 2 speakers stereo '
        f'instrument kit = sampler(asset: "{hits}") '
        "part p on kit { "
        "at 0b: audio(onset: 1, dur: 1b) "
        "at 1b: audio(onset: 3, dur: 1b, reverse: true) "
        f'at 2b: audio("{tone}", length: 0.5s, stretch: 1.5, pitch: 386.3137c) '
        f'at 4b: audio("{tone}", offset: 0.2s, length: 0.3s, loop: true, dur: 1s) '
        "azimuth: curve(0s: 30, 3s: -30) } }"
    )
    ir, _ = compile_source(src)
    text = ir.to_json()
    assert hits in text and "library" not in text and "/" not in hits
    r1 = render(ir, sr=48000, load_asset=assets.load_asset)
    r2 = render(ir, sr=48000, load_asset=assets.load_asset)
    assert np.array_equal(r1.mix, r2.mix)  # deterministic
    assert r1.report["audio_events"] == 4
    peak = float(np.max(np.abs(r1.mix)))
    assert 0.05 < peak <= CEIL + 1e-9
    # the stretched tone (2b = 1 s, 0.75 s long) is at 440 x 5/4 Hz
    seg = r1.mix[int(1.1 * 48000) : int(1.65 * 48000)].sum(axis=1)
    assert abs(1200 * np.log2(f0_hz(seg, 48000) / 550.0)) < 0.5
    # slice 1 of the bursts starts at its detected onset (0.35 s) -> first event, 0..0.5 s
    first = r1.mix[: int(0.5 * 48000)].sum(axis=1)
    assert np.max(np.abs(first[:200])) > 0.05  # attack at the slice start, not silence


def test_registry_rejects_unknown_ids_at_render(registry: dict[str, str]) -> None:
    ir = _piece([_ev(asset="audio_00000000000000000000", dur=1.0)], duration=1.0)
    with pytest.raises(assets.AssetError, match="unknown asset id"):
        render(ir, sr=48000, load_asset=assets.load_asset)


# ---------------------------------------------------------------- local_only (real library)
@pytest.mark.local_only
def test_real_library_sample_through_user_registry() -> None:
    """Uses the first audio asset of the user's own registry (MUSICASCRIPT_HOME or
    ~/.musicascript). Skips if there is no registry or no audio asset. Prints nothing about
    the asset (no names or paths)."""
    if not assets.registry_path().is_file():
        pytest.skip("no local asset registry")
    with assets.connect() as con:
        audio = assets.list_assets(con, "audio")
    if not audio:
        pytest.skip("no audio asset registered")
    aid = audio[0]["id"]
    try:
        x = assets.load_asset(aid, 48000)
    except assets.AssetError:
        pytest.skip("first registered audio asset is not readable")
    if len(x) < 4800 or float(np.max(np.abs(x))) < 1e-4:
        pytest.skip("first registered audio asset is too short or silent")
    events = [
        _ev(asset=aid, dur=1.0, length=min(1.0, len(x) / 48000)),
        _ev(asset=aid, start=1.0, dur=1.0, stretch=1.5, pitch=350, length=min(1.0, len(x) / 48000)),
        _ev(asset=aid, start=2.0, dur=1.0, slice=AudioSlice(by="count", index=1, count=4)),
        _ev(
            asset=aid,
            start=3.0,
            dur=1.0,
            reverse=True,
            loop=True,
            loop_xfade=0.02,
            length=min(0.5, len(x) / 48000),
        ),
    ]
    ir = _piece(events, duration=4.0)
    res = render(ir, sr=48000, load_asset=assets.load_asset)
    assert np.all(np.isfinite(res.mix))
    assert 1e-4 < float(np.max(np.abs(res.mix))) <= CEIL + 1e-9


# ---------------------------------------------------------------- review regressions
@pytest.mark.parametrize("field", ["dur", "fade_in", "length", "offset"])
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_ir_rejects_non_finite_audio_fields(field: str, value: float) -> None:
    """JSON Infinity / NaN must be a validation error, not an OverflowError in the renderer."""
    root = Path(__file__).resolve().parent / "fixtures" / "ir"
    data = json.loads((root / "audio_material.json").read_text("utf-8"))
    data["tracks"][0]["events"][0][field] = value
    with pytest.raises(ValidationError):
        load_ir(json.dumps(data))


@pytest.mark.parametrize(
    "sl",
    [
        AudioSlice(by="count", index=40, count=4096),
        AudioSlice(by="times", index=1, times=[0.5, 0.50000001]),
    ],
)
def test_empty_slice_is_an_error(sl: AudioSlice) -> None:
    x = sine(100.0, 1.0)
    length = 0.001 if sl.by == "count" else None
    with pytest.raises(M.MaterialError, match="slice is empty"):
        _play(x, length=length, slice=sl)


@pytest.mark.parametrize(
    ("body", "warned"),
    [
        ("at 0s: audio(dur: 100ms, fade_in: 80ms, fade_out: 10ms)", True),
        ("at 0s: audio(dur: 100ms, fade_in: 50ms, fade_out: 50ms)", False),
        ("at 0s: audio(length: 0.2s, loop: true, xfade: 150ms, dur: 1s)", True),
        ("at 0s: audio(length: 1s, slice: 0, of: 4, loop: true, xfade: 200ms, dur: 1s)", True),
        ("at 0s: audio(length: 1s, loop: true, xfade: 200ms, dur: 1s)", False),
    ],
)
def test_clamped_fades_warn(body: str, warned: bool) -> None:
    _, diags = compile_source(_src(body))
    assert ("MS296" in {d.code for d in diags}) == warned
    assert all(d.severity == "warning" for d in diags)


def test_bare_integer_pitch_warns_as_ratio() -> None:
    ir, diags = compile_source(_src("at 0s: audio(dur: 1s, pitch: 2)"))
    assert [d.code for d in diags] == ["MS297"]
    assert ir.tracks[0].events[0].pitch == pytest.approx(1200.0)  # still the ratio 2/1
    _, diags = compile_source(_src("at 0s: audio(dur: 1s, pitch: 1.5)"))
    assert diags == []
