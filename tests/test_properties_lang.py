"""Property-based tests (Hypothesis) for the language: a generator of valid MusicaScript,
formatter idempotence / semantic preservation, and the sequence transforms.

Generator coverage (kept honest; extend it when the grammar grows):
- covered: `piece` title strings (with escapes, braces, `//`), `meta` (`;`/`,`/none
  separators, number/string/quantity values), `tempo` constant and ramp, `meter`, `tuning`
  edo(n, a4:) / cents([12 steps]) / ratios([12 steps]) with `tonic:`, `length`, `channels`,
  `let` (acyclic references), every built-in instrument kind except `sampler` (needs an asset)
  with in-range keyword arguments of every type, buses with 1-3 effects and continuous
  effect-parameter controls (`<fx>` and `<fx>_<n>` selectors), parts with/without routing,
  `at` and `repeat` statements, `vel`, `tone` (with/without pitch), `seq` items (note names
  with cents, `^degree` with cents, Hz pitches, rests, chords, refs, calls), top-level
  `chord`, every sequence function (transpose st/c, retrograde, invert, augment, concat,
  loop), track controls (gain/pan/azimuth) as constants or `curve(...)` with `interp`.
- layout: arbitrary spaces/tabs between tokens, no space next to punctuation, newlines
  inside statements, blank lines, `//` comments (containing quotes, braces, `->`, `//`).
- not covered: positional device arguments, `@name` value refs, list-valued `meta`, plugin
  devices, compile errors (the generator only emits programs that compile).
- deliberately avoided (known bugs, each pinned by a strict xfail below): a pitchless
  `tone <dur>` directly followed by an `at` statement (#60); a separator-less `meta` key
  spelled like a unit after a numeric value (#63).
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from musicascript.ir import MusicIR
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.formatter import format_source
from musicascript.lang.parser import parse
from musicascript.lang.stdlib import DEVICES, Param

Tokens = list[str]
Line = Tokens
_PUNCT = set("{}[](),:;|=/") | {"->"}


# ---------------------------------------------------------------- lexical helpers
def num(x: float) -> str:
    """A NUM token (the grammar has no exponent form)."""
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def string_lit(raw: str) -> str:
    return '"' + raw.replace("\\", "\\\\").replace('"', '\\"') + '"'


names = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True).filter(
    lambda s: s
    not in {
        "piece", "meta", "tempo", "meter", "tuning", "length", "channels", "let", "instrument",
        "bus", "part", "on", "at", "repeat", "every", "from", "vel", "curve", "interp", "seq",
        "rest", "chord", "tone", "over",
    }
)  # fmt: skip
text_chars = st.lists(
    st.sampled_from(list("abc XYZ 019_-+.,:;=|{}[]()/<>'\"\\") + ["//", "->", "é", "♪"]),
    max_size=16,
).map("".join)


@st.composite
def in_range(draw: st.DrawFn, lo: float, hi: float) -> float:
    """A value in [lo, hi] that survives `num()` formatting unchanged."""
    v = float(num(lo + (hi - lo) * draw(st.integers(0, 1000)) / 1000))
    return min(max(v, lo), hi)


# ---------------------------------------------------------------- program model
@dataclasses.dataclass
class Scope:
    lets: list[str]
    n_degrees: int = 12


@st.composite
def pitch(draw: st.DrawFn, sc: Scope) -> Tokens:
    kind = draw(st.sampled_from(["name", "name", "degree", "hz"]))
    cents = draw(st.sampled_from(["", "", "+50c", "-25c", "+3.5c"]))
    if kind == "name":
        letter = draw(st.sampled_from("CDEFGAB"))
        acc = draw(st.sampled_from(["", "#", "b", "x", "bb"]))
        return [f"{letter}{acc}{draw(st.integers(2, 6))}{cents}"]
    if kind == "degree":
        return [f"^{draw(st.integers(0, sc.n_degrees))}{cents}"]
    return [f"{num(draw(in_range(30.0, 2000.0)))}hz"]


durations = st.sampled_from(["1b", "0.5b", "2b", ".25b", "250ms", "0.3s", "1s"])


@st.composite
def seq_item(draw: st.DrawFn, sc: Scope, depth: int) -> Tokens:
    kind = draw(st.sampled_from(["note", "note", "note", "rest", "chord", "ref", "call"]))
    if kind == "ref" and sc.lets:
        return [draw(st.sampled_from(sc.lets))]
    if kind == "call" and depth < 2:
        return draw(call_expr(sc, depth + 1))
    if kind == "rest":
        return ["rest", ":", draw(durations)]
    if kind == "chord":
        ps = draw(st.lists(pitch(sc), min_size=1, max_size=3))
        return ["chord", "[", *_join(ps, ","), "]", ":", draw(durations)]
    return [*draw(pitch(sc)), ":", draw(durations)]


def _join(parts: list[Tokens], sep: str) -> Tokens:
    out: Tokens = []
    for i, p in enumerate(parts):
        if i:
            out.append(sep)
        out.extend(p)
    return out


@st.composite
def seq_expr(draw: st.DrawFn, sc: Scope, depth: int = 0) -> Tokens:
    items = draw(st.lists(seq_item(sc, depth), min_size=1, max_size=4))
    return ["seq", "[", *_join(items, ","), "]"]


@st.composite
def call_expr(draw: st.DrawFn, sc: Scope, depth: int) -> Tokens:
    fn = draw(st.sampled_from(["transpose", "retrograde", "invert", "augment", "concat", "loop"]))
    inner = draw(seq_expr(sc, depth)) if depth < 2 else draw(_leaf_seq(sc))
    if fn == "transpose":
        iv = draw(
            st.sampled_from(
                [f"{draw(st.integers(-12, 12))}st", f"{draw(st.integers(-1200, 1200))}c"]
            )
        )
        return ["transpose", "(", *inner, ",", iv, ")"]
    if fn == "retrograde":
        return ["retrograde", "(", *inner, ")"]
    if fn == "invert":
        axis = f"{draw(st.sampled_from('CDEFGAB'))}{draw(st.integers(4, 5))}"
        return ["invert", "(", *inner, ",", axis, ")"]
    if fn == "augment":
        return ["augment", "(", *inner, ",", num(draw(in_range(0.25, 3.0)) or 1), ")"]
    if fn == "loop":
        return ["loop", "(", *inner, ",", str(draw(st.integers(1, 3))), ")"]
    other = draw(_leaf_seq(sc))
    return ["concat", "(", *inner, ",", *other, ")"]


@st.composite
def _leaf_seq(draw: st.DrawFn, sc: Scope) -> Tokens:
    items = draw(st.lists(st.builds(list, seq_item(sc, 2)), min_size=1, max_size=3))
    return ["seq", "[", *_join(items, ","), "]"]


@st.composite
def event_expr(draw: st.DrawFn, sc: Scope) -> Tokens:
    kind = draw(st.sampled_from(["seq", "seq", "ref", "call", "chord", "tone"]))
    if kind == "ref" and sc.lets:
        out = [draw(st.sampled_from(sc.lets))]
    elif kind == "call":
        out = draw(call_expr(sc, 1))
    elif kind == "chord":
        ps = draw(st.lists(pitch(sc), min_size=1, max_size=3))
        out = ["chord", "[", *_join(ps, ","), "]", ":", draw(durations)]
    elif kind == "tone":
        out = ["tone", draw(durations)] + (["at", *draw(pitch(sc))] if draw(st.booleans()) else [])
    else:
        out = draw(seq_expr(sc))
    # A bare `tone <dur>` followed by an `at` statement does not parse (issue #60, see
    # test_bare_tone_followed_by_at_statement), so pitchless tones always carry `vel`.
    if draw(st.booleans()) or out[0] == "tone" and len(out) == 2:
        out += ["vel", num(draw(in_range(0.0, 1.0)))]
    return out


def _value_tokens(p: Param, v: float) -> str:
    unit = {"time": "s", "hz": "hz", "db": "dB", "num": ""}[p.type]
    return num(v) + unit


@st.composite
def device_call(draw: st.DrawFn, kind: str) -> Tokens:
    """`kind(name: value, ...)` with a random subset of in-range keyword arguments."""
    args: list[Tokens] = []
    for name, p in DEVICES[kind].items():
        if not draw(st.booleans()):
            continue
        if p.type in ("time", "hz", "db", "num") and p.min is not None and p.max is not None:
            hi = min(p.max, 2.0) if p.type == "time" else p.max
            val = [_value_tokens(p, draw(in_range(p.min, hi)))]
        elif p.choices:
            val = [string_lit(draw(st.sampled_from(p.choices)))]
        elif p.type == "list":
            items = draw(st.lists(in_range(0.0, 1.0), min_size=1, max_size=4))
            val = ["[", *_join([[num(x)] for x in items], ","), "]"]
        elif name == "source":
            val = [string_lit("sine")]
        else:
            continue
        args.append([name, ":", *val])
    return [kind, "(", *_join(args, ","), ")"]


@st.composite
def curve_or_value(draw: st.DrawFn, p: Param, lo: float, hi: float) -> Tokens:
    if draw(st.booleans()):
        return [_value_tokens(p, draw(in_range(lo, hi)))]
    times = sorted(set(draw(st.lists(in_range(0.0, 8.0), min_size=1, max_size=4))))
    pts = [[f"{num(t)}s", ":", _value_tokens(p, draw(in_range(lo, hi)))] for t in times]
    out = ["curve", "(", *_join(pts, ","), ")"]
    if draw(st.booleans()):
        out += ["interp", draw(st.sampled_from(["linear", "exp", "step", "smooth"]))]
    return out


UNIT_NAMES = {"ms", "khz", "hz", "db", "st", "s", "b", "c"}
TRACK_CTL = {
    "gain": (Param("db", 0.0), -60.0, 12.0),
    "pan": (Param("num", 0.0), -1.0, 1.0),
    "azimuth": (Param("num", 0.0), -360.0, 360.0),
}
INSTRUMENTS = sorted(k for k in DEVICES if k.startswith("synth."))
EFFECTS = sorted(k for k in DEVICES if k.startswith("fx."))


@st.composite
def programs(draw: st.DrawFn) -> list[Line]:
    """A valid MusicaScript program as lines of tokens."""
    used = draw(st.lists(names, min_size=8, max_size=8, unique=True))
    inst_names, bus_names, let_names, part_names = used[:2], used[2:3], used[3:5], used[5:8]
    lines: list[Line] = []
    # tuning
    tkind = draw(st.sampled_from(["none", "edo", "cents", "ratios"]))
    n_deg = 12
    if tkind == "edo":
        n_deg = draw(st.integers(5, 53))
        tun = [
            "tuning",
            "edo",
            "(",
            str(n_deg),
            ",",
            "a4",
            ":",
            f"{draw(st.integers(400, 480))}hz",
            ")",
        ]
    elif tkind in ("cents", "ratios"):
        cents = sorted(
            set(draw(st.lists(st.integers(1, 1199), min_size=11, max_size=11, unique=True)))
        )
        steps = [0.0, *map(float, cents)]
        vals = (
            [num(c) for c in steps] if tkind == "cents" else [num(2 ** (c / 1200)) for c in steps]
        )
        n_deg = len(vals)
        tonic = (
            [",", "tonic", ":", draw(st.sampled_from(["C4", "D4", "262hz"]))]
            if draw(st.booleans())
            else []
        )
        tun = ["tuning", tkind, "(", "[", *_join([[v] for v in vals], ","), "]", *tonic, ")"]
        if tkind == "ratios":  # ratios must ascend after rounding to 6 decimals
            if [float(v) for v in vals] != sorted(float(v) for v in vals) or len(set(vals)) != 12:
                tun = []
    else:
        tun = []
    sc = Scope(lets=[], n_degrees=min(n_deg, 12))
    decls: list[Line] = []
    if tun:
        decls.append(tun)
    if draw(st.booleans()):
        bpm0 = draw(st.integers(30, 240))
        tempo = ["tempo", str(bpm0)]
        if draw(st.booleans()):
            tempo += [
                "->",
                num(draw(in_range(30.0, 240.0))),
                "over",
                f"{draw(st.integers(1, 16))}b",
            ]
        decls.append(tempo)
    if draw(st.booleans()):
        decls.append(
            ["meter", str(draw(st.integers(1, 12))), "/", str(draw(st.sampled_from([2, 4, 8])))]
        )
    if draw(st.booleans()):
        decls.append(["length", f"{draw(st.integers(1, 40))}s"])
    if draw(st.booleans()):
        decls.append(["channels", str(draw(st.integers(1, 4)))])
    if draw(st.booleans()):
        entries: list[Tokens] = []
        # keys spelled like a unit need a separator after a numeric value (issue #63)
        for k in draw(
            st.lists(names.filter(lambda n: n not in UNIT_NAMES), max_size=3, unique=True)
        ):
            v = draw(
                st.one_of(
                    st.builds(lambda i: str(i), st.integers(0, 999)),
                    st.builds(string_lit, text_chars),
                    st.sampled_from(["120hz", "-3dB", "1b"]),
                )
            )
            entries.append([k, ":", v, *draw(st.sampled_from([[], [";"], [","]]))])
        decls.append(["meta", "{", *[t for e in entries for t in e], "}"])
    for ln in let_names:  # acyclic: each let only refers to earlier ones
        decls.append(["let", ln, "=", *draw(seq_expr(sc))])
        sc.lets.append(ln)
    inst_kind: dict[str, str] = {}
    for name in inst_names:
        kind = draw(st.sampled_from(INSTRUMENTS))
        inst_kind[name] = kind
        decls.append(["instrument", name, "=", *draw(device_call(kind))])
    buses: list[str] = []
    for name in bus_names[: draw(st.integers(0, 1))]:
        fx = draw(st.lists(st.sampled_from(EFFECTS), min_size=1, max_size=3))
        chain = _join([draw(device_call(k)) for k in fx], "|")
        body: Tokens = []
        seen: set[tuple[str, str]] = set()
        for i, k in enumerate(fx):
            short = k[3:]
            n_same = fx.count(k)
            sel = short if n_same == 1 else f"{short}_{fx[: i + 1].count(k)}"
            cont = [(pn, p) for pn, p in DEVICES[k].items() if p.continuous]
            if not cont or not draw(st.booleans()):
                continue
            pn, p = draw(st.sampled_from(cont))
            if (sel, pn) in seen:
                continue
            seen.add((sel, pn))
            assert p.min is not None and p.max is not None
            body += [f"{sel}.{pn}", ":", *draw(curve_or_value(p, p.min, p.max))]
        decls.append(
            ["bus", name, "=", *chain, *(["{", *body, "}"] if body or draw(st.booleans()) else [])]
        )
        buses.append(name)
    parts: list[list[Line]] = []
    for i, name in enumerate(part_names[: draw(st.integers(1, 3))]):
        inst = draw(st.sampled_from(inst_names))
        head = ["part", name, "on", inst]
        if buses and draw(st.booleans()):
            head += ["->", buses[0]]
        body_lines: list[Line] = []
        n_stmts = draw(st.integers(1 if i == 0 else 0, 3))
        for _ in range(n_stmts):
            ev = draw(event_expr(sc))
            if draw(st.integers(0, 3)) == 0:
                t0 = draw(st.sampled_from(["0b", "1b", "0s", "500ms"]))
                every = draw(st.sampled_from(["1b", "2b", "0.5s", "1s"]))
                body_lines.append(
                    ["repeat", str(draw(st.integers(1, 4))), "every", every, "from", t0, ":", *ev]
                )
            else:
                t = draw(st.sampled_from(["0b", "2b", "4.5b", "0s", "1.25s", "300ms"]))
                body_lines.append(["at", t, ":", *ev])
        if i == 0:  # guarantee at least one sounding event (MS302 otherwise)
            tail = draw(seq_expr(sc))[2:]
            body_lines.append(["at", "0b", ":", "seq", "[", "C4", ":", "1b", ",", *tail])
        for target in draw(st.lists(st.sampled_from(sorted(TRACK_CTL)), max_size=2, unique=True)):
            p, lo, hi = TRACK_CTL[target]
            body_lines.append([target, ":", *draw(curve_or_value(p, lo, hi))])
        cont = [(pn, p) for pn, p in DEVICES[inst_kind[inst]].items() if p.continuous]
        if cont and draw(st.booleans()):
            pn, p = draw(st.sampled_from(cont))
            assert p.min is not None and p.max is not None
            body_lines.append([pn, ":", *draw(curve_or_value(p, p.min, p.max))])
        parts.append([[*head, "{"], *draw(st.permutations(body_lines)), ["}"]])
    items: list[list[Line]] = [[d] for d in decls] + parts
    items = draw(st.permutations(items))
    title = string_lit(draw(text_chars))
    lines = [["piece", title, "{"], *[ln for it in items for ln in it], ["}"]]
    return lines


# ---------------------------------------------------------------- layout
comments = st.builds(lambda t: "//" + t.replace("\n", " "), text_chars)


@st.composite
def layout(draw: st.DrawFn, lines: list[Line]) -> str:
    """Render token lines with arbitrary (grammar-legal) whitespace, line breaks, blank
    lines and comments."""

    def sep(a: str, b: str) -> str:
        glue = a in _PUNCT or b in _PUNCT
        choices = [" ", "  ", "\t", "\n   "] + ([""] * 3 if glue else [])
        s = draw(st.sampled_from(choices))
        if "\n" in s and draw(st.booleans()):
            s = " " + draw(comments) + s
        return s

    out: list[str] = []
    for line in lines:
        text = line[0]
        for a, b in zip(line, line[1:], strict=False):
            text += sep(a, b) + b
        indent = draw(st.sampled_from(["", "  ", "\t", "        "]))
        trail = draw(st.sampled_from(["", " ", "\t"]))
        if draw(st.integers(0, 4)) == 0:
            trail += " " + draw(comments)
        out.append(indent + text + trail)
        if draw(st.integers(0, 5)) == 0:
            out.append(draw(st.sampled_from(["", "   ", "\t"])))
    return "\n".join(out) + draw(st.sampled_from(["", "\n", "\n\n"]))


sources = programs().flatmap(layout)


# ---------------------------------------------------------------- comparisons
def strip_spans(x: Any) -> Any:
    """AST with every `span` zeroed (spans are positions, not meaning)."""
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        kw = {f.name: strip_spans(getattr(x, f.name)) for f in dataclasses.fields(x)}
        if "span" in kw:
            kw["span"] = (0, 0)
        return type(x)(**kw)
    if isinstance(x, tuple):
        return tuple(strip_spans(v) for v in x)
    if isinstance(x, dict):
        return {k: strip_spans(v) for k, v in x.items()}
    return x


def semantic(ir: MusicIR) -> dict[str, Any]:
    """IR minus what legitimately depends on layout: the source hash and source lines."""
    d = ir.model_dump(exclude={"provenance": {"source_sha256"}})
    for t in d["tracks"]:
        for e in t["events"]:
            e["source"].pop("line")
    return d


# ---------------------------------------------------------------- properties
@settings(max_examples=80)
@given(sources)
def test_generated_programs_compile(src: str) -> None:
    """Generator honesty: every generated program is valid (no error diagnostics)."""
    ir, diags = compile_source(src)
    assert not [d for d in diags if d.severity == "error"]
    assert any(t.events for t in ir.tracks)


@settings(max_examples=80)
@given(sources)
def test_formatter_idempotent(src: str) -> None:
    f1 = format_source(src)
    assert format_source(f1) == f1


@settings(max_examples=80)
@given(sources)
def test_formatter_preserves_meaning(src: str) -> None:
    f1 = format_source(src)
    assert strip_spans(parse(f1)) == strip_spans(parse(src))
    assert semantic(compile_source(f1)[0]) == semantic(compile_source(src)[0])


# ---- sequence transforms (language stdlib; tuning-neutral, act on frequency)
@st.composite
def let_seqs(draw: st.DrawFn) -> str:
    """A sequence that always sounds (a leading note) followed by random items."""
    toks = draw(seq_expr(Scope(lets=[])))
    return " ".join(["seq", "[", "C4:1b", ",", *toks[2:]])


def _events(body: str, let: str, decl: str = "") -> list[tuple[float, float, float]]:
    src = (
        f'piece "t" {{ {decl}\n let x = {let}\n instrument i = synth.sine()\n'
        f" part p on i {{ at 0b: {body} }} }}"
    )
    try:
        ir, _ = compile_source(src)
    except MusicaError as e:
        # The identities only hold while every intermediate pitch is representable
        # (0 < f < 24000 Hz); out-of-range results are reported as MS240, not computed.
        assert {d.code for d in e.diagnostics if d.severity == "error"} <= {"MS240", "MS302"}
        assume(False)
    return sorted((e.start, e.dur, e.freq) for e in ir.tracks[0].events)  # type: ignore[union-attr]


def _same(a: list[tuple[float, float, float]], b: list[tuple[float, float, float]]) -> bool:
    return len(a) == len(b) and all(
        math.isclose(x, y, rel_tol=1e-12, abs_tol=1e-12)
        for p, q in zip(a, b, strict=True)
        for x, y in zip(p, q, strict=True)
    )


tempo_decls = st.sampled_from(
    ["", "tempo 90", "tempo 60 -> 140 over 6b", "tuning edo(19)", "tuning edo(31, a4: 432hz)"]
)
intervals = st.one_of(
    st.integers(-24, 24).map(lambda k: (f"{k}st", 100.0 * k)),
    st.integers(-2400, 2400).map(lambda k: (f"{k}c", float(k))),
)
axes = st.builds(lambda letter, o: f"{letter}{o}", st.sampled_from("CDEFGAB"), st.integers(3, 5))


@settings(max_examples=40)
@given(let_seqs(), intervals, tempo_decls)
def test_transpose_inverse_is_identity(let: str, iv: tuple[str, float], decl: str) -> None:
    tok, c = iv
    back = f"{num(-c)}c"
    assert _same(
        _events(f"transpose(transpose(x, {tok}), {back})", let, decl), _events("x", let, decl)
    )


@settings(max_examples=40)
@given(let_seqs(), intervals, intervals, tempo_decls)
def test_transpose_composes_additively(
    let: str, a: tuple[str, float], b: tuple[str, float], decl: str
) -> None:
    lhs = _events(f"transpose(transpose(x, {a[0]}), {b[0]})", let, decl)
    rhs = _events(f"transpose(x, {num(a[1] + b[1])}c)", let, decl)
    assert _same(lhs, rhs)


@settings(max_examples=40)
@given(let_seqs(), axes, tempo_decls)
def test_invert_is_an_involution(let: str, axis: str, decl: str) -> None:
    assert _same(_events(f"invert(invert(x, {axis}), {axis})", let, decl), _events("x", let, decl))


@settings(max_examples=40)
@given(let_seqs(), axes, intervals)
def test_invert_conjugates_transpose(let: str, axis: str, iv: tuple[str, float]) -> None:
    """Inverting a transposed line equals transposing the inverted line the other way."""
    lhs = _events(f"invert(transpose(x, {iv[0]}), {axis})", let)
    rhs = _events(f"transpose(invert(x, {axis}), {num(-iv[1])}c)", let)
    assert _same(lhs, rhs)


@settings(max_examples=40)
@given(let_seqs(), tempo_decls)
def test_retrograde_involution_and_unit_augment(let: str, decl: str) -> None:
    base = _events("x", let, decl)
    assert _events("retrograde(retrograde(x))", let, decl) == base
    assert _events("augment(x, 1)", let, decl) == base
    assert _events("transpose(x, 0st)", let, decl) == base
    up = _events("transpose(x, 12st)", let, decl)
    assert _same(up, [(s, d, 2 * f) for s, d, f in base])


# ---- known language bug (xfail strict: flips to a failure once fixed)
@pytest.mark.xfail(
    strict=True,
    reason="grammar ambiguity: `tone <dur>` takes the next statement's `at` as its pitch "
    "(LALR shift); GitHub issue #60",
)
def test_bare_tone_followed_by_at_statement() -> None:
    src = 'piece "t" {\n instrument i = synth.sine()\n part p on i {\n  at 0s: tone 1s\n  at 2s: seq [C4:1b]\n }\n}\n'
    ir, _ = compile_source(src)
    assert len(ir.tracks[0].events) == 2


@pytest.mark.xfail(
    strict=True,
    reason="separator-less meta entry whose key is spelled like a unit is lexed as the "
    "previous value's unit; GitHub issue #63",
)
def test_meta_entry_named_like_a_unit_without_separator() -> None:
    src = 'piece "t" {\n meta { seed: 7 s: 1 }\n instrument i = synth.sine()\n part p on i { at 0s: seq [C4:1b] }\n}\n'
    ir, _ = compile_source(src)
    assert ir.seed == 7 and ir.meta["s"] == 1.0


# ---- robustness: extreme pitches are diagnostics, never crashes
@settings(max_examples=60)
@given(
    st.one_of(
        st.integers(-(10**7), 10**7).map(lambda k: f"transpose(seq [C4:1b, ^3:1b], {k}c)"),
        st.integers(-(10**5), 10**5).map(lambda k: f"seq [^{abs(k)}:1b]"),
        st.integers(-(10**4), 10**4).map(lambda k: f"seq [A4{k:+d}c:1b]" if k else "seq [A4:1b]"),
        st.builds(
            lambda a, b: f"invert(seq [{a}:1b], {b})",
            st.sampled_from(["C0", "C2", "A4", "B9"]),
            st.sampled_from(["C0", "C1", "A4", "B9"]),
        ),
    ),
    st.sampled_from(["", "tuning edo(1)", "tuning edo(400)", "tuning edo(12, a4: 20000hz)"]),
)
def test_extreme_pitches_never_crash_the_compiler(body: str, decl: str) -> None:
    src = f'piece "t" {{ {decl}\n instrument i = synth.sine()\n part p on i {{ at 0b: {body} }} }}'
    try:
        ir, _ = compile_source(src)
    except MusicaError as e:
        assert any(d.severity == "error" for d in e.diagnostics)
        return
    for t in ir.tracks:
        for ev in t.events:
            assert 0 < ev.freq < 24000  # type: ignore[union-attr]


@pytest.mark.parametrize("src", ["", "piece", 'piece "x" {', "}}}", "// only a comment"])
def test_formatter_total_on_junk(src: str) -> None:
    f1 = format_source(src)
    assert format_source(f1) == f1
