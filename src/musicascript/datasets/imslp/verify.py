"""Content checks for downloaded/imported score and recording files."""

from __future__ import annotations

import hashlib
import xml.parsers.expat
import zipfile
from pathlib import Path


class CorruptFile(ValueError):
    pass


def hashes(path: Path) -> tuple[str, str]:
    """(sha1, sha256) of a file, streamed."""
    h1, h256 = hashlib.sha1(), hashlib.sha256()  # noqa: S324 (sha1 only to match IMSLP's value)
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h1.update(chunk)
            h256.update(chunk)
    return h1.hexdigest(), h256.hexdigest()


def _check_xml(path: Path) -> None:
    parser = xml.parsers.expat.ParserCreate()

    def no_entities(*_: object) -> None:
        raise CorruptFile("XML entity declarations are not accepted")

    parser.EntityDeclHandler = no_entities
    try:
        with path.open("rb") as fh:
            parser.ParseFile(fh)
    except xml.parsers.expat.ExpatError as exc:
        raise CorruptFile(f"XML parse error: {exc}") from exc


def check_file(path: Path, fmt: str) -> None:
    """Raise CorruptFile if the file does not look like a complete file of `fmt`."""
    size = path.stat().st_size
    if size == 0:
        raise CorruptFile("empty file")
    with path.open("rb") as fh:
        head = fh.read(16)
        fh.seek(max(0, size - 2048))
        tail = fh.read()
    fmt = fmt.lower()
    if fmt == "pdf":
        if not head.startswith(b"%PDF-") or b"%%EOF" not in tail:
            raise CorruptFile("PDF header or %%EOF trailer missing (truncated?)")
    elif fmt in ("mid", "midi"):
        if not head.startswith(b"MThd"):
            raise CorruptFile("MIDI header MThd missing")
    elif fmt in ("wav", "flac", "aif", "aiff", "ogg"):
        import soundfile as sf

        try:
            info = sf.info(str(path))
            if info.frames <= 0:
                raise CorruptFile("audio has no frames")
            with sf.SoundFile(str(path)) as snd:  # decode the last block to detect truncation
                snd.seek(max(0, info.frames - 1024))
                snd.read(1024)
        except (RuntimeError, TypeError, ValueError) as exc:  # LibsndfileError is RuntimeError
            if isinstance(exc, CorruptFile):
                raise
            detail = str(exc).replace(str(path), path.name)  # libsndfile quotes the full path
            raise CorruptFile(f"audio unreadable: {detail}") from exc
    elif fmt == "mp3":
        frame_sync = len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
        if not (head.startswith(b"ID3") or frame_sync):
            raise CorruptFile("MP3 frame sync / ID3 header missing")
    elif fmt in ("xml", "musicxml", "mei"):
        _check_xml(path)
    elif fmt in ("mxl", "zip"):
        try:
            with zipfile.ZipFile(path) as zf:
                bad = zf.testzip()
        except zipfile.BadZipFile as exc:
            raise CorruptFile(f"bad zip: {exc}") from exc
        if bad is not None:
            raise CorruptFile(f"corrupt member {bad}")
    else:
        raise CorruptFile(f"no integrity check for format '{fmt}'")
