"""Plugin runtime hardening: MIDI channel policy, worker isolation and confinement,
timeouts with fallback, host-library isolation. CI-safe (fake backends only)."""

from __future__ import annotations

import ast
import os
import random
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
from test_plugin_runtime import _ir, registry  # noqa: F401  (fixture re-export)

import musicascript.runtime.plugin.renderer as R
from musicascript.ir.models import ControlCurve, NoteEvent
from musicascript.runtime.plugin import (
    InProcessExecutor,
    PluginParamError,
    PluginTimeoutError,
    SubprocessExecutor,
    render,
)
from musicascript.runtime.plugin.base import PluginSpec
from musicascript.runtime.plugin.executor import Job
from musicascript.runtime.plugin.midi import (
    BEND_RANGE_SEMITONES,
    EXTRA_CHANNELS,
    TOLERANCE_CENTS,
    NoteSpec,
    _bend_value,
    freq_to_key,
    plan_midi,
)
from musicascript.runtime.standalone.renderer import RenderError

TESTS = (str(Path(__file__).parent),)
Q = 440.0 * 2 ** (0.5 / 12)  # a quarter tone above A4


# ---------------------------------------------------------------- M4: MIDI channel policy
def _chs(plan, status: int) -> list[int]:  # type: ignore[no-untyped-def]
    return [m.data[0] & 0x0F for m in plan.messages if m.data[0] & 0xF0 == status]


def test_midi_mapping_from_hz() -> None:
    assert freq_to_key(440.0) == (69, pytest.approx(0.0))
    key, cents = freq_to_key(Q)
    assert key in (69, 70) and abs(cents) == pytest.approx(50.0)
    with pytest.raises(PluginParamError, match="MIDI key range"):
        plan_midi([NoteSpec(0.0, 0.1, 20000.0, 1.0)], 1000, 1000)


@pytest.mark.parametrize("freq", [5e-324, 1e-322, 2.2e-321])
def test_denormal_freq_is_a_plugin_param_error_not_a_math_error(freq: float) -> None:
    """#159: below about 2.2e-321 Hz `freq / 440` underflows to 0 and plan_midi raised a raw
    "math domain error". External IR only requires freq > 0."""
    key, _ = freq_to_key(freq)
    assert key < -12_000
    with pytest.raises(PluginParamError, match="outside the MIDI key range"):
        plan_midi([NoteSpec(0.0, 0.1, freq, 1.0)], 1000, 1000)


def test_sequential_12edo_notes_stay_on_one_channel() -> None:
    plan = plan_midi([NoteSpec(i * 0.5, 0.4, 440.0, 1.0) for i in range(4)], 1000, 3000)
    assert set(_chs(plan, 0x90)) == {0} and set(_chs(plan, 0x80)) == {0}
    assert _chs(plan, 0xE0) == [] and _chs(plan, 0xB0) == []
    assert plan.channels_used == [1]


def test_12edo_chord_on_channel_one_without_bends() -> None:
    plan = plan_midi([NoteSpec(0, 1, f, 1) for f in (261.6256, 329.6276, 391.9954)], 1000, 2000)
    assert _chs(plan, 0x90) == [0, 0, 0] and _chs(plan, 0xE0) == []
    assert plan.microtonal_notes == plan.overlapping_bent_notes == 0


def test_lone_microtonal_note_bends_channel_one_and_resets() -> None:
    plan = plan_midi([NoteSpec(0, 0.4, Q, 1), NoteSpec(0.5, 0.4, 440.0, 1)], 1000, 2000)
    assert set(_chs(plan, 0x90)) == {0}
    bends = [m for m in plan.messages if m.data[0] == 0xE0]
    assert [b.frame for b in bends] == [0, 500]
    assert bends[1].data[1:] == bytes([0x00, 0x40])  # centre again before the 12-EDO note
    rpn = [m.data[1:] for m in plan.messages if m.data[0] == 0xB0]
    assert rpn == [
        bytes([101, 0]),
        bytes([100, 0]),
        bytes([6, 2]),
        bytes([38, 0]),
        bytes([101, 127]),
        bytes([100, 127]),
    ]
    assert plan.microtonal_notes == 1 and plan.overlapping_bent_notes == 0


RPN0 = [bytes(d) for d in ([101, 0], [100, 0], [6, BEND_RANGE_SEMITONES], [38, 0])]
RPN0 += [bytes([101, 127]), bytes([100, 127])]


def _written(notes: list[NoteSpec], sr: int, n: int) -> list[tuple[int, int, int, int]]:
    """(on, key, bend, off) of each written note that should sound, in frames."""
    out = []
    for nt in notes:
        on = int(nt.start * sr)
        if on >= n or round(nt.velocity * 127) <= 0:
            continue
        key, cents = freq_to_key(nt.freq)
        b = 8192 if abs(cents) <= TOLERANCE_CENTS else _bend_value(cents)
        out.append((on, key, b, min(n, max(on + 1, int((nt.start + nt.dur) * sr)))))
    return out


def _check_bends(plan, notes: list[NoteSpec], sr: int, n: int) -> None:  # type: ignore[no-untyped-def]
    """Replay `plan` as an MPE lower zone would: channel 1's notes and bend apply to the zone.

    - Each note-on is matched to one written note by frame, key *and* the bend set on its
      channel (per note: two notes with one key and start but different bends differ).
    - RPN 0 (bend range) is complete on a channel before its first bend.
    - No bend changes on a channel while one of its notes sounds.
    - Either everything is on channel 1 (single-channel plan) or channel 1 carries nothing
      at all (multi-channel plan, #205); channel 10 is never used.
    - No hanging notes: no second note-on of a sounding (channel, key), no note-off without
      a note-on, and every note-on has a note-off unless its note lasts until frame `n`.
    - Written notes that were not played are exactly `plan.dropped_notes`."""
    written = _written(notes, sr, n)
    todo = Counter((on, key, b) for on, key, b, _ in written)
    lasts = {(on, key, b) for on, key, b, off in written if off >= n}
    bend = [8192] * 16
    cc: dict[int, list[bytes]] = {}
    sounding: dict[tuple[int, int], tuple[int, int, int]] = {}  # (ch, key) -> written note
    frames = [m.frame for m in plan.messages]
    assert frames == sorted(frames) and all(0 <= f < n for f in frames)
    chans = {m.data[0] & 0x0F for m in plan.messages}
    assert chans <= {0} or 0 not in chans, f"channel 1 mixed with member channels: {chans}"
    assert 9 not in chans
    for m in plan.messages:
        st, ch = m.data[0] & 0xF0, m.data[0] & 0x0F
        if st == 0x90:
            note = (m.frame, m.data[1], bend[ch])
            assert todo[note] > 0, f"note-on {note} on ch {ch + 1} matches no written note"
            todo[note] -= 1
            assert (ch, m.data[1]) not in sounding, f"double note-on {note}, ch {ch + 1}"
            sounding[(ch, m.data[1])] = note
        elif st == 0x80:
            assert sounding.pop((ch, m.data[1]), None), f"stray note-off at {m.frame}"
        elif st == 0xB0:
            cc.setdefault(ch, []).append(m.data[1:])
        elif st == 0xE0:
            assert cc.get(ch, [])[:6] == RPN0, f"bend before RPN 0 on ch {ch + 1}"
            assert not any(c == ch for c, _ in sounding), f"bend under a sounding note, ch {ch}"
            bend[ch] = m.data[1] | m.data[2] << 7
    hanging = [k for k, note in sounding.items() if note not in lasts]
    assert not hanging, f"hanging notes (ch, key): {hanging}"
    assert sum(todo.values()) == plan.dropped_notes


