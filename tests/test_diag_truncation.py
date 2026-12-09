"""Long user names echoed in diagnostics are shortened (#103, follow-up to #78).

Every diagnostic that repeats a user-written identifier goes through
`diagnostics.shorten`: with a 100 000-character name, each message stays under 200
characters (and each hint under 1 000), whatever else fires.
"""

from __future__ import annotations

import pytest

from musicascript.lang.compiler import MAX_NAME_LEN, check_source
from musicascript.lang.diagnostics import (
    SHOWN_LIST_LEN,
    SHOWN_NAME_LEN,
    shorten,
    shorten_list,
)

N = "n" * 100_000  # lower case, so it is also a valid DOTTED_NAME segment
M = "m" * 60_000  # for sources that need the name three times (256 KB source limit)
ZEROS = "0" * 100_000  # a long number literal
PLUGIN = 'piece "x" { instrument k = plugin.someid() '
HEAD = 'piece "x" { instrument i = synth.sine() '


def _piece(body: str) -> str:
    return HEAD + body + " }"


# (expected code, source). Each source holds the long name at most twice, so it stays under
# the 256 KB source limit.
CASES: list[tuple[str, str]] = [
    # MS201: duplicate declarations
    ("MS201", _piece(f"part {N} on i {{ }} part {N} on i {{ }}")),
    ("MS201", _piece(f"let {N} = seq [C4:1b] let {N} = seq [C4:1b]")),
    ("MS201", _piece(f"instrument {N} = synth.sine() instrument {N} = synth.sine()")),
    ("MS201", _piece(f"def {N}(a) = a def {N}(a) = a")),
    ("MS201", _piece(f"section {N} length 1b {{ }} section {N} length 1b {{ }}")),
    # MS202 / MS203: unknown instrument / bus
    ("MS202", _piece(f"part p on {N} {{ }}")),
    ("MS203", _piece(f"part p on i -> {N} {{ }}")),
    # MS205: unknown speaker layout
    ("MS205", _piece(f"speakers {N} part p on i {{ }}")),
    # MS220 / MS222: unknown instrument kind / parameter
    ("MS220", f'piece "x" {{ instrument i = {N}() }}'),
    ("MS222", f'piece "x" {{ instrument i = synth.sine({N}: 1) }}'),
    # MS250: undefined name
    ("MS250", _piece(f"part p on i {{ at 0s: {N} }}")),
    ("MS250", _piece(f"part p on i {{ at 0s: seq [{N}:1b] }}")),
    # MS260: wrong arguments to a def (name, parameter and keyword are all long)
    ("MS260", _piece(f"def {N}(a) = a part p on i {{ at 0s: {N}() }}")),
    ("MS260", _piece(f"def f({N}) = {N} part p on i {{ at 0s: f(seq [C4:1b], b: 1) }}")),
    # MS264: unknown function
    ("MS264", _piece(f"part p on i {{ at 0s: {N}(seq [C4:1b]) }}")),
    # MS266: def shadows / bad parameters
    ("MS266", _piece(f"def {N}(a, a) = a")),
    # MS272: per-note parameter
    ("MS272", _piece(f"part p on i {{ at 0s: seq [C4:1b {{{N}: 1, {N}: 2}}] }}")),
    # MS280: control targets
    ("MS280", _piece(f"part p on i {{ {N}: 0.5 }}")),
    ("MS280", _piece(f"part p on i {{ {N}.gain: 0.5 }}")),
    # MS281: unknown interpolation
    ("MS281", _piece(f"part p on i {{ gain: curve(0s: 0, 1s: 1) interp {N} }}")),
    # MS286: bus effect selector
    ("MS286", _piece(f"bus {N} = fx.reverb(size: 0.5) {{ {N}.mix: 0.5 }}")),
    # MS290: audio() argument name
    ("MS290", _piece(f"part p on i {{ at 0s: audio({N}: 1) }}")),
    # MS310 / MS311 / MS313: form and sections
    ("MS310", _piece(f"part p on i {{ }} form [{N}]")),
    ("MS311", _piece(f"section A {{ {N} {{ at 0s: seq [C4:1b] }} }}")),
    ("MS313", _piece(f"part p on i {{ }} section {N} {{ }}")),
    # MS100: syntax error on a long token
    ("MS100", _piece(f"part p on i {{ at 0s: seq [C4:1b] {N} {N} }}")),
    # MS100 hint: a long number separated from its unit
    ("MS100", _piece(f"part p on i {{ at 0s: seq [C4:0.{ZEROS}1 b] }}")),
    # MS263 (parser): a form repeat count that is not whole, written with a long literal
    ("MS263", _piece(f"part p on i {{ }} section A length 1b {{ }} form [A * 1.5{ZEROS}]")),
    # MS208: plugin effect on a multichannel piece
    ("MS208", _piece(f"channels 4 bus b = plugin.{N}() part p on i -> b {{ at 0s: seq [C4:1b] }}")),
    # MS210: unknown tuning (plain and dotted name)
    ("MS210", _piece(f"tuning {N}() part p on i {{ at 0s: seq [C4:1b] }}")),
    ("MS210", _piece(f"tuning a.{N}() part p on i {{ at 0s: seq [C4:1b] }}")),
    # MS206: the hint names a plugin instrument. Since #187 an instrument name over 64
    # characters is MS209 and its parts are not compiled, so MS209 is what fires here.
    (
        "MS209",
        f'piece "x" {{ instrument {N} = plugin.someid() part p on {N} {{ at 0s: seq [C4:1b] distance: 2 }} }}',
    ),
    # MS282 / MS285 / MS288: controls on a plugin parameter with a long name
    ("MS282", PLUGIN + f"part p on k {{ at 0s: seq [C4:1b] {N}: curve(0s: 1hz) }} }}"),
    ("MS285", PLUGIN + f"part p on k {{ at 0s: seq [C4:1b] {N}: 0.5 }} }}"),
    ("MS288", PLUGIN + f"part p on k {{ at 0s: seq [C4:1b] {N}: 0.5 {N}: 0.6 }} }}"),
    # MS284: <instrument>.<param> out of range (the target holds the instrument name); as
    # above, the over-long instrument name is MS209 since #187
    (
        "MS209",
        f'piece "x" {{ instrument {M} = synth.additive() '
        f"part p on {M} {{ at 0s: seq [C4:1b] {M}.inharmonicity: 5 }} }}",
    ),
    # MS312: section material past its length
    ("MS312", _piece(f"part p on i {{ }} section {N} length 1b {{ p {{ at 0s: seq [C4:4b] }} }}")),
    # MS905: too many effects on a bus
    ("MS905", _piece(f"bus {N} = " + " | ".join(["fx.reverb(size: 0.5)"] * 17))),
    # MS906: def recursion too deep
    ("MS906", _piece(f"def {M}(a) = {M}(a) part p on i {{ at 0s: {M}(seq [C4:1b]) }}")),
]


