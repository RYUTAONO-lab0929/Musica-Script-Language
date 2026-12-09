"""Language v0.2 (MS-015, #7): sections/form, seeded choose, pure defs with limits,
per-note parameters, and the Music IR 0.5.0 fields that carry them."""

from __future__ import annotations

import json
import time
import tracemalloc
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from musicascript.cli import main
from musicascript.ir import SCHEMA_VERSION, MigrationError, load_ir, migrate
from musicascript.ir.models import MusicIR, NoteEvent, SectionSpan, SynthEvent
from musicascript.lang import ast as A
from musicascript.lang import compiler as C
from musicascript.lang.compiler import check_source, compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.formatter import format_source
from musicascript.lang.parser import parse
from musicascript.runtime.standalone.renderer import render

ROOT = Path(__file__).resolve().parents[1]
V02_EXAMPLES = [ROOT / "examples" / "form_and_chance.msc", ROOT / "examples" / "functions.msc"]

BASE = 'piece "t" {{ tempo 120 {decl} instrument s = synth.sine() part p on s {{ {body} }} }}'


def comp(body: str = "", decl: str = "", seed: int | None = None) -> MusicIR:
    return compile_source(BASE.format(decl=decl, body=body), seed=seed)[0]


def codes(body: str = "", decl: str = "") -> list[str]:
    return [d.code for d in check_source(BASE.format(decl=decl, body=body))]


def notes(ir: MusicIR) -> list[NoteEvent]:
    return [e for t in ir.tracks for e in t.events if isinstance(e, NoteEvent)]


def labels(ir: MusicIR) -> list[str | None]:
    return [n.label for n in notes(ir)]


# ------------------------------------------------------------------ parsing
def test_parse_v02_constructs() -> None:
    p = parse(
        'piece "x" { def f(n, s) = if n <= 0 then s else f(n - 1, s) '
        "section A length 4b { lead { at 0b: seq [C4:1b {art: staccato, d: 0.5}] } } "
        "form [A, A * 2] }"
    )
    assert p.defs[0].params == ("n", "s")
    assert isinstance(p.defs[0].body, A.IfExpr)
    assert p.sections[0].length == A.Quantity(4.0, "b", p.sections[0].length.span)  # type: ignore[union-attr]
    assert [(i.section, i.times) for i in p.forms[0].items] == [("A", 1), ("A", 2)]
    item = p.sections[0].parts[0].items[0]
    assert isinstance(item, A.AtStmt) and isinstance(item.event.expr, A.Seq)
    note = item.event.expr.items[0]
    assert isinstance(note, A.NoteItem)
    assert [k for k, _ in note.params] == ["art", "d"]


def test_binary_minus_and_cents_suffix_coexist() -> None:
    p = parse('piece "x" { def f(n) = f(n-1) let a = seq [C4 -14c:1b] }')
    body = p.defs[0].body
    assert isinstance(body, A.Call) and isinstance(body.args[0].value, A.BinOp)
    seq = p.lets[0].expr
    assert isinstance(seq, A.Seq) and isinstance(seq.items[0], A.NoteItem)
    assert seq.items[0].pitch == A.NotePitch("C4", -14.0, seq.items[0].pitch.span)  # type: ignore[union-attr]


# ------------------------------------------------------------------ sections and form
SECTIONS = """piece "s" {{
  tempo 120
  instrument s = synth.sine()
  part a on s {{ }}
  part b on s {{ at 0s: seq [C3:1b] }}
  section X length 4b {{ a {{ at 0b: seq [C4:1b] at 2b: seq [D4:1b] }} }}
  section Y {{ a {{ at 1b: seq [E4:1b] }} b {{ at 0b: seq [G3:2b] }} }}
  {form}
}}"""


def test_form_orders_and_repeats_sections_with_relative_times() -> None:
    ir = compile_source(SECTIONS.format(form="form [X, Y * 2, X]"))[0]
    assert [(s.name, s.occurrence) for s in ir.form] == [("X", 1), ("Y", 1), ("Y", 2), ("X", 2)]
    # X has length 4b = 2 s; Y has no length: it ends at its last sound (2b = 1 s)
    assert [(s.start, s.end) for s in ir.form] == [(0, 2), (2, 3), (3, 4), (4, 6)]
    a = next(t for t in ir.tracks if t.id == "a")
    assert [(e.start, e.label) for e in a.events] == [  # type: ignore[union-attr]
        (0.0, "C4"),
        (1.0, "D4"),
        (2.5, "E4"),
        (3.5, "E4"),
        (4.0, "C4"),
        (5.0, "D4"),
    ]
    b = next(t for t in ir.tracks if t.id == "b")
    assert [e.start for e in b.events] == [0.0, 2.0, 3.0]  # part material + two Y's
    assert ir.duration == pytest.approx(6.0 + C.DEFAULT_TAIL_S)


def test_without_form_sections_play_once_in_declaration_order() -> None:
    ir = compile_source(SECTIONS.format(form=""))[0]
    assert [s.name for s in ir.form] == ["X", "Y"]


def test_section_length_extends_duration_past_material() -> None:
    src = (
        'piece "s" { tempo 60 instrument s = synth.sine() part a on s { } '
        "section X length 10s { a { at 0s: seq [C4:1b] } } }"
    )
    ir = compile_source(src)[0]
    assert ir.form[0].end == 10.0
    assert ir.duration == pytest.approx(10.0 + C.DEFAULT_TAIL_S)


def test_section_beats_follow_the_tempo_ramp() -> None:
    src = (
        'piece "s" { tempo 60 -> 120 over 8b instrument s = synth.sine() part a on s { } '
        "section X length 4b { a { at 2b: seq [C4:1b] } } form [X * 2] }"
    )
    ir = compile_source(src)[0]
    tm = C.TempoMap(60, 120, 8)
    assert ir.form[1].start == pytest.approx(tm.seconds(4))
    assert ir.form[1].end == pytest.approx(tm.seconds(8))
    starts = [n.start for n in notes(ir)]
    assert starts == pytest.approx([tm.seconds(2), tm.seconds(6)])


