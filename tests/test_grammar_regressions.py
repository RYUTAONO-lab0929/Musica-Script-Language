"""Regression tests for two grammar ambiguities.

- #60: a pitchless `tone <dur>` must not take the next statement's `at` as its `at <pitch>`.
- #63: a unit directly follows its number (`1b`), so a separator-less `meta` key spelled like
  a unit (`s`, `b`, `ms`, ...) is a key, not the previous value's unit. `1 b` (with a space)
  used to parse; it is now a syntax error whose hint names the fix.
"""

from __future__ import annotations

import pytest

from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.formatter import format_source
from musicascript.lang.parser import parse

UNITS = ["ms", "kHz", "hz", "Hz", "dB", "db", "st", "s", "b", "c", "%"]
KEY_UNITS = [u for u in UNITS if u != "%"]  # `%` cannot be a key name


def _piece(body: str, decls: str = "") -> str:
    return (
        f'piece "t" {{\n{decls}\n instrument i = synth.sine()\n part p on i {{\n{body}\n }}\n}}\n'
    )


def _events(src: str) -> list[tuple[float, float, float | None]]:
    ir, _ = compile_source(src)
    return [(e.start, e.dur, e.freq) for t in ir.tracks for e in t.events]  # type: ignore[union-attr]


def _syntax_error(src: str) -> str:
    with pytest.raises(MusicaError) as ei:
        compile_source(src)
    (d,) = ei.value.diagnostics
    assert d.code == "MS100"
    return d.hint or ""


# ---------------------------------------------------------------- #60: tone ... at
@pytest.mark.parametrize(
    "tone",
    ["tone 1s", "tone 1s vel 0.5", "tone 1s at A4", "tone 1s at 440hz", "tone 1s at ^2",
     "tone 1s at A4-14c", "tone 1s at choose([A4, C5])", "tone 1b"],
)  # fmt: skip
@pytest.mark.parametrize(
    "time", ["2s", "2b", "2", "2.5", ".5s", "+2s", "2000ms", "2 // comment\n :", "\n 2s"]
)
def test_tone_followed_by_at_statement(tone: str, time: str) -> None:
    colon = "" if time.endswith(":") else ":"
    src = _piece(f"  at 0s: {tone}\n  at {time}{colon} seq [C4:1b]")
    evs = _events(src)
    assert len(evs) == 2
    assert compile_source(src)[0].tracks[0].events[0].kind == "synth"


@pytest.mark.parametrize(
    "follow",
    ["repeat 2 every 1s from 2s: seq [C4:1b]", "gain: -3dB", "pan: curve(0s: -1, 2s: 1)",
     "i.release: 500ms", ""],
)  # fmt: skip
def test_pitchless_tone_followed_by_other_statements(follow: str) -> None:
    src = _piece(f"  at 0s: tone 1s\n  {follow}")
    assert sum(1 for s, _, f in _events(src) if f is None) == 1


def test_pitchless_tone_in_repeat_and_section_followed_by_at() -> None:
    src = _piece(
        "  repeat 2 every 1s from 0s: tone 0.5s\n  at 4s: tone 1s\n  at 5s: seq [C4:1b]",
        decls="",
    ).replace(
        " }\n}\n", " }\n section A { p { at 0b: tone 1s\n at 1b: tone 1s at A4 } }\n form [A]\n}\n"
    )
    evs = _events(src)
    assert len(evs) == 6
    assert sorted(s for s, _, _ in evs) == [0.0, 0.0, 1.0, 1.0, 4.0, 5.0]


def test_tone_pitch_is_still_read_after_at() -> None:
    (ev,) = _events(_piece("  at 0s: tone 1s at A4"))
    assert ev[2] == pytest.approx(440.0)
    (ev,) = _events(_piece("  at 0s: tone 1s at 220hz\n  gain: 0dB"))
    assert ev[2] == pytest.approx(220.0)


def test_at_statement_head_keeps_its_error_name() -> None:
    hint = _syntax_error(_piece("  at 0s: tone 1s\n  at 1s seq [C4:1b]"))
    assert "_AT" not in hint
    with pytest.raises(MusicaError) as ei:
        compile_source(_piece("  at 0s: seq [C4:1b] at 1s: seq [C4:1b] }"))
    assert "_AT" not in str(ei.value)


