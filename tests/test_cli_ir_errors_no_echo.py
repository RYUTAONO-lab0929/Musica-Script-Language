"""#222: every CLI report of an invalid Music IR is `<command> error: invalid Music IR:
<field>: <reason>` (the `validation_text` the API's 422 uses since #207). pydantic's report,
with the raw `input_value`, its documentation URL and a repr of the IR, never reaches stdout
or stderr, so a secret-looking track id, bus id or meta key is not echoed. Exit codes stay:
2 for an invalid IR (`render`, `export`, `validate`), 1 for `.msc` compile errors, whose
MS2xx diagnostics are unchanged."""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from musicascript import cli
from musicascript.cli import main
from musicascript.ir import MusicIR
from musicascript.lang.compiler import compile_source

SECRET = "sk_live SECRET/../x"
SRC = """piece "x" {
  instrument inst = synth.sine()
  bus hall = fx.reverb(size: 0.3, mix: 0.2)
  part lead on inst -> hall { at 0s: seq [C4:1b, E4:1b] }
}
"""
FIXTURES = Path(__file__).parent / "fixtures" / "ir"
PYDANTIC_NOISE = ("input_value", "errors.pydantic.dev", "For further information", "MusicIR(")


def _ir() -> dict[str, Any]:
    ir, _ = compile_source(SRC)
    data: dict[str, Any] = ir.model_dump(mode="json")
    return data


def _track_id(d: dict[str, Any]) -> None:
    d["tracks"][0]["id"] = SECRET


def _bus_id(d: dict[str, Any]) -> None:
    d["buses"][0]["id"] = SECRET
    d["tracks"][0]["bus"] = SECRET


def _meta_key(d: dict[str, Any]) -> None:
    d["meta"][SECRET] = {"nested": SECRET}  # not a meta value: the error `loc` holds the key


def _extra_key(d: dict[str, Any]) -> None:
    d["tracks"][0][SECRET] = 1  # extra_forbidden: the unknown key is the `loc`


def _bad_ref(d: dict[str, Any]) -> None:
    d["tracks"][0]["instrument"] = SECRET


def _dup_track(d: dict[str, Any]) -> None:
    # a custom (model) validator: pydantic's report adds a repr of the whole IR, title included
    d["title"] = SECRET
    d["tracks"].append(copy.deepcopy(d["tracks"][0]))


def _schema_version(d: dict[str, Any]) -> None:  # a migration error
    d["schema_version"] = SECRET


BREAKS: dict[str, Callable[[dict[str, Any]], None]] = {
    "track_id": _track_id,
    "bus_id": _bus_id,
    "meta_key": _meta_key,
    "extra_key": _extra_key,
    "instrument_ref": _bad_ref,
    "duplicate_track": _dup_track,
    "schema_version": _schema_version,
}


def _commands(ir_file: Path, tmp: Path) -> dict[str, list[str]]:
    wav = str(tmp / "mix.wav")
    return {
        "render": ["render", str(ir_file), "-o", wav],
        "render --ir-out file": ["render", str(ir_file), "-o", wav, "--ir-out", str(tmp / "o")],
        "render --ir-out -": ["render", str(ir_file), "-o", wav, "--ir-out", "-"],
        "render --report -": ["render", str(ir_file), "-o", wav, "--report", "-"],
        "export": ["export", str(ir_file), "-o", str(tmp / "exp")],
        "export -o -": ["export", str(ir_file), "--format", "musicxml", "-o", "-"],
        "validate": ["validate", str(ir_file), "--ruleset", "generic.ranges"],
        "validate --json": ["validate", str(ir_file), "--ruleset", "generic.ranges", "--json"],
    }


def _assert_clean(text: str) -> None:
    assert "SECRET" not in text and "sk_live" not in text
    for noise in PYDANTIC_NOISE:
        assert noise not in text