@pytest.mark.parametrize(
    ("form", "code"),
    [
        ("form [Z]", "MS310"),
        ("form [X * 0]", "MS263"),
        ("form [X * 2001]", "MS263"),
        ("form [X] form [Y]", "MS201"),
    ],
)
def test_form_errors(form: str, code: str) -> None:
    assert code in [d.code for d in check_source(SECTIONS.format(form=form))]


def test_section_errors() -> None:
    unknown_part = (
        'piece "s" { instrument s = synth.sine() part a on s { at 0s: tone 1s } '
        "section X length 1b { nope { at 0b: seq [C4:1b] } } }"
    )
    assert "MS311" in [d.code for d in check_source(unknown_part)]
    empty = 'piece "s" { instrument s = synth.sine() part a on s { at 0s: tone 1s } section X { } }'
    assert "MS313" in [d.code for d in check_source(empty)]
    twice = (
        'piece "s" { instrument s = synth.sine() part a on s { at 0s: tone 1s } '
        "section X length 1b { } section X length 1b { } }"
    )
    assert "MS201" in [d.code for d in check_source(twice)]
    too_many = (
        'piece "s" { instrument s = synth.sine() part a on s { at 0s: tone 1s } '
        "section X length 1ms { } form [X * 2000, X * 2000] }"
    )
    assert "MS263" in [d.code for d in check_source(too_many)]


def test_overlong_section_material_warns() -> None:
    src = (
        'piece "s" { instrument s = synth.sine() part a on s { } '
        "section X length 1b { a { at 0b: seq [C4:3b] } } form [X * 3] }"
    )
    _, diags = compile_source(src)
    assert [d.code for d in diags] == ["MS312"]  # reported once, not per repeat


# ------------------------------------------------------------------ choose and seeds
CHOOSE = "repeat 40 every 1b from 0b: seq [choose([C4, D4, E4, F4]):1b]"


def test_same_seed_gives_byte_identical_ir_and_seeds_differ() -> None:
    a = comp(CHOOSE, decl="meta { seed: 9 }").to_json()
    assert a == comp(CHOOSE, decl="meta { seed: 9 }").to_json()
    b = comp(CHOOSE, decl="meta { seed: 10 }")
    assert labels(b) != labels(MusicIR.from_json(a))
    assert json.loads(a)["seed"] == 9 and b.seed == 10


def test_seed_option_overrides_meta_seed() -> None:
    via_option = comp(CHOOSE, decl="meta { seed: 1 }", seed=10)
    assert via_option.seed == 10
    assert labels(via_option) == labels(comp(CHOOSE, decl="meta { seed: 10 }"))


def test_choose_draws_vary_per_evaluation_and_cover_candidates() -> None:
    ls = labels(comp(CHOOSE))
    assert set(ls) == {"C4", "D4", "E4", "F4"}


def test_choose_weights_and_zero_weight() -> None:
    ls = labels(comp("repeat 200 every 1b from 0b: seq [choose([C4, D4, E4], [1, 0, 3]):1b]"))
    assert "D4" not in ls
    assert ls.count("E4") > ls.count("C4")  # 3:1 weights over 200 draws
    kw = labels(comp("repeat 50 every 1b from 0b: seq [choose([C4, D4], weights: [0, 1]):1b]"))
    assert set(kw) == {"D4"}


def test_choose_only_evaluates_the_chosen_candidate() -> None:
    # the unchosen candidate is an undefined name: no MS250 because it is never evaluated
    ir = comp("at 0b: choose([seq [C4:1b], missing], [1, 0])")
    assert labels(ir) == ["C4"]


def test_let_with_choose_is_evaluated_once() -> None:
    decl = "let m = seq [choose([C4, D4, E4, F4, G4, A4, B4]):1b]"
    ir = comp("repeat 30 every 1b from 0b: m", decl=decl)
    assert len(set(labels(ir))) == 1


def test_choose_is_stable_under_formatting() -> None:
    src = BASE.format(decl="meta { seed: 4 }", body=CHOOSE)
    messy = src.replace(" ", "   ").replace("[", "[ ").replace("(", "(  ")
    assert labels(compile_source(format_source(messy))[0]) == labels(compile_source(src)[0])


@pytest.mark.parametrize(
    "body",
    [
        "at 0b: choose([])",
        "at 0b: choose(seq [C4:1b])",
        "at 0b: choose([seq [C4:1b]], [1, 2])",
        "at 0b: choose([seq [C4:1b]], [-1])",
        "at 0b: choose([seq [C4:1b]], [0])",
        "at 0b: choose([seq [C4:1b]], bogus: [1])",
    ],
)
def test_choose_errors(body: str) -> None:
    assert "MS265" in codes(body)


def test_invalid_seed() -> None:
    assert "MS212" in codes("at 0s: tone 1s", decl="meta { seed: 1.5 }")
    assert "MS212" in codes("at 0s: tone 1s", decl="meta { seed: -2 }")
    assert "MS212" in codes("at 0s: tone 1s", decl="meta { seed: 9007199254740993 }")
    assert "MS212" in codes("at 0s: tone 1s", decl="meta { seed: 9007199254740992 }")
    assert comp("at 0s: tone 1s", decl="meta { seed: 9007199254740991 }").seed == 2**53 - 1
    with pytest.raises(MusicaError):
        compile_source(BASE.format(decl="", body="at 0s: tone 1s"), seed=-1)


def test_cli_seed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "c.msc"
    src.write_text(BASE.format(decl="meta { seed: 2 }", body=CHOOSE), encoding="utf-8")
    out = tmp_path / "c.json"
    assert main(["compile", str(src), "--seed", "77", "-o", str(out)]) == 0
    assert json.loads(out.read_text())["seed"] == 77
    assert main(["check", str(src), "--seed", "77"]) == 0


