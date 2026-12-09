"""Continuous parameter control (issue #10): curves on instrument and bus-effect parameters.

Real renders with the standalone runtime and measured features, no mocks.
"""

from pathlib import Path

import numpy as np
import pytest

from musicascript.ir import load_ir
from musicascript.lang.compiler import check_source, compile_source
from musicascript.lang.stdlib import DEVICES
from musicascript.runtime.standalone import dsp
from musicascript.runtime.standalone.renderer import CEILING_DBFS, CONTINUOUS_PARAMS, render

SR = 22050
ROOT = Path(__file__).resolve().parents[1]


def r(src: str):  # type: ignore[no-untyped-def]
    ir, _ = compile_source(src)
    return ir, render(ir, sr=SR)


def centroid(x: np.ndarray, t0: float, t1: float) -> float:
    seg = x[int(t0 * SR) : int(t1 * SR)]
    seg = seg.mean(axis=1) if seg.ndim == 2 else seg
    sp = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    f = np.fft.rfftfreq(len(seg), 1 / SR)
    return float((sp * f).sum() / sp.sum())


def rms_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(x**2)) + 1e-12))


def centroids(x: np.ndarray, seconds: int) -> list[float]:
    return [centroid(x, a, a + 1) for a in range(seconds)]


# ------------------------------------------------------------------ contract
def test_runtime_continuous_set_matches_stdlib() -> None:
    declared = {
        k: frozenset(p for p, spec in params.items() if spec.continuous)
        for k, params in DEVICES.items()
    }
    declared = {k: v for k, v in declared.items() if v}
    assert declared == CONTINUOUS_PARAMS


# ------------------------------------------------------------------ instruments
@pytest.mark.parametrize(
    ("inst", "ctl"),
    [
        ('synth.subtractive(wave: "saw", resonance: 0.1)', "cutoff"),
        ('synth.noise(color: "white")', "cutoff"),
    ],
)
def test_cutoff_sweep_moves_spectral_centroid(inst: str, ctl: str) -> None:
    """Within ONE sustained tone (a single onset) the centroid follows the cutoff curve."""
    _, res = r(
        f'piece "c" {{ length 6s instrument s = {inst} part p on s {{ '
        f"at 0s: tone 6s at 110hz {ctl}: curve(0s: 200hz, 6s: 8kHz) interp exp }} }}"
    )
    c = centroids(res.mix, 6)
    assert all(b > a * 1.2 for a, b in zip(c, c[1:], strict=False)), c
    assert c[-1] > 5 * c[0], c


def test_cutoff_down_sweep_and_static_baseline() -> None:
    src = (
        'piece "c" {{ length 6s instrument s = synth.subtractive(wave: "saw", resonance: 0.1) '
        "part p on s {{ at 0s: tone 6s at 110hz {c} }} }}"
    )
    _, down = r(src.format(c="cutoff: curve(0s: 8kHz, 6s: 200hz) interp exp"))
    c = centroids(down.mix, 6)
    assert all(b < a for a, b in zip(c, c[1:], strict=False)), c
    _, static = r(src.format(c=""))
    s = centroids(static.mix, 6)
    assert max(s) - min(s) < 0.01 * s[0], s  # no curve -> no movement


def test_fm_index_curve_brightens_one_tone() -> None:
    _, res = r(
        'piece "f" { length 6s instrument s = synth.fm(ratio: 1, index: 0) part p on s { '
        "at 0s: tone 6s at 110hz index: curve(0s: 0, 6s: 12) } }"
    )
    c = centroids(res.mix, 6)
    assert c[-1] > 3 * c[0], c


def test_granular_density_curve_fills_gaps() -> None:
    _, res = r(
        'piece "g" { meta { seed: 4 } length 6s instrument g = synth.granular(source: "sine", '
        "grain: 20ms, density: 2, spread: 0) part p on g { at 0s: tone 6s at 500hz "
        "density: curve(0s: 2, 6s: 400) interp exp } }"
    )
    m = np.abs(res.mix).max(axis=1)
    silent_first = float(np.mean(m[:SR] < 1e-6))
    silent_last = float(np.mean(m[5 * SR : 6 * SR] < 1e-6))
    assert silent_first > 0.5 and silent_last < 0.05, (silent_first, silent_last)


def test_constant_curve_equals_static_param() -> None:
    a = r(
        'piece "a" { instrument s = synth.subtractive(cutoff: 900hz) part p on s { '
        "at 0s: seq [A2:1s, E3:1s] cutoff: 900hz } }"
    )[1]
    b = r(
        'piece "a" { instrument s = synth.subtractive(cutoff: 900hz) part p on s { '
        "at 0s: seq [A2:1s, E3:1s] } }"
    )[1]
    assert np.max(np.abs(a.mix - b.mix)) < 1e-12


