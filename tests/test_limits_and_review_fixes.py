"""Regression tests for review findings on PR #34 (resource limits, timing, stems)."""

import time

import numpy as np
import pytest

from musicascript.lang.compiler import check_source, compile_source
from musicascript.runtime.standalone.renderer import render


def codes(src: str) -> list[str]:
    return [d.code for d in check_source(src)]


def test_long_tone_beyond_limit_is_rejected_even_with_length() -> None:
    src = 'piece "x" { length 2s instrument s = synth.sine() part p on s { at 0s: tone 100000s } }'
    assert "MS904" in codes(src)


def test_augmented_note_beyond_limit_is_rejected() -> None:
    src = (
        'piece "x" { length 2s instrument s = synth.sine() '
        "part p on s { at 0s: augment(seq [C4:1s], 100000000) } }"
    )
    assert "MS904" in codes(src)


def test_nested_loop_is_stopped_before_materialising() -> None:
    src = (
        'piece "x" { let a = seq [C4:1ms] instrument s = synth.sine() '
        "part p on s { at 0s: loop(loop(loop(a, 2000), 2000), 2000) } }"
    )
    t0 = time.monotonic()
    assert "MS901" in codes(src)
    assert time.monotonic() - t0 < 2.0


def test_voice_is_clamped_to_piece_end() -> None:
    # 1 s piece, note with 30 s release: render must stay small and fast
    src = (
        'piece "x" { length 1s instrument s = synth.sine(release: 30s) '
        "part p on s { at 0.5s: seq [A4:0.4s] } }"
    )
    ir, _ = compile_source(src)
    t0 = time.monotonic()
    res = render(ir, sr=22050)
    assert res.mix.shape[0] == 22050 and time.monotonic() - t0 < 2.0


def test_parameter_curve_cost_independent_of_position() -> None:
    src = (
        'piece "x" {{ instrument s = synth.subtractive() part p on s {{ '
        "repeat 200 every 1s from 0s: seq [A3:100ms] {c} }} }}"
    )
    ir_c, _ = compile_source(src.format(c="cutoff: curve(0s: 200hz, 200s: 8000hz)"))
    t0 = time.monotonic()
    render(ir_c, sr=22050)
    assert time.monotonic() - t0 < 10.0


def test_repeat_mixed_units_under_tempo_ramp() -> None:
    def starts(frm: str) -> list[float]:
        src = (
            f'piece "r" {{ tempo 60 -> 120 over 8b instrument s = synth.sine() '
            f"part p on s {{ repeat 4 every 2b from {frm}: seq [A4:0.1s] }} }}"
        )
        return [e.start for e in compile_source(src)[0].tracks[0].events]

    assert starts("0s") == pytest.approx(starts("0b"))


def test_negative_tempo_ramp_rejected() -> None:
    src = (
        'piece "x" { tempo 60 -> 120 over -8b instrument s = synth.sine() '
        "part p on s { at 0s: tone 1s } }"
    )
    assert "MS211" in codes(src)


def test_stems_sum_to_mix_on_linear_bus() -> None:
    src = (
        'piece "x" { instrument s = synth.sine() bus b = fx.reverb(mix: 0.4) | fx.gain(level: -6dB) '
        "part a on s -> b { at 0s: seq [A4:1s] } part c on s -> b { at 0s: seq [E5:1s] } }"
    )
    ir, _ = compile_source(src)
    res = render(ir, sr=22050)
    total = sum(res.stems.values())
    assert np.max(np.abs(total - res.mix)) < 1e-9


def test_stems_are_solo_through_bus_on_nonlinear_bus() -> None:
    src = (
        'piece "x" { instrument s = synth.sine() bus b = fx.saturate(drive: 24dB) '
        "part a on s -> b { at 0s: seq [A4:1s] } part c on s -> b { at 0s: seq [E5:1s] } }"
    )
    ir, _ = compile_source(src)
    res = render(ir, sr=22050)
    # documented: non-linear bus => stems do not sum to the mix
    assert np.max(np.abs(sum(res.stems.values()) - res.mix)) > 0.05
