"""Analyse files the user supplies (`musica ref build --file PATH`) into `user_file` items.

Only the file name, the file's sha256 and derived features are stored; never the path, and
never note sequences. Analysis reuses the existing engines:

- scores (MusicXML `.musicxml/.xml/.mxl`, MuseScore `.mscx/.mscz`, Humdrum `.krn`, ABC
  `.abc`): the corpus index parsers (`musicascript.corpus.formats`) for metadata and the
  corpus feature code (`musicascript.corpus.features`) for the interval histogram and, for
  kern `**harm`, the harmony summary;
- audio (`.wav/.flac/.aif/.aiff/.ogg`): the sample analyser (`musicascript.assets.analysis`,
  bounded, numpy/scipy only);
- MIDI (`.mid/.midi`): a small bounded Standard MIDI File reader in this module (the project
  has a MIDI writer but no reader), giving tempo, meter, key signature and the interval
  histogram of each channel's top line (channel 10 is treated as percussion and skipped).
"""

from __future__ import annotations

import hashlib
import os
import stat
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from musicascript.references.models import Licence

MAX_SCORE_BYTES = 64 * 1024 * 1024
MAX_MIDI_BYTES = 16 * 1024 * 1024
MAX_MIDI_EVENTS = 2_000_000
MAX_INSTRUMENTS = 16

SCORE_EXT = {
    ".musicxml": "musicxml",
    ".xml": "musicxml",
    ".mxl": "mxl",
    ".mscx": "mscx",
    ".mscz": "mscz",
    ".krn": "kern",
    ".abc": "abc",
}
MIDI_EXT = {".mid", ".midi"}
AUDIO_EXT = {".wav", ".flac", ".aif", ".aiff", ".ogg"}

USER_LICENCE = Licence(
    id="user-supplied",
    non_commercial=False,
    share_alike=False,
    attribution_required=False,
    notes="supplied by the user as their own file; check the terms before sharing it",
)


class UserFileError(ValueError):
    """A user file could not be read or analysed. The message names the file name only."""


@dataclass(frozen=True)
class UserFileAnalysis:
    filename: str
    sha256: str
    kind: str  # score | midi | audio
    fmt: str
    features: dict[str, Any]
    title: str | None = None
    composer: str | None = None


def file_kind(name: str) -> tuple[str, str]:
    ext = Path(name).suffix.lower()
    if ext in SCORE_EXT:
        return "score", SCORE_EXT[ext]
    if ext in MIDI_EXT:
        return "midi", "midi"
    if ext in AUDIO_EXT:
        return "audio", ext.lstrip(".")
    raise UserFileError(f"{name}: unsupported file type {ext or '(none)'}")


def size_limit(kind: str) -> int:
    if kind == "score":
        return MAX_SCORE_BYTES
    if kind == "midi":
        return MAX_MIDI_BYTES
    from musicascript.assets.analysis import MAX_FILE_BYTES

    return MAX_FILE_BYTES


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def analyse_user_file(path: Path) -> UserFileAnalysis:
    """Analyse one user file. Raises UserFileError (file name only, never the path)."""
    name = path.name
    kind, fmt = file_kind(name)
    try:
        st = path.stat()
    except OSError as e:
        raise UserFileError(f"{name}: cannot read: {e.strerror or type(e).__name__}") from None
    if not stat.S_ISREG(st.st_mode):
        raise UserFileError(f"{name}: not a regular file")
    cap = size_limit(kind)
    if st.st_size > cap:  # checked before hashing, so an oversized file is never read
        raise UserFileError(f"{name}: larger than {cap // 2**20} MiB")
    try:
        digest = _sha256(path)
        if kind == "score":
            feats, title, composer = _score_features(path, fmt)
        elif kind == "midi":
            feats, title, composer = midi_features(path.read_bytes()), None, None
        else:
            feats, title, composer = _audio_features(path), None, None
    except UserFileError:
        raise
    except OSError as e:
        raise UserFileError(f"{name}: cannot read: {e.strerror or type(e).__name__}") from None
    except Exception as e:  # noqa: BLE001 - any parser failure is reported, not raised
        msg = str(e).replace(str(path), name)[:200]
        raise UserFileError(f"{name}: cannot analyse: {type(e).__name__}: {msg}") from None
    return UserFileAnalysis(name, digest, kind, fmt, feats, title, composer)