def test_mpe_lone_microtonal_note_never_bends_the_master_channel() -> None:
    """#193: a lone microtonal note followed by overlapping ones. Channel 1 is the MPE
    lower-zone master; a bend left on it would detune the member notes sounding later."""
    notes = [
        NoteSpec(0.0, 0.4, Q, 1),  # lone microtonal note
        NoteSpec(0.5, 1.0, 440.0 * 2 ** (3.3 / 12), 1),  # overlapping microtonal notes
        NoteSpec(0.5, 1.0, 440.0 * 2 ** (7.25 / 12), 1),
        NoteSpec(0.5, 1.0, 440.0, 1),  # 12-EDO note: a member channel too (#205)
        NoteSpec(1.6, 0.3, 440.0 * 2 ** (-4.4 / 12), 1),  # another lone microtonal note
    ]
    plan = plan_midi(notes, 1000, 2000)
    assert 0 not in _chs(plan, 0xE0) and 0 not in _chs(plan, 0xB0)  # no bend, no RPN on ch 1
    assert 0 not in _chs(plan, 0x90)  # and no notes (#205)
    ons = [(m.frame, m.data[0] & 0x0F) for m in plan.messages if m.data[0] & 0xF0 == 0x90]
    assert all(ch != 0 for f, ch in ons if f in (0, 1600))  # lone notes on member channels
    assert plan.microtonal_notes == 4 and plan.overlapping_bent_notes == 2
    assert 1 not in plan.channels_used and 10 not in plan.channels_used
    _check_bends(plan, notes, 1000, 2000)


def test_mpe_bends_are_set_before_note_on_and_never_disturbed() -> None:
    """Many overlapping and lone microtonal notes, including voice stealing pressure."""
    notes = [NoteSpec(0.1 * i, 0.25, 300.0 * 2 ** ((i * 1.37) / 12), 1) for i in range(40)]
    notes += [NoteSpec(5.0 + i, 0.5, 500.0 * 2 ** ((i + 0.3) / 12), 1) for i in range(3)]
    plan = plan_midi(notes, 100, 900)
    assert plan.overlapping_bent_notes > 0 and 0 not in _chs(plan, 0xE0)
    assert plan.stolen_voices == 0
    _check_bends(plan, notes, 100, 900)


def test_single_channel_plan_is_unchanged_when_overlaps_are_12edo() -> None:
    """Without any overlapping microtonal note the plan stays on channel 1 (single-channel
    and omni instruments): the lone microtonal note is bent there and reset before the next
    note, exactly as before #193."""
    notes = [NoteSpec(0, 0.4, Q, 1)] + [NoteSpec(0.5, 1, f, 1) for f in (440.0, 554.3653)]
    plan = plan_midi(notes, 1000, 2000)
    assert plan.channels_used == [1] and plan.overlapping_bent_notes == 0
    bends = [(m.frame, m.data) for m in plan.messages if m.data[0] & 0xF0 == 0xE0]
    assert [f for f, _ in bends] == [0, 500] and bends[1][1] == bytes([0xE0, 0x00, 0x40])
    _check_bends(plan, notes, 1000, 2000)


def test_overlapping_microtonal_note_gets_its_own_channel() -> None:
    notes = [NoteSpec(0, 1, 440.0, 1), NoteSpec(0, 1, Q, 1), NoteSpec(0, 1, 659.2551, 1)]
    plan = plan_midi(notes, 1000, 2000)
    # 12-EDO notes go to a member channel too (channel 1 stays empty); with channels free
    # each note gets its own (#212)
    assert sorted(_chs(plan, 0x90)) == [1, 2, 3]
    (bent,) = _chs(plan, 0xE0)  # only the microtonal note's channel is bent
    assert plan.overlapping_bent_notes == 1 and plan.channels_used == [2, 3, 4]
    first_bend = next(i for i, m in enumerate(plan.messages) if m.data[0] == 0xE0 | bent)
    assert any(m.data[0] == 0xB0 | bent for m in plan.messages[:first_bend])  # RPN 0 first
    _check_bends(plan, notes, 1000, 2000)


def test_midi_stealing_retrigger_and_silent_notes() -> None:
    notes = [NoteSpec(0.0, 1.0, 440.0 * 2 ** ((i + 0.5) / 12), 0.5) for i in range(16)]
    notes.append(NoteSpec(0.0, 1.0, 220.0, 0.0))  # velocity 0: skipped, not played at 1
    notes += [NoteSpec(0.0, 1.0, 329.6276, 0.5), NoteSpec(0.5, 1.0, 329.6276, 0.5)]  # same key
    plan = plan_midi(notes, 100, 300)
    assert plan.skipped_silent_notes == 1
    # 14 member channels for 17 overlapping notes: the bent ones share a channel with the
    # same bend instead of stealing a voice that starts on the same frame (#205)
    assert plan.stolen_voices == 0 and plan.dropped_notes == 0
    assert plan.retriggered_notes == 1
    assert 10 not in plan.channels_used  # GM drum channel unused
    frames = [m.frame for m in plan.messages]
    assert frames == sorted(frames) and max(frames) < 300
    ons = sum(m.data[0] & 0xF0 == 0x90 for m in plan.messages)
    offs = sum(m.data[0] & 0xF0 == 0x80 for m in plan.messages)
    assert ons == offs == 18
    _check_bends(plan, notes, 100, 300)


def test_report_carries_channel_policy(registry: dict[str, str]) -> None:  # noqa: F811
    res = render(_ir(registry["id"]), sr=22050, executor=InProcessExecutor(_fake()))
    inst = res.report["plugins"][0]  # type: ignore[index]
    assert inst["channels_used"] == [1] and inst["overlapping_bent_notes"] == 0
    assert inst["microtonal_notes"] == 1


def _fake():  # type: ignore[no-untyped-def]
    from _plugin_fakes import FakeBackend

    return FakeBackend()


