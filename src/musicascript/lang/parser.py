"""Lexer/parser: MusicaScript source -> AST (musicascript.lang.ast)."""

from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
from typing import Any

from lark import Lark, Token, Transformer, v_args
from lark.exceptions import UnexpectedCharacters, UnexpectedEOF, UnexpectedInput, UnexpectedToken
from lark.tree import Meta

from . import ast as A
from .diagnostics import Diagnostic, MusicaError

MAX_SOURCE_BYTES = 256_000


@lru_cache(maxsize=1)
def _parser() -> Lark:
    grammar = files("musicascript.lang").joinpath("grammar.lark").read_text(encoding="utf-8")
    return Lark(grammar, parser="lalr", propagate_positions=True, maybe_placeholders=True)


def _sp(meta: Meta) -> A.Span:
    return (getattr(meta, "line", 0) or 0, getattr(meta, "column", 0) or 0)


def _tsp(tok: Token) -> A.Span:
    return (tok.line or 0, tok.column or 0)


_UNIT_NORMAL = {"hz": "hz", "Hz": "hz", "kHz": "hz", "dB": "db", "db": "db"}


@v_args(meta=True)
class _ToAst(Transformer[Token, Any]):
    # ---- scalars ----
    def quantity(self, meta: Meta, ch: list[Token]) -> A.Quantity:
        num, unit = ch
        v = float(num)
        u = str(unit)
        if u == "kHz":
            v *= 1000.0
        return A.Quantity(v, _UNIT_NORMAL.get(u, u), _tsp(num))

    def number(self, meta: Meta, ch: list[Token]) -> A.Number:
        return A.Number(float(ch[0]), _tsp(ch[0]))

    def string(self, meta: Meta, ch: list[Token]) -> A.String:
        raw = str(ch[0])
        return A.String(raw[1:-1].encode().decode("unicode_escape"), _tsp(ch[0]))

    def time(self, meta: Meta, ch: list[Any]) -> A.Quantity:
        q: A.Quantity = ch[0]
        return q

    def bare_time(self, meta: Meta, ch: list[Token]) -> A.Quantity:
        return A.Quantity(float(ch[0]), "b", _tsp(ch[0]))

    def note_pitch(self, meta: Meta, ch: list[Token | None]) -> A.NotePitch:
        name = ch[0]
        assert name is not None
        cents = float(str(ch[1])[:-1]) if len(ch) > 1 and ch[1] is not None else 0.0
        return A.NotePitch(str(name), cents, _tsp(name))

    def degree_pitch(self, meta: Meta, ch: list[Token | None]) -> A.DegreePitch:
        num = ch[0]
        assert num is not None
        cents = float(str(ch[1])[:-1]) if len(ch) > 1 and ch[1] is not None else 0.0
        return A.DegreePitch(int(float(num)), cents, _tsp(num))

    def q_pitch(self, meta: Meta, ch: list[A.Quantity]) -> A.HzPitch | A.Quantity:
        q = ch[0]
        if q.unit == "hz":
            return A.HzPitch(q.value, q.span)
        return q  # checker reports wrong unit

    def listval(self, meta: Meta, ch: list[Any]) -> A.ListValue:
        return A.ListValue(tuple(c for c in ch if c is not None), _sp(meta))

    def name_ref(self, meta: Meta, ch: list[Token]) -> A.NameRef:
        return A.NameRef(str(ch[0]), _tsp(ch[0]))

    def expr_ref(self, meta: Meta, ch: list[Token]) -> A.NameRef:
        return A.NameRef(str(ch[0]), _tsp(ch[0]))

    def ref(self, meta: Meta, ch: list[Token]) -> A.NameRef:
        return A.NameRef(str(ch[0]), _tsp(ch[0]))

    # ---- calls ----
    def kwarg(self, meta: Meta, ch: list[Any]) -> A.Arg:
        return A.Arg(str(ch[0]), ch[1], _sp(meta))

    def posarg(self, meta: Meta, ch: list[Any]) -> A.Arg:
        return A.Arg(None, ch[0], _sp(meta))

    def call(self, meta: Meta, ch: list[Any]) -> A.Call:
        fn = ch[0]
        args = tuple(a for a in ch[1:] if a is not None)
        return A.Call(str(fn), args, _tsp(fn))

    # ---- sequences ----
    def note_item(self, meta: Meta, ch: list[Any]) -> A.NoteItem:
        return A.NoteItem(ch[0], ch[1], _sp(meta))

    def rest_item(self, meta: Meta, ch: list[Any]) -> A.RestItem:
        return A.RestItem(ch[0], _sp(meta))

    def chord_item(self, meta: Meta, ch: list[Any]) -> A.ChordItem:
        return A.ChordItem(tuple(ch[:-1]), ch[-1], _sp(meta))

    chord = chord_item

    def seq(self, meta: Meta, ch: list[Any]) -> A.Seq:
        return A.Seq(tuple(c for c in ch if c is not None), _sp(meta))

    def tone(self, meta: Meta, ch: list[Any]) -> A.Tone:
        return A.Tone(ch[0], ch[1] if len(ch) > 1 else None, _sp(meta))

    def event(self, meta: Meta, ch: list[Any]) -> A.Event:
        vel = float(ch[1]) if len(ch) > 1 and ch[1] is not None else None
        return A.Event(ch[0], vel, _sp(meta))

    # ---- part items ----
    def at_stmt(self, meta: Meta, ch: list[Any]) -> A.AtStmt:
        return A.AtStmt(ch[0], ch[1], _sp(meta))

    def repeat_stmt(self, meta: Meta, ch: list[Any]) -> A.RepeatStmt:
        return A.RepeatStmt(int(float(ch[0])), ch[1], ch[2], ch[3], _sp(meta))

    def curve_point(self, meta: Meta, ch: list[Any]) -> A.CurvePoint:
        return A.CurvePoint(ch[0], ch[1], _sp(meta))

    def curve(self, meta: Meta, ch: list[Any]) -> A.Curve:
        interp = "linear"
        pts = [c for c in ch if isinstance(c, A.CurvePoint)]
        if ch and isinstance(ch[-1], Token):
            interp = str(ch[-1])
        return A.Curve(tuple(pts), interp, _sp(meta))

    def curve_or_value(self, meta: Meta, ch: list[Any]) -> Any:
        return ch[0]

    def control_stmt(self, meta: Meta, ch: list[Any]) -> A.ControlStmt:
        return A.ControlStmt(str(ch[0]), ch[1], _sp(meta))

    # ---- declarations ----
    def route(self, meta: Meta, ch: list[Token]) -> str:
        return str(ch[0])

    def part_decl(self, meta: Meta, ch: list[Any]) -> A.PartDecl:
        name, inst, route, *items = ch
        return A.PartDecl(str(name), str(inst), route, tuple(items), _sp(meta))

    def instrument_decl(self, meta: Meta, ch: list[Any]) -> A.InstrumentDecl:
        return A.InstrumentDecl(str(ch[0]), ch[1], _sp(meta))

    def fx_chain(self, meta: Meta, ch: list[A.Call]) -> tuple[A.Call, ...]:
        return tuple(ch)

    def bus_control(self, meta: Meta, ch: list[Any]) -> A.ControlStmt:
        return A.ControlStmt(str(ch[0]), ch[1], _sp(meta))

    def bus_body(self, meta: Meta, ch: list[A.ControlStmt]) -> tuple[A.ControlStmt, ...]:
        return tuple(ch)

    def bus_decl(self, meta: Meta, ch: list[Any]) -> A.BusDecl:
        return A.BusDecl(str(ch[0]), ch[1], _sp(meta), ch[2] or ())

    def let_decl(self, meta: Meta, ch: list[Any]) -> A.LetDecl:
        return A.LetDecl(str(ch[0]), ch[1], _sp(meta))

    def tempo_decl(self, meta: Meta, ch: list[Any]) -> A.TempoDecl:
        to = float(ch[1]) if len(ch) > 1 and ch[1] is not None else None
        over = ch[2] if len(ch) > 2 else None
        return A.TempoDecl(float(ch[0]), to, over, _sp(meta))

    def meter_decl(self, meta: Meta, ch: list[Token]) -> tuple[str, tuple[int, int]]:
        return ("meter", (int(float(ch[0])), int(float(ch[1]))))

    def tuning_decl(self, meta: Meta, ch: list[A.Call]) -> tuple[str, A.Call]:
        return ("tuning", ch[0])

    def length_decl(self, meta: Meta, ch: list[A.Quantity]) -> tuple[str, A.Quantity]:
        return ("length", ch[0])

    def channels_decl(self, meta: Meta, ch: list[Token]) -> tuple[str, int]:
        return ("channels", int(float(ch[0])))

    def speakers_decl(self, meta: Meta, ch: list[Token]) -> tuple[str, A.SpeakersDecl]:
        return ("speakers", A.SpeakersDecl(str(ch[0]), _sp(meta)))

    def meta_entry(self, meta: Meta, ch: list[Any]) -> tuple[str, Any]:
        return (str(ch[0]), ch[1])

    def meta_decl(self, meta: Meta, ch: list[Any]) -> tuple[str, dict[str, Any]]:
        return ("meta", dict(c for c in ch if isinstance(c, tuple)))

    def piece(self, meta: Meta, ch: list[Any]) -> A.Piece:
        title = str(ch[0])[1:-1]
        kw: dict[str, Any] = {}
        lets, insts, buses, parts = [], [], [], []
        for item in ch[1:]:
            if isinstance(item, A.TempoDecl):
                kw["tempo"] = item
            elif isinstance(item, A.LetDecl):
                lets.append(item)
            elif isinstance(item, A.InstrumentDecl):
                insts.append(item)
            elif isinstance(item, A.BusDecl):
                buses.append(item)
            elif isinstance(item, A.PartDecl):
                parts.append(item)
            elif isinstance(item, tuple):
                kw[item[0]] = item[1]
        return A.Piece(
            title=title,
            lets=tuple(lets),
            instruments=tuple(insts),
            buses=tuple(buses),
            parts=tuple(parts),
            span=_sp(meta),
            **kw,
        )

    def start(self, meta: Meta, ch: list[A.Piece]) -> A.Piece:
        return ch[0]


