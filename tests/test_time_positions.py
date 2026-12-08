"""Issue #91: event positions before the start of the piece/section, or too large to be a
finite time, are MS232 diagnostics (never a raw pydantic ValidationError or ValueError)."""

import json
from pathlib import Path

import pytest

from musicascript.cli import main
from musicascript.ir.models import NoteEvent
from musicascript.lang.compiler import TempoMap, check_source, compile_source
from musicascript.lang.diagnostics import Diagnostic

HEAD = 'piece "t" {{\n  tempo {tempo}\n  instrument s = synth.sine()\n  {body}\n}}\n'
BIG = "9" * 308  # finite literal; at 30 bpm it overflows to an infinite number of seconds


def diags(body: str, tempo: str = "90") -> list[Diagnostic]:
    return check_source(HEAD.format(tempo=tempo, body=body))


def ms232(ds: list[Diagnostic]) -> list[Diagnostic]:
    found = [d for d in ds if d.code == "MS232"]
    assert len(found) == 1, [(d.code, d.message) for d in ds]
    d = found[0]
    assert d.severity == "error" and d.line > 0 and d.hint
    return found


@pytest.mark.parametrize(
    "body,tempo,where",
    [
        # top-level parts, every time unit, constant tempo and a ramp
        ("part p on s { at -1s: seq [C4:1b] }", "90", "-1s"),
        ("part p on s { at -1b: seq [C4:1b] }", "90", "-1b"),
        ("part p on s { at -5ms: tone 1s }", "90", "-5ms"),
        ("part p on s { at -5b: seq [C4:1b] }", "60 -> 120 over 4b", "-5b"),
        ("part p on s { at -0.5s: chord [C4, E4]:1b }", "90", "-0.5s"),
        ('part p on s { at -1s: audio("x", dur: 1s) }', "90", "-1s"),
        # repeat: negative start, and relative offsets summing below 0
        ("part p on s { repeat 2 every 1s from -1s: seq [C4:1b] }", "90", "-1s"),
        ("part p on s { repeat 3 every -1s from 1s: seq [C4:1b] }", "90", "repetition 3"),
        ("part p on s { repeat 3 every -1b from 1s: seq [C4:1b] }", "90", "repetition 3"),
        (
            "part p on s { repeat 3 every -3b from 1s: seq [C4:1b] }",
            "60 -> 120 over 4b",
            "repetition 2",
        ),
        # choose() and def calls in the placed event
        ("part p on s { at -1s: seq [choose([C4, D4]):1b] }", "90", "-1s"),
        ("part p on s { at -1s: choose([seq [C4:1b], seq [D4:1b]]) }", "90", "-1s"),
        ("def f(p) = seq [p:1b, rest:1b]\n part p on s { at -2b: f(C4) }", "90", "-2b"),
    ],
)
def test_negative_positions_in_parts(body: str, tempo: str, where: str) -> None:
    (d,) = ms232(diags(body, tempo))
    assert where in d.message and "the piece" in d.message


@pytest.mark.parametrize(
    "section",
    [
        "section A { p { at -1s: seq [C4:1b] } }",
        "section A { p { at -2b: seq [C4:1b] } }",
        "section A { p { repeat 2 every -2b from 1b: seq [C4:1b] } }",
        "section A { p { repeat 2 every 1b from -1b: seq [C4:1b] } }",
        "section A { p { at -1s: seq [choose([C4, D4]):1b] } }",
    ],
)
def test_negative_positions_in_sections(section: str) -> None:
    (d,) = ms232(diags(f"part p on s {{ }}\n  {section}"))
    assert "section 'A'" in d.message


def test_section_position_is_relative_to_the_section() -> None:
    # B starts at 2s: `at -1s` would be absolute 1s, but positions never precede the section
    body = (
        "part p on s { }\n"
        "  section A length 2s { p { at 0s: seq [C4:1b] } }\n"
        "  section B { p { at -1s: seq [C4:1b] } }\n"
        "  form [A, B]"
    )
    (d,) = ms232(diags(body))
    assert "section 'B'" in d.message and "-1s" in d.message


def test_reported_once_per_repeat_statement() -> None:
    ds = diags("part p on s { repeat 20 every -1s from 1s: seq [C4:1b] }")
    (d,) = ms232(ds)
    assert "repetition 3" in d.message


def test_error_location_points_at_the_statement() -> None:
    src = HEAD.format(
        tempo="90", body="part p on s {\n    at 0s: seq [C4:1b]\n    at -1s: tone 1s\n  }"
    )
    (d,) = ms232(check_source(src))
    assert d.line == 6


@pytest.mark.parametrize(
    "body",
    [
        f"part p on s {{ at {BIG}b: seq [C4:1b] }}",
        f"part p on s {{ at {BIG}b: tone 1b }}",
        f"part p on s {{ repeat 2 every {BIG}b from 0b: seq [C4:1b] }}",
        f"part p on s {{ repeat 2 every {BIG}b from 0s: seq [C4:1b] }}",
        f"part p on s {{ }}\n  section A {{ p {{ at {BIG}b: seq [C4:1b] }} }}",
        f"part p on s {{ at 0s: seq [C4:1b]\n  gain: curve(0s: -6dB, {BIG}b: 0dB) }}",
    ],
)
def test_non_finite_positions(body: str) -> None:
    (d,) = ms232(diags(body, tempo="30"))
    assert "too large" in d.message


def test_valid_positions_still_compile() -> None:
    src = HEAD.format(
        tempo="60 -> 120 over 4b",
        body=(
            "part p on s { at 0s: seq [C4:1b]\n repeat 3 every -1b from 2b: seq [D4:1b] }\n"
            "  section A length 2b { p { at 0b: seq [E4:1b] } }"
        ),
    )
    ir, ds = compile_source(src)
    assert not [d for d in ds if d.severity == "error"]
    starts = sorted(e.start for t in ir.tracks for e in t.events if isinstance(e, NoteEvent))
    assert starts[0] == 0.0 and len(starts) == 5


def test_negative_curve_time_under_tempo_ramp_is_not_a_crash() -> None:
    # used to raise `ValueError: math domain error` from the tempo ramp
    ds = diags(
        "part p on s { at 0s: seq [C4:1b]\n gain: curve(-5b: -6dB, 1s: 0dB) }",
        tempo="60 -> 120 over 4b",
    )
    assert not [d for d in ds if d.severity == "error"]


def test_tempo_map_before_beat_zero_keeps_initial_tempo() -> None:
    tm = TempoMap(60, 120, 4)
    assert tm.seconds(-2) == pytest.approx(-2.0)
    assert tm.beats(-2.0) == pytest.approx(-2.0)
    assert tm.seconds(2) > 0  # the ramp itself is unchanged


def test_cli_check_reports_ms232(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "neg.msc"
    bad.write_text(HEAD.format(tempo="90", body="part p on s { at -1s: tone 1s }"))
    assert main(["check", str(bad), "--json"]) == 1
    codes = [d["code"] for d in json.loads(capsys.readouterr().out)]
    assert "MS232" in codes
