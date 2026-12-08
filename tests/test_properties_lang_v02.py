"""Hypothesis properties for language v0.2 (#7): seeded choose, formatter, def, arithmetic.

Uses the deterministic "ci" Hypothesis profile from conftest.py.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from musicascript.ir.models import NoteEvent
from musicascript.lang.compiler import check_source, compile_source
from musicascript.lang.formatter import format_source

FORM = """piece "p" {{
  meta {{ seed: {seed} }}
  tempo 120
  let m = seq [C4:1b {{articulation: staccato}}, choose([D4, E4, F4], [{w}]):1b]
  def walk(s, n) = if n <= 1 then s else concat(s, walk(transpose(s, choose([1st, 2st])), n - 1))
  instrument s = synth.sine()
  part a on s {{ }}
  section X length 4b {{ a {{ at 0b: walk(seq [G4:1b], {n}) }} }}
  section Y {{ a {{ repeat 3 every 1b from 0b: seq [choose([C5, D5]):1b] at 3b: m }} }}
  form [X * {k}, Y, X]
}}
"""

seeds = st.integers(min_value=0, max_value=2**53 - 1)
weights = st.lists(st.integers(min_value=0, max_value=5), min_size=3, max_size=3).filter(
    lambda ws: sum(ws) > 0
)


def _src(seed: int, w: list[int], n: int, k: int) -> str:
    return FORM.format(seed=seed, w=", ".join(map(str, w)), n=n, k=k)


def _semantic(src: str, seed: int | None = None) -> str:
    ir = compile_source(src, seed=seed)[0]
    # provenance hashes the source text, and source lines move under formatting
    stripped = ir.model_copy(
        update={"provenance": ir.provenance.model_copy(update={"source_sha256": ""})}
    )
    return "\n".join(line for line in stripped.to_json().splitlines() if '"line"' not in line)


@settings(max_examples=40)
@given(seeds, weights, st.integers(1, 6), st.integers(1, 3))
def test_same_seed_gives_identical_bytes(seed: int, w: list[int], n: int, k: int) -> None:
    src = _src(seed, w, n, k)
    a = compile_source(src)[0]
    assert a.seed == seed
    assert a.to_json() == compile_source(src)[0].to_json()
    # the --seed option and meta seed are interchangeable
    assert compile_source(_src(0, w, n, k), seed=seed)[0].tracks == a.tracks


@settings(max_examples=30)
@given(seeds, weights, st.integers(1, 6), st.integers(1, 3), st.integers(0, 3))
def test_formatting_never_changes_the_result(
    seed: int, w: list[int], n: int, k: int, pad: int
) -> None:
    src = _src(seed, w, n, k)
    sp = " " * (pad + 1)
    messy = "\n\n".join(sp + line.strip().replace(", ", "," + sp) for line in src.splitlines())
    formatted = format_source(messy)
    assert format_source(formatted) == formatted
    assert _semantic(formatted) == _semantic(src)


@settings(max_examples=30)
@given(weights, st.integers(1, 6), st.integers(1, 3))
def test_zero_weight_candidates_never_sound(w: list[int], n: int, k: int) -> None:
    ir = compile_source(_src(7, w, n, k))[0]
    banned = {lab for lab, wt in zip(("D4", "E4", "F4"), w, strict=True) if wt == 0}
    labels = {e.label for t in ir.tracks for e in t.events if isinstance(e, NoteEvent)}
    assert not labels & banned
    assert [s.name for s in ir.form] == ["X"] * k + ["Y", "X"]


@settings(max_examples=40)
@given(st.integers(1, 60))
def test_recursive_def_length(n: int) -> None:
    src = (
        'piece "r" { def rep(s, n) = if n <= 1 then s else concat(s, rep(s, n - 1)) '
        "instrument s = synth.sine() part p on s { at 0b: rep(seq [C4:0.1b, D4:0.1b], "
        f"{n}) }} }}"
    )
    ir = compile_source(src)[0]
    assert len(ir.tracks[0].events) == 2 * n


@settings(max_examples=60)
@given(
    st.integers(-50, 50),
    st.integers(-50, 50),
    st.sampled_from(["+", "-", "*"]),
    st.sampled_from(["<", "<=", ">", ">=", "==", "!="]),
)
def test_integer_arithmetic_and_comparison_match_python(a: int, b: int, op: str, cmp: str) -> None:
    expr = f"if ({a} {op} {b}) {cmp} 0 then 2 else 1"
    expected = 2 if eval(f"({a} {op} {b}) {cmp} 0") else 1  # noqa: S307 - literal ints only
    src = (
        f'piece "a" {{ def f() = {expr} instrument s = synth.sine() '
        "part p on s { at 0b: loop(seq [C4:1b], f()) } }"
    )
    assert [d.code for d in check_source(src)] == []
    assert len(compile_source(src)[0].tracks[0].events) == expected
