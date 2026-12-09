"""Lexer/parser: MusicaScript source -> AST (musicascript.lang.ast)."""

from __future__ import annotations

import math
import re
from functools import lru_cache
from importlib.resources import files
from typing import Any

from lark import Lark, Token, Transformer, v_args
from lark.exceptions import (
    UnexpectedCharacters,
    UnexpectedEOF,
    UnexpectedInput,
    UnexpectedToken,
    VisitError,
)
from lark.tree import Meta

from . import ast as A
from .diagnostics import Diagnostic, MusicaError, shorten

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


class _LiteralError(Exception):
    """A literal the grammar accepts but the language cannot represent."""

    def __init__(self, diag: Diagnostic):
        self.diag = diag
        super().__init__(diag.message)


def _num(tok: Token | str) -> float:
    """A numeric literal as a finite float (MS002 for literals that overflow a float)."""
    text = str(tok)
    v = float(text)
    if not math.isfinite(v):
        line, col = (tok.line or 0, tok.column or 0) if isinstance(tok, Token) else (0, 0)
        shown = text if len(text) <= 24 else text[:20] + "..."
        raise _LiteralError(Diagnostic("MS002", "error", f"number {shown} is too large", line, col))
    return v


def _whole(tok: Token, what: str, code: str) -> int:
    """A literal that must be a whole number (e.g. a form repeat count)."""
    v = _num(tok)
    if v != int(v):
        raise _LiteralError(
            Diagnostic(
                code,
                "error",
                f"{what} must be a whole number, got {shorten(str(tok))}",
                tok.line or 0,
                tok.column or 0,
            )
        )
    return int(v)


# JSON string escapes (LANGUAGE_SPEC §2), besides `\uXXXX`
_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
_HEX4 = re.compile(r"[0-9A-Fa-f]{4}")


def _decode_string(tok: Token) -> str:
    """The value of a string literal token: its JSON escapes decoded, every other character
    kept as written (#108: the source is already a str, so non-ASCII text such as `é` or
    `武満` is never re-decoded). `\\uXXXX` escapes of a UTF-16 surrogate pair give one
    character. Other escapes and unpaired surrogates are MS003."""
    inner = str(tok)[1:-1]
    if "\\" not in inner:
        return inner
    out: list[str] = []
    i, n = 0, len(inner)
    while i < n:
        c = inner[i]
        if c != "\\":
            j = inner.find("\\", i)
            j = n if j < 0 else j
            out.append(inner[i:j])
            i = j
            continue
        e = inner[i + 1] if i + 1 < n else ""
        if e in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[e])
            i += 2
            continue
        if e != "u" or not _HEX4.fullmatch(inner, i + 2, i + 6):
            raise _string_error(tok, f"unsupported escape '{shorten(inner[i : i + 2])}'")
        cp = int(inner[i + 2 : i + 6], 16)
        i += 6
        if (
            0xD800 <= cp <= 0xDBFF
            and inner.startswith("\\u", i)
            and _HEX4.fullmatch(inner, i + 2, i + 6)
        ):
            low = int(inner[i + 2 : i + 6], 16)
            if 0xDC00 <= low <= 0xDFFF:
                cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00)
                i += 6
        if 0xD800 <= cp <= 0xDFFF:
            raise _string_error(tok, f"unpaired surrogate escape '\\u{cp:04x}'")
        out.append(chr(cp))
    return "".join(out)


def _string_error(tok: Token, what: str) -> _LiteralError:
    return _LiteralError(
        Diagnostic(
            "MS003",
            "error",
            f"string literal has an {what}",
            tok.line or 0,
            tok.column or 0,
            'strings take JSON escapes only: \\" \\\\ \\/ \\b \\f \\n \\r \\t \\uXXXX',
        )
    )


def _cents(tok: Token | None) -> float:
    if tok is None:
        return 0.0
    return _num(Token(tok.type, str(tok)[:-1], line=tok.line, column=tok.column))


