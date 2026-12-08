import json

import pytest
from pydantic import ValidationError

from musicascript.ir.models import SCHEMA_VERSION, ControlCurve, MusicIR
from musicascript.lang.compiler import compile_source


def test_roundtrip(hello_src: str) -> None:
    ir, _ = compile_source(hello_src)
    again = MusicIR.from_json(ir.to_json())
    assert again == ir
    assert json.loads(ir.to_json())["schema_version"] == SCHEMA_VERSION


def test_schema_export() -> None:
    schema = MusicIR.model_json_schema()
    assert "tracks" in schema["properties"]
    kinds = json.dumps(schema)
    for k in ("note", "synth", "audio"):
        assert f'"{k}"' in kinds


def test_rejects_unknown_fields_and_bad_refs(hello_src: str) -> None:
    d = json.loads(compile_source(hello_src)[0].to_json())
    d["bogus"] = 1
    with pytest.raises(ValidationError):
        MusicIR.model_validate(d)
    d.pop("bogus")
    d["tracks"][0]["instrument"] = "ghost"
    with pytest.raises(ValidationError):
        MusicIR.model_validate(d)


def test_curve_must_be_sorted() -> None:
    with pytest.raises(ValidationError):
        ControlCurve(target="gain", points=[(1.0, 0.0), (0.0, 1.0)])
