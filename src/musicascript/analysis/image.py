"""Spectrogram image export as PNG, written with the standard library only (zlib + struct).

The image is 8-bit greyscale: x = time column, y = frequency band (low frequencies at the
bottom), brightness = level mapped linearly from `db_min` (black) to `db_max` (white). Size is
bounded by the spectrogram limits (<= 1024 x 256 pixels before the integer `scale`, which is
capped so the image stays <= 2048 x 1024).
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import Any

MAX_WIDTH = 2048
MAX_HEIGHT = 1024


def _chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def png_grey(rows: list[list[int]]) -> bytes:
    """Encode rows (top to bottom) of 0..255 ints as an 8-bit greyscale PNG."""
    h = len(rows)
    w = len(rows[0]) if h else 0
    if h == 0 or w == 0 or w > MAX_WIDTH or h > MAX_HEIGHT:
        raise ValueError(f"image size {w}x{h} outside 1..{MAX_WIDTH} x 1..{MAX_HEIGHT}")
    raw = bytearray()
    for r in rows:
        if len(r) != w:
            raise ValueError("ragged image rows")
        raw.append(0)  # filter type: None
        raw.extend(bytes(max(0, min(255, int(v))) for v in r))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b"")
    )


def spectrogram_png(
    spec: dict[str, Any],
    path: str | Path | None = None,
    db_min: float = -100.0,
    db_max: float = 0.0,
    scale: int = 1,
) -> bytes:
    """Render the dict returned by `analysis.spectrogram` / `spectrogram_file` to PNG bytes
    (and write them to `path` if given)."""
    db: list[list[float]] = spec["db"]
    if not db or not db[0]:
        raise ValueError("empty spectrogram")
    if not db_max > db_min:
        raise ValueError("db_max must exceed db_min")
    n_frames, n_bands = len(db), len(db[0])
    s = max(1, min(int(scale), MAX_WIDTH // n_frames, MAX_HEIGHT // n_bands))
    span = db_max - db_min
    rows: list[list[int]] = []
    for b in range(n_bands - 1, -1, -1):  # top row = highest band
        row = []
        for f in range(n_frames):
            x = float(db[f][b])
            x = db_min if math.isnan(x) else min(max(x, db_min), db_max)  # +-inf clamp too
            v = round(255 * (x - db_min) / span)
            row.extend([v] * s)
        rows.extend([row] * s)
    data = png_grey(rows)
    if path is not None:
        Path(path).write_bytes(data)
    return data