@v_args(meta=True)
class _ToAst(Transformer[Token, Any]):
    # ---- scalars ----
    def quantity(self, meta: Meta, ch: list[Token]) -> A.Quantity:
        num, unit = ch
        v = _num(num)
        u = str(unit)
        if u == "kHz":
            v *= 1000.0
        return A.Quantity(v, _UNIT_NORMAL.get(u, u), _tsp(num))

    def number(self, meta: Meta, ch: list[Token]) -> A.Number:
        return A.Number(_num(ch[0]), _tsp(ch[0]))

    def string(self, meta: Meta, ch: list[Token]) -> A.String:
        return A.String(_decode_string(ch[0]), _tsp(ch[0]))

    def time(self, meta: Meta, ch: list[Any]) -> A.Quantity:
        q: A.Quantity = ch[0]
        return q

    def bare_time(self, meta: Meta, ch: list[Token]) -> A.Quantity:
        return A.Quantity(_num(ch[0]), "b", _tsp(ch[0]))

    def note_pitch(self, meta: Meta, ch: list[Token | None]) -> A.NotePitch:
        name = ch[0]
        assert name is not None
        cents = _cents(ch[1] if len(ch) > 1 else None)
        return A.NotePitch(str(name), cents, _tsp(name))

    def degree_pitch(self, meta: Meta, ch: list[Token | None]) -> A.DegreePitch:
        num = ch[0]
        assert num is not None
        cents = _cents(ch[1] if len(ch) > 1 else None)
        return A.DegreePitch(int(_num(num)), cents, _tsp(num))

    def call_pitch(self, meta: Meta, ch: list[A.Call]) -> A.Call:
        return ch[0]

    def name_pitch(self, meta: Meta, ch: list[Token]) -> A.NameRef:
        return A.NameRef(str(ch[0]), _tsp(ch[0]))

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

    # ---- v0.2 arithmetic / comparison / conditional ----
    def _bin(self, op: str, meta: Meta, ch: list[Any]) -> A.BinOp:
        left, right = ch[0], ch[-1]
        return A.BinOp(op, left, right, getattr(left, "span", None) or _sp(meta))

    def add(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("+", meta, ch)

    def sub(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("-", meta, ch)

    def mul(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("*", meta, ch)

    def div(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("/", meta, ch)

    def lt(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("<", meta, ch)

    def le(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("<=", meta, ch)

    def gt(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin(">", meta, ch)

    def ge(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin(">=", meta, ch)

    def eq(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("==", meta, ch)

    def ne(self, meta: Meta, ch: list[Any]) -> A.BinOp:
        return self._bin("!=", meta, ch)

    def if_value(self, meta: Meta, ch: list[Any]) -> A.IfExpr:
        return A.IfExpr(ch[0], ch[1], ch[2], _sp(meta))

    # ---- sequences ----
    def param_entry(self, meta: Meta, ch: list[Any]) -> tuple[str, Any]:
        return (str(ch[0]), ch[1])

    def note_params(self, meta: Meta, ch: list[Any]) -> A.NoteParams:
        return tuple(c for c in ch if c is not None)

    def note_item(self, meta: Meta, ch: list[Any]) -> A.NoteItem:
        return A.NoteItem(ch[0], ch[1], _sp(meta), ch[2] or ())

    def rest_item(self, meta: Meta, ch: list[Any]) -> A.RestItem:
        return A.RestItem(ch[0], _sp(meta))

    def chord_item(self, meta: Meta, ch: list[Any]) -> A.ChordItem:
        # children: pitches..., duration, note_params-or-None
        return A.ChordItem(tuple(ch[:-2]), ch[-2], _sp(meta), ch[-1] or ())

    chord = chord_item

    def seq(self, meta: Meta, ch: list[Any]) -> A.Seq:
        return A.Seq(tuple(c for c in ch if c is not None), _sp(meta))

    def tone(self, meta: Meta, ch: list[Any]) -> A.Tone:
        return A.Tone(ch[0], ch[1] if len(ch) > 1 else None, _sp(meta))

    def event(self, meta: Meta, ch: list[Any]) -> A.Event:
        vel = _num(ch[1]) if len(ch) > 1 and ch[1] is not None else None
        return A.Event(ch[0], vel, _sp(meta))

    # ---- part items ----
    def at_stmt(self, meta: Meta, ch: list[Any]) -> A.AtStmt:
        return A.AtStmt(ch[0], ch[1], _sp(meta))

    def repeat_stmt(self, meta: Meta, ch: list[Any]) -> A.RepeatStmt:
        return A.RepeatStmt(int(_num(ch[0])), ch[1], ch[2], ch[3], _sp(meta))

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

    def def_decl(self, meta: Meta, ch: list[Any]) -> A.DefDecl:
        name, *params, body = ch
        return A.DefDecl(str(name), tuple(str(p) for p in params if p is not None), body, _sp(meta))

    def section_part(self, meta: Meta, ch: list[Any]) -> A.SectionPart:
        return A.SectionPart(str(ch[0]), tuple(ch[1:]), _sp(meta))

    def section_decl(self, meta: Meta, ch: list[Any]) -> A.SectionDecl:
        return A.SectionDecl(str(ch[0]), ch[1], tuple(ch[2:]), _sp(meta))

    def form_item(self, meta: Meta, ch: list[Any]) -> A.FormItem:
        times = _whole(ch[1], "form repeat count", "MS263") if ch[1] is not None else 1
        return A.FormItem(str(ch[0]), times, _sp(meta))

    def form_decl(self, meta: Meta, ch: list[A.FormItem]) -> A.FormDecl:
        return A.FormDecl(tuple(ch), _sp(meta))

    def let_decl(self, meta: Meta, ch: list[Any]) -> A.LetDecl:
        return A.LetDecl(str(ch[0]), ch[1], _sp(meta))

    def tempo_decl(self, meta: Meta, ch: list[Any]) -> A.TempoDecl:
        to = _num(ch[1]) if len(ch) > 1 and ch[1] is not None else None
        over = ch[2] if len(ch) > 2 else None
        return A.TempoDecl(_num(ch[0]), to, over, _sp(meta))

    def meter_decl(self, meta: Meta, ch: list[Token]) -> tuple[str, A.MeterDecl]:
        # kept as written; the compiler checks it (MS215) instead of truncating `3.5/4`
        return ("meter", A.MeterDecl(_num(ch[0]), _num(ch[1]), _sp(meta)))

    def tuning_decl(self, meta: Meta, ch: list[A.Call]) -> tuple[str, A.Call]:
        return ("tuning", ch[0])

    def length_decl(self, meta: Meta, ch: list[A.Quantity]) -> tuple[str, A.Quantity]:
        return ("length", ch[0])

    def channels_decl(self, meta: Meta, ch: list[Token]) -> tuple[str, int]:
        return ("channels", int(_num(ch[0])))

    def speakers_decl(self, meta: Meta, ch: list[Token]) -> tuple[str, A.SpeakersDecl]:
        return ("speakers", A.SpeakersDecl(str(ch[0]), _sp(meta)))

    def meta_entry(self, meta: Meta, ch: list[Any]) -> tuple[str, Any]:
        return (str(ch[0]), ch[1])

    def meta_decl(self, meta: Meta, ch: list[Any]) -> tuple[str, dict[str, Any]]:
        return ("meta", dict(c for c in ch if isinstance(c, tuple)))

    def piece(self, meta: Meta, ch: list[Any]) -> A.Piece:
        title = _decode_string(ch[0])  # #120: decoded like every other string literal
        kw: dict[str, Any] = {}
        lets, insts, buses, parts = [], [], [], []
        defs, sections, forms = [], [], []
        for item in ch[1:]:
            if isinstance(item, A.DefDecl):
                defs.append(item)
            elif isinstance(item, A.SectionDecl):
                sections.append(item)
            elif isinstance(item, A.FormDecl):
                forms.append(item)
            elif isinstance(item, A.TempoDecl):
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
            defs=tuple(defs),
            sections=tuple(sections),
            forms=tuple(forms),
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
        result: A.Piece = _ToAst().transform(tree)
    except UnexpectedInput as e:
        raise MusicaError([_syntax_diag(e, source)]) from None
    except RecursionError:
        # e.g. thousands of nested parentheses: refuse instead of crashing the host
        raise MusicaError([_too_deep()]) from None
    except VisitError as e:  # an exception inside a transformer callback
        if isinstance(e.orig_exc, _LiteralError):
            raise MusicaError([e.orig_exc.diag]) from None
        if isinstance(e.orig_exc, RecursionError):
            raise MusicaError([_too_deep()]) from None
        raise MusicaError(
            [Diagnostic("MS100", "error", f"cannot read this source: {e.orig_exc}")]
        ) from None
    except _LiteralError as e:
        raise MusicaError([e.diag]) from None
    return result


def _too_deep() -> Diagnostic:
    return Diagnostic("MS903", "error", "source nests too deeply to parse")


def _syntax_diag(e: UnexpectedInput, source: str) -> Diagnostic:
    line, col = getattr(e, "line", 0) or 0, getattr(e, "column", 0) or 0
    expected: set[str] = set()
    if isinstance(e, UnexpectedToken):
        expected = set(e.accepts or e.expected)
        kind = "AT" if e.token.type == "_AT" else e.token.type
        got = f"unexpected {kind} {shorten(str(e.token))!r}"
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
    # `_AT` is the keyword `at` that starts an `at <time>:` statement (grammar.lark, #60)
    shown = {"AT" if x == "_AT" else x for x in expected}
    nice = sorted(x for x in shown if not x.startswith("__"))[:8]
    hint = f"expected one of: {', '.join(nice)}" if nice else None
    spaced = _spaced_unit_near(source, _error_offset(e, source))
    if spaced is not None:
        number, unit = shorten(spaced[0]), spaced[1]
        hint = (
            f"a unit must directly follow its number: write {number}{unit}, not {number} {unit}"
            + (f"; {hint}" if hint else "")
        )
    return Diagnostic("MS100", "error", got, line, col, hint)


def _error_offset(e: UnexpectedInput, source: str) -> int:
    if isinstance(e, UnexpectedToken) and e.token.start_pos is not None:
        return int(e.token.start_pos)
    if isinstance(e, UnexpectedEOF):
        return len(source)
    return int(getattr(e, "pos_in_stream", 0) or 0)


_UNIT_NAMES = r"(?:ms|kHz|hz|Hz|dB|db|st|s|b|c|%)"
_SPACED_UNIT = re.compile(
    r"(?<![\w.])([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))[ \t\r\n]+(" + _UNIT_NAMES + r")(?![\w])"
)
_BLANK_TAIL = re.compile(r"(?:\s|//[^\n]*)*")
_STRING_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*')


def _spaced_unit_near(source: str, offset: int) -> tuple[str, str] | None:
    """`<number> <unit>` with whitespace in between, at or just before a syntax error.

    Since #63 a unit must touch its number (`1b`, as LANGUAGE_SPEC.md always said); older
    sources with `1 b` now fail to parse, and this names the cause instead of only the
    expected tokens. Strings and comments are masked so their text never matches.
    """
    masked = _STRING_OR_COMMENT.sub(lambda m: " " * len(m.group(0)), source)
    for m in _SPACED_UNIT.finditer(masked, 0, min(len(masked), offset + 64)):
        if m.start() <= offset <= m.end() or (
            m.end() < offset and _BLANK_TAIL.fullmatch(source, m.end(), offset)
        ):
            return m.group(1), m.group(2)
    return None
