"""Formatter hardening (#5): line wrapping of long lists and nested calls, idempotence on every
.msc in the repository, and the same Music IR before and after formatting."""

from __future__ import annotations

import random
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