@pytest.mark.parametrize("brk", list(BREAKS))
def test_cli_invalid_ir_never_echoes_the_input(
    brk: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _ir()
    BREAKS[brk](data)
    ir_file = tmp_path / "bad.ir.json"
    ir_file.write_text(json.dumps(data), encoding="utf-8")
    for name, argv in _commands(ir_file, tmp_path).items():
        rc = main(argv)
        cap = capsys.readouterr()
        assert rc == 2, (name, cap.err)
        _assert_clean(cap.out + cap.err)
        assert cap.out == "", name  # nothing was loaded, so nothing goes to stdout
        command = argv[0]
        assert cap.err.startswith(f"{command} error: invalid Music IR: "), (name, cap.err)
        assert len(cap.err.strip().splitlines()) == 1, (name, cap.err)  # one line, no dump
    assert not list(tmp_path.rglob("*.wav")) and not (tmp_path / "exp").exists()


def test_cli_invalid_ir_still_names_the_field_and_the_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _ir()
    _track_id(data)
    data["meta"][SECRET] = {"nested": 1}
    data["duration"] = "SECRET-duration"
    ir_file = tmp_path / "bad.ir.json"
    ir_file.write_text(json.dumps(data), encoding="utf-8")
    assert main(["render", str(ir_file), "-o", str(tmp_path / "mix.wav")]) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert "duration: Input should be a valid number" in err
    assert "tracks.0.id: String should match pattern" in err
    assert "meta.<key>." in err  # the key is replaced, the place is still given


def test_cli_custom_validator_and_migration_wording(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _ir()
    _dup_track(data)
    ir_file = tmp_path / "dup.ir.json"
    ir_file.write_text(json.dumps(data), encoding="utf-8")
    assert main(["export", str(ir_file), "-o", str(tmp_path / "exp")]) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert err.strip() == (  # #228: no `value: Value error, ` before a model validator's reason
        "export error: invalid Music IR: duplicate track id: tracks[1].id repeats tracks[0].id"
    )

    data = _ir()
    _schema_version(data)
    ir_file.write_text(json.dumps(data), encoding="utf-8")
    assert main(["validate", str(ir_file), "--ruleset", "generic.ranges"]) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert "unknown Music IR schema_version (known: " in err


def test_cli_migrated_ir_is_reported_safely(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An older-schema IR is migrated first; a secret id in it is still not echoed, and a
    field the old schema lacks is a fixed-wording migration error."""
    old = json.loads((FIXTURES / "hello.json").read_text(encoding="utf-8"))
    assert old["schema_version"] == "0.1.0"
    bad = copy.deepcopy(old)
    bad["tracks"][0]["id"] = SECRET
    ir_file = tmp_path / "old.ir.json"
    ir_file.write_text(json.dumps(bad), encoding="utf-8")
    assert main(["render", str(ir_file), "-o", str(tmp_path / "mix.wav")]) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert "tracks.0.id: String should match pattern" in err

    bad = copy.deepcopy(old)
    bad["speakers"] = SECRET  # 0.1.0 has no speakers
    ir_file.write_text(json.dumps(bad), encoding="utf-8")
    assert main(["export", str(ir_file), "-o", str(tmp_path / "exp")]) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert err.strip() == "export error: invalid Music IR: schema 0.2.0 has no MusicIR.speakers"


def test_cli_invalid_json_is_reported_without_the_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ir_file = tmp_path / "broken.ir.json"
    ir_file.write_text('{"title": "' + SECRET + '", ', encoding="utf-8")
    assert main(["validate", str(ir_file), "--ruleset", "generic.ranges"]) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert err.startswith("validate error: invalid Music IR: Music IR is not valid JSON")


def test_cli_valid_ir_still_works(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ir_file = tmp_path / "ok.ir.json"
    ir_file.write_text(json.dumps(_ir()), encoding="utf-8")
    assert main(["validate", str(ir_file), "--ruleset", "generic.ranges"]) == 0
    capsys.readouterr()
    assert main(["render", str(ir_file), "-o", str(tmp_path / "mix.wav"), "--ir-out", "-"]) == 0
    assert MusicIR.from_json(capsys.readouterr().out).tracks[0].id == "lead"


def test_cli_unreported_validation_error_is_reduced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pydantic error that no command reports itself (here: from building the IR of a
    `.msc`) is caught in `main` and printed as location and reason, exit 2."""

    def boom(_source: str, seed: int | None = None) -> Any:
        data = _ir()
        _track_id(data)
        return MusicIR.model_validate(data), []

    monkeypatch.setattr(cli, "compile_source", boom)
    msc = tmp_path / "p.msc"
    msc.write_text(SRC, encoding="utf-8")
    for argv in (["compile", str(msc)], ["render", str(msc), "-o", str(tmp_path / "m.wav")]):
        rc = main(argv)
        cap = capsys.readouterr()
        assert rc == 2
        _assert_clean(cap.out + cap.err)
        assert cap.err.strip() == (
            f"{argv[0]} error: invalid data: tracks.0.id: String should match pattern "
            "'^[A-Za-z_][A-Za-z0-9_]{0,63}$'"
        )


def test_cli_whole_ir_validator_error_has_no_value_prefix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#228: `value: Value error, tracks[0].bus: unknown bus` reads as the reason alone."""
    data = _ir()
    data["tracks"][0]["bus"] = "SECRET_bus"  # a valid id naming no bus
    ir_file = tmp_path / "bus.ir.json"
    ir_file.write_text(json.dumps(data), encoding="utf-8")
    assert main(["validate", str(ir_file), "--ruleset", "generic.ranges"]) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert err.strip() == "validate error: invalid Music IR: tracks[0].bus: unknown bus"


def _unreported_validation_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """argv of a `compile` whose IR build raises a `ValidationError` no command reports."""

    def boom(_source: str, seed: int | None = None) -> Any:
        data = _ir()
        _track_id(data)
        return MusicIR.model_validate(data), []

    monkeypatch.setattr(cli, "compile_source", boom)
    msc = tmp_path / "p.msc"
    msc.write_text(SRC, encoding="utf-8")
    return ["compile", str(msc)]


def test_cli_debug_env_reraises_an_unreported_validation_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#228: with `MUSICASCRIPT_DEBUG=1` the catch-all in `main` re-raises, so a programming
    bug keeps its traceback; any other value keeps the one-line report."""
    from pydantic import ValidationError

    argv = _unreported_validation_error(monkeypatch, tmp_path)
    monkeypatch.setenv("MUSICASCRIPT_DEBUG", "1")
    with pytest.raises(ValidationError):
        main(argv)
    monkeypatch.setenv("MUSICASCRIPT_DEBUG", "0")
    assert main(argv) == 2
    err = capsys.readouterr().err
    _assert_clean(err)
    assert err.startswith("compile error: invalid data: tracks.0.id: ")


def test_cli_unreported_validation_error_traceback_is_logged_at_debug_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = _unreported_validation_error(monkeypatch, tmp_path)
    monkeypatch.delenv("MUSICASCRIPT_DEBUG", raising=False)
    with caplog.at_level(logging.INFO, logger="musicascript.cli"):
        assert main(argv) == 2
    assert caplog.records == []  # nothing above DEBUG: the input is not logged by default
    with caplog.at_level(logging.DEBUG, logger="musicascript.cli"):
        assert main(argv) == 2
    (rec,) = caplog.records
    assert rec.levelno == logging.DEBUG and rec.exc_info is not None
    assert isinstance(rec.exc_info[1], ValueError)
    _assert_clean(capsys.readouterr().err)


def test_msc_compile_diagnostics_are_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    msc = tmp_path / "bad.msc"
    msc.write_text(SRC.replace("part lead on inst", "part CON on inst"), encoding="utf-8")
    assert main(["compile", str(msc)]) == 1
    err = capsys.readouterr().err
    assert "MS217" in err and "'CON' is a reserved file name on Windows" in err
    assert "invalid Music IR" not in err and "invalid data" not in err
