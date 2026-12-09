"""MEI export against the official MEI 5.0 RelaxNG schema (#107, item 1).

The schema is vendored, unmodified, in `third_party/mei-5.0/` (source, SHA-256 and ECL-2.0
licence in its README). `MUSICASCRIPT_MEI_RNG` points the tests at another local copy.

The validator is `xmllint` (libxml2): no Python dependency is added (lxml is not one). Without
`xmllint` the tests are skipped, unless `MUSICASCRIPT_REQUIRE_MEI_VALIDATION=1` (set in CI),
which turns the missing tool into a failure so that a green CI run means the schema check ran.

All documents go to one `xmllint` call: compiling the 1.4 MB schema takes about 0.5 s, the
documents themselves are quick.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from musicascript.export.mei import export_mei
from musicascript.ir import load_ir
from musicascript.ir.models import MusicIR, NoteEvent
from musicascript.lang.compiler import compile_source

ROOT = Path(__file__).resolve().parents[1]
VENDORED_RNG = ROOT / "third_party" / "mei-5.0" / "mei-all.rng"
VENDORED_SHA256 = "9497f41345a36e846370c9697be44d405a6587130669672e99909c9578bd3b70"
RNG_ENV = "MUSICASCRIPT_MEI_RNG"
REQUIRE_ENV = "MUSICASCRIPT_REQUIRE_MEI_VALIDATION"


def _required() -> bool:
    return os.environ.get(REQUIRE_ENV) == "1"


def _skip_or_fail(reason: str) -> None:
    if _required():
        pytest.fail(f"{reason} ({REQUIRE_ENV}=1)")
    pytest.skip(reason)


def _schema() -> Path:
    override = os.environ.get(RNG_ENV)
    if override:
        p = Path(override)
        if not p.is_file():
            _skip_or_fail(f"{RNG_ENV} does not name a file")
        return p
    return VENDORED_RNG


def _xmllint() -> str:
    exe = shutil.which("xmllint")
    if exe is None:
        _skip_or_fail("xmllint (libxml2) is not installed")
    assert exe is not None
    return exe


# ---------------------------------------------------------------- inputs
def _src(body: str, *, meter: str = "4/4", tempo: str = "60", length: str = "8s") -> str:
    return (
        f'piece "Edge" {{\n tempo {tempo}\n meter {meter}\n tuning edo(12, a4: 440hz)\n'
        f" length {length}\n instrument p = synth.pluck(decay: 1s)\n{body}}}\n"
    )


# targeted constructs; each must export (status "written") and validate
_EDGE_SOURCES: dict[str, str] = {
    "double_accidentals": _src(
        " part a on p { at 0b: seq [Cx4:1b, Dbb4:1b, F#4:1b, Bb3:1b, Ebb5:2b, Gx2:2b] }\n"
    ),
    # ties across the barline and within a bar, dots, a tied continuation with accid.ges
    "ties_and_dots": _src(
        " part a on p { at 1b: seq [F#4:4b, G4:1.5b, A4:0.5b, Bb4:3b, C5:0.75b, D5:0.25b] }\n",
        length="12s",
    ),
    # rests inside a bar, then whole empty bars (mRest)
    "rests_and_measure_rests": _src(
        " part a on p { at 1b: seq [C4:1b, rest:1b, E4:0.5b] \n at 13b: seq [G4:1b] }\n",
        length="16s",
    ),
    "chords": _src(" part a on p { at 0b: seq [chord [C4, E4, G4]:2b, chord [D4, F#4]:1.5b] }\n"),
    # overlapping notes in one part: several layers
    "layers": _src(
        " part a on p {\n  at 0b: seq [C5:3b]\n  at 1b: seq [E4:1b, F4:1b, G4:2b]\n }\n"
    ),
    # several staves, low part gets the bass clef
    "multiple_staves": _src(
        " part hi on p { at 0b: seq [E5:2b, D5:2b, C5:4b] }\n"
        " part mid on p { at 0b: seq [G4:4b, F4:4b] }\n"
        " part lo on p { at 0b: seq [C3:4b, G2:4b] }\n",
        length="10s",
    ),
    # off-grid triplets and quintuplets: quantised to the 32nd grid (tuplets are not notated)
    "tuplets_quantised": _src(
        " part a on p { at 0b: seq [C4:0.3333333b, D4:0.3333333b, E4:0.3333334b, rest:1b,"
        " G4:0.2b, A4:0.2b, B4:0.2b, C5:0.2b, D5:0.2b] }\n"
    ),
    # a ramp: start mark, accel. text and later marks with tstamp inside a bar
    "tempo_ramp": _src(
        " part a on p { at 0b: seq [C4:1b, D4:1b, E4:1b, F4:1b, G4:1b, A4:1b, B4:1b, C5:1b,"
        " D5:2b, E5:1.5b] }\n",
        tempo="60 -> 132 over 8b",
        length="20s",
    ),
    "compound_meter": _src(" part a on p { at 0.5b: seq [C4:1.5b, D4:3b, E4:1b] }\n", meter="6/8"),
}

_C0 = 440.0 * 2 ** (-57 / 12)  # lowest writable note (score.OCTAVE_RANGE)
_B9 = 440.0 * 2 ** (62 / 12)  # highest writable note


def _extreme_octaves() -> MusicIR:
    ir, _ = compile_source(_src(" part a on p { at 0b: seq [C4:1b] }\n"))
    t = ir.tracks[0].model_copy(
        update={
            "events": [
                NoteEvent(start=0.0, dur=1.0, freq=_C0),
                NoteEvent(start=1.0, dur=1.0, freq=_B9),
            ]
        }
    )
    return ir.model_copy(update={"tracks": [t]})


def _xml_invalid_text() -> MusicIR:
    ir, _ = compile_source(_src(" part a on p { at 0b: seq [C4:1b, E4:1b] }\n"))
    d = json.loads(ir.to_json())
    d["title"] = 'T\u0001￾\udc80\n# & <x> "q"'
    return load_ir(json.dumps(d))


def _compiled(src: str) -> Callable[[], MusicIR]:
    return lambda: compile_source(src)[0]


def _ir_file(path: Path) -> Callable[[], MusicIR]:
    return lambda: load_ir(path.read_text(encoding="utf-8"))


DEMO_IRS = sorted(ROOT.glob("demos/*/ir.json"))
FIXTURE_IRS = sorted((ROOT / "tests" / "fixtures" / "ir").glob("*.json"))

CASES: dict[str, Callable[[], MusicIR]] = {
    **{f"demo:{p.parent.name}": _ir_file(p) for p in DEMO_IRS},
    **{f"fixture:{p.stem}": _ir_file(p) for p in FIXTURE_IRS},
    **{f"edge:{k}": _compiled(v) for k, v in _EDGE_SOURCES.items()},
    "edge:extreme_octaves": _extreme_octaves,
    "edge:xml_invalid_text": _xml_invalid_text,
}
# MEI is skipped for these, by design: no notes, or notes off the 12-semitone grid (the MEI
# writer does not round microtonal pitches; MusicXML keeps them). Checked below, so a piece
# that starts exporting MEI joins the validated set instead of silently dropping out.
_NOT_WRITTEN = ("no note events", "off the 12-semitone grid")


@pytest.fixture(scope="module")
def mei_docs() -> dict[str, bytes | None]:
    docs: dict[str, bytes | None] = {}
    for name, make in CASES.items():
        data, res = export_mei(make())
        if data is None:
            assert res.status == "skipped" and any(r in (res.reason or "") for r in _NOT_WRITTEN), (
                name,
                res.status,
                res.reason,
            )
        docs[name] = data
    return docs


@pytest.fixture(scope="module")
def validation(
    mei_docs: dict[str, bytes | None], tmp_path_factory: pytest.TempPathFactory
) -> dict[str, tuple[bool, str]]:
    """name -> (valid, xmllint messages) for every written document, from one xmllint run."""
    exe, rng = _xmllint(), _schema()
    out = tmp_path_factory.mktemp("mei")
    files: dict[str, Path] = {}
    for i, (name, data) in enumerate(mei_docs.items()):
        if data is not None:
            files[name] = out / f"case{i:03d}.mei"
            files[name].write_bytes(data)
    run = subprocess.run(
        [exe, "--noout", "--relaxng", str(rng), *map(str, files.values())],
        capture_output=True,
        text=True,
        timeout=300,
    )
    # xmllint: 0 = all valid, 3 = some document invalid; anything else (5 = the schema did not
    # compile, ...) is a broken setup, not a verdict on the documents
    assert run.returncode in (0, 3), run.stderr[:4000]
    lines = run.stderr.splitlines()
    result: dict[str, tuple[bool, str]] = {}
    for name, f in files.items():
        mine = [ln for ln in lines if ln.startswith(str(f))]
        ok = f"{f} validates" in mine
        result[name] = (ok, "\n".join(mine)[:4000] or run.stderr[:4000])
    return result


def test_vendored_schema_is_the_recorded_mei_5_0_release() -> None:
    digest = hashlib.sha256(VENDORED_RNG.read_bytes()).hexdigest()
    assert digest == VENDORED_SHA256
    readme = (VENDORED_RNG.parent / "README.md").read_text(encoding="utf-8")
    assert VENDORED_SHA256 in readme and "ECL-2.0" in readme
    assert (VENDORED_RNG.parent / "LICENSE-ECL-2.0.txt").is_file()
    assert (VENDORED_RNG.parent / "NOTICE").is_file()


def test_validation_covers_demos_and_edge_cases(mei_docs: dict[str, bytes | None]) -> None:
    written = {n for n, d in mei_docs.items() if d is not None}
    assert {n for n in CASES if n.startswith("edge:")} <= written
    assert sum(n.startswith("demo:") for n in written) >= 5
    assert DEMO_IRS, "no demo IR found"
    # every construct the writer emits occurs in at least one validated document
    allbytes = b"".join(mei_docs[n] or b"" for n in written)
    for construct in (
        b"<mRest",
        b"<rest ",
        b"<chord ",
        b'dots="1"',
        b'tie="i"',
        b'tie="m"',
        b'tie="t"',
        b"accid.ges=",
        b'accid="x"',
        b'accid="ff"',
        b'accid="s"',
        b'accid="f"',
        b'<layer n="2"',
        b'<staffDef n="3"',
        b'clef.shape="F"',
        b"accel.</tempo>",
        b'oct="0"',
        b'oct="9"',
        b"<notesStmt>",
    ):
        assert construct in allbytes, construct


@pytest.mark.parametrize("name", list(CASES))
def test_mei_export_validates_against_mei_5_0_relaxng(
    name: str, mei_docs: dict[str, bytes | None], validation: dict[str, tuple[bool, str]]
) -> None:
    if mei_docs[name] is None:
        pytest.skip("MEI is not written for this piece (checked in the fixture)")
    ok, messages = validation[name]
    assert ok, messages


def test_the_validator_rejects_an_invalid_document(
    mei_docs: dict[str, bytes | None], tmp_path: Path
) -> None:
    """The check is live: the pre-#107 head (annot directly in pubStmt) is rejected."""
    exe, rng = _xmllint(), _schema()
    data = mei_docs["edge:chords"]
    assert data is not None
    bad = data.replace(b"<pubStmt />", b"<pubStmt><annot>x</annot></pubStmt>", 1)
    assert bad != data
    f = tmp_path / "bad.mei"
    f.write_bytes(bad)
    run = subprocess.run(
        [exe, "--noout", "--relaxng", str(rng), str(f)], capture_output=True, text=True, timeout=120
    )
    assert run.returncode != 0 and "fails to validate" in run.stderr, run.stderr
