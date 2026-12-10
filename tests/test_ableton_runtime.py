"""musicascript.runtime.ableton (#25, ADR-0004) without Live: the pure plan, the runner on the
FakeBackend, the BridgeBackend client against the real bridge code with a fake song, the
`musica ableton` CLI, and the layering rule. Nothing here talks to Ableton Live."""

from __future__ import annotations

import ast
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from _ableton_fakes import ROOT, FakeSong, note_spec

from MusicaScript import config as bridge_config
from MusicaScript import protocol, server
from musicascript.cli import main
from MusicaScript.commands import NATIVE_DEVICES, LiveCommands
from musicascript.ir.models import MusicIR, NoteEvent, TempoSegment
from musicascript.lang.compiler import compile_source
from musicascript.runtime.ableton import (
    MANUAL_STEPS,
    AuthError,
    BridgeBackend,
    Capabilities,
    FakeBackend,
    NotTestSetError,
    apply_plan,
    plan_from_ir,
)
from musicascript.runtime.ableton.backend import read_bridge_config, read_token
from musicascript.runtime.ableton.plan import NATIVE_INSTRUMENT
from musicascript.runtime.ableton.types import DeviceSpec, LiveNote

PIECE = """piece "T" {
  tempo 120
  meter 4/4
  tuning edo(12, a4: 440hz)
  length 8s
  instrument fm = synth.fm()
  part lead on fm {
    at 0b: seq [C4:1b, E4:1b, G4:1b, C5:1b]
  }
}"""


def _ir(src: str = PIECE) -> MusicIR:
    ir, diags = compile_source(src)
    assert not [d for d in diags if d.severity == "error"]
    return ir


def _with_notes(ir: MusicIR, notes: list[NoteEvent]) -> MusicIR:
    track = ir.tracks[0].model_copy(update={"events": notes})
    return ir.model_copy(update={"tracks": [track]})


# ------------------------------------------------------------------ plan
def test_plan_maps_12edo_notes_to_midi() -> None:
    plan = plan_from_ir(_ir(), Capabilities.all())
    assert plan.tempo_bpm == 120.0 and plan.signature == (4, 4)
    (t,) = plan.tracks
    assert (t.name, t.kind, t.device) == ("lead", "midi", DeviceSpec("Operator"))
    (clip,) = t.clips
    assert (clip.start_beat, clip.length_beats) == (0.0, 4.0)
    assert [n.pitch for n in clip.notes] == [60, 64, 67, 72]
    assert [n.start_beat for n in clip.notes] == pytest.approx([0, 1, 2, 3])
    assert all(n.duration_beats == pytest.approx(1.0) for n in clip.notes)
    # the instrument stand-in is reported, never silent
    assert [d.feature for d in plan.degradations] == ["instrument"]
    assert set(NATIVE_INSTRUMENT.values()) <= NATIVE_DEVICES


def test_plan_uses_the_tempo_map_for_beats() -> None:
    ir = _ir()
    # 60 bpm for 2 beats, then 120 bpm: a note at 3 s is at beat 2 + 2 = 4
    tempo = [
        TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=60),
        TempoSegment(start_beat=2, start_time=2, bpm=120, bpm_end=120),
    ]
    ir = ir.model_copy(update={"tempo": tempo})
    ir = _with_notes(ir, [NoteEvent(start=3.0, dur=0.5, freq=440.0)])
    plan = plan_from_ir(ir, Capabilities.all())
    (clip,) = plan.tracks[0].clips
    assert clip.start_beat == 4.0
    assert clip.notes[0] == LiveNote(pitch=69, start_beat=0.0, duration_beats=1.0, velocity=102)
    assert plan.tempo_bpm == 60.0
    assert "tempo_changes" in {d.feature for d in plan.degradations}


def test_plan_microtonal_within_one_cent_is_midi() -> None:
    near = 440.0 * 2 ** (0.9 / 1200)
    ir = _with_notes(_ir(), [NoteEvent(start=0, dur=0.5, freq=near)])
    plan = plan_from_ir(ir, Capabilities.all())
    assert plan.tracks[0].clips[0].notes[0].pitch == 69
    assert "microtonal" not in {d.feature for d in plan.degradations}


