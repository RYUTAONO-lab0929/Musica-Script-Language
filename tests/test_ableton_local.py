"""ADR-0004 verification plan against a real Ableton Live with the MusicaScript bridge (#25).

Local only and opt-in: skipped unless `MUSICASCRIPT_ABLETON_SMOKE=1`, and deselected in CI by
the `local_only` marker. Run it by hand with:

    MUSICASCRIPT_ABLETON_SMOKE=1 uv run pytest -m local_only tests/test_ableton_local.py -s

Before running: Live is open with the MusicaScript control surface selected, and the open Set
is the dedicated test Set (saved as `MusicaScript-Test.als`, track 1 named
`__MUSICASCRIPT_TEST_SET__`). Never a real project. The test reads the session token from
`<MUSICASCRIPT_HOME>/ableton/session-token` (default `~/.musicascript`); it writes nothing
outside Live.

`test_refuses_a_non_test_set` needs the user to open a different Set first and is opt-in
separately with `MUSICASCRIPT_ABLETON_SMOKE_NON_TEST=1`.

Each test prints its measured results as JSON (`-s`) for docs/RESEARCH.md §4.
"""

from __future__ import annotations

import json
import os
import socket

import pytest

from musicascript.runtime.ableton import (
    AuthError,
    BridgeBackend,
    BridgeError,
    NotTestSetError,
    UnsupportedError,
)
from musicascript.runtime.ableton.types import DeviceSpec, LiveNote

pytestmark = [
    pytest.mark.local_only,
    pytest.mark.skipif(
        os.environ.get("MUSICASCRIPT_ABLETON_SMOKE") != "1",
        reason="set MUSICASCRIPT_ABLETON_SMOKE=1 with Live and the test Set open",
    ),
]


def _raw(port: int, line: bytes) -> tuple[dict[str, object], bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(line + b"\n")
        f = s.makefile("rb")
        resp = json.loads(f.readline())
        rest = f.read(1)  # b"" once the bridge closed the connection
    return resp, rest


def test_request_without_token_is_refused() -> None:
    b = BridgeBackend()
    for line in (
        json.dumps({"id": 1, "cmd": "set_tempo", "args": {"bpm": 99}}).encode(),
        json.dumps({"id": 2, "token": "0" * 64, "cmd": "hello", "args": {}}).encode(),
    ):
        resp, rest = _raw(b.port, line)
        print(json.dumps({"refusal": resp, "closed": rest == b""}))
        assert resp["ok"] is False and resp["error"]["code"] == "auth"  # type: ignore[index]
        assert rest == b""
    with pytest.raises(AuthError):
        BridgeBackend().connect(token="1" * 64)


def test_verification_plan() -> None:
    b = BridgeBackend()
    measured: dict[str, object] = {}
    try:
        info = b.connect()
        measured["live_version"] = info.live_version
        caps = b.capabilities()
        measured["capabilities"] = caps.to_dict()
        midi = b.create_track("midi", "ms_smoke_midi")
        audio = b.create_track("audio", "ms_smoke_audio")
        measured["tracks"] = [midi.index, audio.index]
        b.verify_test_set()
        notes = [LiveNote(60 + 2 * i, float(i), 0.5, 100) for i in range(4)]
        try:
            clip = b.create_midi_clip(midi, 8.0, 4.0, notes)
            measured["clip"] = {"start": clip.start_beat, "notes": clip.note_count}
            assert clip.start_beat == 8.0 and clip.note_count == 4
        except UnsupportedError as e:
            measured["clip"] = f"unsupported: {e}"
        try:
            dev = b.insert_device(midi, DeviceSpec("Operator"))
            params = b.list_params(dev)
            measured["device"] = {"name": dev.name, "params": len(params)}
            target = next(
                p for p in params if not p.is_quantized and p.name != "Device On" and p.max > p.min
            )
            # Pick a value away from the current one so the read-back proves a change.
            span = target.max - target.min
            want = target.min + span * 0.25
            if abs(want - target.value) < span * 0.05:
                want = target.min + span * 0.75
            back = b.set_param(dev, target.name, want)
            measured["set_param"] = {
                "name": target.name,
                "before": target.value,
                "sent": want,
                "readback": back,
            }
            assert back == pytest.approx(want, rel=1e-3, abs=1e-3)
        except UnsupportedError as e:
            measured["device"] = f"unsupported: {e}"
        try:
            # Live 12 calls the main output "Main" (earlier versions: "Master").
            measured["routing"] = b.set_output_routing(midi, "Main")
        except BridgeError as e:
            measured["routing"] = f"{e.code}: {e}"
        measured["undo"] = b.undo()
    finally:
        print(json.dumps(measured, indent=2))
        b.close()


@pytest.mark.skipif(
    os.environ.get("MUSICASCRIPT_ABLETON_SMOKE_NON_TEST") != "1",
    reason="open a Set that is not the test Set and set MUSICASCRIPT_ABLETON_SMOKE_NON_TEST=1",
)
def test_refuses_a_non_test_set() -> None:
    b = BridgeBackend()
    try:
        with pytest.raises(NotTestSetError) as e:
            b.connect()
        print(json.dumps({"refused": str(e.value)}))
        # Never send a write to a non-test Set: probe the server-side guard with the read-only
        # guarded command `verify_test_set`; the bridge itself answers `not_test_set`.
        with pytest.raises(NotTestSetError) as refused:
            b.call("verify_test_set")
        assert refused.value.code == "not_test_set"
    finally:
        b.close()