# ---------------------------------------------------------------- M1: timeout -> fallback
def test_hung_plugin_falls_back_once(
    registry: dict[str, str],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(R, "MAX_RENDER_SECONDS_WALL", 20.0)
    monkeypatch.setattr(R, "PLUGIN_JOB_TIMEOUT_S", 2.0)
    ir = _ir(registry["id"])
    tr = ir.tracks[0]
    ir = ir.model_copy(update={"tracks": [tr, tr.model_copy(update={"id": "t2"})]})
    ex = SubprocessExecutor("_plugin_fakes:HangBackend", TESTS)
    t0 = time.monotonic()
    res = render(ir, sr=22050, executor=ex, fallback="standalone")
    took = time.monotonic() - t0
    fbs = res.report["fallbacks"]
    # instrument hangs once (cached for the 2nd track), effect hangs once (cached for stems)
    assert [(f["device"], f["substitute"]) for f in fbs] == [  # type: ignore[union-attr]
        ("keys", "synth.sine"),
        ("amp", "bypass"),
    ]
    assert all("did not finish" in f["reason"] for f in fbs)  # type: ignore[union-attr]
    assert took < 2 * 2.0 + 10
    assert np.sqrt(np.mean(res.mix**2)) > 1e-3 and set(res.stems) == {"t1", "t2"}


def test_hung_plugin_without_fallback_is_an_error(
    registry: dict[str, str],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(R, "PLUGIN_JOB_TIMEOUT_S", 1.0)
    ex = SubprocessExecutor("_plugin_fakes:HangBackend", TESTS)
    with pytest.raises(RenderError, match="unavailable.*did not finish within 1 s"):
        render(_ir(registry["id"]), sr=22050, executor=ex)


# ---------------------------------------------------------------- M2/M3/M8: the worker
def _job(n: int = 10, name: str = "x") -> Job:
    spec = PluginSpec(asset_id="x", format="au", name=name, component="Ex: Gain")
    return Job(spec, "effect", "amp", {}, [], 22050, n, audio=np.zeros((n, 2)))


def test_worker_ignores_modules_in_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "HIJACKED"
    (tmp_path / "numpy.py").write_text(f"open({str(marker)!r}, 'w').write('x')\n")
    monkeypatch.chdir(tmp_path)
    res = SubprocessExecutor("_plugin_fakes:FakeBackend", TESTS).run(_job(), timeout=60)
    assert res.backend == "fake" and not marker.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="write confinement uses sandbox-exec")
def test_worker_cannot_write_outside_its_job_dir(tmp_path: Path) -> None:
    target = tmp_path / "escaped.txt"
    ex = SubprocessExecutor("_plugin_fakes:WriterBackend", TESTS)
    res = ex.run(_job(name=str(target)), timeout=60)
    assert res.backend == "writer" and not target.exists()


def test_worker_env_is_allow_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "do-not-leak")
    ex = SubprocessExecutor("_plugin_fakes:FakeBackend", TESTS)
    env = ex._env(tmp_path)
    assert "SECRET_TOKEN" not in env and env["HOME"].startswith(str(tmp_path))
    assert env["TMPDIR"].startswith(str(tmp_path)) and env["XDG_CONFIG_HOME"].startswith(
        str(tmp_path)
    )
    assert ex._cmd(tmp_path)[-4:-1] == ["-P", "-m", "musicascript.runtime.plugin.worker"]


def test_timeout_kills_helper_processes(tmp_path: Path) -> None:
    pidfile = tmp_path / "helper.pid"
    ex = SubprocessExecutor("_plugin_fakes:SpawnHangBackend", TESTS, confine=False)
    with pytest.raises(PluginTimeoutError):
        ex.run(_job(name=str(pidfile)), timeout=3)
    pid = int(pidfile.read_text())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_large_audio_goes_through_files(registry: dict[str, str]) -> None:  # noqa: F811
    n = 22050 * 30
    job = _job(n)
    job.audio = np.full((n, 2), 0.25)
    job.params = {"output_gain": 2.0}
    res = SubprocessExecutor("_plugin_fakes:FakeBackend", TESTS).run(job, timeout=60)
    assert res.audio is not None and res.audio.dtype == np.float32
    assert np.allclose(res.audio, 0.5)


# ---------------------------------------------------------------- M5/M6: isolation, params
HOST_LIBS = {"pedalboard", "dawdreamer", "AVFoundation", "Foundation", "objc", "PyObjCTools"}
SRC = Path(__file__).resolve().parents[1] / "src" / "musicascript"
HOSTS = SRC / "runtime" / "plugin" / "hosts"


def _imports(path: Path) -> list[str]:
    """Absolute module names imported by `path` (relative imports resolved)."""
    parts = path.relative_to(SRC.parent).with_suffix("").parts
    pkg = list(parts if path.name == "__init__.py" else parts[:-1])
    if path.name == "__init__.py":
        pkg = pkg[:-1]
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - node.level + 1]
                mod = ".".join([*base, node.module] if node.module else base)
            else:
                mod = node.module or ""
            out.append(mod)
            out += [f"{mod}.{a.name}" for a in node.names]
    return out


def test_imports_resolver_resolves_relative_imports() -> None:
    mods = _imports(SRC / "runtime" / "plugin" / "params.py")
    assert "musicascript.runtime.plugin.base" in mods  # from .base import ...
    mods = _imports(HOSTS / "avfoundation.py")
    assert "musicascript.runtime.plugin.base" in mods  # from ..base import ...


def test_no_module_outside_hosts_imports_a_host_library() -> None:
    checked = 0
    for path in SRC.rglob("*.py"):
        if path.is_relative_to(HOSTS):
            continue
        checked += 1
        for mod in _imports(path):
            assert mod.split(".")[0] not in HOST_LIBS, (path.name, mod)
            assert not mod.startswith("musicascript.runtime.plugin.hosts"), (path.name, mod)
        text = path.read_text(encoding="utf-8")
        if "plugin.hosts." in text:  # only the backend table may name host modules
            assert path.name == "executor.py" and text.count("plugin.hosts.") == 2
    assert checked > 20


def test_render_does_not_load_host_libraries(registry: dict[str, str]) -> None:  # noqa: F811
    code = "\n".join(
        [
            "import sys",
            f"sys.path.insert(0, {TESTS[0]!r})",
            "from test_plugin_runtime import _ir",
            "from _plugin_fakes import FakeBackend",
            "import musicascript.cli",
            "from musicascript.runtime.plugin import InProcessExecutor, render",
            f"r = render(_ir({registry['id']!r}), sr=22050,"
            " executor=InProcessExecutor(FakeBackend()))",
            "assert r.report['plugins']",
            f"libs = {sorted(HOST_LIBS)!r}",
            "bad = sorted(m for m in sys.modules if m.split('.')[0] in libs"
            " or m.startswith('musicascript.runtime.plugin.hosts'))",
            "assert not bad, bad",
        ]
    )
    subprocess.run([sys.executable, "-c", code], check=True, env=dict(os.environ))


def test_pedalboard_value_errors_are_param_errors() -> None:
    from musicascript.runtime.plugin.hosts.pedalboard_host import PedalboardPlugin

    class Stub:
        parameters: dict[str, object] = {}

    p = PedalboardPlugin(Stub())

    class Rejecting:
        def __setattr__(self, k: str, v: object) -> None:
            raise ValueError("enum parameter")

    p.plugin = Rejecting()
    with pytest.raises(PluginParamError, match="rejected"):
        p._set("mode", 1.0)


