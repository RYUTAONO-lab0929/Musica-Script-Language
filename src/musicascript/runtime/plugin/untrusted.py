"""Validation of what a plugin worker sends back (#48).

The worker runs vendor code, which could rewrite `result.json` in its job directory. The
parent therefore keeps only known fields with checked types and bounded, cleaned strings
before anything reaches the render report, warnings, job results or the history: no
injected keys, no control characters, no long text, and no absolute paths in messages.
"""

from __future__ import annotations

import re
from typing import Any

from musicascript.assets.scanner import strip_controls

MAX_TEXT = 200
MAX_MESSAGE = 500
MAX_PARAMETERS = 20_000
MAX_AUTOMATED = 1_000
# Anything that may start a path: a drive letter (C:\ or C:/), a UNC or URL prefix, ~ or
# ~user followed by a separator, or a separator not inside a word (so "1/2", "dB/oct" stay).
# From there to the next quote or the end of the message is treated as path: paths may
# contain spaces, and a message never needs what follows to be useful.
_PATH_START = (
    r"(?:[A-Za-z]:[\\/]|[A-Za-z][\w+.-]*://|\\\\|~[\w.-]*(?=[\\/])"
    r"|(?<![\w.])[\\/])"
)
_PATH_RE = re.compile(_PATH_START + r"[^'\"]*")
MIDI_COUNTS = (
    "microtonal_notes",
    "overlapping_bent_notes",
    "stolen_voices",
    "dropped_notes",  # validated like the others; the renderer reports its own count (#212)
    "retriggered_notes",
    "skipped_silent_notes",
)
# host_info keys a backend may report, with the accepted value types
HOST_INFO_KEYS: dict[str, tuple[type, ...]] = {"au_loaded_in_process": (bool, type(None))}


def text(v: Any, limit: int = MAX_TEXT) -> str:
    """A string without control/format characters, at most `limit` characters."""
    return strip_controls(str(v))[:limit]


def message(v: Any) -> str:
    """An error message from the worker: cleaned, paths replaced, bounded."""
    return _PATH_RE.sub("<path>", text(v, 4 * MAX_MESSAGE))[:MAX_MESSAGE]


def midi(d: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    src = d if isinstance(d, dict) else {}
    for k in MIDI_COUNTS:
        v = src.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**9:
            out[k] = v
    ch = src.get("channels_used")
    if isinstance(ch, list):
        out["channels_used"] = sorted(
            {c for c in ch if isinstance(c, int) and not isinstance(c, bool) and 1 <= c <= 16}
        )
    return out


def host_info(d: Any) -> dict[str, Any]:
    src = d if isinstance(d, dict) else {}
    return {
        k: src[k] for k, types in HOST_INFO_KEYS.items() if k in src and isinstance(src[k], types)
    }


def names(v: Any, limit: int = MAX_AUTOMATED) -> list[str]:
    return [text(x) for x in v[:limit]] if isinstance(v, list) else []