# ------------------------------------------------------------------ def and limits
def test_recursive_def_with_arithmetic() -> None:
    decl = (
        "def ladder(s, n) = if n <= 1 then s else concat(s, ladder(transpose(s, 2st), n - 1)) "
        "let c = seq [C4:1b]"
    )
    assert labels(comp("at 0b: ladder(c, 4)", decl=decl)) == ["C4", None, None, None]
    fs = [n.freq for n in notes(comp("at 0b: ladder(c, 4)", decl=decl))]
    assert fs == pytest.approx([261.6255653 * 2 ** (k / 6) for k in range(4)])


def test_def_returning_numbers_and_pitches() -> None:
    decl = (
        "def fib(n) = if n < 2 then n else fib(n - 1) + fib(n - 2) "
        "def up(p, k) = transpose(seq [p:1b], k * 100c)"
    )
    ir = comp("at 0b: loop(seq [C4:1b], fib(7))", decl=decl)
    assert len(notes(ir)) == 13
    ir = comp("at 0b: up(A4, 1.5 * 2)", decl=decl)
    assert notes(ir)[0].freq == pytest.approx(440 * 2 ** (3 / 12))


def test_def_scope_is_lexical() -> None:
    # g's body cannot see f's parameter x
    decl = "def g() = seq [x:1b] def f(x) = g()"
    assert "MS250" in codes("at 0b: f(C4)", decl=decl)


def test_recursion_depth_limit() -> None:
    decl = "def deep(n) = if n <= 0 then seq [C4:1b] else deep(n - 1)"
    assert labels(comp(f"at 0b: deep({C.MAX_CALL_DEPTH - 1})", decl=decl)) == ["C4"]
    diags = check_source(BASE.format(decl=decl, body=f"at 0b: deep({C.MAX_CALL_DEPTH})"))
    assert [d.code for d in diags] == ["MS906"]
    assert diags[0].hint


def test_infinite_recursion_is_stopped() -> None:
    assert codes("at 0b: f(1)", decl="def f(n) = f(n)") == ["MS906"]


def test_evaluation_step_budget() -> None:
    decl = "def fib(n) = if n < 2 then n else fib(n - 1) + fib(n - 2)"
    assert codes("at 0b: loop(seq [C4:1b], fib(12))", decl=decl) == []
    assert codes("at 0b: loop(seq [C4:1b], fib(40))", decl=decl) == ["MS907"]


def test_step_budget_leaves_room_for_large_v01_programs(monkeypatch: pytest.MonkeyPatch) -> None:
    """A v0.1-style program near the event limit must not hit the v0.2 step budget."""
    steps = {"n": 0}
    orig = C._Ctx.charge

    def counting_charge(self: C._Ctx, n: int, span: A.Span) -> None:
        steps["n"] += n
        orig(self, n, span)

    monkeypatch.setattr(C._Ctx, "charge", counting_charge)
    reps = " ".join(
        f"repeat 2000 every 0.25b from {i}b: transpose(m, {i % 12}st) vel 0.5" for i in range(24)
    )
    src = (
        'piece "h" { tempo 600 let m = seq [C4:0.25b] instrument s = synth.sine() '
        f"part p on s {{ {reps} }} }}"
    )
    ir, diags = compile_source(src)
    assert diags == [] and len(notes(ir)) == 48_000
    assert steps["n"] == 480_001  # 288,001 node steps + 192,000 notes materialised
    assert steps["n"] * 4 < C.MAX_EVAL_STEPS


@pytest.mark.parametrize("n", [300, 5000])
def test_nesting_limit_without_recursion_error(n: int) -> None:
    # 300: parsed, stopped by the evaluator's nesting limit; 5000: refused by the parser
    deep = "1 + (" * n + "1" + ")" * n
    src = BASE.format(decl=f"def f() = loop(seq [C4:1b], {deep})", body="at 0b: f()")
    got = [d.code for d in check_source(src)]
    assert got == ["MS903"]


def test_deep_if_nesting_is_a_diagnostic_not_a_crash() -> None:
    deep = "if 1 then " * 3000 + "1" + " else 0" * 3000
    src = BASE.format(decl=f"def f() = loop(seq [C4:1b], {deep})", body="at 0b: f()")
    assert [d.code for d in check_source(src)] == ["MS903"]


def test_note_copies_count_against_the_step_budget() -> None:
    """Copying large sequences costs one step per note: a program that does little AST
    work but transposes a 50 000-note let over and over stops quickly with MS907."""
    decl = (
        "let c = loop(seq [C4:0.001b], 2000) "
        "let big = concat(" + ", ".join(["c"] * 25) + ") "
        "def z(x) = 0 "
        "def w(n) = if n == 0 then 0 else w(n - 1) + z(transpose(big, 1st)) "
        "def k(n) = if n <= 0 then w(40) else k(n - 1) + k(n - 1)"
    )
    t0 = time.perf_counter()
    got = codes("at 0b: loop(seq [C4:1b], k(4))", decl=decl)
    assert got == ["MS907"]
    assert time.perf_counter() - t0 < 10  # ~0.6 s here; minutes before notes were counted


_HEAVY_RECURSION = (
    "def z(x) = 0 "
    "def w(n) = if n == 0 then 0 else w(n - 1) + z(transpose(big, 1st)) "
    "def k(n) = if n <= 0 then w(40) else k(n - 1) + k(n - 1)"
)


def _peak_tracemalloc(fn: Any) -> tuple[Any, float, int]:
    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        out = fn()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return out, time.perf_counter() - t0, peak


def test_chord_members_count_against_the_step_budget() -> None:
    """transpose/invert/augment rebuild every chord member, so a chord costs 1 + its
    members: wide chords copied in recursion stop quickly with MS907."""
    chord = "chord[" + ", ".join(["C4"] * 64) + "]"
    decl = f"let big = loop(seq [{chord}:0.001b], 2000) " + _HEAVY_RECURSION
    got, secs, peak = _peak_tracemalloc(lambda: codes("at 0b: loop(seq [C4:1b], k(4))", decl))
    assert got == ["MS907"]
    assert secs < 10 and peak < 200_000_000