def parse(source: str) -> A.Piece:
    """Parse MusicaScript source. Raises MusicaError with diagnostics on syntax errors."""
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise MusicaError(
            [Diagnostic("MS001", "error", f"source exceeds {MAX_SOURCE_BYTES} bytes")]
        )
    try:
        tree = _parser().parse(source)
    except UnexpectedInput as e:
        raise MusicaError([_syntax_diag(e, source)]) from None
    result: A.Piece = _ToAst().transform(tree)
    return result


def _syntax_diag(e: UnexpectedInput, source: str) -> Diagnostic:
    line, col = getattr(e, "line", 0) or 0, getattr(e, "column", 0) or 0
    expected: set[str] = set()
    if isinstance(e, UnexpectedToken):
        expected = set(e.accepts or e.expected)
        got = f"unexpected {e.token.type} {str(e.token)!r}"
    elif isinstance(e, UnexpectedCharacters):
        expected = set(e.allowed or ())
        pos = e.pos_in_stream or 0
        got = (
            f"unexpected character {source[pos]!r}" if pos < len(source) else "unexpected character"
        )
    elif isinstance(e, UnexpectedEOF):
        expected = set(e.expected)
        got = "unexpected end of input"
    else:
        got = "syntax error"
    nice = sorted(x for x in expected if not x.startswith("__"))[:8]
    hint = f"expected one of: {', '.join(nice)}" if nice else None
    return Diagnostic("MS100", "error", got, line, col, hint)