def test_plan_microtonal_beyond_one_cent_degrades_without_rounding() -> None:
    off = 440.0 * 2 ** (1.5 / 1200)
    ir = _with_notes(
        _ir(), [NoteEvent(start=0, dur=0.5, freq=440.0), NoteEvent(start=1, dur=0.5, freq=off)]
    )
    plan = plan_from_ir(ir, Capabilities.all())
    assert plan.tracks[0].clips == ()  # nothing rounded onto the grid
    (d,) = [d for d in plan.degradations if d.feature == "microtonal"]
    assert d.track == "lead" and "1.5 cents" in d.detail and "audio clip" in d.detail


def test_plan_hello_example_records_every_gap() -> None:
    ir = _ir((ROOT / "examples" / "hello.msc").read_text())
    plan = plan_from_ir(ir, Capabilities.all())
    feats = {(d.track, d.feature) for d in plan.degradations}
    assert ("melody", "microtonal") in feats  # A4+50c
    assert ("wind", "synth_events") in feats
    assert ("wind", "automation") in feats
    assert ("melody", "bus") in feats and (None, "buses") in feats
    assert ("melody", "instrument") in feats  # synth.additive -> Operator stand-in
    assert plan.signature == (3, 4) and plan.tempo_bpm == 90.0


def test_plan_respects_capabilities() -> None:
    plan = plan_from_ir(_ir(), Capabilities(create_midi_track=True))
    assert plan.tempo_bpm is None and plan.signature is None
    assert plan.tracks[0].clips == () and plan.tracks[0].device is None
    feats = {d.feature for d in plan.degradations}
    assert {"tempo", "meter", "notes", "instrument"} <= feats
    assert plan_from_ir(_ir(), Capabilities()).tracks == ()


# ------------------------------------------------------------------ runner on FakeBackend
def test_runner_applies_plan_and_checks_guard_per_batch() -> None:
    fake = FakeBackend()
    fake.connect(FakeBackend.TOKEN)
    plan = plan_from_ir(_ir(), fake.capabilities())
    report = apply_plan(plan, fake)
    assert report.ok and report.aborted is None
    assert fake.guard_checks == 2  # song settings + one track
    ops = [o["op"] for o in report.operations]
    assert ops == [
        "verify_test_set",
        "set_tempo",
        "set_signature",
        "verify_test_set",
        "create_track",
        "insert_device",
        "create_midi_clip",
    ]
    clip = report.operations[-1]
    assert clip["readback"]["note_count"] == 4 and clip["readback"]["start_beat"] == 0.0
    assert fake.tracks[1]["name"] == "lead" and fake.tracks[1]["devices"][0]["name"] == "Operator"
    d = report.to_dict()
    assert d["manual_steps"] == list(MANUAL_STEPS) and d["degradations"]
    json.dumps(d)


def test_runner_stops_when_the_set_changes() -> None:
    fake = FakeBackend()
    fake.connect(FakeBackend.TOKEN)
    plan = plan_from_ir(_ir(), fake.capabilities())

    real = fake.verify_test_set

    def switch_after_first() -> None:
        real()
        fake.file_name = "Other.als"  # the user opens another Set after the first batch

    fake.verify_test_set = switch_after_first  # type: ignore[method-assign]
    report = apply_plan(plan, fake)
    assert report.aborted and "refused" in report.aborted
    assert not report.ok and len(fake.tracks) == 1  # no track was created


def test_runner_refuses_on_non_test_set() -> None:
    fake = FakeBackend(file_name="Real Song.als")
    with pytest.raises(NotTestSetError):
        fake.connect(FakeBackend.TOKEN)
    report = apply_plan(plan_from_ir(_ir(), Capabilities.all()), fake)
    assert report.aborted and "guard failed" in report.aborted and fake.log == []
    with pytest.raises(AuthError):
        FakeBackend().connect("wrong")