def test_chord_width_is_capped() -> None:
    wide = "chord[" + ", ".join(["C4"] * 65) + "]"
    assert codes(f"at 0b: seq [{wide}:1b]") == ["MS908", "MS302"]
    ok = "chord[" + ", ".join(["C4"] * 64) + "]"
    assert codes(f"at 0b: seq [{ok}:1b]") == []


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("[" + ", ".join(["1"] * 257) + "]", "at most 256 numbers"),
        ('"' + "a" * 257 + '"', "at most 256 bytes"),
    ],
)
def test_per_note_value_size_is_capped(value: str, why: str) -> None:
    d = check_source(BASE.format(decl="", body=f"at 0b: seq [C4:1b {{v: {value}}}]"))
    assert [x.code for x in d] == ["MS272"] and why in d[0].message


def test_per_note_params_have_a_total_budget() -> None:
    """Allowed per-value sizes on many notes cannot blow up the IR: the total per-note
    parameter size is capped (MS272) before the IR is built."""
    v = "[" + ", ".join(["1"] * 256) + "]"
    body = f"at 0b: loop(seq [C4:0.001b {{v: {v}}}], 2000)"
    d, secs, peak = _peak_tracemalloc(lambda: check_source(BASE.format(decl="", body=body)))
    assert [x.code for x in d] == ["MS272"] and "in all" in d[0].message
    assert secs < 10 and peak < 200_000_000
    # a modest amount still compiles
    ir = comp("at 0b: loop(seq [C4:0.001b {v: [1, 2, 3]}], 2000)")
    assert len(notes(ir)) == 2000 and notes(ir)[0].params == {"v": [1.0, 2.0, 3.0]}


HUGE = "9" * 400  # overflows a float


@pytest.mark.parametrize(
    "body",
    [
        f"at 0b: seq [C4:1b {{x: {HUGE}}}]",
        f"at 0b: seq [^{HUGE}:1b]",
        f"at 0b: loop(seq [C4:1b], ^{HUGE})",
        f"at 0b: seq [C4:{HUGE}b]",
        f"repeat {HUGE} every 1b from 0b: seq [C4:1b]",
    ],
)
def test_overflowing_number_literals_are_rejected(body: str) -> None:
    assert codes(body) == ["MS002"]


def test_overflowing_or_fractional_form_counts() -> None:
    assert [d.code for d in check_source(SECTIONS.format(form=f"form [X * {HUGE}]"))] == ["MS002"]
    assert [d.code for d in check_source(SECTIONS.format(form="form [X * 2.7]"))] == ["MS263"]


def test_choose_weights_with_infinite_sum() -> None:
    w = "17" + "0" * 307  # 1.7e308: finite, but two of them overflow
    assert "MS265" in codes(f"at 0b: seq [choose([C4, D4], [{w}, {w}]):1b]")


@pytest.mark.parametrize(
    "body",
    [
        "at 0b: transpose(seq [C4:1b], 200st)",
        "at 0b: invert(seq [C0:1b], C9)",
        "at 0b: seq [^400:1b]",
    ],
)
def test_out_of_range_frequencies_are_ms240_not_a_crash(body: str) -> None:
    got = codes(body)
    assert "MS240" in got


def test_out_of_range_frequencies_inside_sections() -> None:
    src = (
        'piece "t" { tempo 120 instrument s = synth.sine() part p on s { } '
        "section A { p { at 0b: transpose(seq [C4:1b], 200st) } } form [A] }"
    )
    assert "MS240" in [d.code for d in check_source(src)]


# ---- #68: follow-ups from the property-test review (#66)
BIG = "1" + "0" * 400  # float() gives inf


@pytest.mark.parametrize(
    "src",
    [
        f'piece "t" {{ meta {{ seed: 1, foo: {BIG} }} instrument s = synth.sine() '
        "part p on s { at 0b: seq [C4:1b] } }",
        f'piece "t" {{ instrument s = synth.additive(partials: [1, {BIG}]) '
        "part p on s { at 0b: seq [C4:1b] } }",
        f'piece "t" {{ instrument s = synth.sine() part p on s {{ at {BIG}s: seq [C4:1b] }} }}',
        f'piece "t" {{ instrument s = synth.sine() part p on s {{ at 0b: seq [C4:1b] '
        f"gain: curve(0s: -6dB, {BIG}ms: 0dB) }} }}",
    ],
)
def test_overflowing_literals_are_diagnostics_not_validation_errors(src: str) -> None:
    """M1: a literal that overflows to inf is MS002 from check_source, and compile_source
    raises MusicaError (never a raw pydantic ValidationError)."""
    assert [d.code for d in check_source(src)] == ["MS002"]
    with pytest.raises(MusicaError):
        compile_source(src)


def test_hz_literals_share_the_frequency_bound() -> None:
    """M2/#144: Hz literals and computed pitches use one bound, 0.001 <= f < 24000 Hz."""
    low = notes(comp("at 0b: seq [0.5hz:1b]"))
    assert low[0].freq == 0.5
    via_transpose = notes(comp("at 0b: transpose(seq [C0:1b], -6000c)"))
    assert 0 < via_transpose[0].freq < 1
    assert codes("at 0b: seq [0hz:1b]")[0] == "MS240"
    assert codes("at 0b: seq [24000hz:1b]")[0] == "MS240"
    assert codes("at 0b: seq [23999hz:1b]") == []


def test_hz_lower_bound_is_inclusive_at_one_millihertz() -> None:
    """#144: the floor is C.MIN_HZ = 0.001 Hz, inclusive; anything below is MS240."""
    assert C.MIN_HZ == 1e-3
    assert notes(comp("at 0b: seq [0.001hz:1b]"))[0].freq == 0.001
    for hz in ("0.000999", "0." + "0" * 320 + "5", "0." + "0" * 309 + "1"):
        assert codes(f"at 0b: seq [{hz}hz:1b]")[0] == "MS240", hz


@pytest.mark.parametrize(
    "body",
    [
        "at 0b: chord [0.0005hz, C4]:1b",
        "at 0b: tone 1b at 0.0001hz",
        # computed pitches: each written pitch is valid, the result is below 0.001 Hz
        "at 0b: transpose(seq [1hz:1b], -12000c)",
        "at 0b: transpose(seq [C0:1b], -18000c)",
        "at 0b: seq [^-250:1b]",
    ],
)
def test_sub_millihertz_pitches_are_ms240(body: str) -> None:
    got = codes(body)
    assert got and set(got) <= {"MS240", "MS302"} and got[0] == "MS240"


