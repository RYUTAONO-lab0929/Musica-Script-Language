"""String literals keep non-ASCII text, IR validators do not echo names (#108; since #217
they name the location and the rule only), and per-note parameter names are capped (#108,
follow-ups to the #106 review)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from pydantic import ValidationError

from musicascript.ir import MusicIR, load_ir
from musicascript.ir.migrate import MigrationError, migrate
from musicascript.ir.models import SCHEMA_VERSION, SectionSpan, speaker_layout
from musicascript.lang import ast as A
from musicascript.lang.compiler import MAX_PARAM_NAME_LEN, check_source, compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.lang.formatter import format_source
from musicascript.lang.parser import parse


def _value(literal: str) -> str:
    """The decoded value of a string literal, read through `meta { s: <literal> }`."""
    value = parse(f'piece "x" {{ meta {{ s: {literal} }} }}').meta["s"]
    assert isinstance(value, A.String)
    return value.value


# ------------------------------------------------------------------ 1. string literals
@pytest.mark.parametrize(
    "text",
    ["é", "naïve café", "武満徹", "坂本龍一 – async", "±½°§¶µ→≠∞", "Ωμέγα", "ἀρχή"],
)
def test_non_ascii_text_is_kept_as_written(text: str) -> None:
    value = _value(f'"{text}"')
    assert value == text
    assert len(value) == len(text)  # not counted double (was "Ã©" for "é")


@pytest.mark.parametrize(
    ("literal", "value"),
    [
        (r'"a\"b"', 'a"b'),
        (r'"a\\b"', "a\\b"),
        (r'"a\/b"', "a/b"),
        (r'"\b"', "\b"),
        (r'"\f"', "\f"),
        (r'"\n"', "\n"),
        (r'"\r"', "\r"),
        (r'"\t"', "\t"),
        ('"\\u00e9"', "\u00e9"),
        ('"\\u00E9"', "\u00e9"),  # upper-case hex
        ('"\\u6b66\\u6e80"', "\u6b66\u6e80"),
        ('"\\ud834\\udd1e"', "\U0001d11e"),  # surrogate pair: one character (G clef)
        ('"\\uD834\\uDD1E"', "\U0001d11e"),  # the same pair, upper-case hex
        (r'"\\n"', "\\n"),  # an escaped backslash followed by n
        (r'"é\n武"', "é\n武"),  # escapes next to non-ASCII text
        ('""', ""),
    ],
)
def test_every_json_escape_is_decoded(literal: str, value: str) -> None:
    if literal != '""':
        assert "\\" in literal  # the source text holds the escape, not the decoded character
    assert _value(literal) == value


@pytest.mark.parametrize(
    ("literal", "shown"),
    [
        (r'"\x41"', r"\x"),
        (r'"\q"', r"\q"),
        (r'"\a"', r"\a"),
        (r'"\0"', r"\0"),
        (r'"\N{BULLET}"', r"\N"),
        (r'"\u12"', r"\u"),  # fewer than four hex digits
        (r'"\ud834"', r"\ud834"),  # unpaired high surrogate
        (r'"\udd1e"', r"\udd1e"),  # unpaired low surrogate
        ('"\\ud834\\u0041"', r"\ud834"),  # high surrogate not followed by a low one
    ],
)
def test_other_escapes_are_ms003(literal: str, shown: str) -> None:
    with pytest.raises(MusicaError) as ei:
        parse(f'piece "x" {{ meta {{ s: {literal} }} }}')
    (d,) = ei.value.diagnostics
    assert d.code == "MS003" and shown in d.message
    assert (d.line, d.column) == (1, 23)
    assert d.hint is not None and "JSON escapes" in d.hint


def test_non_ascii_strings_reach_the_ir_unchanged() -> None:
    src = (
        'piece "x" { meta { composer: "武満徹" } instrument i = synth.sine() '
        'part p on i { at 0s: seq [C4:1b {word: "café", sym: "→\\u00e9"}] } }'
    )
    ir, _ = compile_source(src)
    assert ir.meta["composer"] == "武満徹"
    ev = ir.tracks[0].events[0]
    assert ev.params == {"word": "café", "sym": "→é"}
    assert load_ir(ir.to_json()) == ir


def test_text_size_limit_counts_utf8_bytes_of_the_decoded_text() -> None:
    # 128 x "é" = 256 UTF-8 bytes: at the MS272 limit. Mis-decoded it was 512 bytes.
    ok = 'piece "x" { instrument i = synth.sine() part p on i { at 0s: seq [C4:1b {w: "%s"}] } }'
    assert "MS272" not in {d.code for d in check_source(ok % ("é" * 128))}
    assert "MS272" in {d.code for d in check_source(ok % ("é" * 129))}


# ------------------------------------------------------------------ 2. IR validator echoes
LONG = "\n" + "x" * 100_000  # a control character and a huge name, as loaded IR JSON may hold


def _doc() -> dict[str, Any]:
    src = (
        'piece "x" { instrument i = synth.sine() bus b = fx.reverb(size: 0.5) '
        "part p on i -> b { at 0s: seq [C4:1b] } }"
    )
    ir, _ = compile_source(src)
    data: dict[str, Any] = json.loads(ir.to_json())
    return data


def _with(change: Any) -> dict[str, Any]:
    data = copy.deepcopy(_doc())
    change(data)
    return data


def _ring8(d: dict[str, Any], name: str) -> None:
    d["channels"] = 8
    d["speakers"] = speaker_layout("ring8").model_dump()
    d["speakers"]["name"] = name


BAD_DOCS = [
    (
        "controls[0].device must be",
        lambda d: d["tracks"][0].update(
            controls=[{"target": LONG, "points": [[0, 0]], "device": LONG}]
        ),
    ),
    (
        "must name one of",
        lambda d: d["buses"][0].update(
            controls=[{"target": LONG, "points": [[0, 0]], "device": LONG}]
        ),
    ),
    ("number of speakers must equal", lambda d: (_ring8(d, LONG), d.update(channels=2))),
    (
        "starts before section",
        lambda d: d.update(
            form=[
                {"name": LONG, "start": 0, "end": 1},
                {"name": LONG, "start": 0.5, "end": 1},
            ]
        ),
    ),
    (
        "share a direction",
        lambda d: (
            _ring8(d, LONG),
            d["speakers"]["speakers"][1].update(azimuth=0),
        ),
    ),
]

# #187: track, instrument and bus ids are NAMEs of at most 64 characters, so a long id is
# rejected by the field pattern before any validator could echo it; pydantic's pattern
# message does not repeat the input. These are the documents that used to reach a validator
# message with a long id in it.
LONG_ID_DOCS = [
    ("unknown instrument", lambda d: d["tracks"][0].update(instrument=LONG)),
    ("unknown instrument", lambda d: d["tracks"][0].update(id=LONG, instrument=LONG)),
    ("unknown bus", lambda d: d["tracks"][0].update(bus=LONG)),
    (
        "duplicate control targets",
        lambda d: d["tracks"][0].update(
            id=LONG, controls=[{"target": "gain", "points": [[0, 0]]}] * 2
        ),
    ),
    (
        "duplicate (device, target)",
        lambda d: d["buses"][0].update(
            id=LONG, controls=[{"target": "mix", "points": [[0, 0]], "device": "x"}] * 2
        ),
    ),
    (
        "not used with a speaker layout",
        lambda d: (
            _ring8(d, "ring8"),
            d["tracks"][0].update(id=LONG, controls=[{"target": "pan", "points": [[0, 0]]}]),
        ),
    ),
    (
        "needs a speaker layout",
        lambda d: d["tracks"][0].update(
            id=LONG, controls=[{"target": "elevation", "points": [[0, 0]]}]
        ),
    ),
    (
        "values must be in",
        lambda d: (
            _ring8(d, "ring8"),
            d["tracks"][0].update(id=LONG, controls=[{"target": "elevation", "points": [[0, 99]]}]),
        ),
    ),
]


@pytest.mark.parametrize(("fragment", "change"), LONG_ID_DOCS, ids=[f for f, _ in LONG_ID_DOCS])
def test_long_ids_are_rejected_without_being_echoed(fragment: str, change: Any) -> None:
    with pytest.raises(ValidationError) as ei:
        MusicIR.model_validate(_with(change))
    msgs = [e["msg"] for e in ei.value.errors()]
    assert any("should match pattern" in m for m in msgs), msgs
    for m in msgs:
        assert len(m) < 300, len(m)
        assert "\n" not in m and "xxxx" not in m


@pytest.mark.parametrize(("fragment", "change"), BAD_DOCS, ids=[f for f, _ in BAD_DOCS])
def test_ir_validators_do_not_echo_names(fragment: str, change: Any) -> None:
    with pytest.raises(ValidationError) as ei:
        MusicIR.model_validate(_with(change))
    msgs = [e["msg"] for e in ei.value.errors()]
    assert any(fragment in m for m in msgs), msgs
    for m in msgs:
        assert len(m) < 300, len(m)
        assert "\n" not in m and "xxxx" not in m  # #217: not even shortened


def test_section_span_and_speaker_layout_do_not_echo_their_names() -> None:
    with pytest.raises(ValidationError) as ei:
        SectionSpan(name=LONG, start=2, end=2)
    (err,) = ei.value.errors()
    assert err["msg"].endswith("section: end must be after start")
    assert "xxxx" not in err["msg"]
    with pytest.raises(ValueError) as e2:
        speaker_layout(LONG)
    assert "xxxx" not in str(e2.value) and "\n" not in str(e2.value)
    assert "unknown speaker layout (known: stereo, ring8)" in str(e2.value)


def test_name_shaped_ids_are_not_echoed_either() -> None:
    # #217: the message names the location and the rule; even a NAME-shaped id is not repeated
    with pytest.raises(ValidationError) as ei:
        MusicIR.model_validate(_with(lambda d: d["tracks"][0].update(instrument="nope")))
    (msg,) = [e["msg"] for e in ei.value.errors()]
    assert msg.endswith("tracks[0].instrument: unknown instrument"), msg
    assert "nope" not in msg


def test_lone_surrogates_are_not_echoed() -> None:
    # JSON may carry an unpaired surrogate; the message must not repeat it (#217) and must
    # stay valid UTF-8 (#187: ids cannot hold one any more, so a control target carries it)
    data = _with(
        lambda d: d["tracks"][0].update(
            controls=[{"target": "\ud800", "points": [[0, 0]], "device": "x"}]
        )
    )
    with pytest.raises(ValidationError) as ei:
        MusicIR.model_validate(data)
    (msg,) = [e["msg"] for e in ei.value.errors()]
    assert "controls[0].device must be null or the track's instrument" in msg
    assert "ud800" not in msg and "\ud800" not in msg
    msg.encode("utf-8")


def test_migration_errors_do_not_echo_names() -> None:
    with pytest.raises(MigrationError) as ei:
        migrate({"schema_version": LONG})
    assert "unknown Music IR schema_version" in str(ei.value)
    assert len(str(ei.value)) < 300 and "\n" not in str(ei.value)
    with pytest.raises(MigrationError) as ei:
        migrate({"schema_version": "0.1.0", "buses": [{"id": LONG, "controls": []}]})
    assert "0.1.0 has no Bus.controls (buses[0])" in str(ei.value)
    assert "xxxx" not in str(ei.value) and "\n" not in str(ei.value)


# ------------------------------------------------------------------ 3. per-note param names
def _with_param(name: str) -> str:
    return (
        'piece "x" { instrument i = synth.sine() '
        f"part p on i {{ at 0s: seq [C4:1b {{{name}: 1}}, D4:1b {{{name}: 2}}] }} }}"
    )


def test_param_name_at_the_limit_compiles() -> None:
    name = "a" * MAX_PARAM_NAME_LEN
    ir, _ = compile_source(_with_param(name))
    assert [e.params for e in ir.tracks[0].events] == [{name: 1.0}, {name: 2.0}]


def test_longer_param_name_is_ms213() -> None:
    assert MAX_PARAM_NAME_LEN == 64
    diags = check_source(_with_param("a" * 65))
    ms213 = [d for d in diags if d.code == "MS213"]
    assert len(ms213) == 2  # one per note that writes it, each at its value
    assert ms213[0].message == "per-note parameter name is 65 characters long (limit 64)"
    assert ms213[0].severity == "error" and ms213[0].hint == "use a shorter name"
    assert ms213[0].line == 1 and ms213[0].column > 0
    with pytest.raises(MusicaError):
        compile_source(_with_param("a" * 65))


def test_long_param_name_is_not_echoed() -> None:
    name = "n" * 100_000
    diags = check_source(_with_param(name))
    assert "MS213" in {d.code for d in diags}
    assert all(len(d.message) < 200 for d in diags)


def test_param_name_cap_reports_a_repeated_name_once_per_map() -> None:
    name = "b" * 70
    src = (
        'piece "x" { instrument i = synth.sine() '
        f"part p on i {{ at 0s: seq [C4:1b {{{name}: 1, {name}: 2}}] }} }}"
    )
    codes = [d.code for d in check_source(src)]
    assert codes.count("MS213") == 1 and "MS272" in codes


# ------------------------------------------------------------------ 4. piece title escapes (#120)
@pytest.mark.parametrize(
    ("literal", "value"),
    [
        ('"A\\u00e9"', "Aé"),
        (r'"say \"hi\""', 'say "hi"'),
        (r'"a\\b"', "a\\b"),
        (r'"a\/b"', "a/b"),
        ('"\\ud834\\udd1e clef"', "\U0001d11e clef"),
        ('"武満 é"', "武満 é"),  # non-ASCII text kept as written
        ('"plain"', "plain"),
    ],
)
def test_piece_title_escapes_are_decoded(literal: str, value: str) -> None:
    assert parse(f"piece {literal} {{ }}").title == value


def test_decoded_piece_title_reaches_the_ir() -> None:
    src = (
        'piece "Caf\\u00e9 \\"live\\"" { instrument i = synth.sine() '
        "part p on i { at 0s: seq [C4:1b] } }"
    )
    ir, _ = compile_source(src)
    assert ir.title == 'Café "live"'
    assert load_ir(ir.to_json()) == ir


@pytest.mark.parametrize(
    ("literal", "shown"),
    [(r'"\x41"', r"\x"), (r'"\q"', r"\q"), (r'"\ud834"', r"\ud834")],
)
def test_bad_piece_title_escapes_are_ms003(literal: str, shown: str) -> None:
    with pytest.raises(MusicaError) as ei:
        parse(f"piece {literal} {{ }}")
    (d,) = ei.value.diagnostics
    assert d.code == "MS003" and shown in d.message
    assert (d.line, d.column) == (1, 7)


# ------------------------------------------------------------------ 5. int() on untrusted text (#120)
@pytest.mark.parametrize(
    "version",
    ["1" * 5000 + ".0.0", "0." + "9" * 5000 + ".0", "0.5." + "0" * 10, "1" * 10 + ".0.0"],
)
def test_overlong_schema_version_component_is_a_migration_error(version: str) -> None:
    with pytest.raises(MigrationError) as ei:
        migrate({"schema_version": version})
    msg = str(ei.value)
    assert "longer than 9 digits" in msg
    assert len(msg) < 200 and "\n" not in msg
    assert version not in msg and "11111" not in msg and "99999" not in msg  # #217


def test_overlong_schema_version_through_load_ir() -> None:
    with pytest.raises(MigrationError, match="longer than 9 digits"):
        load_ir(json.dumps({"schema_version": "1" * 5000 + ".0.0"}))


@pytest.mark.parametrize("field", ["channels", "duration", "seed"])
def test_load_ir_number_past_the_digit_limit_is_a_migration_error(field: str) -> None:
    text = f'{{"schema_version": "{SCHEMA_VERSION}", "{field}": {"1" * 5000}}}'
    with pytest.raises(MigrationError, match="Music IR is not valid JSON") as ei:
        load_ir(text)
    assert len(str(ei.value)) < 200 and "\n" not in str(ei.value)


def test_load_ir_deep_nesting_is_a_migration_error() -> None:
    # 100k one-byte brackets: ~200 kB of text, rejected by the JSON parser's recursion guard
    with pytest.raises(MigrationError, match="Music IR is not valid JSON") as ei:
        load_ir("[" * 100_000)
    assert len(str(ei.value)) < 200


def test_load_ir_keeps_the_decode_error_message() -> None:
    with pytest.raises(MigrationError) as ei:
        load_ir("{")
    assert str(ei.value).startswith("Music IR is not valid JSON: Expecting property name")
    assert "line 1 column 2 (char 1)" in str(ei.value)


@pytest.mark.parametrize("version", ["².0.0", "0.٥.0", SCHEMA_VERSION + "¹"])
def test_non_ascii_digits_in_schema_version_are_unknown(version: str) -> None:
    # str.isdigit() accepts these; int() rejects '²' and would read '٥' as 5
    with pytest.raises(MigrationError, match="unknown Music IR schema_version"):
        migrate({"schema_version": version})


def test_nine_digit_schema_version_component_is_still_compared() -> None:
    with pytest.raises(MigrationError, match="newer than this build supports"):
        migrate({"schema_version": "999999999.0.0"})


@pytest.mark.parametrize(
    "line",
    ['piece "x" { \x00' + "1" * 5000 + "\x00 }", 'piece "x" { \x005\x00 }', 'a \x000\x00 "s"'],
)
def test_formatter_keeps_lines_with_a_nul_outside_strings(line: str) -> None:
    # a NUL outside a string used to be read as a string placeholder (IndexError, or int()
    # past Python's digit limit); such a line (never valid source) is kept as written
    assert line.strip() in format_source(line)
