"""Formatter hardening (#5): line wrapping of long lists and nested calls, idempotence on every
.msc in the repository, and the same Music IR before and after formatting."""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any

import pytest

import musicascript.lang.formatter as fmt
from musicascript.lang.compiler import compile_source
from musicascript.lang.formatter import WIDTH, format_source

ROOT = Path(__file__).resolve().parents[1]
SOURCES = sorted(
    {
        *ROOT.glob("examples/**/*.msc"),
        *ROOT.glob("demos/*/*.msc"),
        *ROOT.glob("tests/fixtures/**/*.msc"),
    }
)
IDS = [str(p.relative_to(ROOT)) for p in SOURCES]


def _ir(src: str) -> dict[str, Any]:
    """The compiled Music IR without source locations (formatting moves lines) or provenance."""
    ir, diags = compile_source(src)
    d = ir.model_dump(exclude={"provenance"})
    for t in d["tracks"]:
        for e in t["events"]:
            e.pop("source")
    d["_diagnostics"] = sorted((x.code, x.severity, x.message) for x in diags)
    return d


def test_sources_were_found() -> None:
    assert {p.relative_to(ROOT).parts[0] for p in SOURCES} == {"examples", "demos", "tests"}
    assert len(SOURCES) >= 20


@pytest.mark.parametrize("path", SOURCES, ids=IDS)
def test_idempotent_and_same_ir(path: Path) -> None:
    src = path.read_text(encoding="utf-8")
    once = format_source(src)
    assert format_source(once) == once
    assert _ir(once) == _ir(src)


@pytest.mark.parametrize("path", SOURCES, ids=IDS)
def test_only_comments_exceed_the_width(path: Path) -> None:
    for line in format_source(path.read_text(encoding="utf-8")).splitlines():
        assert len(line) <= WIDTH or "//" in line, line