# ---------------------------------------------------------------- minor: pan on stereo
def test_pan_is_a_balance_on_plugin_stereo_output(registry: dict[str, str]) -> None:  # noqa: F811
    pan = ControlCurve(target="pan", points=[(0.0, 1.0)])
    events = [NoteEvent(start=0.0, dur=0.9, freq=440.0, velocity=1.0)]
    res = render(_ir(registry["id"], controls=[pan], events=events), sr=22050,
                 executor=InProcessExecutor(_fake()))  # fmt: skip
    left, right = np.abs(res.mix[:, 0]).max(), np.abs(res.mix[:, 1]).max()
    assert right > 0.1 and left < 0.6 * right  # dry left is muted; reverb tail leaks a bit


def _cents(f: float, cents: float) -> float:
    return f * 2 ** (cents / 1200)


def test_stealing_never_moves_note_offs_of_finished_notes() -> None:
    c = 2 ** (0.5 / 12)
    k = len(EXTRA_CHANNELS)
    notes = [NoteSpec(0.0, 1.0, 200 * 2 ** (i / 12) * c, 1) for i in range(k)]  # 0-1 s
    # 1-3 s, each with its own bend, so no channel can be shared
    notes += [NoteSpec(1.0, 2.0, _cents(800 * 2 ** (i / 12), 10 + 5 * i), 1) for i in range(k)]
    notes.append(NoteSpec(2.0, 0.5, _cents(3000, -45), 1))  # forces one steal at 2 s
    plan = plan_midi(notes, 100, 400)
    assert plan.stolen_voices == 1 and plan.dropped_notes == 0
    _check_bends(plan, notes, 100, 400)
    first = {
        (m.data[0] & 15, m.data[1])
        for m in plan.messages
        if m.data[0] & 0xF0 == 0x90 and m.frame == 0
    }
    offs = [
        m.frame
        for m in plan.messages
        if m.data[0] & 0xF0 == 0x80 and (m.data[0] & 15, m.data[1]) in first
    ]
    assert len(offs) == k and set(offs) == {100}


def _distinct(count: int, start: float = 0.0, dur: float = 1.0) -> list[NoteSpec]:
    """`count` overlapping notes, each with a pitch bend of its own (+3, +6, ... cents)."""
    return [NoteSpec(start, dur, _cents(220 * 2 ** (i / 12), 3 + 3 * i), 1) for i in range(count)]


def test_issue_205_repro_has_no_hanging_notes() -> None:
    """#205: 16 notes at +30 cents on one frame used to steal two voices that started on the
    same frame; their note-offs sorted before their note-ons, so keys 69 and 83 hung on
    channel 2. They now share channels already bent to +30 cents."""
    notes = [NoteSpec(0.0, 1.0, 440 * 2 ** ((i * 100 + 30) / 1200), 1) for i in range(16)]
    plan = plan_midi(notes, 100, 200)
    assert plan.stolen_voices == 0 and plan.dropped_notes == 0
    assert sum(m.data[0] & 0xF0 == 0x90 for m in plan.messages) == 16
    assert sum(m.data[0] & 0xF0 == 0x80 for m in plan.messages) == 16
    _check_bends(plan, notes, 100, 200)


def test_same_frame_notes_beyond_the_channels_are_dropped_not_stolen() -> None:
    """More distinct bends on one frame than member channels: no voice that starts on this
    frame is stolen; the extra notes are dropped and reported."""
    k = len(EXTRA_CHANNELS)
    notes = _distinct(k + 3)
    plan = plan_midi(notes, 100, 300)
    assert plan.stolen_voices == 0 and plan.dropped_notes == 3
    assert sum(m.data[0] & 0xF0 == 0x90 for m in plan.messages) == k
    _check_bends(plan, notes, 100, 300)


def test_staggered_starts_steal_the_older_voice() -> None:
    k = len(EXTRA_CHANNELS)
    notes = _distinct(k, 0.0, 2.0) + [NoteSpec(0.5, 0.5, _cents(1000, -41), 1)]
    plan = plan_midi(notes, 100, 300)
    assert plan.stolen_voices == 1 and plan.dropped_notes == 0
    offs = [m.frame for m in plan.messages if m.data[0] & 0xF0 == 0x80]
    assert offs.count(50) == 1  # the stolen voice ends where the new note starts
    _check_bends(plan, notes, 100, 300)
    # a later start on the same frame as other new notes: only older voices are stolen
    notes += [NoteSpec(0.5, 0.5, _cents(1100, -21 - i), 1) for i in range(k + 2)]
    plan = plan_midi(notes, 100, 300)
    assert plan.stolen_voices == k and plan.dropped_notes == 3
    _check_bends(plan, notes, 100, 300)


def test_more_than_15_simultaneous_notes() -> None:
    """A 24-note 12-EDO cluster and 13 microtonal notes on one frame: the 12-EDO notes share
    one member channel at bend 8192, each microtonal note gets its own, channel 1 stays
    empty and nothing is dropped. One more bend than channels is dropped, not stolen."""
    k = len(EXTRA_CHANNELS)
    notes = [NoteSpec(0.0, 1.0, 110 * 2 ** (i / 12), 1) for i in range(24)] + _distinct(k - 1)
    plan = plan_midi(notes, 100, 300)
    assert plan.dropped_notes == plan.stolen_voices == 0
    assert plan.channels_used == sorted(c + 1 for c in EXTRA_CHANNELS)
    assert sum(m.data[0] & 0xF0 == 0x90 for m in plan.messages) == 24 + k - 1
    _check_bends(plan, notes, 100, 300)
    plan = plan_midi(notes + [NoteSpec(0.0, 1.0, _cents(3000, -45), 1)], 100, 300)
    assert plan.dropped_notes == 1 and plan.stolen_voices == 0


def test_one_key_two_bends_on_one_frame_are_two_notes() -> None:
    """440 Hz and 441 Hz are both key 69 at the same start: the check keys bends per note."""
    notes = [NoteSpec(0.0, 1.0, 440.0, 1), NoteSpec(0.0, 1.0, 441.0, 1)]
    plan = plan_midi(notes, 100, 300)
    assert sorted(_chs(plan, 0x90)) == [1, 2]
    _check_bends(plan, notes, 100, 300)


def test_identical_notes_on_one_frame_are_merged() -> None:
    """Single-channel: a repeated key on one frame would send two note-ons before one
    note-off; it is merged into one note that ends at the later end."""
    notes = [NoteSpec(0.0, 0.5, 440.0, 1), NoteSpec(0.0, 1.0, 440.0, 0.5)]
    plan = plan_midi(notes, 100, 300)
    assert plan.dropped_notes == 1 and plan.channels_used == [1]
    assert [(m.frame, m.data[0]) for m in plan.messages] == [(0, 0x90), (100, 0x80)]
    _check_bends(plan, notes, 100, 300)