# ------------------------------------------------------------------ bus effects
REVERB = (
    'piece "r" {{ length 8s instrument s = synth.pluck(decay: 0.2s, release: 20ms) '
    "bus b = fx.reverb(size: 0.85, mix: 0) {{ {c} }} "
    "part p on s -> b {{ repeat 8 every 1s from 0s: seq [A3:0.05s] }} }}"
)


def test_reverb_mix_curve_changes_wet_energy_over_time() -> None:
    """Identical plucks every second; the reverb tail (0.5..1 s after each pluck, where the
    dry pluck has decayed) grows as reverb.mix ramps 0 -> 1."""
    _, res = r(REVERB.format(c="reverb.mix: curve(0s: 0, 8s: 1)"))
    tails = [rms_db(res.mix[int((k + 0.5) * SR) : (k + 1) * SR]) for k in range(8)]
    assert tails[-1] - tails[1] > 6, tails
    assert np.mean(tails[5:]) > np.mean(tails[1:4]) + 3, tails
    _, dry = r(REVERB.format(c=""))
    dry_tails = [rms_db(dry.mix[int((k + 0.5) * SR) : (k + 1) * SR]) for k in range(8)]
    assert tails[-1] > dry_tails[-1] + 20, (tails, dry_tails)


def test_constant_bus_curve_equals_static_effect_param() -> None:
    src = (
        'piece "r" {{ instrument s = synth.pluck() bus b = fx.reverb(mix: {m}) | '
        "fx.delay(time: 0.2s, feedback: 0.3, mix: 0.3) {{ {c} }} "
        "part p on s -> b {{ at 0s: seq [A3:0.5s, C4:0.5s] }} }}"
    )
    a = r(src.format(m=0.0, c="reverb.mix: 0.4 delay.feedback: 0.3"))[1]
    b = r(src.format(m=0.4, c=""))[1]
    assert np.max(np.abs(a.mix - b.mix)) < 1e-9


def test_bus_lowpass_cutoff_curve_moves_centroid() -> None:
    _, res = r(
        'piece "l" { length 6s instrument n = synth.noise(color: "white") '
        "bus b = fx.lowpass() { lowpass.cutoff: curve(0s: 8kHz, 6s: 200hz) interp exp } "
        "part p on n -> b { at 0s: tone 6s } }"
    )
    c = centroids(res.mix, 6)
    assert all(b < a for a, b in zip(c, c[1:], strict=False)), c
    assert c[0] > 5 * c[-1], c


@pytest.mark.parametrize(
    "ctl",
    [
        "delay.feedback: curve(0s: 0, 4s: 0.9)",
        "delay.mix: curve(0s: 0, 4s: 1)",
        "gain.level: curve(0s: -40dB, 4s: 0dB)",
        "saturate.drive: curve(0s: 0dB, 4s: 30dB)",
        "highpass.cutoff: curve(0s: 50hz, 4s: 3kHz)",
        "reverb.size: curve(0s: 0, 4s: 1)",
        "reverb.damp: curve(0s: 0, 4s: 1)",
    ],
)
def test_every_continuous_effect_param_renders_and_changes_output(ctl: str) -> None:
    sel = ctl.split(".")[0]
    chain = {
        "delay": "fx.delay(time: 0.1s)",
        "gain": "fx.gain()",
        "saturate": "fx.saturate()",
        "highpass": "fx.highpass()",
        "reverb": "fx.reverb()",
    }[sel]
    src = (
        'piece "e" {{ length 4s instrument s = synth.subtractive() bus b = {chain} {{ {c} }} '
        "part p on s -> b {{ repeat 8 every 0.5s from 0s: seq [A2:0.2s] }} }}"
    )
    _, mod = r(src.format(chain=chain, c=ctl))
    _, ref = r(src.format(chain=chain, c=""))
    assert np.all(np.isfinite(mod.mix))
    assert np.abs(mod.mix).max() <= 10 ** (CEILING_DBFS / 20) + 1e-9
    assert np.max(np.abs(mod.mix - ref.mix)) > 1e-3


# ------------------------------------------------------------------ diagnostics
BUS_SRC = (
    'piece "d" {{ instrument s = synth.sine() bus b = fx.reverb() | fx.lowpass() | fx.lowpass() '
    "{{ {c} }} part p on s -> b {{ at 0s: tone 1s }} }}"
)