@pytest.mark.parametrize("width", [60, 30, 8])
def test_narrow_widths_stay_idempotent_and_same_ir(
    width: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # every break the wrapper can make is exercised (at width 8 nearly every list breaks)
    monkeypatch.setattr(fmt, "WIDTH", width)
    for path in SOURCES:
        src = path.read_text(encoding="utf-8")
        once = format_source(src)
        assert format_source(once) == once, path
        assert _ir(once) == _ir(src), path


def _scramble(src: str, rng: random.Random) -> str:
    """Random line breaks inside brackets (after `(`, `[` and the commas they enclose) and random
    indentation. Lines with a comment or a string are left whole, so none is cut."""
    out = []
    for line in src.splitlines():
        if "//" not in line and '"' not in line:
            depth = 0
            pieces = []
            for i, ch in enumerate(line):
                pieces.append(ch)
                depth += (ch in "([") - (ch in ")]")
                after_comma = ch == "," and depth > 0 and line[i + 1 : i + 2] == " "
                if (ch in "([" or after_comma) and rng.random() < 0.3:
                    pieces.append("\n" + " " * rng.randint(0, 6))
            line = "".join(pieces)
        out.append(" " * rng.randint(0, 6) + line.strip() + " " * rng.randint(0, 2))
    return "\n".join(out)


def test_hand_wrapped_sources_format_like_the_originals() -> None:
    rng = random.Random(5)
    for path in SOURCES:
        src = path.read_text(encoding="utf-8")
        messy = _scramble(src, rng)
        assert format_source(messy) == format_source(src), path


def test_long_list_is_packed_into_lines() -> None:
    notes = ", ".join(f"C{i % 8}:1b" for i in range(40))
    src = f'piece "x" {{\n  let m = seq [{notes}]\n}}\n'
    out = format_source(src)
    lines = out.splitlines()
    assert lines[1] == "  let m = seq ["
    assert lines[2].startswith("    C0:1b, C1:1b,") and lines[2].endswith(",")
    assert all(len(x) <= WIDTH for x in lines)
    assert lines[-2] == "  ]"
    assert format_source(out) == out


def test_nested_calls_break_outside_in() -> None:
    inner = ", ".join(f"{n}4:0.5b" for n in "CDEFGABCDEFGAB")
    src = (
        'piece "x" {\n  instrument s = synth.sine()\n  part p on s {\n'
        f"    at 0b: augment(transpose(retrograde(seq [{inner}]), -7st), 0.5) vel 0.4\n"
        "  }\n}\n"
    )
    out = format_source(src)
    assert out == (
        'piece "x" {\n  instrument s = synth.sine()\n  part p on s {\n'
        "    at 0b: augment(\n"
        "      transpose(\n"
        "        retrograde(\n"
        "          seq [\n"
        "            C4:0.5b, D4:0.5b, E4:0.5b, F4:0.5b, G4:0.5b, A4:0.5b, B4:0.5b, C4:0.5b, D4:0.5b,\n"
        "            E4:0.5b, F4:0.5b, G4:0.5b, A4:0.5b, B4:0.5b\n"
        "          ]\n"
        "        ),\n"
        "        -7st\n"
        "      ),\n"
        "      0.5\n"
        "    ) vel 0.4\n"
        "  }\n}\n"
    )
    assert format_source(out) == out
    assert all(len(x) <= WIDTH for x in out.splitlines())
    assert _ir(out) == _ir(src)


def test_effect_chain_breaks_before_each_pipe() -> None:
    chain = " | ".join(
        ["fx.delay(time: 375ms, feedback: 0.55, mix: 0)", "fx.saturate(drive: 12dB, mix: 0)"]
        + ["fx.lowpass(cutoff: 12kHz)", "fx.reverb(size: 0.75, damp: 0.45, mix: 0.25)"]
    )
    src = (
        'piece "x" {\n  instrument s = synth.sine()\n'
        f"  bus b = {chain} {{\n    delay.mix: curve(0s: 0, 4s: 0.4)\n  }}\n"
        "  part p on s -> b {\n    at 0s: seq [C4:1s]\n  }\n}\n"
    )
    out = format_source(src)
    assert (
        "  bus b = fx.delay(time: 375ms, feedback: 0.55, mix: 0)\n"
        "    | fx.saturate(drive: 12dB, mix: 0)\n"
        "    | fx.lowpass(cutoff: 12kHz)\n"
        "    | fx.reverb(size: 0.75, damp: 0.45, mix: 0.25) {\n"
        "    delay.mix: curve(0s: 0, 4s: 0.4)\n"
        "  }\n"
    ) in out
    assert format_source(out) == out
    assert _ir(out) == _ir(src)


def test_long_meta_and_note_params_break_inside_braces() -> None:
    params = '{articulation: staccato, dynamic: "mf", bright: 0.3, steps: [1, 2, 3], x: 1}'
    src = (
        'piece "x" {\n'
        '  meta { seed: 6, style: ["baroque", "classical"], tags: [study, "two voices"], '
        'range: [80, 1200], key: "C major" }\n'
        "  instrument s = synth.sine()\n"
        f"  part p on s {{\n    at 0s: seq [C4:1b {params}, D4:1b {params}]\n  }}\n}}\n"
    )
    out = format_source(src)
    assert "  meta {\n    seed: 6,\n" in out
    assert format_source(out) == out
    assert all(len(x) <= WIDTH for x in out.splitlines())
    assert _ir(out) == _ir(src)


def test_comment_inside_a_list_keeps_its_line_breaks() -> None:
    src = (
        'piece "x" {\n  instrument s = synth.sine()\n  part p on s {\n'
        "    at 0s: seq [C4:1b,   // first\n"
        "  D4:1b,\n"
        "        E4:1b]  // last\n"
        "  }\n}\n"
    )
    out = format_source(src)
    assert ("    at 0s: seq [C4:1b, // first\n      D4:1b,\n      E4:1b] // last\n  }\n") in out
    assert format_source(out) == out
    assert _ir(out) == _ir(src)


def test_comment_line_between_effects_keeps_the_chain() -> None:
    src = (
        'piece "x" {\n  instrument s = synth.sine()\n'
        "  bus b = fx.reverb(mix: 0.3)\n  // then a gain\n  | fx.gain(level: -3dB)\n"
        "  part p on s -> b {\n    at 0s: seq [C4:1s]\n  }\n}\n"
    )
    out = format_source(src)
    assert "  bus b = fx.reverb(mix: 0.3)\n    // then a gain\n    | fx.gain(level: -3dB)\n" in out
    assert format_source(out) == out
    assert _ir(out) == _ir(src)


def test_strings_are_never_split_or_respaced() -> None:
    title = "a, b | c -> d = e [f] (g) {h}  // not a comment"
    long = '"' + "x, " * 60 + '"'
    src = f'piece "{title}" {{\n  meta {{ note: {long}, k: 1 }}\n  instrument s = synth.sine()\n'
    src += "  part p on s {\n    at 0s: seq [C4:1s]\n  }\n}\n"
    out = format_source(src)
    assert f'piece "{title}" {{' in out and long in out
    assert format_source(out) == out
    assert _ir(out) == _ir(src)


@pytest.mark.parametrize(
    "src",
    [
        'piece "x" {\n  let m = seq [C4:1b,\n  D4:1b\n',  # bracket never closed
        'piece "x" {\n  let m = seq [C4:1b, D4:1b))\n}\n',  # mismatched closers
        'piece "x" {\n  let m = seq [C4:1b, "unterminated\n}\n',
        "  ]  ]  )  \n  [  \n",
        'piece "x" {\n  let m = seq [\x00' + "1" * 300 + "\x00,\n  C4:1b]\n}\n",
    ],
)
def test_invalid_sources_do_not_crash_and_stay_idempotent(src: str) -> None:
    out = format_source(src)
    assert format_source(out) == out


def test_nul_outside_a_string_keeps_its_line_inside_a_wrapped_list() -> None:
    # #120/#121: a line with a NUL outside a string (never valid source) is kept as written,
    # also when it is part of a multi-line list; the list is then not joined or re-wrapped
    nul_line = "C4:1b, \x005\x00,   D4:1b,"
    src = f'piece "x" {{\n  let m = seq [\n{nul_line}\n  E4:1b]\n}}\n'
    out = format_source(src)
    assert nul_line.strip() in out
    assert format_source(out) == out


# Python's str.splitlines also breaks lines at these characters; the parser only at "\n"
LINE_LIKE = ["\r", "\f", "\v", "\x1c", "\x1d", "\x1e", "\x85", " ", " "]


@pytest.mark.parametrize("ch", LINE_LIKE, ids=lambda c: f"U+{ord(c):04X}")
def test_only_newline_ends_a_line(ch: str) -> None:
    comment = f"// hi{ch}    at 1s: seq [D4:1s, E4:1s]"
    src = (
        f'piece "a{ch}b" {{\n  instrument s = synth.sine()\n  part p on s {{\n'
        f"    at 0s: seq [C4:1s]\n    {comment}\n  }}\n}}\n"
    )
    out = format_source(src)
    assert f'piece "a{ch}b" {{' in out
    assert f"\n    {comment}\n" in out  # still one comment line
    assert format_source(out) == out
    ir = _ir(out)
    assert ir == _ir(src)
    assert len(ir["tracks"][0]["events"]) == 1  # the commented-out `at` stays a comment


def test_crlf_line_endings_format_like_lf() -> None:
    for path in SOURCES:
        src = path.read_text(encoding="utf-8")
        assert format_source(src.replace("\n", "\r\n")) == format_source(src), path


def _deep(levels: int, notes: int) -> str:
    inner = "seq [" + ", ".join(["C4:1b"] * notes) + "]"
    call = "transpose(" * levels + inner + ", 1st)" * levels
    return f'piece "x" {{\n  instrument s = synth.sine()\n  let m = {call}\n}}\n'


@pytest.mark.parametrize(
    ("levels", "notes"),
    [(fmt.MAX_WRAP_NESTING, 5), (600, 5), (5000, 1), (190, 200), (10, 4000), (1, 30000)],
)
def test_deep_or_huge_statements_are_fast_and_never_crash(levels: int, notes: int) -> None:
    # past MAX_WRAP_NESTING or WRAP_BUDGET a statement stays on one line, instead of hitting
    # Python's recursion limit or rescanning a huge text once per nesting level
    src = _deep(levels, notes)
    start = time.perf_counter()
    out = format_source(src)
    assert format_source(out) == out
    assert time.perf_counter() - start < 5.0
    if levels + 1 > fmt.MAX_WRAP_NESTING:  # `seq [` is one more level
        assert len(out.splitlines()) == 4


def test_nesting_below_the_limit_still_wraps() -> None:
    out = format_source(_deep(fmt.MAX_WRAP_NESTING - 2, 1))
    assert len(out.splitlines()) > 4
    assert format_source(out) == out


def test_repository_sources_nest_far_below_the_limit() -> None:
    assert max(fmt._nesting(p.read_text(encoding="utf-8")) for p in SOURCES) * 4 < (
        fmt.MAX_WRAP_NESTING
    )


def test_wrap_budget_boundary_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    # #139 review: re-joining a wrapped `{...}` adds spaces (`{a: 1}` -> `{ a: 1 }`); a budget
    # measured on the joined length then let the first run wrap and the second give up
    params = '{articulation: staccato, dynamic: "mf", bright: 0.3, steps: [1, 2, 3], xx: 2}'
    stmt = "at 0s: transpose(seq [" + ", ".join(f"C4:.2b {params}" for _ in range(120)) + "], 1st)"
    src = f'piece "x" {{\n  instrument s = synth.sine()\n  part p on s {{\n    {stmt}\n  }}\n}}\n'
    cost = fmt._wrap_cost(fmt._norm_code(stmt))
    for budget, wraps in [(cost, True), (cost - 1, False), (cost + 1, True)]:
        monkeypatch.setattr(fmt, "WRAP_BUDGET", budget)
        once = format_source(src)
        assert (len(once.splitlines()) > 6) == wraps, budget
        twice = format_source(once)
        assert twice == once, budget
        assert fmt._wrap_cost(" ".join(x.strip() for x in once.splitlines()[3:-2])) == cost
        assert _ir(once) == _ir(src)


# #139 review (N2): a `{ ... }` body on the line of a statement that is wrapped. Its items are
# statements of their own on the next run, so they must already sit at the block's depth.
CHAIN = (
    "fx.delay(time: 375ms, feedback: 0.55, mix: 0) | fx.reverb(size: 0.75, damp: 0.45, mix: 0.25)"
)
BODY = "delay.mix: curve(0s: 0, 4s: 0.4, 8s: 0.2) reverb.mix: curve(0s: 0.1, 4s: 0.3)"


def test_effect_chain_with_a_one_line_body_is_idempotent() -> None:
    src = (
        f'piece "x" {{\n  instrument s = synth.sine()\n  bus b = {CHAIN} {{ {BODY} }}\n'
        "  part p on s -> b {\n    at 0s: seq [C4:1s]\n  }\n}\n"
    )
    out = format_source(src)
    assert (
        "  bus b = fx.delay(time: 375ms, feedback: 0.55, mix: 0)\n"
        "    | fx.reverb(size: 0.75, damp: 0.45, mix: 0.25) {\n"
        f"    {BODY}\n"
        "  }\n"
    ) in out
    assert format_source(out) == out
    assert _ir(out) == _ir(src)


ONE_LINE_BLOCKS = [
    # a part body on the part's line
    "part p2 on s -> b { at 0s: seq [C4:1s, D4:1s, E4:1s, F4:1s] pan: curve(0s: -1, 2s: 1, 4s: -1)"
    " interp smooth gain: -3dB }",
    # a section with a part block inside, on one line
    "section A length 4b { p { at 0b: seq [C4:1b, D4:1b, E4:1b, F4:1b] at 2b: seq [G4:1b] }"
    " q { at 0b: seq [C3:4b] } }",
    # meta, and note parameters ending a long event
    'meta { seed: 6, style: ["baroque", "classical"], key: "C major", range: [80, 1200], x: 1 }',
    "part q2 on s { at 0s: chord [C4, E4, G4, B4, D5, F5, A5]:1b {articulation: staccato,"
    ' dynamic: "mf", bright: 0.3} vel 0.5 }',
    # an effect chain with a body, then more statements on the same line
    f"bus c = {CHAIN} {{ {BODY} }} part r on s -> c {{ at 0s: seq [C4:1s] }}",
]


@pytest.mark.parametrize("width", [100, 60, 30, 8])
@pytest.mark.parametrize("stmt", ONE_LINE_BLOCKS)
def test_one_line_blocks_are_idempotent(
    stmt: str, width: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fmt, "WIDTH", width)
    src = (
        'piece "x" {\n  instrument s = synth.sine()\n'
        f"  bus b = {CHAIN} {{ {BODY} }}\n"
        "  part p on s -> b { at 0s: seq [C2:1s] }\n  part q on s { at 0s: seq [C2:1s] }\n"
        f"  {stmt}\n}}\n"
    )
    out = format_source(src)
    assert format_source(out) == out
    assert _ir(out) == _ir(src)


@pytest.mark.parametrize("width", [100, 60, 30, 8])
def test_whole_sources_on_one_line_are_idempotent(
    width: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # every block of every program on one line (comments dropped): each `{ ... }` broken at
    # statement level must come out as the statements the next run reads
    monkeypatch.setattr(fmt, "WIDTH", width)
    for path in SOURCES:
        src = path.read_text(encoding="utf-8")
        one = " ".join(fmt._split_code_comment(line)[0] for line in src.split("\n"))
        out = format_source(one)
        assert format_source(out) == out, path
        assert _ir(out) == _ir(src), path


def test_block_closed_partway_through_a_line_is_idempotent() -> None:
    # #139 review (N3): a `}` partway through a line closes the enclosing block, so the rest
    # of the line is not at the statement's block depth; such a statement stays unwrapped
    notes = ", ".join(f"{n}4:1b" for n in "CDEFGAB") + ", C5:1b, D5:1b, E5:1b, F5:1b, G5:1b"
    src = (
        'piece "x" {\n  instrument s = synth.sine()\n  part a on s {\n    at 0s: seq [C4:1b]\n'
        f"    pan: 0.5 }} part b on s {{ at 0s: seq [{notes}] vel 0.5 }}\n}}\n"
    )
    out = format_source(src)
    assert f"    pan: 0.5 }} part b on s {{ at 0s: seq [{notes}] vel 0.5 }}\n" in out
    assert format_source(out) == out
    assert _ir(out) == _ir(src)


@pytest.mark.parametrize("width", [100, 30, 8])
def test_runs_of_lines_joined_onto_one_line_are_idempotent(
    width: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # collapse fuzz: random runs of consecutive lines (comments dropped) joined onto one line,
    # so blocks open and close partway through lines; seeded, so the cases are fixed
    monkeypatch.setattr(fmt, "WIDTH", width)
    rng = random.Random(139)
    for path in SOURCES:
        src = path.read_text(encoding="utf-8")
        lines = [fmt._split_code_comment(line)[0] for line in src.split("\n")]
        ref = _ir(src)
        for _ in range(4):
            out_lines: list[str] = []
            i = 0
            while i < len(lines):
                n = rng.choice([1, 1, 2, 3, 5, 8])
                out_lines.append(" ".join(lines[i : i + n]))
                i += n
            joined = "\n".join(out_lines)
            once = format_source(joined)
            assert format_source(once) == once, (path, joined)
            assert _ir(once) == ref, path