@pytest.mark.parametrize(
    ("body", "n"),
    [
        ("  at 0s: tone 1s at 440hz // tuned: A4\n  at 1s: seq [C4:1b]", 2),
        ("  at 0s: seq [C4:1b]\n  at 1s: tone 1s at 440hz // TODO: retune", 2),
        ("  at 0s: tone 1s at // 2s: x\n    A4", 1),
        ("  at 0s: tone 1s\n  at 2s // the time: two seconds\n  : seq [C4:1b]", 2),
        ("  at 0s: tone 1s\n  at // when: now\n 2s: seq [C4:1b]", 2),
    ],
)
def test_colon_inside_a_comment_never_ends_an_at_head(body: str, n: int) -> None:
    assert len(_events(_piece(body))) == n


def test_tone_pitch_comment_with_colon_at_end_of_file() -> None:
    src = 'piece "t" { instrument i = synth.sine() part p on i { at 0s: tone 1s at 440hz } }'
    assert len(_events(src + " // TODO: retune")) == 1
    assert len(_events(src + "\n// end: here")) == 1


def test_formatter_keeps_tone_followed_by_at() -> None:
    src = _piece("  at 0s: tone 1s\n  at 2s: tone 1s at A4\n  at 3s: tone 1s")
    out = format_source(src)
    assert format_source(out) == out
    assert _events(out) == _events(src)


# ---------------------------------------------------------------- #63: meta and units
@pytest.mark.parametrize("unit", KEY_UNITS)
@pytest.mark.parametrize("value", ["7", "7.5", "-3", "1b", "440hz", '"x"'])
@pytest.mark.parametrize("sep", ["", ",", ";"])
def test_meta_key_named_like_a_unit(unit: str, value: str, sep: str) -> None:
    piece = parse(_piece("  at 0s: seq [C4:1b]", decls=f" meta {{ a: {value}{sep} {unit}: 1 }}"))
    assert list(piece.meta) == ["a", unit]


@pytest.mark.parametrize("unit", UNITS)
def test_unit_directly_after_number_is_a_quantity(unit: str) -> None:
    piece = parse(_piece("  at 0s: seq [C4:1b]", decls=f" meta {{ a: 7{unit} b: 1 }}"))
    assert list(piece.meta) == ["a", "b"]
    assert getattr(piece.meta["a"], "unit", None) is not None


def test_meta_seed_followed_by_unit_named_key() -> None:
    ir, _ = compile_source(_piece("  at 0s: seq [C4:1b]", decls=" meta { seed: 7 s: 1 ms: 2 }"))
    assert ir.seed == 7 and ir.meta["s"] == 1.0 and ir.meta["ms"] == 2.0


@pytest.mark.parametrize(
    ("body", "fix"),
    [("  at 0 s: seq [C4:1b]", "0s"),
     ("  at 0s: seq [C4:1 b]", "1b"),
     ("  at 0s: seq [C4:1b]\n  gain: -3 dB\n  at 1s: seq [C4:1b]", "-3dB"),
     ("  at 0s: seq [C4:1b]\n  gain: 50 %", "50%"),
     ("  at 0s: tone 1s at 440 hz", "440hz"),
     ("  at 0s: transpose(seq [C4:1b], 7 st)", "7st"),
     ("  at 0s: transpose(seq [C4:1b], 7\n    // a comment\n    c)", "7c"),
     ("  at 0s: tone 1.5 s", "1.5s")],
)  # fmt: skip
def test_space_between_number_and_unit_is_diagnosed(body: str, fix: str) -> None:
    hint = _syntax_error(_piece(body))
    assert f"write {fix}," in hint


def test_space_before_unit_in_meta_is_diagnosed() -> None:
    hint = _syntax_error(_piece("  at 0s: seq [C4:1b]", decls=" meta { len: 7 s }"))
    assert "write 7s, not 7 s" in hint


@pytest.mark.parametrize(
    "src",
    [_piece('  at 0s: seq [C4:1b]\n  gain: "3 dB" )'),  # inside a string
     _piece("  at 0s: seq [C4:1b] // 3 dB\n  gain: )"),  # inside a comment
     _piece("  at 0s: seq [C4:1b]\n  gain: )", decls=" meta { seed: 7 s: 1 }")],
)  # fmt: skip
def test_unit_hint_only_for_real_spaced_units(src: str) -> None:
    assert "a unit must directly follow" not in _syntax_error(src)
