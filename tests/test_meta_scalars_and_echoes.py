"""Strict meta scalars, MS214 for scalars, list rows of strings, theory echo sweep (#130)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from musicascript.ir.models import MusicIR
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import Diagnostic, MusicaError
from musicascript.theory import TheoryError
from musicascript.theory.fugue import check_scope, subject_from_track
from musicascript.theory.modes import diatonic_mode
from musicascript.theory.pcset import forte_prime_form
from musicascript.theory.rhythm import as_duration
from musicascript.theory.rulesets import get as get_ruleset
from musicascript.theory.rulesets.serial import parse_row
from musicascript.theory.serial import row_form

LONG = "x" * 1000
PARTS = "part up on s { at 0b: seq [C5:1b, D5:1b] }"


def piece(meta: str) -> MusicIR:
    src = f'piece "t" {{\nmeta {{ {meta} }}\ntempo 60\ninstrument s = synth.sine()\n{PARTS}\n}}'
    return compile_source(src)[0]


def ms214(meta: str) -> list[Diagnostic]:
    with pytest.raises(MusicaError) as e:
        piece(meta)
    return [d for d in e.value.diagnostics if d.code == "MS214"]


def _doc() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(piece('style: "baroque"').model_dump_json())
    return data


# ------------------------------------------------------------------ 1. strict scalars


@pytest.mark.parametrize("value", [True, False])
def test_bool_scalar_is_rejected(value: bool) -> None:
    data = _doc()
    data["meta"]["x"] = value
    with pytest.raises(ValidationError):
        MusicIR.model_validate(data)
    with pytest.raises(ValidationError):
        MusicIR.model_validate_json(json.dumps(data))


def test_valid_scalars_keep_their_type() -> None:
    data = _doc()
    data["meta"].update(n=3, f=2.5, s="2", name="baroque")
    for ir in (MusicIR.model_validate(data), MusicIR.model_validate_json(json.dumps(data))):
        assert ir.meta["n"] == 3.0 and isinstance(ir.meta["n"], float)
        assert ir.meta["f"] == 2.5
        assert ir.meta["s"] == "2"  # a numeric string stays a string
        assert ir.meta["name"] == "baroque"


def test_source_true_is_still_a_string() -> None:
    assert piece("x: true").meta["x"] == "true"


# ------------------------------------------------------------------ 2. MS214 for scalars


@pytest.mark.parametrize(
    ("meta", "kind", "hint"),
    [
        ("key: C4", "the note value C4", 'write the note as a string, e.g. key: "C4"'),
        (
            "x: 1+2",
            "an expression ('+')",
            "meta values are not evaluated; write the result as a number, e.g. 3 for 1+2",
        ),
        (
            "x: if 1 then 2 else 3",
            "an if expression",
            "meta values are not evaluated; write the result as a number, e.g. 3 for 1+2",
        ),
        (
            "x: foo(1)",
            "a call to foo",
            "meta values are not evaluated; write a number, a string or a name instead",
        ),
    ],
)
def test_unsupported_scalars_are_ms214(meta: str, kind: str, hint: str) -> None:
    (d,) = ms214(meta)
    key = meta.split(":")[0]
    assert d.message == (
        f"meta {key}: a value must be a number, a string, a name or a list of them, not {kind}"
    )
    assert d.hint == hint


def test_seed_scalar_reports_ms212_only() -> None:
    with pytest.raises(MusicaError) as e:
        piece("seed: C4")
    assert [d.code for d in e.value.diagnostics] == ["MS212"]


def test_scalar_ms214_shortens_long_key() -> None:
    (d,) = ms214(f"{'k' * 200}: C4")
    assert "(200 chars)" in d.message and "k" * 100 not in d.message
    assert "k" * 100 not in (d.hint or "")


# ------------------------------------------------------------------ 5. hint wording


@pytest.mark.parametrize(
    ("meta", "hint"),
    [
        ("style: [C4]", 'write the note as a string, e.g. style: ["C4"]'),
        (
            'style: [["a"], "b"]',
            "meta lists do not nest; flatten the list or split it into several",
        ),
        ('style: ["a", 1+2]', "meta values are not evaluated; write the result as a number"),
        ('style: ["a", f(1)]', "meta values are not evaluated; write a number, a string or a name"),
    ],
)
def test_list_item_hint_fits_kind(meta: str, hint: str) -> None:
    (d,) = ms214(meta)
    assert (d.hint or "").startswith(hint)


# ------------------------------------------------------------------ 3. list rows of strings


def test_row_string_list_is_tokenised() -> None:
    row = ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "t", "E"]
    assert parse_row(row) == tuple(range(12))
    assert parse_row(" ".join(row)) == tuple(range(12))


def test_row_string_list_bad_token_has_prefix() -> None:
    with pytest.raises(TheoryError, match=r"^meta\.row: bad pitch-class token 'x'$"):
        parse_row(["0", "x"])
    with pytest.raises(TheoryError) as e:
        parse_row(["0", LONG])
    assert str(e.value).startswith("meta.row:") and LONG not in str(e.value)


def test_row_string_list_reaches_validate_row() -> None:
    with pytest.raises(TheoryError, match=r"^meta\.row: "):
        parse_row(["0", "1"])  # too short: RowError, still prefixed


def test_row_item_is_echoed_as_written() -> None:
    with pytest.raises(TheoryError, match=r"^meta\.row: bad pitch-class token ' '$"):
        parse_row([" "])
    assert parse_row([f" {i} " for i in range(10)] + [" t", "E "]) == tuple(range(12))


# ------------------------------------------------------------------ 4. echo sweep


def _ir_with_track(track_id: str, events: list[dict[str, Any]]) -> MusicIR:
    # #187: a valid IR track id is a NAME of at most 64 characters, so the long id is set
    # with `model_copy` (no validation): the theory messages must shorten it anyway.
    data = _doc()
    data["tracks"][0]["events"] = events
    ir = MusicIR.model_validate(data)
    track = ir.tracks[0].model_copy(update={"id": track_id})
    return ir.model_copy(update={"tracks": [track, *ir.tracks[1:]]})


def _note(start: float, freq: float) -> dict[str, Any]:
    return {
        "kind": "note",
        "start": start,
        "dur": 1.0,
        "freq": freq,
        "label": "",
        "velocity": 0.8,
        "params": {},
    }


ECHO_CASES: list[tuple[str, Callable[[str], object], str]] = [
    ("check_scope style", lambda s: check_scope(s), "but style 'x"),
    ("check_scope tuning", lambda s: check_scope("baroque", s), "got tuning 'x"),
    ("ruleset name", get_ruleset, "unknown ruleset 'x"),
    ("forte name", forte_prime_form, "unknown Forte set-class name 'x"),
    ("mode name", diatonic_mode, "unknown diatonic mode 'x"),
    ("row-form label", lambda s: row_form(range(12), s), "bad row-form label 'x"),
    ("duration", lambda s: as_duration([s]), "not a duration: ['x"),
    ("track: no notes", lambda s: subject_from_track(_ir_with_track(s, []), s), "track 'x"),
    (
        "track: off grid",
        lambda s: subject_from_track(_ir_with_track(s, [_note(0.0001, 523.2511306011972)]), s),
        "of 'x",
    ),
    (
        "track: off 12-EDO",
        lambda s: subject_from_track(_ir_with_track(s, [_note(0.0, 530.0)]), s),
        "note 0 of 'x",
    ),
]


@pytest.mark.parametrize(("name", "call", "needle"), ECHO_CASES, ids=[c[0] for c in ECHO_CASES])
def test_long_echoes_are_shortened(name: str, call: Callable[[str], object], needle: str) -> None:
    with pytest.raises(TheoryError) as e:
        call(LONG)
    msg = str(e.value)
    assert needle in msg and LONG not in msg and "chars)" in msg


def test_short_echoes_are_unchanged() -> None:
    with pytest.raises(TheoryError, match=r"unknown diatonic mode 'nope'; one of"):
        diatonic_mode("nope")
    with pytest.raises(TheoryError, match=r"^unknown Forte set-class name 'nope'$"):
        forte_prime_form("nope")
    with pytest.raises(TheoryError, match=r"^bad row-form label 'Q1'; expected"):
        row_form(range(12), "Q1")
    with pytest.raises(TheoryError, match=r"^unknown ruleset 'nope'; available: "):
        get_ruleset("nope")
    with pytest.raises(TheoryError, match=r"^not a duration: True$"):
        as_duration(True)
    with pytest.raises(TheoryError, match=r"^not a duration: \[1\]$"):
        as_duration([1])
    with pytest.raises(TheoryError, match=r"but style 'pop' was requested$"):
        check_scope("pop")
    with pytest.raises(TheoryError, match=r"^track 'up' has no notes$"):
        subject_from_track(_ir_with_track("up", []), "up")
