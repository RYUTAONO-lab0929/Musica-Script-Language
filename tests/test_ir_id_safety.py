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
from musicascript.ir.models import NAME_ID_PATTERN, MusicIR, is_reserved_name
from musicascript.lang.compiler import MAX_NAME_LEN, check_source, compile_source
from musicascript.lang.diagnostics import MusicaError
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


# ---------------------------------------------------------------- #198 follow-ups
RESERVED = (
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)
# each reserved name in upper, lower and mixed case
RESERVED_VARIANTS = sorted({v for r in RESERVED for v in (r, r.lower(), r[0] + r[1:].lower())})


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        jobs_dir=tmp_path / "home" / "api" / "jobs",
        allowed_hosts=("testserver",),
        min_free_bytes=0,
    )


def _case_dup(kind: str) -> dict[str, Any]:
    """A compiled IR with a second `kind` whose id differs from the first only in case."""
    data = _ir()
    if kind == "track":
        t = copy.deepcopy(data["tracks"][0])
        t["id"] = "MELODY"
        data["tracks"].append(t)
    elif kind == "instrument":
        data["instruments"].append({"id": "INST", "kind": "synth.sine", "params": {}})
    else:
        data["buses"].append({"id": "Hall", "effects": []})
    return data


@pytest.mark.parametrize("kind", ["track", "instrument", "bus"])
def test_model_rejects_case_only_duplicate_ids(kind: str) -> None:
    with pytest.raises(ValidationError, match=f"{kind} ids .* differ only in case"):
        MusicIR.model_validate(_case_dup(kind))
    with pytest.raises(ValueError, match="differ only in case"):
        load_ir(json.dumps(_case_dup(kind)))


def test_model_rejects_case_only_duplicate_effect_ids() -> None:
    data = _ir()
    data["buses"][0]["effects"].append({"id": "HALL.0", "kind": "fx.reverb", "params": {}})
    with pytest.raises(ValidationError, match="effect ids .* differ only in case"):
        MusicIR.model_validate(data)


@pytest.mark.parametrize(
    ("kind", "decl"),
    [
        ("part", "part Lead on inst { at 0s: tone 1s } part lead on inst { at 0s: tone 1s }"),
        ("instrument", "instrument Inst = synth.sine() part p on inst { at 0s: tone 1s }"),
        ("bus", "bus Hall = fx.reverb(size: 0.3) part p on inst -> hall { at 0s: tone 1s }"),
    ],
)
def test_compiler_reports_case_only_duplicates_as_ms216(kind: str, decl: str) -> None:
    src = f'piece "x" {{ instrument inst = synth.sine() bus hall = fx.reverb(size: 0.3) {decl} }}'
    diags = check_source(src)
    ms216 = [d for d in diags if d.code == "MS216"]
    assert len(ms216) == 1, [(d.code, d.message) for d in diags]
    assert ms216[0].severity == "error"
    assert f"{kind} names" in ms216[0].message
    assert "differ only in case" in ms216[0].message
    with pytest.raises(MusicaError):
        compile_source(src)


def test_compiler_exact_duplicate_stays_ms201() -> None:
    src = (
        'piece "x" { instrument inst = synth.sine() '
        "part p on inst { at 0s: tone 1s } part p on inst { at 0s: tone 1s } }"
    )
    codes = [d.code for d in check_source(src)]
    assert "MS201" in codes and "MS216" not in codes


def test_api_render_rejects_case_only_duplicate_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    with TestClient(create_app(_settings(tmp_path))) as client:
        r = client.post("/render", json={"ir": _case_dup("track")})
        assert r.status_code == 422, r.text
        assert "differ only in case" in r.json()["detail"]
        assert client.get("/jobs").json()["total"] == 0
    assert not [p for p in tmp_path.rglob("*.wav")]