@pytest.mark.parametrize(("code", "src"), CASES, ids=[f"{c}-{i}" for i, (c, _) in enumerate(CASES)])
def test_long_names_are_shortened_in_every_diagnostic(code: str, src: str) -> None:
    assert len(src.encode()) < 256_000
    diags = check_source(src)
    assert code in {d.code for d in diags}, [d.format() for d in diags]
    for d in diags:
        assert len(d.message) < 200, (d.code, len(d.message))
        assert d.hint is None or len(d.hint) < 1000, (d.code, len(d.hint))


def test_shortened_message_names_the_length() -> None:
    diags = check_source(_piece(f"part p on i {{ }} form [{N}]"))
    (ms310,) = [d for d in diags if d.code == "MS310"]
    assert ms310.message == f"form names unknown section '{'n' * 40}... (100000 chars)'"


def test_ms201_on_long_part_fires_with_ms209_and_both_stay_small() -> None:
    diags = check_source(_piece(f"part {N} on i {{ }} part {N} on i {{ }}"))
    codes = [d.code for d in diags]
    assert "MS201" in codes and "MS209" in codes
    assert all(len(d.message) < 200 for d in diags)


@pytest.mark.parametrize("n", [1, SHOWN_NAME_LEN - 1, SHOWN_NAME_LEN])
def test_short_names_are_echoed_unchanged(n: int) -> None:
    name = "s" * n
    assert shorten(name) == name
    diags = check_source(_piece(f"part p on i {{ }} form [{name}]"))
    (ms310,) = [d for d in diags if d.code == "MS310"]
    assert f"'{name}'" in ms310.message


def test_shown_name_len_matches_the_ms209_limit() -> None:
    # every section/part name that compiles is echoed in full
    assert SHOWN_NAME_LEN == MAX_NAME_LEN


def test_shorten_escapes_control_characters() -> None:
    assert shorten("a\nb\rc\td") == "a\\nb\\rc\\td"
    assert shorten("\x00\x1b\x7f\x85  ") == "\\x00\\x1b\\x7f\\x85\\u2028\\u2029"
    assert shorten("é ü 音") == "é ü 音"  # printable non-ASCII is kept
    # the length limit applies to the escaped form, and an escape is never split
    assert shorten("\n" * 100) == "\\n" * 20 + "... (100 chars)"


def test_string_literal_cannot_inject_a_diagnostic_line() -> None:
    # the string literal holds a real newline once its \n escape is decoded
    src = _piece('part p on i { at 0s: audio("a\\nERROR fake.msc:1:1 MS999 injected") }')
    diags = check_source(src)
    (ms291,) = [d for d in diags if d.code == "MS291"]
    assert "\n" not in ms291.message and "\\n" in ms291.message
    for d in diags:
        lines = d.format("x.msc").splitlines()
        assert lines[0].startswith("x.msc:")
        assert all(line.startswith("  hint: ") for line in lines[1:])


def test_shorten_format() -> None:
    assert shorten("a" * (SHOWN_NAME_LEN + 1)) == "a" * 40 + f"... ({SHOWN_NAME_LEN + 1} chars)"


def test_shorten_list_caps_the_count() -> None:
    names = [f"s{i}" for i in range(SHOWN_LIST_LEN + 3)]
    assert shorten_list(names[:2]) == "s0, s1"
    assert shorten_list([]) == ""
    assert shorten_list(names).endswith(", ... (3 more)")
    assert shorten_list(names).count(",") == SHOWN_LIST_LEN  # 15 between names + 1 before the tail


def test_hint_listing_many_long_sections_stays_small() -> None:
    sections = " ".join(f"section {c * 3000} length 1b {{ }}" for c in "abcdefghijklmnopqrstuvwxyz")
    diags = check_source(_piece(f"part p on i {{ }} {sections} form [zz]"))
    (ms310,) = [d for d in diags if d.code == "MS310"]
    assert ms310.hint is not None and len(ms310.hint) < 1000
    assert ms310.hint.endswith(f"... ({26 - SHOWN_LIST_LEN} more)")
