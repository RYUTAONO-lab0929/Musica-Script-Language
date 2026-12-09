"""#187: IR ids can never put a file outside the job / stems directory.

A track id is the file name of its stem (`<stems_dir>/<id>.wav`). The IR schema restricts
track, instrument and bus ids to the grammar's NAME shape (64 characters at most) and bus
effect ids to `<NAME>.<index>`; `export()` checks every stem name again before it writes
anything. Each way in is covered: the model, `export()`, `POST /render {ir}` and the CLI.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from musicascript.api import Settings, create_app
from musicascript.cli import main
from musicascript.ir import load_ir, music_ir_schema
from musicascript.ir.models import NAME_ID_PATTERN, MusicIR
from musicascript.lang.compiler import MAX_NAME_LEN, check_source, compile_source
from musicascript.runtime.standalone.renderer import (
    RenderError,
    RenderResult,
    export,
    stem_paths,
)

SRC = """piece "ids" {
  instrument inst = synth.sine()
  bus hall = fx.reverb(size: 0.3, mix: 0.2)
  part melody on inst -> hall { at 0s: tone 0.2s at 440hz }
}
"""

# Every one of these must be rejected wherever an id is accepted.
UNSAFE = [
    "../x",
    "../../x",
    "/abs/x",
    "a/b",
    "a\\b",
    ".",
    "..",
    "",
    "C:x",
    "x\n",
    "x y",
    "1x",
    "x.0",  # an effect id shape is not a track / instrument / bus id
    "é",
    "x" * (MAX_NAME_LEN + 1),
]


def _ir() -> dict[str, Any]:
    ir, _ = compile_source(SRC)
    data: dict[str, Any] = ir.model_dump(mode="json")
    return data


def _with_track_id(track_id: str) -> dict[str, Any]:
    data = _ir()
    data["tracks"][0]["id"] = track_id
    return data


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file() or p.is_symlink()}


# ---------------------------------------------------------------- model and schema
def test_compiled_ids_are_valid() -> None:
    data = _ir()
    assert [t["id"] for t in data["tracks"]] == ["melody"]
    assert [b["effects"][0]["id"] for b in data["buses"]] == ["hall.0"]
    MusicIR.model_validate(data)


@pytest.mark.parametrize("bad", UNSAFE, ids=repr)
def test_model_rejects_unsafe_track_id(bad: str) -> None:
    with pytest.raises(ValidationError):
        MusicIR.model_validate(_with_track_id(bad))
    with pytest.raises(ValueError):
        load_ir(json.dumps(_with_track_id(bad)))


@pytest.mark.parametrize("bad", UNSAFE, ids=repr)
def test_model_rejects_unsafe_instrument_and_bus_ids(bad: str) -> None:
    inst = _ir()
    inst["instruments"][0]["id"] = bad
    inst["tracks"][0]["instrument"] = bad
    with pytest.raises(ValidationError):
        MusicIR.model_validate(inst)
    bus = _ir()
    bus["buses"][0]["id"] = bad
    bus["tracks"][0]["bus"] = bad
    with pytest.raises(ValidationError):
        MusicIR.model_validate(bus)


@pytest.mark.parametrize("bad", ["../0", "hall.x", "hall.0.0", ".0", "hall/0", "hall.", ""])
def test_model_rejects_unsafe_effect_id(bad: str) -> None:
    data = _ir()
    data["buses"][0]["effects"][0]["id"] = bad
    with pytest.raises(ValidationError):
        MusicIR.model_validate(data)


@pytest.mark.parametrize("good", ["x", "_", "X_9", "a" * MAX_NAME_LEN])
def test_model_accepts_name_shaped_ids(good: str) -> None:
    data = _with_track_id(good)
    data["instruments"][0]["id"] = good
    data["tracks"][0]["instrument"] = good
    MusicIR.model_validate(data)


def test_model_rejects_duplicate_ids() -> None:
    data = _ir()
    data["tracks"].append(copy.deepcopy(data["tracks"][0]))
    with pytest.raises(ValidationError, match="duplicate track id"):
        MusicIR.model_validate(data)
    data = _ir()
    data["instruments"].append(copy.deepcopy(data["instruments"][0]))
    with pytest.raises(ValidationError, match="duplicate instrument id"):
        MusicIR.model_validate(data)
    data = _ir()
    data["buses"].append(copy.deepcopy(data["buses"][0]))
    with pytest.raises(ValidationError, match="duplicate bus id"):
        MusicIR.model_validate(data)
    data = _ir()
    data["buses"][0]["effects"].append(copy.deepcopy(data["buses"][0]["effects"][0]))
    with pytest.raises(ValidationError, match="duplicate effect ids"):
        MusicIR.model_validate(data)


def test_model_rejects_dotted_instrument_id() -> None:
    data = _ir()
    data["instruments"].append({"id": "inst.0", "kind": "synth.sine", "params": {}})
    with pytest.raises(ValidationError, match="must be a NAME"):
        MusicIR.model_validate(data)


def test_schema_carries_the_id_patterns() -> None:
    defs = music_ir_schema()["$defs"]
    assert defs["Track"]["properties"]["id"]["pattern"] == NAME_ID_PATTERN
    assert defs["Track"]["properties"]["instrument"]["pattern"] == NAME_ID_PATTERN
    assert defs["Bus"]["properties"]["id"]["pattern"] == NAME_ID_PATTERN
    assert "pattern" in defs["DeviceDef"]["properties"]["id"]


@pytest.mark.parametrize("kind", ["instrument", "bus"])
def test_long_instrument_and_bus_names_are_ms209(kind: str) -> None:
    name = "n" * (MAX_NAME_LEN + 1)
    decl = (
        f"instrument {name} = synth.sine()"
        if kind == "instrument"
        else f"bus {name} = fx.reverb(size: 0.3)"
    )
    route = f"on {name}" if kind == "instrument" else f"on i -> {name}"
    src = f'piece "x" {{ instrument i = synth.sine() {decl} part p {route} {{ at 0s: tone 1s }} }}'
    codes = [d.code for d in check_source(src)]
    assert "MS209" in codes, codes
    assert not {"MS202", "MS203"} & set(codes), codes  # the declaration exists


# ---------------------------------------------------------------- export()
def _result(*names: str) -> RenderResult:
    x = np.zeros((64, 2))
    return RenderResult(8000, x, {n: x for n in names})


@pytest.mark.parametrize("bad", UNSAFE, ids=repr)
def test_export_rejects_unsafe_stem_names_before_writing(tmp_path: Path, bad: str) -> None:
    # `RenderResult` is a plain dataclass, so export() must not trust its stem names.
    if bad == "/abs/x":
        bad = str(tmp_path / "abs" / "x")
    job = tmp_path / "jobs" / "j1"
    job.mkdir(parents=True)
    with pytest.raises(RenderError):
        export(_result("ok", bad), job / "mix.wav", job / "stems")
    assert _files(tmp_path) == set()  # not even the mix or the valid stem


@pytest.mark.parametrize(("a", "b"), [("Bass", "bass"), ("abc", "ABC")])
def test_export_rejects_case_duplicate_stems(tmp_path: Path, a: str, b: str) -> None:
    with pytest.raises(RenderError, match="same file"):
        export(_result(a, b), tmp_path / "mix.wav", tmp_path / "stems")
    assert _files(tmp_path) == set()


def test_stem_paths_rejects_duplicate_names(tmp_path: Path) -> None:
    # a dict cannot hold a name twice, but another runtime could report one twice
    with pytest.raises(RenderError, match="same file"):
        stem_paths(["x", "x"], tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_export_does_not_follow_a_symlinked_stem(tmp_path: Path) -> None:
    victim = tmp_path / "victim.wav"
    victim.write_bytes(b"keep")
    stems = tmp_path / "job" / "stems"
    stems.mkdir(parents=True)
    (stems / "melody.wav").symlink_to(victim)
    with pytest.raises(RenderError):
        export(_result("melody"), tmp_path / "job" / "mix.wav", stems)
    assert victim.read_bytes() == b"keep"
    assert not (tmp_path / "job" / "mix.wav").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_export_refuses_a_symlinked_mix(tmp_path: Path) -> None:
    victim = tmp_path / "victim.wav"
    victim.write_bytes(b"keep")
    (tmp_path / "mix.wav").symlink_to(victim)
    with pytest.raises(RenderError, match="symbolic link"):
        export(_result(), tmp_path / "mix.wav")
    assert victim.read_bytes() == b"keep"


def test_export_writes_valid_stems_atomically(tmp_path: Path) -> None:
    stems = tmp_path / "stems"
    written = export(_result("melody", "Bass_2"), tmp_path / "mix.wav", stems)
    assert written == [tmp_path / "mix.wav", stems / "melody.wav", stems / "Bass_2.wav"]
    assert _files(tmp_path) == set(written)  # no temporary file is left behind


# ---------------------------------------------------------------- API and CLI
@pytest.mark.parametrize("bad", ["../x", "../../x", "/abs/x", "a/b", "a\\b", ".", "..", ""])
def test_api_render_rejects_unsafe_track_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    if bad == "/abs/x":
        bad = str(tmp_path / "abs" / "x")
    settings = Settings(
        jobs_dir=tmp_path / "home" / "api" / "jobs",
        allowed_hosts=("testserver",),
        min_free_bytes=0,
    )
    with TestClient(create_app(settings)) as client:
        r = client.post("/render", json={"ir": _with_track_id(bad)})
        assert r.status_code == 422, r.text
        assert client.get("/jobs").json()["total"] == 0
    assert not [p for p in tmp_path.rglob("*.wav")]


@pytest.mark.parametrize("bad", ["../x", "/abs/x", "a/b", "a\\b", "..", ""])
def test_cli_render_rejects_unsafe_track_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    if bad == "/abs/x":
        bad = str(tmp_path / "abs" / "x")
    ir_file = tmp_path / "in" / "x.ir.json"
    ir_file.parent.mkdir()
    ir_file.write_text(json.dumps(_with_track_id(bad)), encoding="utf-8")
    out = tmp_path / "job" / "mix.wav"
    rc = main(["render", str(ir_file), "-o", str(out), "--stems", str(tmp_path / "job" / "st")])
    assert rc == 2
    assert "invalid Music IR" in capsys.readouterr().err
    assert not [p for p in tmp_path.rglob("*.wav")]


def test_cli_render_ir_with_safe_ids_writes_stems(tmp_path: Path) -> None:
    ir_file = tmp_path / "x.ir.json"
    ir_file.write_text(json.dumps(_ir()), encoding="utf-8")
    st = tmp_path / "st"
    rc = main(["render", str(ir_file), "-o", str(tmp_path / "mix.wav"), "--stems", str(st)])
    assert rc == 0
    assert sorted(p.name for p in st.iterdir()) == ["melody.wav"]