def test_runner_turns_unsupported_into_degradation() -> None:
    fake = FakeBackend(caps=Capabilities(create_midi_track=True, set_tempo=True))
    fake.connect(FakeBackend.TOKEN)
    plan = plan_from_ir(_ir(), Capabilities.all())  # planned with more than the backend has
    report = apply_plan(plan, fake)
    statuses = {o["op"]: o["status"] for o in report.operations}
    assert statuses["set_signature"] == "unsupported"
    assert statuses["insert_device"] == "unsupported"
    assert {"set_signature", "insert_device", "create_midi_clip"} <= {
        d.feature for d in report.degradations
    }


def test_runner_sets_only_reported_params() -> None:
    from musicascript.runtime.ableton.types import LivePlan, PlannedTrack

    fake = FakeBackend()
    fake.connect(FakeBackend.TOKEN)
    plan = LivePlan(
        tempo_bpm=None,
        signature=None,
        tracks=(
            PlannedTrack(
                ir_track="x",
                name="x",
                kind="midi",
                device=DeviceSpec("Operator"),
                params=(("Volume", -6.0), ("Invented Knob", 1.0)),
                output_routing="Master",
            ),
        ),
    )
    report = apply_plan(plan, fake)
    sets = [o for o in report.operations if o["op"] == "set_param"]
    assert [o["args"]["name"] for o in sets] == ["Volume"] and sets[0]["readback"] == -6.0
    assert any("Invented Knob" in d.detail for d in report.degradations)
    assert fake.tracks[1]["output"] == "Master"


# ------------------------------------------------------------------ BridgeBackend <-> bridge
@pytest.fixture
def bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[int, FakeSong]]:
    """The real bridge protocol and server code, on an ephemeral loopback port, with a fake
    song and its token in a temporary MUSICASCRIPT_HOME (never the real ~/.musicascript)."""
    home = tmp_path / "home"
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(home))
    token = bridge_config.new_token()
    bridge_config.write_token(bridge_config.ableton_dir(), token)
    song = FakeSong()
    disp = protocol.Dispatcher(token, "MusicaScript-Test.als", LiveCommands(song, note_spec, "t"))
    srv = server.BridgeServer(disp, port=0)
    port = srv.start()
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            srv.poll()
            time.sleep(0.002)

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    yield port, song
    stop.set()
    th.join(5)
    srv.stop()


def test_bridge_backend_end_to_end(bridge: tuple[int, FakeSong]) -> None:
    port, song = bridge
    b = BridgeBackend(port)
    info = b.connect()
    assert info.test_set_ok and info.file_name == "MusicaScript-Test.als"
    caps = b.capabilities()
    report = apply_plan(plan_from_ir(_ir(), caps), b)
    assert report.ok, report.to_dict()
    assert song.tempo == 120.0 and [t.name for t in song.tracks][1:] == ["lead"]
    clip = song.tracks[1].arrangement_clips[0]
    assert [n[0] for n in clip.notes] == [60, 64, 67, 72]
    dev = report.operations[5]["readback"]
    assert dev["name"] == "Operator"
    assert b.undo() is True and song.undo_count == 1
    b.close()


def test_bridge_backend_refuses_non_test_set(bridge: tuple[int, FakeSong]) -> None:
    port, song = bridge
    song.file_path = "/x/My Song.als"
    b = BridgeBackend(port)
    with pytest.raises(NotTestSetError):
        b.connect()
    with pytest.raises(NotTestSetError):
        b.set_tempo(100)  # refused server-side too
    assert song.tempo == 120.0
    b.close()


def test_bridge_backend_wrong_token(bridge: tuple[int, FakeSong]) -> None:
    port, song = bridge
    b = BridgeBackend(port)
    with pytest.raises(AuthError):
        b.connect(token="0" * 64)
    b.close()