def test_cli_render_rejects_case_only_duplicate_ids(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ir_file = tmp_path / "x.ir.json"
    ir_file.write_text(json.dumps(_case_dup("track")), encoding="utf-8")
    out = tmp_path / "mix.wav"
    rc = main(["render", str(ir_file), "-o", str(out), "--stems", str(tmp_path / "st")])
    assert rc == 2
    assert "differ only in case" in capsys.readouterr().err
    assert not [p for p in tmp_path.rglob("*.wav")]


def test_cli_render_rejects_case_only_duplicate_parts_in_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    msc = tmp_path / "x.msc"
    msc.write_text(
        'piece "x" { instrument inst = synth.sine() '
        "part Lead on inst { at 0s: tone 1s } part lead on inst { at 0s: tone 1s } }",
        encoding="utf-8",
    )
    out = tmp_path / "mix.wav"
    rc = main(["render", str(msc), "-o", str(out), "--stems", str(tmp_path / "st")])
    assert rc != 0
    assert "MS216" in capsys.readouterr().err
    assert not [p for p in tmp_path.rglob("*.wav")]


def test_cli_render_rejects_stdout_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ir_file = tmp_path / "x.ir.json"
    ir_file.write_text(json.dumps(_ir()), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    rc = main(["render", str(ir_file), "-o", "-"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "'-o -'" in err and "not supported" in err
    assert not (tmp_path / "-").exists()
    assert not [p for p in tmp_path.rglob("*.wav")]


@pytest.mark.parametrize("name", RESERVED_VARIANTS)
def test_model_rejects_windows_reserved_ids(name: str) -> None:
    with pytest.raises(ValidationError, match="reserved file name on Windows"):
        MusicIR.model_validate(_with_track_id(name))
    inst = _ir()
    inst["instruments"][0]["id"] = name
    inst["tracks"][0]["instrument"] = name
    with pytest.raises(ValidationError, match="reserved file name on Windows"):
        MusicIR.model_validate(inst)
    bus = _ir()
    bus["buses"][0]["id"] = name
    bus["buses"][0]["effects"][0]["id"] = f"{name}.0"
    bus["tracks"][0]["bus"] = name
    with pytest.raises(ValidationError, match="reserved file name on Windows"):
        MusicIR.model_validate(bus)


@pytest.mark.parametrize("name", RESERVED_VARIANTS)
def test_effect_id_with_reserved_base_is_rejected(name: str) -> None:
    # `<NAME>.<n>` is a reserved name "with an extension"
    data = _ir()
    data["buses"][0]["effects"][0]["id"] = f"{name}.0"
    with pytest.raises(ValidationError, match="reserved file name on Windows"):
        MusicIR.model_validate(data)


@pytest.mark.parametrize("name", RESERVED_VARIANTS)
def test_stem_paths_rejects_windows_reserved_names(tmp_path: Path, name: str) -> None:
    with pytest.raises(RenderError, match="reserved file name on Windows"):
        stem_paths(["ok", name], tmp_path)
    with pytest.raises(RenderError, match="reserved file name on Windows"):
        export(_result("ok", name), tmp_path / "mix.wav", tmp_path / "stems")
    assert _files(tmp_path) == set()


@pytest.mark.parametrize("name", RESERVED)
def test_is_reserved_name_ignores_case_and_extension(name: str) -> None:
    for v in (name, name.lower(), f"{name}.wav", f"{name.lower()}.tar.gz", f"{name}.0"):
        assert is_reserved_name(v), v


@pytest.mark.parametrize(
    "good", ["CONSOLE", "con_", "COM0", "COM10", "LPT", "LPT0", "nul1x", "AUXX", "_CON"]
)
def test_names_near_reserved_ones_are_accepted(tmp_path: Path, good: str) -> None:
    assert not is_reserved_name(good)
    MusicIR.model_validate(_with_track_id(good))
    assert stem_paths([good], tmp_path) == {good: tmp_path / f"{good}.wav"}


@pytest.mark.parametrize("name", ["CON", "nul", "Com1", "lpt9"])
@pytest.mark.parametrize("kind", ["part", "instrument", "bus"])
def test_compiler_reports_reserved_names_as_ms217(kind: str, name: str) -> None:
    decl = {
        "part": f"part {name} on inst {{ at 0s: tone 1s }}",
        "instrument": f"instrument {name} = synth.sine() part p on {name} {{ at 0s: tone 1s }}",
        "bus": f"bus {name} = fx.reverb(size: 0.3) part p on inst -> {name} {{ at 0s: tone 1s }}",
    }[kind]
    src = f'piece "x" {{ instrument inst = synth.sine() {decl} }}'
    diags = check_source(src)  # reported, not a crash on an IR id the compiler cannot build
    ms217 = [d for d in diags if d.code == "MS217"]
    assert len(ms217) == 1, [(d.code, d.message) for d in diags]
    assert f"{kind} name '{name}'" in ms217[0].message
    assert not {"MS202", "MS203"} & {d.code for d in diags}  # the declaration exists


def test_api_422_does_not_echo_input_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    data = _with_track_id("../echo-me-not-" + "q" * 30)
    data["duration"] = "echo-me-not-duration"
    with TestClient(create_app(_settings(tmp_path))) as client:
        r = client.post("/render", json={"ir": data})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail.startswith("invalid Music IR: ")
    assert "input_value" not in detail and "echo-me-not" not in detail
    assert "tracks.0.id" in detail and "duration" in detail  # still says what is wrong
