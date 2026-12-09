"""Real audio tests: these render actual sound with the standalone runtime (no mocks)."""

import numpy as np
import pytest

from musicascript.analysis import analyze, has_frequency, onsets
from musicascript.lang.compiler import compile_source
from musicascript.lang.stdlib import DEVICES
from musicascript.runtime.standalone.renderer import CEILING_DBFS, render

SR = 22050


def r(src: str, sr: int = SR):  # type: ignore[no-untyped-def]
    ir, _ = compile_source(src)
    return ir, render(ir, sr=sr)


def test_hello_not_silent_finite_no_clip(hello_src: str) -> None:
    ir, res = r(hello_src)
    a = analyze(res.mix, res.sr)
    assert a["finite"]
    assert a["rms_dbfs"] > -40
    assert a["peak_dbfs"] <= CEILING_DBFS + 1e-6
    assert a["duration_s"] == pytest.approx(ir.duration, abs=1 / SR)
    assert res.report["midi_used"] is False


@pytest.mark.parametrize("freq", [220.0, 440.0, 1000.0, 3000.0])
def test_specified_frequency_present(freq: float) -> None:
    _, res = r(
        f'piece "f" {{ instrument s = synth.sine() part p on s {{ at 0s: seq [{freq}hz:2s] }} }}'
    )
    assert has_frequency(res.mix, SR, freq, tol_cents=5)
    assert not has_frequency(res.mix, SR, freq * 1.5, tol_cents=5)


def test_microtone_rendered_at_right_pitch() -> None:
    _, res = r('piece "m" { instrument s = synth.sine() part p on s { at 0s: seq [A4+50c:2s] } }')
    target = 440 * 2 ** (50 / 1200)
    assert has_frequency(res.mix, SR, target, tol_cents=4)
    assert not has_frequency(res.mix, SR, 440, tol_cents=4, rel_db=-20)


def test_beat_time_matches_absolute_time() -> None:
    src = (
        'piece "b" { tempo 120 instrument s = synth.pluck(decay: 0.3s, release: 10ms) '
        "part p on s { repeat 4 every 1b from 0b: seq [A4:0.25b] } }"
    )
    _, res = r(src)
    on = onsets(res.mix, SR)
    assert len(on) >= 4
    expected = [0.0, 0.5, 1.0, 1.5]
    for e in expected:
        assert min(abs(o - e) for o in on) < 0.05