@pytest.mark.parametrize(
    ("ctl", "code"),
    [
        ("reverb.time: 0.3", "MS280"),  # unknown param of a known effect
        ("reverb.wetness: 0.3", "MS280"),
        ("chorus.mix: 0.3", "MS286"),  # effect not in this bus
        ("lowpass.cutoff: 300hz", "MS286"),  # ambiguous: two lowpasses
        ("lowpass_3.cutoff: 300hz", "MS286"),
        ("reverb.mix: 3dB", "MS282"),  # wrong unit
        ("reverb.mix: curve(0s: 0, 1s: 2)", "MS284"),  # out of range
        ("reverb.mix: 0.1 reverb.mix: 0.2", "MS288"),  # duplicate
    ],
)
def test_invalid_bus_targets_give_diagnostics(ctl: str, code: str) -> None:
    diags = check_source(BUS_SRC.format(c=ctl))
    assert code in {d.code for d in diags if d.severity == "error"}, diags


def test_delay_time_is_not_continuously_controllable() -> None:
    src = (
        'piece "d" { instrument s = synth.sine() bus b = fx.delay() { delay.time: 0.2s } '
        "part p on s -> b { at 0s: tone 1s } }"
    )
    assert "MS287" in {d.code for d in check_source(src)}


def test_indexed_selector_and_ir_device_ids() -> None:
    ir, diags = compile_source(
        BUS_SRC.format(c="lowpass_2.cutoff: curve(0s: 200hz, 1s: 2kHz) reverb.mix: 50%")
    )
    assert not [d for d in diags if d.severity == "error"]
    ctl = {c.device: c for c in ir.buses[0].controls}
    assert ctl["b.2"].target == "cutoff" and ctl["b.2"].unit == "Hz"
    assert ctl["b.0"].target == "mix" and ctl["b.0"].points == [(0.0, 0.5)]


def test_invalid_part_target_and_onset_warning() -> None:
    src = 'piece "d" {{ instrument s = synth.fm() part p on s {{ at 0s: tone 1s {c} }} }}'
    assert "MS280" in {d.code for d in check_source(src.format(c="cutoff: 300hz"))}
    warn = [d for d in check_source(src.format(c="attack: 10ms")) if d.code == "MS285"]
    assert warn and warn[0].severity == "warning"
    assert not [d for d in check_source(src.format(c="index: curve(0s: 1, 1s: 9)"))]


def test_ir_rejects_bus_control_without_matching_device() -> None:
    ir, _ = compile_source(BUS_SRC.format(c="reverb.mix: 0.5"))
    data = ir.model_dump(mode="json")
    data["buses"][0]["controls"][0]["device"] = "nowhere"
    with pytest.raises(ValueError, match="must name one of the bus.s effects"):
        load_ir(__import__("json").dumps(data))


# ------------------------------------------------------------------ dsp details
def test_tv_filter_matches_lfilter_when_constant() -> None:
    from scipy import signal

    x = np.random.default_rng(0).standard_normal(5000)
    b, a = dsp.rbj_biquad("lowpass", np.full(1, 1000.0), 0.7, SR)
    nb = int(np.ceil(5000 / dsp.CONTROL_BLOCK))
    y = dsp.tv_filter(x, np.repeat(b, nb, axis=0), np.repeat(a, nb, axis=0))
    assert np.max(np.abs(y - signal.lfilter(b[0], a[0], x))) < 1e-12


def test_example_renders() -> None:
    src = (ROOT / "examples" / "param_control.msc").read_text(encoding="utf-8")
    ir, res = r(src)
    assert any(b.controls for b in ir.buses)
    assert np.abs(res.mix).max() <= 10 ** (CEILING_DBFS / 20) + 1e-9
    assert rms_db(res.mix) > -40


# ------------------------------------------------------------------ review fixes (PR #43)
def _saw(n: int, sr: int = 48000) -> np.ndarray:
    return dsp.oscillator("saw", 110, n, sr)


