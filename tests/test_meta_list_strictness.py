"""Meta lists are strict: no silent coercion or drops; theory echoes are shortened (#124)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from musicascript.echo import SHOWN_NAME_LEN
from musicascript.ir import MigrationError, load_ir, migrate
from musicascript.ir.models import MusicIR
from musicascript.ir.schema import music_ir_schema
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.theory import TheoryError, validate
from musicascript.theory.harmony import parse_key

ROOT = Path(__file__).resolve().parents[1]
FIFTHS = "part up on s { at 0b: seq [C5:1b, D5:1b] }\npart lo on s { at 0b: seq [F4:1b, G4:1b] }"
LONG = "x" * 1000


def piece(meta: str, parts: str = FIFTHS) -> MusicIR:
    src = f'piece "t" {{\nmeta {{ {meta} }}\ntempo 60\ninstrument s = synth.sine()\n{parts}\n}}'
    return compile_source(src)[0]


def ms214(meta: str) -> list[str]:
    with pytest.raises(MusicaError) as e:
        piece(meta)
    return [d.message for d in e.value.diagnostics if d.code == "MS214"]


def _doc() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(piece('style: "baroque"').model_dump_json())
    return data


# ------------------------------------------------------------------ 1. strict IR model


@pytest.mark.parametrize(
    "value", [[1.5, "2"], ["2", 1.5], [True], [False, 1.0], ["a", True], [1, "a"]]
)
def test_mixed_or_bool_lists_are_rejected(value: list[Any]) -> None:
    data = _doc()
    data["meta"]["x"] = value
    with pytest.raises(ValidationError):
        MusicIR.model_validate(data)
    with pytest.raises(ValidationError):
        MusicIR.model_validate_json(json.dumps(data))


def test_uniform_lists_still_load() -> None:
    data = _doc()
    data["meta"].update(nums=[1, 2.5], ints=[40, 2000], tags=["a", "b"], empty=[])
    for ir in (MusicIR.model_validate(data), MusicIR.model_validate_json(json.dumps(data))):
        assert ir.meta["nums"] == [1.0, 2.5]
        assert ir.meta["ints"] == [40.0, 2000.0]
        assert ir.meta["tags"] == ["a", "b"]
        assert ir.meta["empty"] == []
        assert ir.meta["style"] == "baroque"


def test_schema_file_is_unchanged() -> None:
    on_disk = json.loads((ROOT / "schemas" / "music-ir-0.6.0.json").read_text("utf-8"))
    assert music_ir_schema() == on_disk


def test_every_fixture_still_loads() -> None:
    paths = sorted((ROOT / "tests" / "fixtures" / "ir").glob("*.json"))
    assert paths
    for path in paths:
        load_ir(path.read_text("utf-8"))


# ------------------------------------------------------------------ 2. compiler: no silent drops


@pytest.mark.parametrize(
    ("meta", "kind"),
    [
        ('style: [["a"], "b"]', "a nested list"),
        ('style: ["a", 1+2]', "an expression ('+')"),
        ("style: [C4]", "the note value C4"),
        ('style: ["a", if 1 then 2 else 3]', "an if expression"),
    ],
)
def test_unsupported_list_items_are_ms214(meta: str, kind: str) -> None:
    (msg,) = ms214(meta)
    assert msg == f"meta style: a list item must be a number, a string or a name, not {kind}"


def test_each_unsupported_item_is_reported() -> None:
    assert len(ms214('style: [C4, D4, "a"]')) == 2


def test_long_key_is_shortened_in_ms214() -> None:
    (msg,) = ms214(f"{'k' * 200}: [C4]")
    assert "(200 chars)" in msg and "k" * 100 not in msg


def test_supported_lists_compile_without_diagnostics() -> None:
    ir = piece('style: ["a", b], range: [40, 2kHz]')
    assert ir.meta["style"] == ["a", "b"]


# ------------------------------------------------------------------ 3. theory echoes


def test_parse_key_echo_is_shortened() -> None:
    with pytest.raises(TheoryError) as e:
        parse_key([LONG])
    assert "(1004 chars)" in str(e.value) and LONG not in str(e.value)
    with pytest.raises(TheoryError, match=r"meta key \['C major'\] is not a key"):
        parse_key(["C major"])  # short echoes are unchanged


def test_chorale_voice_role_echo_is_shortened() -> None:
    ir = piece(f'style: "baroque", voice_up: "{LONG}"')
    with pytest.raises(TheoryError) as e:
        validate(ir, "common_practice.chorale")
    msg = str(e.value)
    assert "meta voice_up must be one of" in msg and LONG not in msg
    assert len(msg) < 200 + SHOWN_NAME_LEN


def test_style_scope_echo_is_shortened() -> None:
    ir = piece(f'style: "{LONG}"')
    with pytest.raises(TheoryError) as e:
        validate(ir, "common_practice.basic")
    assert LONG not in str(e.value) and "(1002 chars)" in str(e.value)


# ------------------------------------------------------------------ 4. 0.5.0 numeric strings


def test_migration_rejects_numeric_string_lists_from_050() -> None:
    text = (ROOT / "tests" / "fixtures" / "ir" / "form_and_chance.json").read_text("utf-8")
    data: dict[str, Any] = json.loads(text)
    assert data["schema_version"] == "0.5.0"
    data["meta"]["ratio"] = ["1.5"]  # 0.5.0's lax list[float] accepted this as [1.5]
    with pytest.raises(MigrationError, match="before 0.6.0 have no string lists"):
        migrate(data)
    data["meta"]["ratio"] = [1.5]  # written as a number it migrates
    assert MusicIR.model_validate(migrate(data)).meta["ratio"] == [1.5]