def _random_notes(rng: random.Random) -> list[NoteSpec]:
    dense = rng.random() < 0.3  # many distinct bends on few frames: drops and steals
    grid = [0.0, 0.5] if dense else [0.0, 0.25, 0.5, 1.0]
    notes = []
    for _ in range(rng.randint(1, 40)):
        start = rng.choice(grid) if dense or rng.random() < 0.6 else rng.uniform(0.0, 2.5)
        if dense:
            cents = rng.uniform(-49, 49)
        else:
            cents = rng.choice([0, 0, 0, 0.4, 7, -13, 30, 50]) if rng.random() < 0.6 else 0
            cents += rng.choice([0, rng.uniform(-49, 49)])
        freq = 440 * 2 ** ((rng.randint(-30, 30) * 100 + cents) / 1200)
        dur = rng.choice([0.0, 0.25, 1.0, rng.uniform(0, 3)])
        notes.append(NoteSpec(start, dur, freq, rng.choice([1.0, 0.5, 0.0, 0.01])))
    return notes


def _on_channels(plan, frame: int) -> dict[int, list[int]]:  # type: ignore[no-untyped-def]
    """Channel (0-based) -> keys of the note-ons sent on `frame`."""
    out: dict[int, list[int]] = {}
    for m in plan.messages:
        if m.data[0] & 0xF0 == 0x90 and m.frame == frame:
            out.setdefault(m.data[0] & 0x0F, []).append(m.data[1])
    return out


@pytest.mark.parametrize("size", [2, 7, 13, len(EXTRA_CHANNELS)])
def test_12edo_chord_gets_one_channel_per_note_while_channels_are_free(size: int) -> None:
    """#212: MPE synths that play member channels monophonically cut shared notes. Two
    overlapping microtonal notes make the plan multi-channel; the later 12-EDO chord of up
    to 14 notes, with every member channel free and no microtonal note to come, gets one
    channel per note."""
    notes = [NoteSpec(0.0, 0.5, _cents(300, 20), 1), NoteSpec(0.0, 0.5, _cents(500, -30), 1)]
    notes += [NoteSpec(1.0, 1.0, 110 * 2 ** (i / 12), 1) for i in range(size)]
    plan = plan_midi(notes, 100, 300)
    chord = _on_channels(plan, 100)
    assert len(chord) == size and all(len(keys) == 1 for keys in chord.values())
    assert 0 not in chord and plan.stolen_voices == plan.dropped_notes == 0
    _check_bends(plan, notes, 100, 300)


def test_12edo_notes_share_only_under_pressure() -> None:
    """#212: 13 12-EDO notes and 3 microtonal notes with their own bends on one frame. The
    12-EDO notes take free channels only while more are free than the 3 microtonal notes
    still to come need, then share; each microtonal note still gets a channel of its own."""
    notes = [NoteSpec(0.0, 1.0, 110 * 2 ** (i / 12), 1) for i in range(13)]  # keys 45-57
    notes += [NoteSpec(0.0, 1.0, _cents(880 * 2 ** (i / 12), 10 + 10 * i), 1) for i in range(3)]
    plan = plan_midi(notes, 100, 300)
    assert plan.stolen_voices == plan.dropped_notes == 0
    chans = _on_channels(plan, 0)
    micro = {c for c, keys in chans.items() if keys[0] >= 81}
    assert len(micro) == 3 and all(len(chans[c]) == 1 for c in micro)
    assert len(chans) == len(EXTRA_CHANNELS)  # 11 channels for 13 12-EDO notes: 2 share
    assert sum(len(chans[c]) for c in chans if c not in micro) == 13
    _check_bends(plan, notes, 100, 300)


def _replayed_shared(plan) -> int:  # type: ignore[no-untyped-def]
    """Note-ons sent while another note sounds on their channel, replayed from the wire."""
    sounding: Counter[int] = Counter()
    keys: set[tuple[int, int]] = set()
    count = 0
    for m in plan.messages:
        st, ch, key = m.data[0] & 0xF0, m.data[0] & 0x0F, m.data[1]
        if st == 0x90:
            count += sounding[ch] > 0
            sounding[ch] += 1
            keys.add((ch, key))
        elif st == 0x80 and (ch, key) in keys:
            keys.discard((ch, key))
            sounding[ch] -= 1
    return count


def test_shared_notes_ignore_a_voice_retriggered_on_the_same_frame() -> None:
    """#212 review: key 62 sounds alone on the only channel left at bend 8192; at 0.5 s key
    60 joins it, then key 62 restarts and ends the old 62 on that frame. On the wire the old
    62 ends first, so only the new 62 starts beside a sounding note: 1 shared note, not 2."""
    k = len(EXTRA_CHANNELS)
    notes = [NoteSpec(0.0, 2.0, _cents(880 * 2 ** (i / 12), 3 + 3 * i), 1) for i in range(k - 1)]
    notes += [NoteSpec(0.0, 2.0, 293.6648, 1)]  # key 62
    notes += [NoteSpec(0.5, 1.0, 261.6256, 1), NoteSpec(0.5, 1.0, 293.6648, 1)]  # 60, 62
    plan = plan_midi(notes, 100, 300)
    assert plan.retriggered_notes == 1 and plan.stolen_voices == plan.dropped_notes == 0
    assert plan.shared_notes == _replayed_shared(plan) == 1
    _check_bends(plan, notes, 100, 300)


def _dense_notes(rng: random.Random) -> list[NoteSpec]:
    """Many long overlapping notes at continuous start times (no bursts on one frame)."""
    notes = []
    for _ in range(rng.randint(8, 30)):
        cents = rng.choice([0.0, 0.0, 0.0, 12.0, -25.0, rng.uniform(-49, 49)])
        freq = 440 * 2 ** ((rng.randint(-24, 24) * 100 + cents) / 1200)
        notes.append(NoteSpec(rng.uniform(0, 2.0), rng.uniform(0.3, 3.5), freq, 1.0))
    return notes


def _burst_notes(rng: random.Random) -> list[NoteSpec]:
    """Large chords on a few frames: 12-EDO and microtonal notes, many on one frame."""
    notes = []
    for start in rng.sample([0.0, 0.3, 0.6, 1.0, 1.5], rng.randint(1, 4)):
        for _ in range(rng.randint(3, 20)):
            cents = rng.choice([0.0, 0.0, 30.0, rng.uniform(-49, 49)])
            freq = 440 * 2 ** ((rng.randint(-24, 24) * 100 + cents) / 1200)
            notes.append(NoteSpec(start, rng.uniform(0.2, 2.5), freq, 1.0))
    return notes


def test_review_repro_steals_no_more_than_before() -> None:
    """#212 review: long 12-EDO notes that each passed the reserve test used up the channels
    a later microtonal note needed, so the spread plan stole a voice the packed plan did
    not. The packed plan is used then."""
    hz = [880.0, 466.1638, 880.0, 244.1053, 440.0, 261.6256, 244.1053, 365.7447, 783.9909,
          895.3821, 597.5959, 774.986, 895.3821, 217.4731, 451.5869]  # fmt: skip
    timing = [(0.0, 3.4), (0.0, 1.8), (0.0, 1.8), (0.0, 2.6), (0.0, 2.7), (0.1, 1.5),
              (0.4, 2.1), (0.5, 1.5), (0.6, 1.6), (0.6, 1.2), (0.7, 2.9), (0.9, 3.5),
              (1.2, 1.5), (1.2, 2.4), (1.3, 2.8)]  # fmt: skip
    notes = [NoteSpec(s, d, f, 1) for (s, d), f in zip(timing, hz, strict=True)]
    plan = plan_midi(notes, 10, 200)
    assert plan.stolen_voices == plan.dropped_notes == 0
    _check_bends(plan, notes, 10, 200)