def test_read_token_checks_mode(tmp_path: Path) -> None:
    with pytest.raises(AuthError, match="no session token"):
        read_token(tmp_path)
    p = tmp_path / "session-token"
    p.write_text("a" * 64)
    p.chmod(0o644)
    with pytest.raises(AuthError, match="readable by others"):
        read_token(tmp_path)
    p.chmod(0o600)
    assert read_token(tmp_path) == "a" * 64
    p.write_text("short")
    with pytest.raises(AuthError, match="malformed"):
        read_token(tmp_path)


def test_client_reads_bridge_config(tmp_path: Path) -> None:
    assert read_bridge_config(tmp_path) == (9201, "MusicaScript-Test.als")
    (tmp_path / "bridge.json").write_text(json.dumps({"port": 9333, "test_set_name": "A.als"}))
    assert read_bridge_config(tmp_path) == (9333, "A.als")
    (tmp_path / "bridge.json").write_text(json.dumps({"port": 11000, "test_set_name": "../a.als"}))
    assert read_bridge_config(tmp_path) == (9201, "MusicaScript-Test.als")


# ------------------------------------------------------------------ CLI
def test_cli_check_and_build(
    bridge: tuple[int, FakeSong], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    port, song = bridge
    assert main(["ableton", "check", "--port", str(port), "--json"]) == 0
    out = capsys.readouterr()
    data = json.loads(out.out)
    assert data["test_set"]["ok"] and data["capabilities"]["create_midi_clip"]
    assert "Render/export audio is manual" in out.err and "Saving the Set is manual" in out.err
    src = tmp_path / "t.msc"
    src.write_text(PIECE)
    assert main(["ableton", "build", str(src), "--port", str(port)]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["ok"] and "manual" in out.err
    assert [t.name for t in song.tracks][1:] == ["lead"]
    song.tracks[0].name = "Audio 1"  # sentinel gone
    assert main(["ableton", "check", "--port", str(port)]) == 1
    assert "REFUSED" in capsys.readouterr().out
    assert main(["ableton", "build", str(src), "--port", str(port)]) == 1
    assert "nothing was written" in capsys.readouterr().err
    assert len(song.tracks) == 2


def test_cli_check_without_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path))
    assert main(["ableton", "check"]) == 2
    err = capsys.readouterr().err
    assert "no session token" in err and "manual" in err


def test_cli_install_script(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ableton", "install-script"]) == 2
    err = capsys.readouterr().err
    assert "--dest is required" in err and "Remote Scripts" in err and "nothing was copied" in err
    dest = tmp_path / "User Library" / "Remote Scripts"
    assert main(["ableton", "install-script", "--dest", str(dest)]) == 0
    installed = dest / "MusicaScript"
    names = sorted(p.name for p in installed.iterdir())
    assert "__init__.py" in names and "surface.py" in names and "__pycache__" not in names
    assert main(["ableton", "install-script", "--dest", str(dest)]) == 2  # exists
    assert "--force" in capsys.readouterr().err
    assert main(["ableton", "install-script", "--dest", str(dest), "--force"]) == 0
    other = tmp_path / "other"
    (other / "MusicaScript").mkdir(parents=True)
    (other / "MusicaScript" / "__init__.py").write_text("someone else's script")
    assert main(["ableton", "install-script", "--dest", str(other), "--force"]) == 2
    assert (other / "MusicaScript" / "__init__.py").read_text() == "someone else's script"


# ------------------------------------------------------------------ layering
def test_runtime_ableton_never_imports_lang() -> None:
    """runtime.ableton reads IR (and the shared IR readers in export), never the language."""
    pkg = ROOT / "src" / "musicascript" / "runtime" / "ableton"
    allowed = ("musicascript.ir", "musicascript.export.timing", "musicascript.export.pitch")
    files = list(pkg.glob("*.py"))
    assert len(files) >= 5
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module.startswith("musicascript"):
                    assert node.module.startswith(allowed), (f.name, node.module)
            elif isinstance(node, ast.Import):
                assert not any(a.name.startswith("musicascript") for a in node.names), f.name