def test_hz_device_arguments_are_not_pitch_bounded() -> None:
    """#144 only bounds sounding pitches; an `hz` device argument keeps its own range (MS226)."""
    d = check_source(
        BASE.format(decl="bus b = fx.lowpass(cutoff: 0.0005hz)", body="at 0b: seq [C4:1b]")
    )
    assert [x.code for x in d] == ["MS226"]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("at 0b: seq [0hz:1b]", "frequency 0 Hz must be >= 0.001 and < 24000 Hz"),
        ("at 0b: seq [0.0001hz:1b]", "frequency 0.0001 Hz must be >= 0.001 and < 24000 Hz"),
        ("at 0b: seq [24000hz:1b]", "frequency 24000 Hz must be >= 0.001 and < 24000 Hz"),
        ("at 0b: transpose(seq [C4:1b], 200st)", "Hz must be >= 0.001 and < 24000 Hz"),
        ("at 0b: transpose(seq [1hz:1b], -12000c)", "Hz must be >= 0.001 and < 24000 Hz"),
    ],
)
def test_ms240_names_the_half_open_bounds(body: str, fragment: str) -> None:
    d = check_source(BASE.format(decl="", body=body))
    assert d[0].code == "MS240" and fragment in d[0].message


def test_invert_accepts_a_hz_axis() -> None:
    """#146: a Hz axis (a call argument, so a Quantity, not a HzPitch) works like a note."""
    by_hz = notes(comp("at 0b: invert(seq [C4:1b, E4:1b], 440hz)"))
    by_note = notes(comp("at 0b: invert(seq [C4:1b, E4:1b], A4)"))
    assert [n.freq for n in by_hz] == pytest.approx([n.freq for n in by_note])
    assert by_hz[0].freq == pytest.approx(440.0**2 / 261.6255653005986)  # A4^2 / C4
    # the same Quantity reaches a pitch position through a def parameter or a def result
    ir = comp(
        "at 0b: hit(440hz) at 2b: invert(seq [C4:1b], ax())",
        decl="def hit(p) = seq [p:1b] def ax() = 440hz",
    )
    assert [n.freq for n in notes(ir)] == pytest.approx([440.0, by_hz[0].freq])


@pytest.mark.parametrize("axis", ["0hz", "-5hz", "0.0005hz", "24000hz"])
def test_invert_hz_axis_has_the_pitch_bounds(axis: str) -> None:
    """#146: the axis never sounds, but it gets the pitch bounds anyway: an axis outside
    [0.001, 24000) Hz reflects every valid pitch out of that range, so nothing is lost and the
    error points at the axis instead of at each resulting note."""
    d = check_source(BASE.format(decl="", body=f"at 0b: invert(seq [C4:1b], {axis})"))
    assert [x.code for x in d] == ["MS240"]
    assert "must be >= 0.001 and < 24000 Hz" in d[0].message


def test_invert_axis_with_a_wrong_unit_is_ms241() -> None:
    d = check_source(BASE.format(decl="", body="at 0b: invert(seq [C4:1b], 7st)"))
    assert [x.code for x in d] == ["MS241"] and "got unit 'st'" in d[0].message


@pytest.mark.parametrize(
    ("decl", "message"),
    [
        ("tuning edo(12, a4: 440hz, tonic: 0hz)", "tonic must be >= 0.001 Hz, got 0 Hz"),
        ("tuning edo(12, a4: 440hz, tonic: -5hz)", "tonic must be >= 0.001 Hz, got -5 Hz"),
        ("tuning edo(12, tonic: 0.0005hz)", "tonic must be >= 0.001 Hz, got 0.0005 Hz"),
        ("tuning edo(12, a4: 0.001hz, tonic: C0)", "tonic must be >= 0.001 Hz, got 3.71627e-05"),
        ("tuning edo(12, a4: 0hz)", "a4 must be >= 0.001 Hz, got 0 Hz"),
        ("tuning cents([0, 700], a4: -3hz)", "a4 must be >= 0.001 Hz, got -3 Hz"),
    ],
)
def test_tuning_reference_frequencies_are_ms210(decl: str, message: str) -> None:
    """#146: a4/tonic of 0 or below compiled (tonic) or leaked pydantic's text (a4)."""
    d = check_source(BASE.format(decl=decl, body="at 0b: seq [^0:1b]"))
    # with a4: 0.001hz the default ^0 (C4, about 0.0006 Hz) is also below the pitch floor
    assert d[0].code == "MS210" and {x.code for x in d} <= {"MS210", "MS240", "MS302"}
    assert d[0].message.startswith(message)
    assert "validation error" not in d[0].message and "pydantic" not in d[0].message
    with pytest.raises(MusicaError):
        compile_source(BASE.format(decl=decl, body="at 0b: seq [^0:1b]"))


def test_tuning_references_have_no_upper_bound() -> None:
    """A reference need not sound: only the pitches built from it are range-checked."""
    ir = comp("at 0b: seq [^-24:1b]", decl="tuning edo(12, tonic: 30000hz)")
    assert ir.tuning.tonic_hz == 30000.0
    assert notes(ir)[0].freq == pytest.approx(7500.0)


_A4_MSG = "a4 expects a frequency in hz, got "
_TONIC_MSG = "tonic expects a frequency in hz or a note name, got "


