"""Write the API's OpenAPI document: `python -m musicascript.api.openapi [out]`."""

from __future__ import annotations

import sys
from pathlib import Path

from .app import openapi_json

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "schemas/openapi.json"
    Path(out).write_text(openapi_json(), encoding="utf-8")
