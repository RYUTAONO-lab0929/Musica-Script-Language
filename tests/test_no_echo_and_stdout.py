"""#207: 422 responses never echo the caller's input, and `-` as a CLI output path is stdout.

API: FastAPI's body-validation 422 is reduced to redacted `loc` + `msg`; `validation_text`
shows an unknown key as `<key>` at any depth and never repeats a bad discriminator tag; an
unknown `schema_version` is not repeated either. CLI: `compile -o -`, `render --ir-out -` and
`render --report -` print only that JSON to stdout; `render --stems -` is refused (exit 2). No
file named `-` is ever created.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from musicascript.api import Settings, create_app
from musicascript.cli import main
from musicascript.ir import MigrationError, MusicIR, migrate
from musicascript.ir.models import safe_errors, validation_text
from musicascript.lang.compiler import compile_source

SECRET = "sk-live-SECRETKEY"
SRC = 'piece "x" { instrument inst = synth.sine() part lead on inst { at 0s: tone 0.2s } }'


def _ir() -> dict[str, Any]:
    ir, _ = compile_source(SRC)
    data: dict[str, Any] = ir.model_dump(mode="json")
    return data


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path / "home"))
    settings = Settings(
        jobs_dir=tmp_path / "home" / "api" / "jobs",
        allowed_hosts=("testserver",),
        min_free_bytes=0,
    )
    with TestClient(create_app(settings)) as c:
        yield c


def _assert_clean(text: str, *forbidden: str) -> None:
    for s in (SECRET, *forbidden):
        assert s not in text, f"response echoes {s!r}: {text[:300]}"


# ---------------------------------------------------------------- validation_text
def _validation_text_of(data: dict[str, Any]) -> str:
    with pytest.raises(ValueError) as ei:
        MusicIR.model_validate(data)
    return validation_text(ei.value)


def test_validation_text_masks_an_unknown_top_level_key() -> None:
    text = _validation_text_of({**_ir(), SECRET: 1})
    assert text == "<key>: Extra inputs are not permitted"


def test_validation_text_masks_an_unknown_nested_key() -> None:
    data = _ir()
    data["tracks"][0]["events"][0][SECRET] = 1
    text = _validation_text_of(data)
    assert SECRET not in text
    assert "tracks.0.events.0.synth.<key>: Extra inputs are not permitted" in text


def test_validation_text_never_repeats_a_bad_kind_tag() -> None:
    data = _ir()
    data["tracks"][0]["events"][0]["kind"] = SECRET
    text = _validation_text_of(data)
    assert SECRET not in text
    assert text.startswith("tracks.0.events.0: input tag does not match any expected tag")
    assert "'note'" in text  # the expected tags come from the schema


def test_unknown_schema_version_is_not_repeated() -> None:
    with pytest.raises(MigrationError) as ei:
        migrate({**_ir(), "schema_version": SECRET})
    assert SECRET not in str(ei.value)
    assert "unknown Music IR schema_version" in str(ei.value)


def test_meta_string_list_migration_error_does_not_repeat_the_key() -> None:
    with pytest.raises(MigrationError) as ei:
        migrate({**_ir(), "schema_version": "0.5.0", "meta": {SECRET: ["a"]}})
    assert SECRET not in str(ei.value)


def test_validation_text_whole_ir_validator_is_the_reason_alone() -> None:
    """#228: a whole-IR (model) validator's error has an empty `loc`; it reads as its
    reason, without the `value: ` placeholder and pydantic's `Value error, ` prefix."""
    data = _ir()
    data["tracks"][0]["bus"] = "SECRET_bus"  # a valid id naming no bus
    assert _validation_text_of(data) == "tracks[0].bus: unknown bus"  # the id is not repeated


def test_safe_errors_strips_the_value_error_prefix_only_for_value_errors() -> None:
    errors = [
        {"type": "value_error", "loc": ("body",), "msg": "Value error, x: bad", "input": SECRET},
        {"type": "string_type", "loc": ("body", "a"), "msg": "Value error, kept"},
    ]
    assert safe_errors(errors) == [(["body"], "x: bad"), (["body", "a"], "Value error, kept")]


# ---------------------------------------------------------------- API 422 bodies
def test_api_whole_ir_validator_error_reads_as_the_reason(client: TestClient) -> None:
    data = _ir()
    data["title"] = SECRET  # pydantic's report would repeat it in a repr of the IR
    data["tracks"][0]["bus"] = "SECRET_bus"  # a valid id naming no bus
    r = client.post("/render", json={"ir": data})
    assert r.status_code == 422
    _assert_clean(r.text, "SECRET_bus", "Value error", "value: ")
    assert r.json()["detail"] == "invalid Music IR: tracks[0].bus: unknown bus"


def test_api_extra_key_in_ir_top_level(client: TestClient) -> None:
    r = client.post("/render", json={"ir": {**_ir(), SECRET: 1}})
    assert r.status_code == 422
    _assert_clean(r.text)
    assert r.json()["detail"] == "invalid Music IR: <key>: Extra inputs are not permitted"