# --------------------------------------------------------------------------- scores
def _score_features(path: Path, fmt: str) -> tuple[dict[str, Any], str | None, str | None]:
    from musicascript.corpus.features import harmony_summary, interval_histogram
    from musicascript.corpus.formats import harmony, melodic_lines, parse_score

    infos = parse_score(path, fmt)
    if not infos:
        raise UserFileError(f"{path.name}: no score found")
    info = infos[0]
    feats: dict[str, Any] = {
        "analysis": "corpus-parsers",
        "format": fmt,
        "key": info.key,
        "key_signature": info.key_signature,
        "meters": info.meters[:16],
        "n_parts": info.n_parts,
        "instruments": info.instruments[:MAX_INSTRUMENTS],
        "n_measures": info.n_measures,
        "length_qb": info.length_qb,
        "n_notes": info.n_notes,
        "form": info.form,
    }
    if len(infos) > 1:
        feats["n_tunes"] = len(infos)
    lines = melodic_lines(path, fmt)
    if lines:
        feats["intervals"] = interval_histogram(lines)
    h = harmony(path, fmt)
    if h is not None and h.labels:
        feats["harmony"] = harmony_summary(h)
    return _drop_none(feats), info.title, info.composer


# --------------------------------------------------------------------------- audio
def _audio_features(path: Path) -> dict[str, Any]:
    """The sample analyser's scalar descriptors (numbers, flags and short labels)."""
    from musicascript.assets.analysis import ANALYSIS_VERSION, analyze_file

    res = analyze_file(path.parent, path)
    out: dict[str, Any] = {"analysis": f"sample-analysis-v{ANALYSIS_VERSION}"}
    for k in sorted(res):
        v = res[k]
        if isinstance(v, bool | int | float) or (isinstance(v, str) and len(v) <= 40):
            out[k] = v
    return out


# --------------------------------------------------------------------------- MIDI
class MidiError(ValueError):
    pass


def _vlq(data: bytes, i: int, end: int) -> tuple[int, int]:
    v = 0
    for _ in range(4):
        if i >= end:
            raise MidiError("truncated variable-length number")
        b = data[i]
        i += 1
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            return v, i
    raise MidiError("variable-length number longer than 4 bytes")


_DATA_LEN = {0x80: 2, 0x90: 2, 0xA0: 2, 0xB0: 2, 0xC0: 1, 0xD0: 1, 0xE0: 2}


@dataclass
class _SmfScan:
    fmt: int
    division: int
    tracks_read: int
    n_notes: int
    max_tick: int
    tempos: list[int]
    meters: list[str]
    keys: list[str]
    onsets: dict[tuple[int, int], dict[int, int]]  # (track, ch) -> tick -> top pitch