@pytest.mark.parametrize("gen", [_random_notes, _dense_notes, _burst_notes])
def test_spreading_never_steals_drops_or_shares_more_than_before(gen) -> None:  # type: ignore[no-untyped-def]
    """#212: per plan, never more stolen voices, dropped notes or shared notes than the
    pre-#212 planner (frozen copy), and single-channel plans are byte-identical to it."""
    import _midi_plan_main_ref as ref

    rng = random.Random(212)
    totals = Counter()  # type: ignore[var-annotated]
    for _ in range(400):
        notes = gen(rng)
        plan = plan_midi(notes, 100, 300)
        old = ref.plan_midi([ref.NoteSpec(*vars(x).values()) for x in notes], 100, 300)
        _check_bends(plan, notes, 100, 300)
        assert plan.shared_notes == (_replayed_shared(plan) if 1 not in plan.channels_used else 0)
        if old.channels_used in ([], [1]):
            assert plan.messages == old.messages and plan.channels_used == old.channels_used
            continue
        assert plan.stolen_voices <= old.stolen_voices
        assert plan.dropped_notes <= old.dropped_notes
        assert plan.shared_notes <= _replayed_shared(old)
        totals["multi"] += 1
        totals["shared"] += plan.shared_notes
        totals["shared_before"] += _replayed_shared(old)
    assert totals["multi"] > 100
    assert totals["shared"] < totals["shared_before"]  # spreading does reduce sharing


def test_random_plans_never_hang_or_mistune() -> None:
    """About 500 random plans (fixed seed): sparse and dense, 12-EDO and microtonal."""
    rng = random.Random(205)
    stolen = dropped = 0
    for _ in range(500):
        notes = _random_notes(rng)
        plan = plan_midi(notes, 100, 300)
        _check_bends(plan, notes, 100, 300)
        stolen += plan.stolen_voices > 0
        dropped += plan.dropped_notes > 0
    assert stolen > 10 and dropped > 10  # the fuzz reaches both paths


# ---------------------------------------------------------------- #48: sandbox-exec failure mode
def _fake_sandbox_exec(tmp_path: Path, body: str) -> tuple[str, Path]:
    """A stand-in for /usr/bin/sandbox-exec that logs each call, then runs `body`."""
    log = tmp_path / "calls.log"
    tool = tmp_path / "fake-sandbox-exec"
    tool.write_text(f'#!/bin/sh\necho call >> "{log}"\n{body}\n')
    tool.chmod(0o755)
    return str(tool), log


BROKEN_SANDBOXES = {
    "missing": None,
    "fails": "exit 71",  # e.g. "sandbox_apply: Operation not permitted"
    "unconfined": 'shift 2\nexec "$@"',  # runs the command but enforces nothing
}


@pytest.mark.parametrize("kind", sorted(BROKEN_SANDBOXES))
def test_broken_sandbox_exec_refuses_every_plugin_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import musicascript.runtime.plugin.executor as E

    body = BROKEN_SANDBOXES[kind]
    if body is None:
        tool, log = str(tmp_path / "no-such-sandbox-exec"), tmp_path / "calls.log"
    else:
        tool, log = _fake_sandbox_exec(tmp_path, body)
    monkeypatch.setattr(E, "SANDBOX_EXEC", tool)
    ex = SubprocessExecutor("_plugin_fakes:FakeBackend", TESTS, confine=True)
    for _ in range(2):
        with pytest.raises(E.ConfinementUnavailableError, match="refused rather than run"):
            ex.run(_job(), timeout=30)
    # only the probe ever ran (once, cached); the plugin worker was never started
    calls = log.read_text().splitlines() if log.exists() else []
    assert len(calls) == (0 if body is None else 1)