@pytest.mark.parametrize("ctor", ["edo(12, {})", "ratios([1, 1.5], {})", "cents([0, 700], {})"])
@pytest.mark.parametrize(
    ("arg", "message", "hint"),
    [
        ("a4: 432", _A4_MSG + "a bare number (432)", "write the unit: a4: 432hz"),
        ("a4: C4", _A4_MSG + "the note C4", "a4: 432hz"),
        ("a4: 7st", _A4_MSG + "7st", "a4: 432hz"),
        ("a4: ^2", _A4_MSG + "the degree ^2", "a4: 432hz"),
        ("a4: x", _A4_MSG + "the name 'x'", "a4: 432hz"),
        ("a4: 400hz + 32hz", _A4_MSG + "an expression", "a4: 432hz"),
        ("tonic: 261", _TONIC_MSG + "a bare number (261)", "write the unit: tonic: 261hz"),
        ("tonic: 7st", _TONIC_MSG + "7st", "tonic: C4"),
        ("tonic: ^2", _TONIC_MSG + "the degree ^2", "tonic: C4"),
        ('tonic: "C4"', _TONIC_MSG + "a string", "tonic: C4"),
    ],
)
def test_tuning_references_of_the_wrong_kind_are_ms210(
    ctor: str, arg: str, message: str, hint: str
) -> None:
    """#160: these silently used 440 Hz (a4) or C4 (tonic), a different tuning than written."""
    src = BASE.format(decl="tuning " + ctor.format(arg), body="at 0b: seq [^0:1b]")
    d = check_source(src)
    assert [x.code for x in d] == ["MS210"]
    assert d[0].message == message and hint in (d[0].hint or "")
    # the diagnostic points at the value, not at the call (a degree's span starts after `^`)
    col = src.index(arg) + arg.index(": ") + 3 + ("^" in arg)
    assert (d[0].line, d[0].column) == (1, col)
    with pytest.raises(MusicaError):
        compile_source(src)


@pytest.mark.parametrize(
    ("arg", "message"),
    [
        ("a4: f()", _A4_MSG + "a call"),
        ("tonic: f()", _TONIC_MSG + "a call"),
        ("a4: seq [C4:1b]", _A4_MSG + "a sequence"),
    ],
)
def test_tuning_reference_calls_are_named_in_words(arg: str, message: str) -> None:
    """#165: the fallback printed the AST class name ("got Call")."""
    d = check_source(BASE.format(decl=f"tuning edo(12, {arg})", body="at 0b: seq [^0:1b]"))
    assert d[0].code == "MS210" and d[0].message == message


@pytest.mark.parametrize(
    ("arg", "unit_hint"),
    [
        ("a4: 432", True),
        ("a4: 0.001", True),
        ("a4: 0", False),
        ("a4: -440", False),
        ("a4: 0.0009", False),
        ("tonic: 0", False),
        ("tonic: -261", False),
    ],
)
def test_tuning_unit_hint_only_where_the_unit_makes_it_valid(arg: str, unit_hint: bool) -> None:
    """#165: `a4: -440` hinted `a4: -440hz`, which is MS210 itself."""
    d = check_source(BASE.format(decl=f"tuning edo(12, {arg})", body="at 0b: seq [C4:1b]"))
    assert d[0].code == "MS210"
    assert ("write the unit" in (d[0].hint or "")) is unit_hint
    if not unit_hint:
        assert d[0].hint and ("a4: 432hz" in d[0].hint or "tonic: C4" in d[0].hint)


@pytest.mark.parametrize("ctor", ["edo(12, {})", "ratios([1, 1.5], {})", "cents([0, 700], {})"])
@pytest.mark.parametrize(
    "args",
    ["a4: 432hz, a4: 432", "a4: 432hz, a4: 440hz", "tonic: C4, a4: 440hz, tonic: D4"],
)
def test_tuning_keyword_given_twice_is_ms210(ctor: str, args: str) -> None:
    """#165: a repeated keyword silently kept the last value."""
    src = BASE.format(decl="tuning " + ctor.format(args), body="at 0b: seq [^0:1b]")
    d = check_source(src)
    name = args.split(":")[0]
    func = ctor.split("(")[0]
    assert d[0].code == "MS210"
    assert d[0].message == f"{func}() argument '{name}' given twice"
    # it points at the second occurrence
    assert d[0].column == src.index(f"{name}:", src.index(f"{name}:") + 1) + 1
    with pytest.raises(MusicaError):
        compile_source(src)


@pytest.mark.parametrize(
    ("decl", "body", "code", "message"),
    [
        (
            "instrument t = synth.sine(attack: 10ms, attack: 20ms)",
            "at 0b: seq [C4:1b]",
            "MS222",
            "synth.sine argument 'attack' given twice",
        ),
        (
            "bus b = fx.reverb(size: 0.5, mix: 0.2, size: 0.9)",
            "at 0b: seq [C4:1b]",
            "MS222",
            "fx.reverb argument 'size' given twice",
        ),
        (
            "instrument t = plugin.x(a: 1, a: 2)",
            "at 0b: seq [C4:1b]",
            "MS222",
            "plugin.x argument 'a' given twice",
        ),
        (
            "",
            "at 0b: seq [choose([C4, D4], weights: [1, 0], weights: [0, 1]):1b]",
            "MS265",
            "choose() argument 'weights' given twice",
        ),
        (
            "",
            "at 0b: transpose(seq [C4:1b], by: 2st, by: 7st)",
            "MS260",
            "transpose() argument 'by' given twice",
        ),
        (
            "def f(a) = seq [C4:1b]",
            "at 0b: f(a: 1, a: 2)",
            "MS260",
            "f(): parameter 'a' given twice",
        ),
    ],
)
def test_keyword_given_twice_in_other_calls(decl: str, body: str, code: str, message: str) -> None:
    """#165: every call that takes keyword arguments reports a repeated one in its own code
    family (audio() and per-note parameters already did: MS290, MS272)."""
    d = check_source(BASE.format(decl=decl, body=body))
    hit = [x for x in d if x.message == message]
    assert hit and hit[0].code == code, [x.to_dict() for x in d]


def test_def_unknown_keyword_given_twice_is_reported_once() -> None:
    d = check_source(BASE.format(decl="def f(a) = seq [C4:1b]", body="at 0b: f(1, b: 1, b: 2)"))
    errors = [x for x in d if x.code != "MS302"]  # MS302: no sound events (f() is empty)
    assert [(x.code, x.message) for x in errors] == [("MS260", "f(): has no parameter 'b'")]


