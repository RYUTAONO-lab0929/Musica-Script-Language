"""The TextMate grammar (editors/textmate) against the real language (#5).

Two kinds of checks:

- sync: every keyword, operator, unit and built-in name the parser, compiler and standard
  library know is in the TextMate grammar, and the grammar lists nothing they do not know;
- tokens: every .msc in the repository (examples, demos, test fixtures) and a snippet with
  each lexical form is tokenised by a small TextMate engine below and compared, token by token,
  with the tokens Lark produces from the normative grammar (keywords, strings, comments, pitches,
  numbers with units, operators, built-in names).

The engine runs the grammar's regexes with Python `re`, so the grammar keeps to the regex subset
Python and Oniguruma share (lookarounds, classes, groups; no \\G, \\h, possessive quantifiers).
It implements what this grammar uses: `match`/`captures`, `begin`/`end` (the end pattern wins a
tie, as in vscode-textmate), `include` of repository rules, and the earliest-match-first,
first-listed-on-tie rule. The same grammar was also run through vscode-textmate with
vscode-oniguruma outside the test suite (see the PR); this test needs no Node.
"""

from __future__ import annotations

import json
import re
import tomllib
from functools import cache, lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any, get_args

import pytest
from lark import Lark, Token

from musicascript.ir.models import SPEAKER_PRESETS, ControlCurve
from musicascript.lang.compiler import BUILTIN_FUNCTIONS, check_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.parser import parse
from musicascript.lang.stdlib import DEVICES, FUNCTIONS, TRACK_CONTROLS

ROOT = Path(__file__).resolve().parents[1]
GRAMMAR_PATH = ROOT / "editors" / "textmate" / "musicascript.tmLanguage.json"
LARK_SRC = files("musicascript.lang").joinpath("grammar.lark").read_text(encoding="utf-8")
SOURCES = sorted(
    {
        *ROOT.glob("examples/**/*.msc"),
        *ROOT.glob("demos/*/*.msc"),
        *ROOT.glob("tests/fixtures/**/*.msc"),
    }
)

Rule = dict[str, Any]
Scoped = list[tuple[int, int, str]]  # (start, end, scope) on one line


@lru_cache(maxsize=1)
def _grammar() -> Rule:
    g: Rule = json.loads(GRAMMAR_PATH.read_text(encoding="utf-8"))
    return g