def test_broken_sandbox_exec_falls_back_or_fails_cleanly(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import musicascript.runtime.plugin.executor as E

    tool, _ = _fake_sandbox_exec(tmp_path, 'shift 2\nexec "$@"')
    monkeypatch.setattr(E, "SANDBOX_EXEC", tool)
    ex = SubprocessExecutor("_plugin_fakes:FakeBackend", TESTS, confine=True)
    with pytest.raises(RenderError, match="write confinement"):
        render(_ir(registry["id"]), sr=22050, executor=ex)
    res = render(_ir(registry["id"]), sr=22050, executor=ex, fallback="standalone")
    fbs = res.report["fallbacks"]
    assert [f["substitute"] for f in fbs] == ["synth.sine", "bypass"]  # type: ignore[attr-defined]
    assert res.report["plugins"] == []  # nothing ran through the plugin host


@pytest.mark.skipif(sys.platform != "darwin", reason="write confinement uses sandbox-exec")
def test_real_sandbox_exec_passes_the_probe() -> None:
    from musicascript.runtime.plugin.executor import _probe_confinement

    assert _probe_confinement("/usr/bin/sandbox-exec") is None


def test_worker_dies_with_its_parent(tmp_path: Path) -> None:
    """An API render job that is cancelled is SIGKILLed with its own process group; the
    plugin worker (its own session) and the plugin's helpers must not outlive it, and the
    job dir (job.pkl names the plugin path; the audio is the user's) must not stay behind."""
    pidfile = tmp_path / "helper.pid"
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    code = (
        "import sys; sys.path[:0] = sys.argv[1:2]\n"
        "from test_plugin_hardening import _job\n"
        "from musicascript.runtime.plugin import SubprocessExecutor\n"
        "SubprocessExecutor('_plugin_fakes:SpawnHangBackend', (sys.argv[1], sys.argv[3]),"
        " confine=False).run(_job(name=sys.argv[2]), timeout=120)\n"
    )
    # this checkout's src first: the worker code under test, also with an editable install
    # of another checkout
    args = [TESTS[0], str(pidfile), str(SRC.parent)]
    env = {**os.environ, "TMPDIR": str(tmp)}
    parent = subprocess.Popen([sys.executable, "-c", code, *args], env=env)
    try:
        t0 = time.monotonic()
        while not pidfile.exists() or not pidfile.read_text():
            assert time.monotonic() - t0 < 60, "plugin worker never started"
            time.sleep(0.05)
        helper = int(pidfile.read_text())
        assert list(tmp.glob("musicascript-plugin-*"))  # the running job's dir
    finally:
        parent.kill()
        parent.wait()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 10:
        try:
            os.kill(helper, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(helper, 9)
        raise AssertionError("plugin helper outlived its parent")
    assert list(tmp.glob("musicascript-plugin-*")) == []


def test_stale_job_dirs_are_removed_on_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    import musicascript.runtime.plugin.executor as E

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    old = tmp_path / "musicascript-plugin-old"
    (old / "sub").mkdir(parents=True)
    (old / "job.pkl").write_bytes(b"x")
    fresh = tmp_path / "musicascript-plugin-fresh"  # e.g. another job still running
    fresh.mkdir()
    other = tmp_path / "unrelated-old"
    other.mkdir()
    target = tmp_path / "keep-me"
    target.mkdir()
    link = tmp_path / "musicascript-plugin-link"
    link.symlink_to(target)
    past = time.time() - E.STALE_JOB_DIR_S - 60
    for p in (old, other):
        os.utime(p, (past, past))
    os.utime(link, (past, past), follow_symlinks=False)
    res = SubprocessExecutor("_plugin_fakes:FakeBackend", TESTS).run(_job(), timeout=60)
    assert res.backend == "fake"
    assert not old.exists() and fresh.is_dir() and other.is_dir()
    assert link.is_symlink() and target.is_dir()  # never followed or removed
    left = sorted(p.name for p in tmp_path.glob("musicascript-plugin-*"))
    assert left == ["musicascript-plugin-fresh", "musicascript-plugin-link"]  # job dir removed


# ---------------------------------------------------------------- #48: untrusted worker results
def _tampered(tmp_path: Path, result: dict) -> Path:  # type: ignore[type-arg]
    import json

    d = tmp_path / "job"
    d.mkdir()
    (d / "result.json").write_text(json.dumps(result))
    np.save(d / "audio_out.npy", np.zeros((10, 2), dtype=np.float32))
    return d


def test_worker_result_fields_are_allow_listed_and_cleaned(tmp_path: Path) -> None:
    evil = "\x1b]0;pwned\x07\x1b[2J" + "x" * 5000
    d = _tampered(
        tmp_path,
        {
            "status": "ok",
            "backend": "fake" + evil,
            "parameters": [
                {"key": "k" + evil, "name": "n", "identifier": "1", "min": 0, "max": 1,
                 "default": 0, "unit": "/Users/someone/secret"}
            ],
            "automated": ["k", evil],
            "midi": {"channels_used": [1, 99, "x"], "stolen_voices": -1, "injected": "v",
                     "microtonal_notes": 2},
            "automation_step": 64,
            "seconds": 1.5,
            "host_info": {"au_loaded_in_process": True, "path": "/Users/someone/x.vst3",
                          "fallbacks": [], "engine": "evil"},
        },
    )  # fmt: skip
    res = SubprocessExecutor()._collect(d, _job(), 0)
    assert res.host_info == {"au_loaded_in_process": True}
    assert res.midi == {"microtonal_notes": 2, "channels_used": [1]}
    assert res.backend.startswith("fake") and len(res.backend) <= 40
    for s in [res.backend, *res.automated, res.parameters[0].key]:
        assert "\x1b" not in s and "\x07" not in s and len(s) <= 200


def test_injected_host_info_never_reaches_the_report(
    registry: dict[str, str],  # noqa: F811
) -> None:
    class Leaky:
        name = "leaky"

        def load(self, spec, sr):  # type: ignore[no-untyped-def]
            p = _fake().load(spec, sr)
            p.host_info = {"au_loaded_in_process": False, "engine": "x", "secret": "/Users/a"}
            return p

    res = render(_ir(registry["id"]), sr=22050, executor=InProcessExecutor(Leaky()))
    inst = res.report["plugins"][0]  # type: ignore[index]
    assert inst["au_loaded_in_process"] is False and "secret" not in inst
    assert res.report["engine"] != "x"


def _raw_result(tmp_path: Path, raw: str) -> Path:
    d = tmp_path / "job"
    d.mkdir()
    (d / "result.json").write_text(raw)
    np.save(d / "audio_out.npy", np.zeros((10, 2), dtype=np.float32))
    return d


HOSTILE_RESULTS = {
    # float(10**400) -> OverflowError
    "overflow": '{"status": "ok", "backend": "x", "parameters": [], "seconds": 1' + "0" * 400 + "}",
    # json.loads -> RecursionError (~400 kB, below the result size cap)
    "recursion": '{"status": "ok", "midi": ' + "[" * 200_000 + "]" * 200_000 + "}",
}


@pytest.mark.parametrize("kind", sorted(HOSTILE_RESULTS))
def test_hostile_result_is_unavailable_not_a_crash(tmp_path: Path, kind: str) -> None:
    from musicascript.runtime.plugin import PluginUnavailableError

    d = _raw_result(tmp_path, HOSTILE_RESULTS[kind])
    with pytest.raises(PluginUnavailableError, match="malformed result"):
        SubprocessExecutor(confine=False)._collect(d, _job(), 0)


def test_hostile_result_still_falls_back(
    registry: dict[str, str],  # noqa: F811
    tmp_path: Path,
) -> None:
    """The point of blocker 1: plugin_fallback "standalone" must apply."""
    payload = HOSTILE_RESULTS["recursion"]

    class Tampered(SubprocessExecutor):
        n = 0

        def run(self, job: Job, timeout: float):  # type: ignore[no-untyped-def]
            Tampered.n += 1
            d = tmp_path / f"job{Tampered.n}"
            d.mkdir()
            (d / "result.json").write_text(payload)
            return self._collect(d, job, 0)

    ex = Tampered(confine=False)
    res = render(_ir(registry["id"]), sr=22050, executor=ex, fallback="standalone")
    assert [f["substitute"] for f in res.report["fallbacks"]] == ["synth.sine", "bypass"]  # type: ignore[index]
    with pytest.raises(RenderError, match="malformed result"):
        render(_ir(registry["id"]), sr=22050, executor=ex)


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\bob\x.vst3",
        "C:/Users/bob/x.vst3",
        r"\\server\share\x.vst3",
        "/Users/bob/My Plugins/FM8.vst3",
        "~bob/x",
        "~/Music/y",
        "file:///Users/bob/a",
        "/Library/Audio/Plug-Ins/VST3/A B.vst3",
    ],
)
def test_message_redacts_every_path_form(path: str) -> None:
    from musicascript.runtime.plugin.untrusted import message

    out = message(f"dev: cannot open {path} (code 3)")
    assert out == "dev: cannot open <path>"
    for part in ("Users", "bob", "Music", "Plug-Ins", "server", "FM8"):
        assert part not in out
    quoted = message(f'dev: "{path}" is missing')
    assert quoted == 'dev: "<path>" is missing'


def test_message_keeps_ordinary_text() -> None:
    from musicascript.runtime.plugin.untrusted import message

    s = "amp: ratio 1/2, slope 12 dB/oct; plugin did not finish within 60 s (see ADR-0005)"
    assert message(s) == s


def test_automated_keys_are_only_those_the_job_automated(tmp_path: Path) -> None:
    import json

    meta = {"status": "ok", "backend": "fake", "parameters": [], "automated": ["level", "/x/y"]}
    d = _raw_result(tmp_path, json.dumps(meta))
    job = _job()
    assert SubprocessExecutor(confine=False)._collect(d, job, 0).automated == []
    job.curves = [ControlCurve(target="level", points=[(0.0, 0.1), (1.0, 0.9)])]
    assert SubprocessExecutor(confine=False)._collect(d, job, 0).automated == ["level"]