@pytest.mark.parametrize("ctor", ["edo(12, {})", "ratios([1, 1.5], {})", "cents([0, 700], {})"])
def test_tuning_references_in_hz_and_note_tonics_still_compile(ctor: str) -> None:
    ir = comp("at 0b: seq [^0:1b]", decl="tuning " + ctor.format("a4: 432hz, tonic: 220hz"))
    assert (ir.tuning.reference_hz, ir.tuning.tonic_hz) == (432.0, 220.0)
    ir = comp("at 0b: seq [^0:1b]", decl="tuning edo(12, a4: 432hz, tonic: D4+10c)")
    assert ir.tuning.tonic_hz == pytest.approx(432.0 * 2 ** (-7 / 12) * 2 ** (10 / 1200))


def test_invert_note_and_degree_axes_are_not_range_checked() -> None:
    """#160 spec wording: only a Hz axis has the literal bounds; a note axis far below the
    pitch range is fine as long as the reflected pitches are in range."""
    ir = comp("at 0b: invert(transpose(seq [C0:1b], -40000c), C0-20000c)")
    assert 0.001 <= notes(ir)[0].freq < 24000


def test_validation_text_drops_pydantic_boilerplate() -> None:
    try:
        MusicIR.model_validate({})
    except ValueError as e:
        text = C._validation_text(e)
    assert "errors.pydantic.dev" not in text and "\n" not in text and "title:" in text


CENTS_HUGE = "0, " + ", ".join(str(1300000 + i) for i in range(11))
HUGE_CENTS = "1" + "0" * 300  # finite, but 2 ** (c / 1200) overflows


@pytest.mark.parametrize(
    ("decl", "body", "expected"),
    [
        # finite steps whose ratio 2 ** (c / 1200) overflows (review of #135)
        ("tuning cents([0, 1300000], a4: 440hz)", "at 0b: seq [^1:1b]", "MS240"),
        (f"tuning cents([{CENTS_HUGE}], a4: 440hz)", "at 0b: seq [C4:1b]", "MS240"),
        (f"tuning cents([{CENTS_HUGE}], a4: 440hz, tonic: D4)", "at 0b: seq [^1:1b]", "MS210"),
        # a note-valued device parameter with an overflowing cents offset
        (
            f"bus b = fx.lowpass(cutoff: C4+{HUGE_CENTS}c)",
            "at 0b: seq [C4:1b]",
            "MS240",
        ),
    ],
)
def test_overflowing_pitch_arithmetic_is_a_diagnostic(decl: str, body: str, expected: str) -> None:
    """M1 follow-up: finite literals whose pitch overflows a float are diagnostics from
    check_source (never a bare OverflowError) and MusicaError from compile_source."""
    src = BASE.format(decl=decl, body=body)
    assert expected in [d.code for d in check_source(src)]
    with pytest.raises(MusicaError):
        compile_source(src)


@pytest.mark.parametrize(
    "kind", ["sine", "additive", "subtractive", "fm", "noise", "granular", "pluck"]
)
@pytest.mark.parametrize("hz", [1e-310, 0.001, 0.5], ids=["1e-310hz", "0.001hz", "0.5hz"])
def test_sub_audio_hz_pitches_render_finite(kind: str, hz: float) -> None:
    """Any 0 < f the IR accepts renders (pluck's period is bounded by the note length). Since
    #144 the language stops below 0.001 Hz, but the IR keeps `freq > 0`, so a denormal pitch
    can still arrive from hand-written IR and is set on the event directly."""
    ir, _ = compile_source(
        f'piece "t" {{ tempo 240 instrument s = synth.{kind}() '
        f"part p on s {{ at 0b: seq [0.5hz:1b] }} }}"
    )
    tr = ir.tracks[0]
    ev = tr.events[0].model_copy(update={"freq": hz})
    ir = ir.model_copy(update={"tracks": [tr.model_copy(update={"events": [ev]})]})
    MusicIR.model_validate(ir.model_dump())  # still valid IR
    res = render(ir, sr=22050)
    assert np.all(np.isfinite(res.mix))


@pytest.mark.parametrize(
    "event",
    [
        "transpose(seq [C4:1b], 200st)",
        "seq [30000hz:1b]",
        "seq [^400:1b]",
    ],
)
@pytest.mark.parametrize("every", ["1b", "1s"])
def test_out_of_range_pitch_in_repeat_is_reported_once(event: str, every: str) -> None:
    """M3: one MS240 for a `repeat 50` statement, not one per repetition."""
    got = codes(f"repeat 50 every {every} from 0b: {event}")
    assert got.count("MS240") == 1


def test_sequence_as_if_condition_names_the_kind() -> None:
    d = check_source(
        BASE.format(
            decl="def f() = if seq [C4:1b] then seq [C4:1b] else seq [D4:1b]", body="at 0b: f()"
        )
    )
    msg = next(x.message for x in d if x.code == "MS253")
    assert "a sequence" in msg and "_Notes" not in msg


def test_over_duration_is_reported_once() -> None:
    # 1000 notes, 4b apart at 120 bpm: the last ~400 start after the 1200 s limit
    got = codes("repeat 1000 every 4b from 0b: seq [C4:1b]")
    assert got.count("MS904") == 1


@pytest.mark.parametrize(
    ("decl", "body", "code"),
    [
        ("def f(a) = seq []", "at 0b: f()", "MS260"),
        ("def f(a) = seq []", "at 0b: f(1, 2)", "MS260"),
        ("def f(a) = seq []", "at 0b: f(b: 1)", "MS260"),
        ("def loop(a) = seq []", "at 0s: tone 1s", "MS266"),
        ("def f(a, a) = seq []", "at 0s: tone 1s", "MS266"),
        ("def f(a) = seq [] def f(b) = seq []", "at 0s: tone 1s", "MS201"),
        ("def f() = 1 / 0", "at 0b: loop(seq [C4:1b], f())", "MS252"),
        ("def f() = 2st + 3", "at 0b: transpose(seq [C4:1b], f())", "MS252"),
        ('def f() = if "yes" then 1 else 2', "at 0b: loop(seq [C4:1b], f())", "MS253"),
        ("def f() = 3", "at 0b: f()", "MS251"),
        ("", 'at 0b: open("/etc/passwd")', "MS264"),
    ],
)
def test_def_errors(decl: str, body: str, code: str) -> None:
    assert code in codes(body, decl)