def test_gain_curve_works() -> None:
    src = (
        'piece "g" { instrument n = synth.noise() part p on n { at 0s: tone 4s '
        "gain: curve(0s: -60dB, 4s: 0dB) } }"
    )
    _, res = r(src)
    m = res.mix.mean(axis=1)
    first, last = m[: SR // 2], m[int(3 * SR) : int(3.5 * SR)]
    assert np.sqrt((last**2).mean()) > 20 * np.sqrt((first**2).mean())


def test_pan_works() -> None:
    _, left = r(
        'piece "l" { instrument s = synth.sine() part p on s { at 0s: tone 1s at 300hz pan: -1 } }'
    )
    rms = np.sqrt((left.mix**2).mean(axis=0))
    assert rms[0] > 100 * rms[1]


def test_eight_channel_azimuth() -> None:
    src = (
        'piece "a" { channels 8 instrument s = synth.sine() part p on s { at 0s: tone 2s at 300hz '
        "azimuth: 90 } }"
    )
    _, res = r(src)
    assert res.mix.shape[1] == 8
    rms = np.sqrt((res.mix**2).mean(axis=0))
    assert int(np.argmax(rms)) == 2  # 90 degrees on an 8-speaker ring = speaker index 2


def test_no_midi_sound_art_granular() -> None:
    src = (
        'piece "g" { meta { seed: 3 } instrument g = synth.granular(source: "noise", density: 120) '
        "bus v = fx.reverb(size: 0.9, mix: 0.4) part p on g -> v { at 0s: tone 5s } }"
    )
    ir, res = r(src)
    assert all(e.kind == "synth" for t in ir.tracks for e in t.events)
    assert analyze(res.mix, SR)["rms_dbfs"] > -45


def test_same_seed_is_bit_identical_and_seed_matters() -> None:
    src = (
        'piece "s" {{ meta {{ seed: {s} }} instrument g = synth.granular(density: 80) '
        "part p on g {{ at 0s: tone 2s at 500hz }} }}"
    )
    _, a = r(src.format(s=1))
    _, b = r(src.format(s=1))
    _, c = r(src.format(s=2))
    assert np.array_equal(a.mix, b.mix)
    assert not np.array_equal(a.mix, c.mix)


@pytest.mark.parametrize("kind", sorted(k for k in DEVICES if k.startswith("synth.")))
def test_every_standalone_synth_renders(kind: str) -> None:
    _, res = r(f'piece "k" {{ instrument s = {kind}() part p on s {{ at 0s: seq [A3:1s] }} }}')
    a = analyze(res.mix, SR)
    assert a["finite"] and a["rms_dbfs"] > -50, a


@pytest.mark.parametrize("kind", sorted(k for k in DEVICES if k.startswith("fx.")))
def test_every_standalone_effect_renders(kind: str) -> None:
    _, res = r(
        f'piece "e" {{ instrument s = synth.pluck() bus b = {kind}() '
        "part p on s -> b { at 0s: seq [A3:1s] } }"
    )
    assert np.all(np.isfinite(res.mix)) and np.abs(res.mix).max() > 1e-4


def test_stems_match_tracks(hello_src: str) -> None:
    ir, res = r(hello_src)
    assert set(res.stems) == {t.id for t in ir.tracks}
    for s in res.stems.values():
        assert s.shape == res.mix.shape


def test_loud_input_is_limited() -> None:
    body = ", ".join("chord [C4, E4, G4, C5, E5]:4s" for _ in range(1))
    src = (
        'piece "loud" { instrument s = synth.subtractive(resonance: 0.9) '
        "part p on s { repeat 8 every 0s from 0s: seq [" + body + "] vel 1 } }"
    )
    _, res = r(src)
    assert np.abs(res.mix).max() <= 10 ** (CEILING_DBFS / 20) + 1e-9
    assert res.report["safety_gain_db"] < 0


# ---------------------------------------------------------------- #137: Nyquist guard
def _one(inst: str, pitch: str = "20000hz", extra: str = "") -> str:
    return (
        f'piece "n" {{ instrument s = {inst} part p on s {{ {extra} at 0s: seq [{pitch}:0.5s] }} }}'
    )


@pytest.mark.parametrize(
    "inst", ["synth.sine()", "synth.fm(ratio: 1, index: 1)", "synth.subtractive()"]
)
def test_voice_above_nyquist_is_not_synthesised(inst: str) -> None:
    """20 kHz at 22.05 kHz used to alias to 2050 Hz; now silent and reported."""
    _, res = r(_one(inst))
    assert np.abs(res.mix).max() == 0.0
    kind = inst.split("(")[0]
    assert res.report["warnings"] == [
        f"1 voice(s) of {kind} at or above the Nyquist frequency (11025 Hz at 22050 Hz) were "
        "not synthesised (they would alias to a wrong pitch)"
    ]


def test_voice_above_nyquist_at_22k_still_plays_at_48k() -> None:
    _, res = r(_one("synth.sine()"), sr=48000)
    assert has_frequency(res.mix, 48000, 20000.0, tol_cents=5)
    assert "warnings" not in res.report


def test_fm_modulator_above_nyquist_is_removed() -> None:
    """4 kHz x ratio 3 = 12 kHz > 11025 Hz: the carrier plays alone, without the aliased
    sidebands (the modulator would alias to 10050 Hz, giving sidebands at 6050 Hz, ...)."""
    _, res = r(_one("synth.fm(ratio: 3, index: 2)", "4000hz"))
    assert has_frequency(res.mix, SR, 4000.0, tol_cents=5)
    assert not has_frequency(res.mix, SR, 6050.0, tol_cents=20, rel_db=-60)
    assert res.report["warnings"] == [
        "1 synth.fm voice(s) had a modulator (pitch x ratio) at or above the Nyquist "
        "frequency (11025 Hz at 22050 Hz); the carrier plays unmodulated there"
    ]
    # the same voice at 48 kHz keeps its modulator (12 kHz < 24 kHz)
    _, hi = r(_one("synth.fm(ratio: 3, index: 2)", "4000hz"), sr=48000)
    assert "warnings" not in hi.report
    assert has_frequency(hi.mix, 48000, 4000.0 + 12000.0, tol_cents=5, rel_db=-40)


def test_fm_modulator_curve_crossing_nyquist_is_removed_only_above_it() -> None:
    src = _one("synth.fm(ratio: 1, index: 2)", "4000hz", "ratio: curve(0s: 1, 0.5s: 4)")
    _, res = r(src)
    assert res.report["warnings"][0].startswith("1 synth.fm voice(s) had a modulator")
    # the first part (ratio below 11025 / 4000 = 2.76) is still modulated: not a pure sine
    plain = r(_one("synth.sine()", "4000hz"))[1].mix
    n = len(res.mix) // 4
    assert np.abs(res.mix[:n] - plain[:n]).max() > 0.01


# ---------------------------------------------------------------- #147: one Nyquist threshold
def test_additive_voice_with_every_partial_above_nyquist_is_counted() -> None:
    """Additive used to be silent here without a word; now it is reported like the others."""
    _, res = r(_one("synth.additive()"))
    assert np.abs(res.mix).max() == 0.0
    assert res.report["warnings"] == [
        "1 voice(s) of synth.additive at or above the Nyquist frequency (11025 Hz at 22050 Hz) "
        "were not synthesised (they would alias to a wrong pitch)"
    ]


def test_additive_with_a_partial_below_nyquist_plays_without_warning() -> None:
    """4 kHz: partial 2 (8 kHz) stays, partials 3 and 4 (12, 16 kHz) are dropped; the voice
    sounds, so nothing is counted (partial-level drops are not warnings)."""
    _, res = r(_one("synth.additive()", "4000hz"))
    assert has_frequency(res.mix, SR, 4000.0, tol_cents=5)
    assert has_frequency(res.mix, SR, 8000.0, tol_cents=5, rel_db=-40)
    assert "warnings" not in res.report


def test_additive_partial_just_below_nyquist_is_now_kept() -> None:
    """The threshold is sr/2 for every synth: 10.6 kHz (0.96 x 11025 Hz) used to be dropped
    by additive's 0.95 x sr/2 margin while synth.sine played it."""
    src = _one("synth.additive(partials: [1])", "10600hz")
    _, res = r(src)
    assert has_frequency(res.mix, SR, 10600.0, tol_cents=5)
    assert "warnings" not in res.report
    sine = r(_one("synth.sine()", "10600hz"))[1]
    assert has_frequency(sine.mix, SR, 10600.0, tol_cents=5)


def test_additive_partials_threshold_is_nyquist() -> None:
    from musicascript.runtime.standalone import dsp

    kept = dsp.additive_partials(1000.0, 22050, [1.0, 0.0, 1.0] + [1.0] * 8, 0.0)
    assert [k for k, _, _ in kept] == [1, 3, 4, 5, 6, 7, 8, 9, 10, 11]  # 11 kHz < 11025 Hz
    assert dsp.additive_partials(11025.0, 22050, [1.0], 0.0) == []


def test_fade_gate_reaches_zero_where_off_starts() -> None:
    from musicascript.runtime.standalone import dsp

    off = np.zeros(20, dtype=bool)
    off[10:14] = True
    g = dsp.fade_gate(off, 4)
    assert np.array_equal(g[10:14], np.zeros(4))
    assert np.allclose(g[6:10], [1.0, 0.75, 0.5, 0.25]) and np.allclose(
        g[14:18], [0.25, 0.5, 0.75, 1.0]
    )
    assert np.array_equal(g[:6], np.ones(6)) and np.array_equal(g[18:], np.ones(2))
    assert np.array_equal(dsp.fade_gate(np.zeros(5, dtype=bool), 4), np.ones(5))


def test_fm_ratio_curve_crossing_nyquist_fades_the_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """The renderer passes dsp.fm an index that is 0 wherever the modulator is at or above
    sr/2 and that never steps by more than index / (FM_GUARD_FADE x sr) per sample."""
    from musicascript.runtime.standalone import dsp, renderer

    seen: list[tuple[np.ndarray, np.ndarray]] = []
    real_fm = dsp.fm

    def spy(freq, n, sr, ratio, index, index_decay):  # type: ignore[no-untyped-def]
        seen.append((np.asarray(ratio) * freq, np.broadcast_to(index, (n,)).copy()))
        return real_fm(freq, n, sr, ratio, index, index_decay)

    monkeypatch.setattr(renderer.dsp, "fm", spy)
    _, res = r(_one("synth.fm(ratio: 1, index: 2)", "4000hz", "ratio: curve(0s: 1, 0.5s: 4)"))
    ((mod, index),) = seen
    above = mod >= SR / 2
    assert above.any() and (~above).any()
    assert np.all(index[above] == 0.0)
    assert np.abs(np.diff(index)).max() <= 2.0 / round(renderer.FM_GUARD_FADE * SR) + 1e-12
    assert res.report["warnings"][0].startswith("1 synth.fm voice(s) had a modulator")


def test_fm_fade_removes_the_click_of_switching_the_modulator_off() -> None:
    """Measured splatter (#147): ratio steps 2.7 -> 2.8 (10.8 kHz -> 11.2 kHz modulator at
    22.05 kHz). Energy in bins quiet in both steady states, worst 256-sample frame around the
    step: the old switch gives about -30 dB re the peak bin, the 10 ms fade about -46 dB."""
    from musicascript.runtime.standalone import dsp, renderer

    n, c, f = SR, SR // 2, 4000.0
    ratio = np.where(np.arange(n) < c, 2.7, 2.8)
    above = ratio * f >= SR / 2
    switch = dsp.fm(f, n, SR, ratio, np.where(above, 0.0, 2.0), 0)
    gate = dsp.fade_gate(above, round(renderer.FM_GUARD_FADE * SR))
    fade = dsp.fm(f, n, SR, ratio, 2.0 * gate, 0)
    w, win = 256, np.hanning(256)

    def spec(x: np.ndarray, at: int) -> np.ndarray:
        return np.abs(np.fft.rfft(x[at - w // 2 : at + w // 2] * win)) ** 2

    ref = spec(switch, c - 4000) + spec(switch, c + 4000)
    quiet = ref < ref.max() * 1e-6

    def worst(x: np.ndarray) -> float:
        frames = range(c - 600, c + 300, 8)
        return max(float(10 * np.log10(spec(x, a)[quiet].sum() / ref.max())) for a in frames)

    assert worst(switch) > -35
    assert worst(fade) < -42
