"""Meta lists of strings survive compilation (issue #111, Music IR 0.6.0)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from musicascript.agent.context import ir_summary
from musicascript.agent.team import run_theory
from musicascript.ir import SCHEMA_VERSION, MigrationError, load_ir, migrate
from musicascript.ir.models import MusicIR
from musicascript.ir.schema import music_ir_schema
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.theory import RulesetScopeError, TheoryError, analyze_harmony, fugue, validate

ROOT = Path(__file__).resolve().parents[1]
CP = "common_practice.basic"
CHORALE = "common_practice.chorale"
FIFTHS = "part up on s { at 0b: seq [C5:1b, D5:1b] }\npart lo on s { at 0b: seq [F4:1b, G4:1b] }"


def piece(meta: str, parts: str = FIFTHS) -> MusicIR:
    src = f'piece "t" {{\nmeta {{ {meta} }}\ntempo 60\ninstrument s = synth.sine()\n{parts}\n}}'
    return compile_source(src)[0]


def compile_error(meta: str) -> MusicaError:
    with pytest.raises(MusicaError) as e:
        piece(meta)
    return e.value


# ------------------------------------------------------------------ compiler


def test_string_lists_reach_the_ir() -> None:
    ir = piece('style: ["Baroque", "common practice"], tags: [study, "two voices"]')
    assert ir.meta["style"] == ["Baroque", "common practice"]
    assert ir.meta["tags"] == ["study", "two voices"]  # names are kept as strings too


def test_numeric_lists_are_unchanged() -> None:
    ir = piece("range: [40, 2000], row: [0, 7, 1], empty: []")
    assert ir.meta["range"] == [40.0, 2000.0]
    assert ir.meta["row"] == [0.0, 7.0, 1.0]
    assert ir.meta["empty"] == []
    # a range in meta is still applied by the generic ruleset
    rep = validate(piece("range: [400, 2000]"), "generic.ranges")
    assert not rep["passed"]
    assert any("meta range" in v["reason"] for v in rep["violations"])


def test_mixed_list_is_ms214() -> None:
    err = compile_error('style: ["baroque", 3]')
    (d,) = [d for d in err.diagnostics if d.code == "MS214"]
    assert d.severity == "error" and "meta style" in d.message
    assert "only numbers or only strings" in d.message
    assert any(d.code == "MS214" for d in compile_error("range: [40, high]").diagnostics)


# ------------------------------------------------------------------ theory engine


def test_single_tag_list_behaves_like_a_string() -> None:
    as_list = validate(piece('style: ["baroque"]'), CP)
    as_str = validate(piece('style: "baroque"'), CP)
    assert as_list["passed"] == as_str["passed"] is False
    assert as_list["violations"] == as_str["violations"]
    assert [r["applied"] for r in as_list["rules"]] == [r["applied"] for r in as_str["rules"]]
    chord = "part a on s { at 0b: seq [C4:1b] }\npart b on s { at 0b: seq [E4:1b] }"
    labels = analyze_harmony(piece('style: ["classical"], key: "C major"', chord))
    assert labels == analyze_harmony(piece('style: "classical", key: "C major"', chord))


def test_mixed_style_with_serial_is_refused_by_common_practice() -> None:
    ir = piece('style: ["baroque", "serial"]')
    assert ir.meta["style"] == ["baroque", "serial"]
    for ruleset in (CP, CHORALE):
        with pytest.raises(RulesetScopeError, match=r"\['baroque', 'serial'\]"):
            validate(ir, ruleset)
    assert validate(ir, "generic.ranges")["passed"]  # unscoped rulesets still apply
    # the agent's theory step falls back instead of failing
    rep = run_theory(ir, CP)
    assert rep["ruleset"] == "generic.ranges" and "serial" in rep["fallback_from"]["reason"]


def test_several_common_practice_tags_are_in_scope() -> None:
    assert validate(piece('style: ["Baroque", "classical"]'), CP)["rules"]


def test_string_list_where_numbers_are_expected_is_a_theory_error() -> None:
    with pytest.raises(TheoryError, match=r"meta range must be \[low, high\]"):
        validate(piece('range: ["low", "high"]'), "generic.ranges")
    with pytest.raises(TheoryError, match="meta range_up must be"):
        validate(piece('style: "baroque", range_up: ["a", "b"]'), CHORALE)
    # #130: string items are tokenised like a string row, so the error keeps the prefix
    with pytest.raises(TheoryError, match=r"^meta\.row: bad pitch-class token 'C'$"):
        validate(piece('style: "serial", row: ["C", "G"]'), "serial.twelve_tone")


def test_fugue_meta_keeps_every_tag() -> None:
    assert fugue._style_meta(["Classical", "baroque"]) == {"style": ["baroque", "classical"]}
    assert fugue._style_meta("Baroque") == {"style": "baroque"}


def test_agent_summary_carries_string_lists() -> None:
    summary = ir_summary(piece('style: ["baroque", "classical"]'))
    assert summary["meta"]["style"] == ["baroque", "classical"]
    json.dumps(summary)


# ------------------------------------------------------------------ IR schema


def test_round_trip_and_validation() -> None:
    ir = piece('style: ["baroque", "classical"], range: [80, 1200], key: "C major"')
    again = load_ir(ir.model_dump_json())
    assert again == ir and again.meta["style"] == ["baroque", "classical"]
    data = json.loads(ir.model_dump_json())
    data["meta"]["style"] = ["baroque", 1]
    with pytest.raises(ValidationError):
        MusicIR.model_validate(data)
    meta_schema = music_ir_schema()["properties"]["meta"]["additionalProperties"]["anyOf"]
    assert {"items": {"type": "string"}, "type": "array"} in meta_schema
    assert {"items": {"type": "number"}, "type": "array"} in meta_schema


def _v050_doc() -> dict[str, Any]:
    text = (ROOT / "tests" / "fixtures" / "ir" / "form_and_chance.json").read_text("utf-8")
    data: dict[str, Any] = json.loads(text)
    assert data["schema_version"] == "0.5.0"
    return data


def test_migration_050_to_060() -> None:
    assert SCHEMA_VERSION == "0.6.0"
    data = _v050_doc()
    out = migrate(data)
    assert out["schema_version"] == "0.6.0"
    assert out["meta"] == data["meta"]
    MusicIR.model_validate(out)


def test_migration_rejects_string_lists_before_060() -> None:
    data = _v050_doc()
    data["meta"]["style"] = ["baroque"]
    with pytest.raises(MigrationError, match="before 0.6.0 have no string lists"):
        migrate(data)
    data["schema_version"] = "0.4.0"
    data.pop("form")
    for t in data["tracks"]:
        for e in t["events"]:
            e.pop("params", None)
    with pytest.raises(MigrationError, match="before 0.6.0 have no string lists"):
        migrate(data)
