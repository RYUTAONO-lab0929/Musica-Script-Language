import pytest

from musicascript.lang import ast as A
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.parser import parse


def test_parses_example(hello_src: str) -> None:
    p = parse(hello_src)
    assert p.title == "Hello, MusicaScript"
    assert p.meter is not None and (p.meter.count, p.meter.unit) == (3, 4)
    assert [i.name for i in p.instruments] == ["bell", "air"]
    assert p.parts[0].route == "hall" and p.parts[1].route is None


def test_units_and_pitches() -> None:
    p = parse(
        'piece "x" { part p on i { at 1.5s: seq [C#4:0.5b, A4-31c:250ms, 440hz:1b, ^7:1b] } }'
    )
    seq = p.parts[0].items[0].event.expr
    assert isinstance(seq, A.Seq)
    n0, n1, n2, n3 = seq.items
    assert n0.pitch == A.NotePitch("C#4", 0.0, n0.pitch.span) and n0.dur.unit == "b"
    assert n1.pitch.cents == -31 and n1.dur.unit == "ms"
    assert isinstance(n2.pitch, A.HzPitch) and n2.pitch.hz == 440
    assert isinstance(n3.pitch, A.DegreePitch) and n3.pitch.degree == 7


def test_khz_and_db_normalised() -> None:
    p = parse(
        'piece "x" { instrument n = synth.noise(cutoff: 2kHz) part p on n { at 0s: tone 1s gain: -6dB } }'
    )
    q = p.instruments[0].call.args[0].value
    assert q.unit == "hz" and q.value == 2000


def test_syntax_error_has_location_and_hint() -> None:
    with pytest.raises(MusicaError) as e:
        parse('piece "x" {\n  tempo 90\n  part p on i { at 0b seq [C4:1b] }\n}')
    d = e.value.diagnostics[0]
    assert d.code == "MS100" and d.line == 3 and d.hint


def test_comments_ignored() -> None:
    p = parse('// a\npiece "x" { // b\n tempo 60 // c\n}')
    assert p.tempo and p.tempo.bpm == 60


def test_source_size_limit() -> None:
    with pytest.raises(MusicaError):
        parse('piece "x" {' + " " * 300_000 + "}")
