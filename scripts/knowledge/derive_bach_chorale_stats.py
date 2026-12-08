"""Derive aggregate Bach-chorale statistics from the music21 corpus (issue #17, ADR-0007).

The corpus is NOT committed. It ships inside the `music21` package (optional extra `corpus`,
pinned in pyproject.toml / uv.lock); this script reads it locally and writes only aggregate
numbers. Reproduce the committed file with::

    uv sync --extra corpus
    uv run --extra corpus python scripts/knowledge/derive_bach_chorale_stats.py \
        --out src/musicascript/knowledge/data/derived/bach-chorales-music21.json

and check that the committed file is still reproduced with ``--check`` instead of writing.

For tests (no music21, no network) the same computation runs on a JSON list of pieces in the
corpus-neutral format of `musicascript.knowledge.chorale_stats` (``--pieces-json``).

Selection from music21's `bach` corpus directory: every `*.mxl` file, sorted by name; a file
is included iff it has exactly four parts and each part has at least one pitched note. Parts
are taken top to bottom as soprano, alto, tenor, bass. Ties are merged (`stripTies`); a chord
inside one part contributes its highest pitch; grace notes are skipped. The key is music21's
`analyze('key')` (Krumhansl-Schmuckler key finding) on the whole piece.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from musicascript.knowledge.chorale_stats import (
    CorpusNote,
    CorpusPiece,
    compute_stats,
    piece_from_dict,
)

SOURCE_ID = "SRC-MUSIC21-CORPUS"
SCRIPT = "scripts/knowledge/derive_bach_chorale_stats.py"
COMMAND = (
    "uv run --extra corpus python scripts/knowledge/derive_bach_chorale_stats.py "
    "--out src/musicascript/knowledge/data/derived/bach-chorales-music21.json"
)
OUTPUT_FORMAT = "musicascript.derived-stats/0.1.0"


def _key_name(k: Any) -> str:
    return f"{k.tonic.name.replace('-', 'b')} {k.mode}"


def _part_notes(part: Any, fermata_offsets: set[float] | None) -> tuple[CorpusNote, ...]:
    from music21 import chord, note  # optional dependency, imported only here

    out: list[CorpusNote] = []
    for n in part.stripTies().flatten().notes:
        ql = float(n.duration.quarterLength)
        if ql <= 0:
            continue  # grace note
        if isinstance(n, chord.Chord):
            midi = max(p.midi for p in n.pitches)
        elif isinstance(n, note.Note):
            midi = n.pitch.midi
        else:
            continue
        onset = float(n.offset)
        fermata = fermata_offsets is not None and any(
            onset <= f < onset + ql for f in fermata_offsets
        )
        out.append(CorpusNote(onset, ql, int(midi), fermata))
    return tuple(out)


def _fermata_offsets(part: Any) -> set[float]:
    from music21 import expressions

    return {
        float(n.offset)
        for n in part.flatten().notes
        if any(isinstance(e, expressions.Fermata) for e in n.expressions)
    }


def load_music21_pieces() -> tuple[list[CorpusPiece], dict[str, Any]]:
    """Read music21's bach corpus; return included pieces and a description of the input."""
    import music21
    from music21 import corpus

    files = sorted(
        (Path(str(p)) for p in corpus.getComposer("bach") if str(p).endswith(".mxl")),
        key=lambda p: p.name,
    )
    digest = hashlib.sha256()
    excluded: Counter[str] = Counter()
    pieces: list[CorpusPiece] = []
    for f in files:
        digest.update(f.name.encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
        score = corpus.parse(str(f), forceSource=True)
        parts = list(score.parts)
        if len(parts) != 4:
            excluded[f"parts != 4 ({len(parts)})"] += 1
            continue
        voices = tuple(
            _part_notes(p, _fermata_offsets(p) if i == 0 else None) for i, p in enumerate(parts)
        )
        if any(not v for v in voices):
            excluded["a part without pitched notes"] += 1
            continue
        pieces.append(CorpusPiece(f.stem, _key_name(score.analyze("key")), voices))
    info = {
        "source": SOURCE_ID,
        "music21_version": music21.__version__,
        "corpus_directory": "music21/corpus/bach (*.mxl)",
        "files_considered": len(files),
        "files_sha256": digest.hexdigest(),
        "included": len(pieces),
        "excluded": dict(sorted(excluded.items())),
        "key_method": "music21 Score.analyze('key') (Krumhansl-Schmuckler)",
        "voice_order": "parts top to bottom = soprano, alto, tenor, bass",
    }
    return pieces, info


def load_json_pieces(path: Path) -> tuple[list[CorpusPiece], dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    pieces = [piece_from_dict(d) for d in data["pieces"]]
    info = {"source": data.get("source", path.name), "included": len(pieces)}
    return pieces, info


def build(pieces: Sequence[CorpusPiece], info: dict[str, Any], command: str) -> dict[str, Any]:
    return {
        "format": OUTPUT_FORMAT,
        "generator": {"script": SCRIPT, "command": command},
        "input": info,
        "stats": compute_stats(pieces),
    }


def render(doc: dict[str, Any]) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, required=True, help="output JSON file")
    ap.add_argument("--pieces-json", type=Path, help="use a JSON piece list instead of music21")
    ap.add_argument(
        "--check", action="store_true", help="compare with --out instead of writing; 1 on drift"
    )
    args = ap.parse_args(argv)
    if args.pieces_json is not None:
        pieces, info = load_json_pieces(args.pieces_json)
        command = f"python {SCRIPT} --pieces-json {args.pieces_json.name} --out <file>"
    else:
        pieces, info = load_music21_pieces()
        command = COMMAND
    text = render(build(pieces, info, command))
    if args.check:
        old = args.out.read_text(encoding="utf-8") if args.out.is_file() else ""
        if old != text:
            print(f"drift: {args.out} differs from the recomputed statistics", file=sys.stderr)
            return 1
        print(f"ok: {args.out} reproduced")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out} ({info['included']} pieces)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
