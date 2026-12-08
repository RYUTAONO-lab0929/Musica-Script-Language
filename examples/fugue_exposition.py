"""Generate a four-voice fugal exposition (plus a short episode) as Music IR JSON.

    uv run python examples/fugue_exposition.py -o out/fugue_exposition.ir.json
    uv run musica validate out/fugue_exposition.ir.json --ruleset common_practice.chorale
    uv run musica render out/fugue_exposition.ir.json -o out/fugue_exposition.wav

The subject below is a test subject written for this example (not a quotation). It opens with
the dominant, so `answer(kind="auto")` produces a tonal answer. See musicascript.theory.fugue.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from musicascript.theory.fugue import exposition, make_line

SUBJECT = make_line(
    [
        ("G4", 1),
        ("C5", 1),
        ("B4", 0.5),
        ("A4", 0.5),
        ("B4", 1),
        ("C5", 0.5),
        ("D5", 0.5),
        ("E5", 1),
        ("D5", 1),
        ("C5", 1),
    ]
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--out", required=True, help="where to write the Music IR JSON")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    result = exposition(
        SUBJECT,
        "C major",
        episode_repeats=3,
        seed=a.seed,
        title="fugal exposition in C major (generated)",
    )
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(result.ir.to_json(), encoding="utf-8")
    print(json.dumps(result.summary(), indent=2, ensure_ascii=False))
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