def _all_regexes(node: Any) -> list[str]:
    out: list[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("match", "begin", "end") and isinstance(v, str):
                out.append(v)
            else:
                out += _all_regexes(v)
    elif isinstance(node, list):
        for v in node:
            out += _all_regexes(v)
    return out


# ---------------------------------------------------------------- a minimal TextMate engine


def _flatten(patterns: list[Rule]) -> list[Rule]:
    """Include references and pattern-only containers expanded, in order."""
    repo = _grammar()["repository"]
    out: list[Rule] = []
    for p in patterns:
        if "include" in p:
            out += _flatten([repo[p["include"].removeprefix("#")]])
        elif "match" in p or "begin" in p:
            out.append(p)
        else:
            out += _flatten(p["patterns"])
    return out


@cache
def _rx(src: str) -> re.Pattern[str]:
    return re.compile(src)


def _captures(m: re.Match[str], caps: dict[str, Rule] | None, out: Scoped) -> None:
    for g, rule in (caps or {}).items():
        gi = int(g)
        if m.group(gi) is not None and m.end(gi) > m.start(gi):
            out.append((m.start(gi), m.end(gi), rule["name"]))


def tokenize(text: str) -> list[Scoped]:
    """Per line, the (start, end, scope) spans the grammar assigns (innermost scope last)."""
    top = _flatten(_grammar()["patterns"])
    lines: list[Scoped] = []
    open_rule: Rule | None = None
    for line in text.split("\n"):
        spans: Scoped = []
        pos = 0
        open_start = 0
        while pos <= len(line):
            if open_rule is not None:
                end = _rx(open_rule["end"]).search(line, pos)
                best: tuple[re.Match[str], Rule] | None = None
                for r in _flatten(open_rule.get("patterns", [])):
                    m = _rx(r["match"]).search(line, pos)
                    if m and (best is None or m.start() < best[0].start()):
                        best = (m, r)
                if end and (best is None or end.start() <= best[0].start()):
                    _captures(end, open_rule.get("endCaptures"), spans)
                    spans.insert(0, (open_start, end.end(), open_rule["name"]))
                    open_rule = None
                    pos = end.end() if end.end() > pos else pos + 1
                    continue
                if best is None:  # cannot happen with `$` in every end pattern
                    raise AssertionError(f"unterminated {open_rule['name']} in {line!r}")
                m, r = best
                spans.append((m.start(), m.end(), r["name"]))
                pos = max(m.end(), pos + 1)
                continue
            found: tuple[re.Match[str], Rule] | None = None
            for r in top:
                m = _rx(r.get("match") or r["begin"]).search(line, pos)
                if m and (found is None or m.start() < found[0].start()):
                    found = (m, r)
            if found is None:
                break
            m, r = found
            if "begin" in r:
                _captures(m, r.get("beginCaptures"), spans)
                open_rule, open_start = r, m.start()
                pos = m.end()
                continue
            if "name" in r:
                spans.append((m.start(), m.end(), r["name"]))
            _captures(m, r.get("captures"), spans)
            pos = max(m.end(), pos + 1)
        assert open_rule is None, f"a string never spans lines: {line!r}"
        lines.append(spans)
    return lines


def scopes_at(lines: list[Scoped], line: int, col: int) -> list[str]:
    """Scopes covering 0-based (line, col), outermost first."""
    return [s for a, b, s in lines[line] if a <= col < b]


# ---------------------------------------------------------------- ground truth from Lark


def _lark_tokens(src: str) -> tuple[list[Token], list[Token]]:
    comments: list[Token] = []
    parser = Lark(
        LARK_SRC,
        parser="lalr",
        keep_all_tokens=True,
        propagate_positions=True,
        lexer_callbacks={"COMMENT": comments.append},
    )
    tree = parser.parse(src)
    toks = sorted(
        (t for t in tree.scan_values(lambda v: isinstance(v, Token))),
        key=lambda t: (t.line, t.column),
    )
    return toks, comments


def _keywords() -> set[str]:
    code = "\n".join(line.split("//")[0] for line in LARK_SRC.splitlines())
    return {w for w in re.findall(r'"([a-z]+)"', code)}


def _operators() -> set[str]:
    code = "\n".join(line.split("//")[0] for line in LARK_SRC.splitlines())
    return {w for w in re.findall(r'"([^"a-zA-Z0-9\s]+)"', code)}


TUNINGS_HINT = re.compile(r"\(use ([a-z, ]+)\)")


def _tunings() -> set[str]:
    # the compiler's own list, from its MS210 hint for an unknown tuning
    diags = check_source('piece "t" { tuning no_such_tuning(12) }')
    m = next(TUNINGS_HINT.search(d.message) for d in diags if d.code == "MS210")
    assert m is not None
    return {w.strip() for w in re.split(r",| or ", m.group(1)) if w.strip()}


def _expected(tok: Token, prev: Token | None, nxt: Token | None) -> str | None:
    """The scope prefix the TextMate grammar must give the start of a Lark token."""
    v = str(tok)
    if tok.type == "COMMENT":
        return "comment.line.double-slash"
    if tok.type == "STRING":
        return "string.quoted.double"
    if tok.type == "NOTE_NAME":
        return "constant.other.pitch.note"
    if tok.type == "CENTS":
        return "constant.other.pitch.cents"
    if tok.type == "UNIT":
        return "keyword.other.unit"
    if tok.type == "NUM":
        if prev is not None and str(prev) == "^":
            return "constant.other.pitch.degree"
        return "constant.numeric"
    if v in _keywords() or tok.type == "_AT":
        return "keyword."
    if tok.type in ("NAME", "DOTTED_NAME"):
        nxt_v = str(nxt) if nxt is not None else ""
        prev_v = str(prev) if prev is not None else ""
        if v in DEVICES:
            return "support.function.device"
        if v.startswith("plugin."):
            return "support.function.plugin"
        if nxt_v == "(" and v in BUILTIN_FUNCTIONS:
            return "support.function.builtin"
        if nxt_v == "(" and v in _tunings():
            return "support.function.tuning"
        if prev_v == "speakers" and v in SPEAKER_PRESETS:
            return "support.constant.speaker-layout"
        if prev_v == "interp":
            return "support.constant.interpolation"
        if nxt_v == ":" and v in TRACK_CONTROLS:
            return "support.variable.control"
        if nxt_v == ":":
            return "variable."
        if prev_v == "@":
            return "variable.other.reference"
        return None  # a plain name: no scope required
    if v in ("{", "}", "(", ")", "[", "]", ",", ";", ":"):
        return "punctuation."
    return "keyword.operator."


def _check_source(src: str, where: str) -> int:
    toks, comments = _lark_tokens(src)
    lines = tokenize(src)
    checked = 0
    for i, tok in enumerate(toks):
        prev = toks[i - 1] if i else None
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        want = _expected(tok, prev, nxt)
        if want is None:
            continue
        assert tok.line is not None and tok.column is not None and tok.end_column is not None
        line, first, last = tok.line - 1, tok.column - 1, tok.end_column - 2
        for col in (first, last):
            got = scopes_at(lines, line, col)
            assert any(s.startswith(want) for s in got), (
                f"{where}:{tok.line}:{col + 1}: {tok.type} {str(tok)!r} wants {want}*, got {got}"
            )
        checked += 1
    for c in comments:
        assert c.line is not None and c.column is not None
        got = scopes_at(lines, c.line - 1, c.column - 1)
        assert any(s.startswith("comment.line") for s in got), f"{where}:{c.line}: {got}"
        checked += 1
    return checked


# ---------------------------------------------------------------- tests


def test_grammar_metadata_and_file_association() -> None:
    g = _grammar()
    assert g["scopeName"] == "source.musicascript"
    assert g["fileTypes"] == ["msc"]
    pkg = json.loads((GRAMMAR_PATH.parent / "package.json").read_text(encoding="utf-8"))
    (lang,) = pkg["contributes"]["languages"]
    assert lang["extensions"] == [".msc"]
    (gram,) = pkg["contributes"]["grammars"]
    assert gram["scopeName"] == g["scopeName"] and gram["language"] == lang["id"]
    assert (GRAMMAR_PATH.parent / gram["path"]).resolve() == GRAMMAR_PATH.resolve()
    assert "dependencies" not in pkg and "devDependencies" not in pkg
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert pkg["version"] == project["version"]


def test_every_regex_compiles() -> None:
    regexes = _all_regexes(_grammar())
    assert len(regexes) > 20
    for r in regexes:
        re.compile(r)
        # constructs Python accepts but Oniguruma reads differently, or the reverse
        assert "\\G" not in r and "\\h" not in r and "(?P" not in r and "++" not in r, r


def _alternation(repo_key: str, index: int = 0) -> set[str]:
    rule = _grammar()["repository"][repo_key]
    rx = rule["patterns"][index]["match"] if "patterns" in rule else rule["match"]
    m = re.search(r"\(\?:([A-Za-z0-9_|]+)\)", rx)
    assert m is not None, rx
    return set(m.group(1).split("|"))


def test_keywords_match_the_lark_grammar() -> None:
    tm: set[str] = set()
    for i in range(3):
        tm |= _alternation("keyword", i)
    assert tm == _keywords()


def test_units_match_the_lark_grammar() -> None:
    m = re.search(r"^UNIT[^:]*:.*?\(([a-zA-Z%|]+)\)", LARK_SRC, re.M)
    assert m is not None
    lark_units = m.group(1)
    assert f"({lark_units})" in _grammar()["repository"]["quantity"]["match"]
    for unit in lark_units.split("|"):
        (spans,) = tokenize(f"x: 12{unit}")
        assert (5, 5 + len(unit), "keyword.other.unit.musicascript") in spans, unit


def test_pitch_terminals_match_the_lark_grammar() -> None:
    rules = _grammar()["repository"]["pitch"]["patterns"]
    for term in ("NOTE_NAME", "CENTS"):
        m = re.search(rf"^{term}\.\d+: /(.*)/$", LARK_SRC, re.M)
        assert m is not None
        body = m.group(1).replace("\\b", "").replace("(", "(?:")
        assert body in rules[0]["match"], (term, body)
    assert "[+-][0-9]+(?:\\.[0-9]+)?c" in rules[1]["match"]  # cents after a degree


def test_builtin_names_match_the_compiler_and_stdlib() -> None:
    assert set(FUNCTIONS) <= set(BUILTIN_FUNCTIONS)
    assert _alternation("builtin", 0) == set(BUILTIN_FUNCTIONS)
    assert _alternation("builtin", 1) == _tunings()
    assert _alternation("control") == set(TRACK_CONTROLS)
    layouts = re.search(r"\(stereo[^)]*\)", _grammar()["repository"]["speaker-layout"]["match"])
    assert layouts is not None and set(layouts.group(0)[1:-1].split("|")) == set(SPEAKER_PRESETS)
    rx = _grammar()["repository"]["device"]["patterns"][0]["match"]
    body = re.search(r"\]\)\(\?:(.*)\)\(\?!", rx)  # the alternation after the lookbehind
    assert body is not None
    names: set[str] = set()
    # top-level alternatives: `family\.(?:a|b)` or a bare `name`
    for alt in re.findall(r"[a-z]+\\\.\(\?:[a-z|]+\)|[a-z]+", body.group(1)):
        if "(" in alt:
            family, members = alt.split("\\.(?:")
            names |= {f"{family}.{m}" for m in members.rstrip(")").split("|")}
        else:
            names.add(alt)
    assert names == set(DEVICES)
    # every device name is scoped as a device where it is called
    for name in DEVICES:
        (spans,) = tokenize(f"instrument x = {name}()")
        assert (15, 15 + len(name), "support.function.device.musicascript") in spans, name


def test_interpolations_are_the_ones_the_compiler_accepts() -> None:
    rx = _grammar()["repository"]["interpolation"]["match"]
    m = re.search(r"\(linear[^)]*\)", rx)
    assert m is not None
    names = m.group(0)[1:-1].split("|")
    # both directions: the IR's interpolation type lists exactly these names ...
    assert set(names) == set(get_args(ControlCurve.model_fields["interp"].annotation))
    # ... and the compiler accepts each of them, and rejects others (MS281)
    for name in [*names, "no_such_interp"]:
        src = f'piece "i" {{ instrument s = synth.sine() part p on s {{ pan: curve(0s: 0, 1s: 1) interp {name} }} }}'
        codes = {d.code for d in check_source(src)}
        assert ("MS281" in codes) == (name == "no_such_interp"), (name, codes)


ESCAPES = [
    *(f"\\{c}" for c in '"\\/bfnrt'),
    "\\u00e9",
    "\\uFFFF",
    "\\ud834\\udd1e",  # a high+low surrogate pair: one character
    "\\uD834\\uDD1E",
    "\\ud800",  # lone high surrogate
    "\\udc00",  # lone low surrogate
    "\\udbff\\u0041",  # high surrogate not followed by a low one
    "\\udc00\\ud800",  # low then high
    "\\u12",
    "\\x41",
    "\\q",
    "\\0",
    "\\u00e9\\ud800x",
]


@pytest.mark.parametrize("body", ESCAPES)
def test_invalid_escape_scope_matches_the_parser(body: str) -> None:
    # a string gets an invalid-escape scope exactly when the parser rejects it (MS003)
    src = f'piece "{body}" {{ }}'
    try:
        parse(src)
        rejected = False
    except MusicaError as e:
        assert {d.code for d in e.diagnostics} == {"MS003"}, e.diagnostics
        rejected = True
    (spans,) = tokenize(src)
    marked = any(s.startswith("invalid") for _, _, s in spans)
    assert marked == rejected, (body, spans)


def test_every_operator_and_punctuation_is_scoped() -> None:
    ops = _operators() | {"="}
    assert {"->", "|", "^", "@", "<=", "!=", "{", ":"} <= ops
    for op in ops:
        text = {"^": "^5", "@": "@x"}.get(op, f"a {op} b")
        (spans,) = tokenize(text)
        col = text.index(op)
        got = [s for a, b, s in spans if a <= col < b]
        assert any(s.startswith(("keyword.operator", "punctuation")) for s in got), (op, got)


SNIPPET = r"""// every lexical form, checked token by token against Lark
piece "Esc \"q\" \\ \/ \b\f\n\r\t \u00e9 \ud834\udd1e 武満" {
  meta { seed: 7; tags: [a, "b"], range: [-1.5, .25] }
  tempo 60 -> 90 over 8b
  meter 7/8
  tuning edo(19, a4: 440hz, tonic: C4)
  length 2.5s
  channels 8
  speakers ring8
  let m = seq [C4:1b, F#3+31c:1b {articulation: staccato, bright: 0.3}, Bb-1:0.5b, Cx4 -14c:250ms, ^0:1b, ^-1+50c:1b, ^4:2b, 440hz:1s, rest:1b, chord [C4, E4]:1b]
  def f(n) = if n <= 0 then seq [] else concat(seq [^0:1b], f(n - 1))
  def g() = if 1 >= 2 then 1 else if 1 == 1 then 2 * 3 / 4 + 1 else 0
  instrument s = synth.fm(ratio: 2, index: 3, attack: 10ms)
  instrument v = plugin.vendor_x.synth_y(cutoff: 2kHz)
  bus b = fx.reverb(mix: 0.3) | fx.gain(level: -3dB) | fx.lowpass(cutoff: 1kHz) { reverb.mix: curve(0s: 0, 4b: 1) interp smooth }
  part p on s -> b {
    at 0b: m vel 0.8
    at 1s: transpose(m, 7st)
    repeat 4 every 2b from 0b: seq [choose([C4, E4]):1b]
    at 2s: tone 1s at 220hz
    at 3s: audio("asset_1", length: 0.5s)
    pan: curve(0s: -1, 4s: 1) interp exp
    gain: -6dB
    azimuth: 90
    s.cutoff: 50%
  }
  section A length 4b { p { at 0b: m } }
  form [A, A * 2]
}
"""


def test_snippet_tokens_match_lark() -> None:
    assert _check_source(SNIPPET, "snippet") > 150
    lines = tokenize(SNIPPET)
    # the invalid escape scope exists for MS003 escapes, which Lark itself accepts
    (bad,) = tokenize('"a \\x41 b"')
    assert any(s == "invalid.illegal.escape.musicascript" for _, _, s in bad)
    (ok,) = tokenize('"\\u00e9 \\n"')
    assert not any(s.startswith("invalid") for _, _, s in ok)
    # microtonal pitch: note and cents get separate scopes
    row = SNIPPET.splitlines().index(next(x for x in SNIPPET.splitlines() if "F#3+31c" in x))
    col = SNIPPET.splitlines()[row].index("+31c")
    assert "constant.other.pitch.cents.musicascript" in scopes_at(lines, row, col)


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(ROOT)))
def test_repository_sources_tokenize_like_lark(path: Path) -> None:
    assert _check_source(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT))) > 0


def test_sources_were_found() -> None:
    dirs = {p.relative_to(ROOT).parts[0] for p in SOURCES}
    assert dirs == {"examples", "demos", "tests"} and len(SOURCES) >= 20