def test_api_extra_key_in_ir_nested(client: TestClient) -> None:
    data = _ir()
    data["tracks"][0][SECRET] = 1
    r = client.post("/render", json={"ir": data})
    assert r.status_code == 422
    _assert_clean(r.text)
    assert "tracks.0.<key>: Extra inputs are not permitted" in r.json()["detail"]


def test_api_extra_key_in_request_body(client: TestClient) -> None:
    r = client.post("/render", json={"source": SRC, SECRET: 1})
    assert r.status_code == 422
    _assert_clean(r.text)
    assert r.json() == {
        "detail": [{"loc": ["body", "<key>"], "msg": "Extra inputs are not permitted"}]
    }


def test_api_bad_kind_tag(client: TestClient) -> None:
    data = _ir()
    data["tracks"][0]["events"][0]["kind"] = SECRET
    r = client.post("/render", json={"ir": data})
    assert r.status_code == 422
    _assert_clean(r.text)
    assert "tracks.0.events.0: input tag does not match" in r.json()["detail"]


def test_api_unknown_schema_version(client: TestClient) -> None:
    r = client.post("/render", json={"ir": {**_ir(), "schema_version": SECRET}})
    assert r.status_code == 422
    _assert_clean(r.text)
    assert "unknown Music IR schema_version" in r.json()["detail"]


def test_api_string_ir_is_not_echoed(client: TestClient, tmp_path: Path) -> None:
    path = str(tmp_path / f"{SECRET}.ir.json")
    r = client.post("/render", json={"ir": path})
    assert r.status_code == 422
    _assert_clean(r.text, path, str(tmp_path))
    (item,) = r.json()["detail"]
    assert item == {"loc": ["body", "ir"], "msg": "Input should be a valid dictionary"}


def test_api_string_sample_rate_with_a_path_is_not_echoed(
    client: TestClient, tmp_path: Path
) -> None:
    path = str(tmp_path / "secret" / f"{SECRET}.wav")
    r = client.post("/render", json={"source": SRC, "sample_rate": path})
    assert r.status_code == 422
    _assert_clean(r.text, path, str(tmp_path))
    (item,) = r.json()["detail"]
    assert set(item) == {"loc", "msg"}  # no input, ctx, url or type
    assert item["loc"] == ["body", "sample_rate"]
    assert "22050" in item["msg"]


def test_api_query_422_has_only_loc_and_msg(client: TestClient) -> None:
    r = client.get("/jobs", params={"limit": SECRET})
    assert r.status_code == 422
    _assert_clean(r.text)
    assert all(set(item) == {"loc", "msg"} for item in r.json()["detail"])


def test_openapi_documents_the_reduced_422_item(client: TestClient) -> None:
    item = client.get("/openapi.json").json()["components"]["schemas"]["ValidationError"]
    assert set(item["properties"]) == {"loc", "msg"}
    assert item["required"] == ["loc", "msg"]


# ---------------------------------------------------------------- CLI: `-` is stdout
@pytest.fixture
def msc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)  # a relative `-` would land here
    f = tmp_path / "x.msc"
    f.write_text(SRC, encoding="utf-8")
    return f


def _no_dash_file(root: Path) -> None:
    assert not [p for p in root.rglob("-")], "a file named '-' was created"


def test_compile_dash_out_prints_only_the_ir(
    msc: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["compile", str(msc), "-o", "-"]) == 0
    out = capsys.readouterr().out
    MusicIR.model_validate_json(out)  # stdout is exactly one IR document
    _no_dash_file(tmp_path)


def test_render_report_dash_prints_only_the_report(
    msc: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["render", str(msc), "-o", str(tmp_path / "mix.wav"), "--report", "-"])
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)  # one JSON document, nothing else
    assert set(rep) == {"render", "analysis"}
    assert (tmp_path / "mix.wav").is_file()
    _no_dash_file(tmp_path)


def test_render_ir_out_dash_prints_only_the_ir(
    msc: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["render", str(msc), "-o", str(tmp_path / "mix.wav"), "--ir-out", "-"])
    assert rc == 0
    ir = MusicIR.model_validate_json(capsys.readouterr().out)
    assert [t.id for t in ir.tracks] == ["lead"]
    _no_dash_file(tmp_path)


def test_render_file_outputs_still_print_the_summary(
    msc: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["render", str(msc), "-o", str(tmp_path / "mix.wav"), "--report", "r.json"])
    assert rc == 0
    assert "written" in json.loads(capsys.readouterr().out)
    assert set(json.loads((tmp_path / "r.json").read_text())) == {"render", "analysis"}


def test_render_stems_dash_is_refused(
    msc: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["render", str(msc), "-o", str(tmp_path / "mix.wav"), "--stems", "-"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "'--stems -'" in captured.err and captured.out == ""
    assert not [p for p in tmp_path.rglob("*.wav")]
    _no_dash_file(tmp_path)


def test_render_ir_out_and_report_cannot_both_be_dash(
    msc: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "mix.wav"
    rc = main(["render", str(msc), "-o", str(out), "--ir-out", "-", "--report", "-"])
    assert rc == 2
    assert capsys.readouterr().out == ""
    assert not out.exists()
    _no_dash_file(tmp_path)