def test_quantity_arithmetic() -> None:
    decl = "def half(q) = q / 2"
    ir = comp("at 0b: transpose(seq [C4:1b], half(4st))", decl=decl)
    assert notes(ir)[0].freq == pytest.approx(261.6255653 * 2 ** (2 / 12))
    assert "MS252" in codes("at 0b: transpose(seq [C4:1b], 2st - 1c)")
    ir = comp("at 0b: loop(seq [C4:1b], 4b / 2b)")
    assert len(notes(ir)) == 2


# ------------------------------------------------------------------ per-note parameters
def test_note_params_reach_the_ir_and_survive_transforms() -> None:
    decl = 'let m = seq [C4:1b {articulation: staccato, dynamic: "mf", bright: 0.25}, D4:1b]'
    ir = comp("at 0b: m at 4b: transpose(retrograde(augment(m, 2)), 7st)", decl=decl)
    ns = notes(ir)
    assert ns[0].params == {"articulation": "staccato", "dynamic": "mf", "bright": 0.25}
    assert ns[1].params == {}
    assert ns[3].params == ns[0].params  # retrograde: C4 is last; transposed and augmented
    data = json.loads(ir.to_json())
    assert data["tracks"][0]["events"][0]["params"]["articulation"] == "staccato"
    assert load_ir(ir.to_json()) == ir


def test_chord_params_apply_to_every_chord_note_and_def_args() -> None:
    decl = "def acc(p, lvl) = seq [p:1b {accent: lvl, tags: [1, 2]}]"
    ir = comp("at 0b: chord [C4, E4]:1b {x: 1} at 2b: acc(G4, 0.5 + 0.25)", decl=decl)
    ns = notes(ir)
    assert [n.params for n in ns] == [{"x": 1.0}, {"x": 1.0}, {"accent": 0.75, "tags": [1.0, 2.0]}]


def test_unpitched_instruments_carry_params_on_synth_events() -> None:
    src = 'piece "n" { instrument n = synth.noise() part p on n { at 0s: seq [C4:1s {hit: 2}] } }'
    ev = compile_source(src)[0].tracks[0].events[0]
    assert isinstance(ev, SynthEvent) and ev.params == {"hit": 2.0}


@pytest.mark.parametrize(
    "body",
    [
        "at 0b: seq [C4:1b {gain: 3dB}]",
        "at 0b: seq [C4:1b {a: 1, a: 2}]",
        "at 0b: seq [C4:1b {a: seq [C4:1b]}]",
        "at 0b: seq [C4:1b {" + ", ".join(f"p{i}: {i}" for i in range(33)) + "}]",
    ],
)
def test_note_param_errors(body: str) -> None:
    assert "MS272" in codes(body)


def test_note_params_do_not_change_the_standalone_render() -> None:
    plain = comp("at 0b: seq [C4:1b, E4:1b]")
    tagged = comp("at 0b: seq [C4:1b {articulation: staccato}, E4:1b {dyn: 0.2}]")
    a, b = render(plain, sr=22050), render(tagged, sr=22050)
    np.testing.assert_array_equal(a.mix, b.mix)


# ------------------------------------------------------------------ IR 0.5.0
def _form_doc() -> dict[str, Any]:
    text = (ROOT / "tests" / "fixtures" / "ir" / "form_and_chance.json").read_text("utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def test_migration_040_rejects_050_fields() -> None:
    data = _form_doc()
    data["schema_version"] = "0.4.0"
    with pytest.raises(MigrationError, match="before 0.5.0 have no MusicIR.form"):
        migrate(data)
    data.pop("form")
    with pytest.raises(MigrationError, match="before 0.5.0 have no NoteEvent.params"):
        migrate(data)
    for t in data["tracks"]:
        for e in t["events"]:
            e.pop("params", None) if e["kind"] == "note" else None
    out = migrate(data)
    assert out["schema_version"] == SCHEMA_VERSION
    ir = MusicIR.model_validate(out)
    assert ir.form == [] and all(not n.params for n in notes(ir))


def test_ir_rejects_bad_form() -> None:
    data = _form_doc()
    with pytest.raises(ValueError, match="end must be after start"):
        SectionSpan(name="A", start=2, end=2)
    data["form"][1]["start"] = 0.0
    with pytest.raises(ValueError, match="starts before section"):
        MusicIR.model_validate(data)


# ------------------------------------------------------------------ examples and formatter
@pytest.mark.parametrize("path", V02_EXAMPLES, ids=lambda p: p.stem)
def test_v02_examples_render_non_silent(path: Path) -> None:
    ir, diags = compile_source(path.read_text(encoding="utf-8"))
    assert not [d for d in diags if d.severity == "error"]
    res = render(ir, sr=22050)
    peak = float(np.max(np.abs(res.mix)))
    assert np.all(np.isfinite(res.mix))
    assert 1e-3 < peak <= 10 ** (-1 / 20) + 1e-6


@pytest.mark.parametrize("path", V02_EXAMPLES, ids=lambda p: p.stem)
def test_formatter_round_trips_v02_syntax(path: Path) -> None:
    src = path.read_text(encoding="utf-8")
    messy = "\n\n".join("   " + line.strip() + "   " for line in src.splitlines())
    f1 = format_source(messy)
    assert format_source(f1) == f1
    assert format_source(src) == src  # examples are committed formatted

    def strip(s: str) -> dict[str, Any]:
        d = compile_source(s)[0].model_dump(exclude={"provenance"})
        for t in d["tracks"]:
            for e in t["events"]:
                e.pop("source")
        return d

    assert strip(f1) == strip(src)


def test_formatter_keeps_comparison_operators() -> None:
    src = "def f(n)=if n<=0 then 1 else if n>=2 then 2 else if n==1 then 3 else n!=4\n"
    out = format_source(src)
    assert "<=" in out and ">=" in out and "==" in out and "!=" in out
    assert out.startswith("def f(n) = if")
