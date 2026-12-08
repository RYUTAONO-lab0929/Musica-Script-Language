"""JSON Schema export for knowledge profiles and source registries.

The committed files `schemas/knowledge-profile-<v>.json` and `schemas/knowledge-sources-<v>.json`
must equal `schema_files()` byte for byte (drift test). Regenerate with
`uv run python -m musicascript.knowledge.schema schemas/`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from musicascript.knowledge.models import PROFILE_FORMAT_VERSION, Profile, SourceRegistry

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    schema: dict[str, Any] = model.model_json_schema()
    schema["$schema"] = JSON_SCHEMA_DIALECT
    schema["x-format-version"] = PROFILE_FORMAT_VERSION
    return schema


def _dump(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def schema_files(version: str = PROFILE_FORMAT_VERSION) -> dict[str, str]:
    """File name -> deterministic JSON text."""
    return {
        f"knowledge-profile-{version}.json": _dump(_schema(Profile)),
        f"knowledge-sources-{version}.json": _dump(_schema(SourceRegistry)),
    }


def write_schemas(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in schema_files().items():
        p = out_dir / name
        p.write_text(text, encoding="utf-8")
        written.append(p)
    return written


if __name__ == "__main__":
    for p in write_schemas(Path(sys.argv[1] if len(sys.argv) > 1 else "schemas")):
        print(p)