def _scan_smf(data: bytes) -> _SmfScan:
    """One bounded pass over a Standard MIDI File (channel 10 is skipped as percussion)."""
    from musicascript.corpus.formats import key_from_fifths

    if len(data) < 14 or data[:4] != b"MThd":
        raise MidiError("not a Standard MIDI File")
    hlen, fmt, ntrks, division = struct.unpack(">IHHH", data[4:14])
    if hlen < 6:
        raise MidiError("bad header length")
    i = 8 + hlen
    tempos: list[int] = []
    meters: list[str] = []
    keys: list[str] = []
    onsets: dict[tuple[int, int], dict[int, int]] = {}  # (track, ch) -> tick -> top pitch
    n_notes = 0
    events = 0
    max_tick = 0
    tracks_read = 0
    for t in range(ntrks):
        if i + 8 > len(data):
            break
        if data[i : i + 4] != b"MTrk":
            raise MidiError("missing track chunk")
        (tlen,) = struct.unpack(">I", data[i + 4 : i + 8])
        j, end = i + 8, min(i + 8 + tlen, len(data))
        i = i + 8 + tlen
        tracks_read += 1
        tick, running = 0, 0
        while j < end:
            events += 1
            if events > MAX_MIDI_EVENTS:
                raise MidiError(f"more than {MAX_MIDI_EVENTS} events")
            delta, j = _vlq(data, j, end)
            tick += delta
            if j >= end:
                break
            b = data[j]
            if b == 0xFF:
                if j + 1 >= end:
                    break
                mtype = data[j + 1]
                ln, j = _vlq(data, j + 2, end)
                body = data[j : j + ln]
                j += ln
                if mtype == 0x51 and len(body) == 3:
                    tempos.append((body[0] << 16) | (body[1] << 8) | body[2])
                elif mtype == 0x58 and len(body) >= 2 and len(meters) < 64:
                    m = f"{body[0]}/{2 ** min(body[1], 6)}"
                    if m not in meters:
                        meters.append(m)
                elif mtype == 0x59 and len(body) == 2 and len(keys) < 64:
                    sf = struct.unpack("b", body[:1])[0]
                    k = key_from_fifths(sf, "minor" if body[1] else "major")
                    if k and k not in keys:
                        keys.append(k)
                elif mtype == 0x2F:
                    break
                running = 0
                continue
            if b in (0xF0, 0xF7):
                ln, j = _vlq(data, j + 1, end)
                j += ln
                running = 0
                continue
            if b & 0x80:
                running = b
                j += 1
            elif not running:
                raise MidiError("data byte without status")
            hi, ch = running & 0xF0, running & 0x0F
            n = _DATA_LEN.get(hi, 0)
            if j + n > end:
                break
            if hi == 0x90 and data[j + 1] > 0 and ch != 9:
                pitch = data[j]
                bucket = onsets.setdefault((t, ch), {})
                bucket[tick] = max(bucket.get(tick, -1), pitch)
                n_notes += 1
            j += n
        max_tick = max(max_tick, tick)
    return _SmfScan(fmt, division, tracks_read, n_notes, max_tick, tempos, meters, keys, onsets)


def midi_note_lines(data: bytes) -> dict[str, list[tuple[int, float]]]:
    """Top line of each (track, channel) as `(tick, pitch)` pairs sorted by tick. Used only
    in memory by the anti-copy check (#157); never stored in an item."""
    scan = _scan_smf(data)
    return {
        f"{t}:{ch}": [(tick, float(p)) for tick, p in sorted(seq.items())]
        for (t, ch), seq in sorted(scan.onsets.items())
    }


def midi_features(data: bytes) -> dict[str, Any]:
    """Tempo, meter, key signature and interval histogram of a Standard MIDI File."""
    from musicascript.corpus.features import interval_histogram

    scan = _scan_smf(data)
    fmt, division, max_tick, tempos = scan.fmt, scan.division, scan.max_tick, scan.tempos
    lines = {
        f"{t}:{ch}": [float(p) for _, p in sorted(seq.items())]
        for (t, ch), seq in sorted(scan.onsets.items())
    }
    feats: dict[str, Any] = {
        "analysis": "smf-reader",
        "format": "midi",
        "smf_format": fmt,
        "tracks": scan.tracks_read,
        "n_notes": scan.n_notes,
        "meters": scan.meters,
        "key_signatures": scan.keys,
    }
    if division & 0x8000 == 0 and division:
        feats["ticks_per_quarter"] = division
        feats["length_qb"] = round(max_tick / division, 3)
    if tempos:
        bpms = [round(60_000_000 / us, 2) for us in tempos if us]
        feats["tempo_bpm_first"] = bpms[0] if bpms else None
        feats["tempo_changes"] = len(tempos)
    if lines:
        feats["intervals"] = interval_histogram(lines)
    return _drop_none(feats)


def _drop_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None and v != []}


def is_regular_readable(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.stat().st_mode) and os.access(path, os.R_OK)
    except OSError:
        return False
