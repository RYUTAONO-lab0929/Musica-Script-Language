"""#217: `musica schema -o -` / `musica export -o -` write to stdout (text formats) or are
rejected with exit 2 (binary formats), never creating a file named `-`; and the custom IR
validator and migration messages name the location and the rule, never the caller's value."""

from __future__ import annotations

import copy
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from musicascript.api import Settings, create_app
from musicascript.cli import main
from musicascript.lang.compiler import compile_source

SRC = """piece "dash" {
  instrument inst = synth.sine()
  bus hall = fx.reverb(size: 0.3, mix: 0.2)
  part melody on inst -> hall { at 0s: seq [C4:1b, E4:1b, G4:2b] }
}
"""


@pytest.fixture
def msc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)  # a file named `-` would land here
    path = tmp_path / "piece.msc"
    path.write_text(SRC, encoding="utf-8")
    return path


def _no_dash_file(root: Path) -> None:
    assert not [p for p in root.rglob("-")], "a file named '-' was created"


# ---------------------------------------------------------------- schema -o -
def test_schema_dash_writes_json_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["schema", "-o", "-"]) == 0
    out = capsys.readouterr().out
    schema = json.loads(out)  # stdout is that one JSON document
    assert schema["title"] == "MusicIR" and "$defs" in schema
    _no_dash_file(tmp_path)
    assert main(["schema"]) == 0
    assert capsys.readouterr().out == out  # same as the default


# ---------------------------------------------------------------- export -o -
@pytest.mark.parametrize(("fmt", "root"), [("musicxml", "score-partwise"), ("mei", "mei")])
def test_export_dash_writes_xml_to_stdout(
    msc: Path, fmt: str, root: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["export", str(msc), "--format", fmt, "-o", "-"]) == 0
    cap = capsys.readouterr()
    doc = ET.fromstring(cap.out.encode("utf-8"))  # stdout is only the XML document
    assert doc.tag.rsplit("}", 1)[-1] == root
    assert f"{fmt}: written -> stdout" in cap.err
    _no_dash_file(msc.parent)
    assert sorted(p.name for p in msc.parent.iterdir()) == ["piece.msc"]


