"""Demonstration works (issue #32): every demo compiles to its committed IR, passes its checks,
and its committed / re-rendered measurements satisfy the claims in its README.

The full 48 kHz re-render (compared with the committed analysis.json) is `local_only`; CI
renders every demo at 22.05 kHz instead (all six take a few seconds) and checks the same
claims on that audio.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("demos_build", ROOT / "demos" / "build.py")
assert _spec is not None and _spec.loader is not None
build = importlib.util.module_from_spec(_spec)
sys.modules["demos_build"] = build
_spec.loader.exec_module(build)

DEMOS = build.load_demos()
IDS = [d.id for d in DEMOS]


def _json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def test_demo_directories_are_complete() -> None:
    assert [d.number for d in DEMOS] == list(range(1, len(DEMOS) + 1))
    assert len(DEMOS) >= 6
    for d in DEMOS:
        for name in ("README.md", "ir.json", "validation.json", "analysis.json", d.source):
            assert (d.path / name).is_file(), f"{d.id}: missing {name}"
        assert not list(d.path.glob("*.wav")), f"{d.id}: WAV files must not be committed"
        readme = (d.path / "README.md").read_text(encoding="utf-8")
        assert build.MEASURED_BEGIN in readme and build.MEASURED_END in readme
        assert (d.path / "ir.json").stat().st_size < 500_000


def _same(a: Any, b: Any, path: str = "") -> None:
    """Structural equality; floats may differ in the last bits across platforms' libm (the
    tempo-ramp times of demo 06 do between macOS and Linux), so they compare at 1e-9 relative."""
    if isinstance(a, float) or isinstance(b, float):
        assert isinstance(a, int | float) and isinstance(b, int | float), path
        assert a == pytest.approx(b, rel=1e-9, abs=1e-12), path
    elif isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), path
        for k in a:
            _same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _same(x, y, f"{path}[{i}]")
    else:
        assert a == b, path


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_source_compiles_to_committed_ir(demo: Any) -> None:
    ir = build.build_ir(demo)
    _same(json.loads(ir.to_json()), _json(demo.path / "ir.json"))
    assert build.warnings_of(demo) == []


@pytest.mark.parametrize("demo", [d for d in DEMOS if d.sketch], ids=lambda d: d.id)
def test_sketch_reproduces_source(demo: Any) -> None:
    assert build.sketch_output(demo) == demo.source_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_validation_passes_and_is_committed(demo: Any) -> None:
    ir = build.build_ir(demo)
    rep = build.validation(demo, ir)
    assert rep["passed"], rep
    for report in rep["rulesets"].values():
        assert report["counts"]["hard"] == 0
    assert build.dump(rep) == (demo.path / "validation.json").read_text(encoding="utf-8")


def test_declared_checks() -> None:
    by_num = {d.number: d for d in DEMOS}
    assert by_num[1].isorhythm_tracks == ("tenor",)
    assert "common_practice.chorale" in by_num[2].rulesets
    assert "common_practice.chorale" in by_num[3].rulesets
    assert "serial.twelve_tone" in by_num[5].rulesets
    iso = _json(by_num[1].path / "validation.json")["isorhythm"]["tenor"]
    assert iso["isorhythmic"] and iso["talea_period"] == 5 and iso["color_period"] == 10
    assert iso["talea_factors"] == ["1"] * 5 + ["1/2"] * 5
    chorale = _json(by_num[2].path / "validation.json")["rulesets"]["common_practice.chorale"]
    assert chorale["counts"]["soft"] == 0
    serial = _json(by_num[5].path / "validation.json")["rulesets"]["serial.twelve_tone"]
    assert serial["violations"] == []
    space = build.build_ir(by_num[6])
    assert space.channels == 8 and space.speakers is not None
    assert space.speakers.name == "ring8"


# Well-known published rows (pitch classes, C = 0); demo 05's row must be none of their 48
# forms. A demo row must be our own (issue #32); an earlier draft matched Webern's Op.24.
KNOWN_ROWS = {
    "Webern Op.21": [9, 6, 7, 8, 4, 5, 11, 10, 2, 1, 0, 3],
    "Webern Op.24": [11, 10, 2, 3, 7, 6, 8, 4, 5, 0, 1, 9],
    "Webern Op.27": [3, 11, 10, 2, 1, 0, 6, 4, 7, 5, 9, 8],
    "Webern Op.28": [10, 9, 0, 11, 3, 4, 1, 2, 6, 5, 8, 7],
    "Schoenberg Op.25": [4, 5, 7, 1, 6, 3, 8, 2, 11, 0, 9, 10],
    "Schoenberg Op.31": [10, 4, 6, 3, 5, 9, 2, 1, 7, 8, 11, 0],
    "Schoenberg Op.33a": [10, 5, 0, 11, 9, 6, 1, 3, 7, 8, 2, 4],
    "Berg Violin Concerto": [7, 10, 2, 6, 9, 0, 4, 8, 11, 1, 3, 5],
    "Berg Lyric Suite": [5, 4, 0, 9, 7, 2, 8, 1, 3, 6, 10, 11],
}
SERIAL_STATEMENTS = {
    "violin_part": ["P0", "R5", "I7", "RI0"],
    "clarinet_part": ["I3", "P8", "R3"],
    "cello_part": ["I5", "R0", "P5", "RI10"],
    "piano_part": ["RI5", "P2", "R11", "I0"],
}


def test_serial_row_is_original_and_statements_match_readme() -> None:
    from musicascript.theory.posttonal import pitch_classes
    from musicascript.theory.serial import identify_row_form, row_forms

    demo = next(d for d in DEMOS if d.number == 5)
    ir = build.build_ir(demo)
    row = [int(x) for x in ir.meta["row"]]
    forms = {tuple(f) for f in row_forms(row).values()}
    for name, known in KNOWN_ROWS.items():
        assert tuple(known) not in forms, f"demo 05 row is a form of {name}"
    readme = (demo.path / "README.md").read_text(encoding="utf-8")
    for track, labels in SERIAL_STATEMENTS.items():
        pcs = pitch_classes(ir, track)
        assert len(pcs) == 12 * len(labels)
        found = [identify_row_form(pcs[i : i + 12], row) for i in range(0, len(pcs), 12)]
        assert found == [[lab] for lab in labels], track
        part = track.removesuffix("_part")
        line = next(ln for ln in readme.splitlines() if ln.startswith(f"| {part} |"))
        assert [c.split(" ")[0] for c in line.split("|")[2].strip().split(", ")] == labels


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_committed_analysis_meets_claims(demo: Any) -> None:
    a = _json(demo.path / "analysis.json")
    assert a["sample_rate"] == 48000
    assert build.check_claims(demo, build.build_ir(demo), a) == []
    readme = (demo.path / "README.md").read_text(encoding="utf-8")
    assert build.measured_block(a) in readme, "README numbers differ from analysis.json"


def test_index_lists_every_demo() -> None:
    text = (ROOT / "demos" / "README.md").read_text(encoding="utf-8")
    assert build.index_block(DEMOS) in text


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_low_rate_render_meets_claims(demo: Any, tmp_path: Path) -> None:
    ir = build.build_ir(demo)
    a = build.measure(ir, tmp_path, sr=22050, min_free=300 * 2**20)
    assert not list(tmp_path.glob("*.wav"))
    assert build.check_claims(demo, ir, a) == []


def test_render_refuses_a_wav_dir_inside_the_repository() -> None:
    target = ROOT / "demos" / "wav-should-not-exist"
    with pytest.raises(RuntimeError, match="inside the repository"):
        build.measure(build.build_ir(DEMOS[0]), target, sr=22050)
    assert not target.exists()


@pytest.mark.local_only
@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_full_render_matches_committed_analysis(demo: Any, tmp_path: Path) -> None:
    ir = build.build_ir(demo)
    new = build.headline(build.measure(ir, tmp_path, sr=48000))
    old = build.headline(_json(demo.path / "analysis.json"))
    assert new["duration_s"] == pytest.approx(old["duration_s"], abs=1e-6)
    assert new["channels"] == old["channels"]
    for k in ("peak_dbfs", "true_peak_dbfs", "integrated_lufs"):
        assert new[k] == pytest.approx(old[k], abs=0.05), k
    assert new["onset_count"] == old["onset_count"]