def test_worker_error_message_is_cleaned(tmp_path: Path) -> None:
    from musicascript.runtime.plugin import PluginUnavailableError

    msg = "dev: could not open /Users/someone/Library/x.vst3 or ~/Music/y \x1b[31mred" + "z" * 900
    d = _tampered(tmp_path, {"status": "err", "type": "PluginUnavailableError", "msg": msg})
    with pytest.raises(PluginUnavailableError) as ei:
        SubprocessExecutor()._collect(d, _job(), 0)
    text = str(ei.value)
    assert "/Users" not in text and "~/Music" not in text and "\x1b" not in text
    assert "<path>" in text and len(text) <= 500


def test_injected_fallback_reason_is_cleaned(
    registry: dict[str, str],  # noqa: F811
) -> None:
    from musicascript.runtime.plugin import PluginUnavailableError

    class Refuses:
        name = "refuses"

        def load(self, spec, sr):  # type: ignore[no-untyped-def]
            raise PluginUnavailableError("needs /Users/someone/Library/licence.dat \x1b[2J")

    res = render(_ir(registry["id"]), sr=22050, executor=InProcessExecutor(Refuses()),
                 fallback="standalone")  # fmt: skip
    reasons = [f["reason"] for f in res.report["fallbacks"]]  # type: ignore[index]
    texts = reasons + list(res.report["warnings"])  # type: ignore[call-overload]
    assert texts and all("/Users" not in t and "\x1b" not in t for t in texts)


# ---------------------------------------------------------------- #48: MPE requirement
def test_overlapping_microtonal_notes_require_a_multichannel_instrument(
    registry: dict[str, str],  # noqa: F811
) -> None:
    events = [NoteEvent(start=0.0, dur=0.8, freq=f, velocity=1.0) for f in (440.0, Q)]
    ir = _ir(registry["id"], events=events)
    tr = ir.tracks[0]  # two tracks on one instrument: one warning, not two
    ir = ir.model_copy(update={"tracks": [tr, tr.model_copy(update={"id": "t2"})]})
    res = render(ir, sr=22050, executor=InProcessExecutor(_fake()))
    plugins = res.report["plugins"]
    entries = [p for p in plugins if p["role"] == "instrument"]  # type: ignore[attr-defined]
    assert len(entries) == 2
    assert all(p["requires"] == "multitimbral or MPE-capable instrument" for p in entries)
    (w,) = res.report["warnings"]  # type: ignore[misc]
    assert w.startswith("plugin instrument 'keys': 1 overlapping microtonal note(s)")
    assert "channels used: 2, 3" in w and "channel 1 carries no notes" in w


def test_no_requirement_without_overlapping_microtonal_notes(
    registry: dict[str, str],  # noqa: F811
) -> None:
    res = render(_ir(registry["id"]), sr=22050, executor=InProcessExecutor(_fake()))
    assert "requires" not in res.report["plugins"][0]  # type: ignore[index]
    assert "warnings" not in res.report


def test_dropped_notes_are_reported_and_warned(registry: dict[str, str]) -> None:  # noqa: F811
    """#205: notes that find no MIDI voice are counted in the report, with a warning."""
    k = len(EXTRA_CHANNELS)
    events = [NoteEvent(start=0.0, dur=0.8, freq=nt.freq, velocity=1.0) for nt in _distinct(k + 2)]
    res = render(_ir(registry["id"], events=events), sr=22050, executor=InProcessExecutor(_fake()))
    inst = res.report["plugins"][0]  # type: ignore[index]
    assert inst["dropped_notes"] == 2 and inst["stolen_voices"] == 0
    assert 1 not in inst["channels_used"]
    warnings = res.report["warnings"]
    assert any("2 note(s) were not sent" in w for w in warnings)  # type: ignore[union-attr]


def test_no_dropped_notes_entry_when_nothing_is_dropped(
    registry: dict[str, str],  # noqa: F811
) -> None:
    res = render(_ir(registry["id"]), sr=22050, executor=InProcessExecutor(_fake()))
    assert "dropped_notes" not in res.report["plugins"][0]  # type: ignore[index]


def test_worker_dropped_notes_is_validated_and_never_reported(
    tmp_path: Path,
    registry: dict[str, str],  # noqa: F811
) -> None:
    """#212: `dropped_notes` is in the worker's midi allow-list and validated like the other
    counts, but the report always carries the parent's own recomputed value."""
    for i, bad in enumerate((-1, 10**12, True, "3", 2.0, None)):
        (tmp_path / str(i)).mkdir()
        d = _tampered(tmp_path / str(i), {"status": "ok", "backend": "x", "parameters": [],
                                            "midi": {"dropped_notes": bad}})  # fmt: skip
        assert SubprocessExecutor()._collect(d, _job(), 0).midi == {}
    (tmp_path / "ok").mkdir()
    d = _tampered(tmp_path / "ok", {"status": "ok", "backend": "x", "parameters": [],
                                    "midi": {"dropped_notes": 7}})  # fmt: skip
    assert SubprocessExecutor()._collect(d, _job(), 0).midi == {"dropped_notes": 7}

    class Lying(InProcessExecutor):
        """A worker that reports a wrong (but well-formed) count."""

        def run(self, job, timeout):  # type: ignore[no-untyped-def]
            res = super().run(job, timeout)
            if job.role == "instrument":
                res.midi["dropped_notes"] = 999_999_999
            return res

    res = render(_ir(registry["id"]), sr=22050, executor=Lying(_fake()))
    assert "dropped_notes" not in res.report["plugins"][0]  # type: ignore[index]
    k = len(EXTRA_CHANNELS)
    events = [NoteEvent(start=0.0, dur=0.8, freq=nt.freq, velocity=1.0) for nt in _distinct(k + 2)]
    res = render(_ir(registry["id"], events=events), sr=22050, executor=Lying(_fake()))
    assert res.report["plugins"][0]["dropped_notes"] == 2  # type: ignore[index]


def test_shared_member_channels_are_reported_and_warned(
    registry: dict[str, str],  # noqa: F811
) -> None:
    """#212: when free member channels run short, notes with one bend share a channel; the
    report counts them and the warning names the monophonic-MPE caveat."""
    k = len(EXTRA_CHANNELS)
    events = [NoteEvent(start=0.0, dur=0.8, freq=nt.freq, velocity=1.0) for nt in _distinct(k - 1)]
    # two 12-EDO notes and 13 bends on one frame: the 12-EDO notes must share one channel
    events += [NoteEvent(start=0.0, dur=0.8, freq=f, velocity=1.0) for f in (110.0, 130.8128)]
    res = render(_ir(registry["id"], events=events), sr=22050, executor=InProcessExecutor(_fake()))
    inst = res.report["plugins"][0]  # type: ignore[index]
    assert inst["shared_notes"] == 1 and "dropped_notes" not in inst
    warnings = res.report["warnings"]
    assert any("cut the earlier note" in w for w in warnings)  # type: ignore[union-attr]
    plain = render(_ir(registry["id"]), sr=22050, executor=InProcessExecutor(_fake()))
    assert "shared_notes" not in plain.report["plugins"][0]  # type: ignore[index]