def test_export_dash_writes_the_report_json_to_stdout(
    msc: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["export", str(msc), "--format", "report", "-o", "-"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["source"]["name"] == "piece.msc"
    assert [e["format"] for e in report["exports"]] == ["report"]
    _no_dash_file(msc.parent)


def test_export_dash_reads_an_ir_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    ir, _ = compile_source(SRC)
    (tmp_path / "piece.ir.json").write_text(ir.to_json(), encoding="utf-8")
    assert main(["export", "piece.ir.json", "--format", "musicxml", "-o", "-"]) == 0
    ET.fromstring(capsys.readouterr().out.encode("utf-8"))
    _no_dash_file(tmp_path)


@pytest.mark.parametrize(
    "formats",
    [
        None,  # the default: every format, including MIDI and PDF
        "midi",
        "pdf",
        "musicxml,midi",
        "musicxml,mei",  # two documents cannot share stdout
    ],
)
def test_export_dash_rejects_binary_and_multiple_formats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    formats: str | None,
) -> None:
    monkeypatch.chdir(tmp_path)
    # the input does not exist: the check runs before any work, so it is never read
    argv = ["export", "missing.msc", "-o", "-"]
    if formats is not None:
        argv += ["--format", formats]
    assert main(argv) == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "'-o -'" in cap.err and "exactly one text format" in cap.err
    if formats in (None, "midi", "pdf", "musicxml,midi"):
        assert "binary" in cap.err
    assert list(tmp_path.iterdir()) == []


def test_export_dash_with_no_document_is_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # an electronic piece has no notes, so MusicXML is skipped: stdout stays empty
    monkeypatch.chdir(tmp_path)
    (tmp_path / "e.msc").write_text(
        'piece "e" { instrument i = synth.sine() part p on i { at 0s: tone 1s at 440hz } }',
        encoding="utf-8",
    )
    assert main(["export", "e.msc", "--format", "musicxml", "-o", "-"]) == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "musicxml: skipped" in cap.err and "no musicxml document" in cap.err
    assert sorted(p.name for p in tmp_path.iterdir()) == ["e.msc"]


def test_export_to_a_directory_is_unchanged(msc: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = msc.parent / "out"
    assert main(["export", str(msc), "--format", "musicxml,midi", "-o", str(out)]) == 0
    results = json.loads(capsys.readouterr().out)
    assert [r["format"] for r in results] == ["musicxml", "midi"]
    assert sorted(p.name for p in out.iterdir()) == ["piece.mid", "piece.musicxml"]


# ---------------------------------------------------------------- validator wording
# A secret-looking value that is still a valid NAME id (so it passes the id pattern and
# reaches the custom validators), and one for fields that take any string.
SECRET = "sk_live_51SECRETtoken9"
SECRET_ANY = "sk-live-SECRETtoken/../Users/me"
FRAGMENT = "SECRETtoken"


def _ir() -> dict[str, Any]:
    ir, _ = compile_source(SRC)
    data: dict[str, Any] = ir.model_dump(mode="json")
    return data


def _ring8(d: dict[str, Any], channels: int = 8) -> None:
    d["channels"] = channels
    d["speakers"] = {"name": SECRET_ANY, "speakers": [{"azimuth": k * 45.0} for k in range(8)]}


def _case_dup_tracks(d: dict[str, Any]) -> None:
    d["tracks"][0]["id"] = SECRET
    t = copy.deepcopy(d["tracks"][0])
    t["id"] = SECRET.upper()
    d["tracks"].append(t)


def _dup_effects(d: dict[str, Any]) -> None:
    fx = d["buses"][0]["effects"]
    fx[0]["id"] = f"{SECRET}.0"
    fx.append(copy.deepcopy(fx[0]))


def _form(d: dict[str, Any], spans: list[tuple[float, float]]) -> None:
    d["form"] = [{"name": SECRET_ANY, "start": a, "end": b} for a, b in spans]


def _overlap(d: dict[str, Any]) -> None:
    _form(d, [(0, 1), (0.5, 1)])


def _bad_section(d: dict[str, Any]) -> None:
    _form(d, [(1, 0.5)])


def _track_control(d: dict[str, Any]) -> None:
    d["tracks"][0]["controls"] = [{"target": SECRET_ANY, "points": [[0, 0]], "device": SECRET}]


def _dup_controls(d: dict[str, Any]) -> None:
    d["tracks"][0]["controls"] = [{"target": SECRET_ANY, "points": [[0, 0]]}] * 2


def _bus_control(d: dict[str, Any]) -> None:
    d["buses"][0]["controls"] = [{"target": SECRET_ANY, "points": [[0, 0]], "device": SECRET}]


def _same_direction(d: dict[str, Any]) -> None:
    _ring8(d)
    d["speakers"]["speakers"][1]["azimuth"] = 0.0


def _v010_bus_controls(d: dict[str, Any]) -> None:
    d["schema_version"] = "0.1.0"
    d["buses"][0]["id"] = SECRET_ANY
    d["buses"][0]["controls"] = []


def _long_version(d: dict[str, Any]) -> None:
    d["schema_version"] = "0.5." + "7" * 40


CASES: list[tuple[str, Any, str]] = [
    ("reserved track id", lambda d: d["tracks"][0].update(id="lPt7"), "reserved file name"),
    ("case-only duplicate", _case_dup_tracks, "differ only in case"),
    ("duplicate bus", lambda d: d["buses"].append(copy.deepcopy(d["buses"][0])), "duplicate"),
    ("duplicate effect", _dup_effects, "duplicate effect id"),
    ("unknown instrument", lambda d: d["tracks"][0].update(instrument=SECRET), "unknown instr"),
    ("unknown bus", lambda d: d["tracks"][0].update(bus=SECRET), "unknown bus"),
    (
        "dotted instrument",
        lambda d: d["instruments"].append({"id": f"{SECRET}.1", "kind": "synth.sine"}),
        "must be a NAME",
    ),
    ("track control device", _track_control, "controls[0].device must be null"),
    ("duplicate controls", _dup_controls, "duplicate control targets"),
    ("bus control device", _bus_control, "must name one of the bus's effects"),
    ("section end", _bad_section, "end must be after start"),
    ("form overlap", _overlap, "starts before section"),
    ("speaker direction", _same_direction, "share a direction"),
    ("speaker count", lambda d: _ring8(d, channels=2), "number of speakers must equal"),
    ("migration bus controls", _v010_bus_controls, "has no Bus.controls (buses[0])"),
    ("migration version", _long_version, "longer than 9 digits"),
]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    settings = Settings(
        jobs_dir=tmp_path / "home" / "api" / "jobs",
        allowed_hosts=("testserver",),
        min_free_bytes=0,
    )
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.mark.parametrize(("name", "change", "rule"), CASES, ids=[c[0] for c in CASES])
def test_api_422_names_the_rule_not_the_value(
    client: Any, name: str, change: Any, rule: str
) -> None:
    data = _ir()
    change(data)
    r = client.post("/render", json={"ir": data})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert rule in detail, detail  # the custom validator ran and still says what is wrong
    for leaked in (FRAGMENT, "sk_live", "sk-live", "/Users", "lPt7", "7777777"):
        assert leaked not in detail, detail