@pytest.mark.parametrize(("lo", "hi"), [(15000, 100), (8000, 200), (100, 15000), (200, 8000)])
@pytest.mark.parametrize("res", [0.2, 0.95])
def test_cutoff_step_has_no_transient(lo: int, hi: int, res: float) -> None:
    """A cutoff step must not overshoot the louder of the two static filters by > 1 dB
    (carrying the raw lfilter state across the change gave +18.9 dB for 15 kHz -> 100 Hz)."""
    sr, n = 48000, 48000
    x = _saw(n, sr)
    fc = np.where(np.arange(n) < n // 2, float(lo), float(hi))
    y = dsp.resonant_lowpass(x, sr, fc, res)
    ref = max(
        np.abs(dsp.resonant_lowpass(x, sr, float(lo), res)).max(),
        np.abs(dsp.resonant_lowpass(x, sr, float(hi), res)).max(),
    )
    assert 20 * np.log10(np.abs(y).max() / ref) < 1.0


def test_extreme_cutoff_jumps_stay_bounded() -> None:
    sr, n = 48000, 96000
    x = dsp.oscillator("saw", 55, n, sr)
    fc = np.where((np.arange(n) // 480) % 2 == 0, 20.0, 20000.0)  # 20 Hz <-> 20 kHz / 10 ms
    y = dsp.resonant_lowpass(x, sr, fc, 0.95)
    static = np.abs(dsp.resonant_lowpass(x, sr, 20000.0, 0.95)).max()
    assert np.abs(y).max() < 1.25 * static  # was 128 with state carry (static 1.24)


@pytest.mark.parametrize("kind", ["lowpass", "highpass"])
def test_tv_biquad_equals_static_filter_when_constant(kind: str) -> None:
    sr = 48000
    x = np.random.default_rng(1).standard_normal((4000, 2))
    y = dsp.butter(x, sr, dsp.BlockCurve(np.full(dsp.n_blocks(4000), 1000.0)), kind)
    y0 = dsp.butter(x, sr, np.full(4000, 1000.0), kind)  # constant array -> static path
    ref = dsp.tv_biquad(x, kind, np.full(dsp.n_blocks(4000), 1000.0), 1 / np.sqrt(2), sr)
    assert np.max(np.abs(y - ref)) < 1e-12 and np.max(np.abs(y0 - ref)) < 1e-9


def test_cutoff_step_rms_matches_static_in_part_and_bus() -> None:
    sr = 22050

    def rms(src: str) -> tuple[float, float]:
        ir, _ = compile_source(src)
        res = render(ir, sr=sr)
        return rms_db(res.mix[2 * sr : 4 * sr]), float(res.report["safety_gain_db"])  # type: ignore[arg-type]

    part = (
        'piece "x" {{ length 4s instrument s = synth.subtractive(wave: "saw", resonance: 0.2, '
        "cutoff: 100hz) part p on s {{ at 0s: tone 4s at 110hz {c} }} }}"
    )
    st, _ = rms(part.format(c=""))
    st2, _ = rms(part.format(c="cutoff: curve(0s: 15kHz, 1s: 100hz) interp step"))
    assert abs(st - st2) < 0.5, (st, st2)
    bus = (
        'piece "y" {{ length 4s instrument s = synth.subtractive(wave: "saw", cutoff: 20kHz) '
        "bus b = fx.lowpass(cutoff: 100hz) {{ {c} }} part p on s -> b {{ at 0s: tone 4s at 110hz }} }}"
    )
    b1, g1 = rms(bus.format(c=""))
    b2, g2 = rms(bus.format(c="lowpass.cutoff: curve(0s: 18kHz, 1s: 100hz) interp step"))
    assert abs(b1 - b2) < 0.5 and abs(g1 - g2) < 0.5, (b1, b2, g1, g2)


def test_bus_chain_and_dsp_loops_honour_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from musicascript.runtime.standalone import renderer

    past = time.monotonic() - 1.0
    x = np.random.default_rng(0).standard_normal((48000, 2))
    with pytest.raises(dsp.DeadlineExceeded):
        dsp.tv_biquad(
            x, "lowpass", np.linspace(100, 9000, dsp.n_blocks(48000)), 0.7, 48000, deadline=past
        )
    with pytest.raises(dsp.DeadlineExceeded):
        dsp.reverb(x, 48000, 0.5, 0.5, 0.5, deadline=past)
    ir, _ = compile_source(BUS_SRC.format(c="reverb.mix: curve(0s: 0, 1s: 1)"))
    with pytest.raises(dsp.DeadlineExceeded):
        renderer._bus_chain(x, ir.buses[0], 48000, deadline=past)
    monkeypatch.setattr(renderer, "MAX_RENDER_SECONDS_WALL", -1.0)
    with pytest.raises(renderer.RenderError, match="wall-clock"):
        render(ir, sr=SR)


def test_stems_optional_and_single_track_bus_reuses_output() -> None:
    ir, _ = compile_source(REVERB.format(c="reverb.mix: curve(0s: 0, 8s: 1)"))
    with_stems = render(ir, sr=SR)
    without = render(ir, sr=SR, stems=False)
    assert without.stems == {}
    assert np.array_equal(with_stems.mix, without.mix)
    assert np.array_equal(with_stems.stems["p"], with_stems.mix)


def test_bus_caps_diagnostic() -> None:
    chain = " | ".join(["fx.gain()"] * 17)
    src = (
        f'piece "c" {{ instrument s = synth.sine() bus b = {chain} '
        "part p on s -> b { at 0s: tone 1s } }"
    )
    assert "MS905" in {d.code for d in check_source(src)}


@pytest.mark.parametrize(
    ("inst", "ctl"),
    [
        ("synth.granular(density: 40)", "density: 40"),
        ("synth.granular(grain: 50ms)", "grain: 50ms"),
        ("synth.fm(ratio: 1.5)", "ratio: 1.5"),
        ("synth.fm(index: 3)", "index: 3"),
        ("synth.noise(cutoff: 900hz)", "cutoff: 900hz"),
        ("synth.subtractive(resonance: 0.5)", "resonance: 0.5"),
    ],
)
def test_constant_curve_equals_static_for_every_instrument(inst: str, ctl: str) -> None:
    src = (
        'piece "a" {{ meta {{ seed: 1 }} instrument s = {i} part p on s {{ '
        "at 0s: tone 2s at 300hz {c} }} }}"
    )
    a = r(src.format(i=inst, c=ctl))[1]
    b = r(src.format(i=inst, c=""))[1]
    assert np.max(np.abs(a.mix - b.mix)) < 1e-12


def test_block_rate_params_are_not_materialised_per_sample() -> None:
    from musicascript.ir.models import ControlCurve
    from musicascript.runtime.standalone.renderer import param_signal

    c = ControlCurve(target="cutoff", points=[(0.0, 100.0), (10.0, 5000.0)])
    v = param_signal(c, 480000, 48000, 0, block_rate=True)
    assert isinstance(v, dsp.BlockCurve) and v.values.shape == (480000 // dsp.CONTROL_BLOCK,)
    assert param_signal(c.model_copy(update={"points": [(0.0, 7.0)]}), 1000, 48000) == 7.0


def test_ir_rejects_duplicate_controls_and_future_fields_in_old_docs() -> None:
    import json

    from musicascript.ir import MigrationError

    ir, _ = compile_source(BUS_SRC.format(c="reverb.mix: 0.5"))
    data = ir.model_dump(mode="json")
    data["buses"][0]["controls"].append(dict(data["buses"][0]["controls"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        load_ir(json.dumps(data))
    ir2, _ = compile_source(
        'piece "t" { instrument s = synth.sine() part p on s { at 0s: tone 1s pan: 0.2 } }'
    )
    d2 = ir2.model_dump(mode="json")
    d2["tracks"][0]["controls"].append(dict(d2["tracks"][0]["controls"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        load_ir(json.dumps(d2))
    old = ir.model_dump(mode="json")
    old["schema_version"] = "0.1.0"
    with pytest.raises(MigrationError, match="0.1.0 has no Bus.controls"):
        load_ir(json.dumps(old))
    old2 = ir2.model_dump(mode="json")
    old2["schema_version"] = "0.1.0"
    old2["buses"] = []
    with pytest.raises(MigrationError, match="ControlCurve.device"):
        load_ir(json.dumps(old2))


def test_time_controls_accept_beats() -> None:
    ir, diags = compile_source(
        'piece "b" { tempo 120 instrument g = synth.granular() part p on g { '
        "at 0s: tone 2s grain: curve(0s: 0.1b, 1s: 0.5b) } }"
    )
    assert not [d for d in diags if d.severity == "error"]
    assert ir.tracks[0].controls[0].points == [(0.0, 0.05), (1.0, 0.25)]


@pytest.mark.parametrize(
    "patch",
    [
        {"buses": 5},
        {"buses": [5, "x"]},
        {"tracks": 7},
        {"tracks": [{"id": "t", "instrument": "x", "controls": 7}]},
        {"tracks": [{"id": "t", "instrument": "x", "controls": [3]}]},
        {"tracks": ["t"]},
    ],
)
def test_malformed_010_documents_raise_validation_errors_not_type_errors(
    patch: dict[str, object],
) -> None:
    import json

    data = json.loads((ROOT / "tests" / "fixtures" / "ir" / "hello.json").read_text())
    assert data["schema_version"] == "0.1.0"
    data.update(patch)
    with pytest.raises(ValueError):  # MigrationError and pydantic ValidationError
        load_ir(json.dumps(data))
