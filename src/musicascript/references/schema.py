"""JSON Schema export for reference dossiers.

The committed file `schemas/reference-dossier-<v>.json` must equal `schema_files()` byte for
byte (drift test). Regenerate with `uv run python -m musicascript.references.schema schemas/`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from musicascript.references.models import DOSSIER_FORMAT_VERSION, Dossier

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def dossier_schema() -> dict[str, Any]:
    schema: dict[str, Any] = Dossier.model_json_schema()
    schema["$schema"] = JSON_SCHEMA_DIALECT
    schema["x-format-version"] = DOSSIER_FORMAT_VERSION
    schema["description"] = (
        "MusicaScript reference dossier (ADR-0008, docs/REFERENCES.md). Structure only: "
        "ids, content_hash and licence_summary are derived values that the Python loader "
        "recomputes and checks."
    )
    return schema


def schema_files(version: str = DOSSIER_FORMAT_VERSION) -> dict[str, str]:
    """File name -> deterministic JSON text."""
    text = json.dumps(dossier_schema(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    return {f"reference-dossier-{version}.json": text}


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
