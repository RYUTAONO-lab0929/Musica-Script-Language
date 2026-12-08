"""JSON Schema export for the Music IR.

The committed file `schemas/music-ir-<SCHEMA_VERSION>.json` must equal `schema_json()`
byte for byte; a test and a CI step check this (schema drift check).
Regenerate with `musica schema -o schemas/music-ir-<version>.json`.
"""

from __future__ import annotations

import json
from typing import Any

from .models import SCHEMA_VERSION, MusicIR

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def schema_filename(version: str = SCHEMA_VERSION) -> str:
    """File name of the exported schema for `version`, e.g. `music-ir-0.1.0.json`."""
    return f"music-ir-{version}.json"


def music_ir_schema() -> dict[str, Any]:
    """MusicIR JSON Schema (Pydantic validation mode) with dialect and version annotations."""
    schema: dict[str, Any] = MusicIR.model_json_schema()
    schema["$schema"] = JSON_SCHEMA_DIALECT
    schema["x-schema-version"] = SCHEMA_VERSION
    return schema


def schema_json() -> str:
    """Deterministic serialisation: sorted keys, 2-space indent, trailing newline."""
    return json.dumps(music_ir_schema(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
