"""The MusicaScript bridge Remote Script (#25, ADR-0004) without Live: protocol, token, guard,
allow-list and the non-blocking server, driven with a fake `song`. These tests say nothing
about how the script behaves inside Live 12; that is tests/test_ableton_local.py (run on Live
12.4.16, docs/evidence/15-ableton-live.md)."""

from __future__ import annotations

import ast
import json
import os
import socket
import stat
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from _ableton_fakes import (
    BRIDGE_PARENT,
    SENTINEL,
    FakeSong,
    commands,
    guard,
    note_spec,
    protocol,
    server,
)
from _ableton_fakes import bridge_config as config

NATIVE_DEVICES = commands.NATIVE_DEVICES
LiveCommands = commands.LiveCommands
check_test_set = guard.check_test_set

TOKEN = "ab" * 32
BRIDGE = BRIDGE_PARENT / "MusicaScript"


def _dispatcher(song: FakeSong | None = None, name: str = "MusicaScript-Test.als"):
    return protocol.Dispatcher(TOKEN, name, LiveCommands(song or FakeSong(), note_spec, "12.x"))


def _req(cmd: str, args: dict[str, Any] | None = None, token: str = TOKEN, rid: int = 1) -> bytes:
    return json.dumps({"id": rid, "token": token, "cmd": cmd, "args": args or {}}).encode()


def _call(d: protocol.Dispatcher, cmd: str, args: dict[str, Any] | None = None, **kw: Any):
    return d.handle_line(_req(cmd, args, **kw))


# ------------------------------------------------------------------ token and config
def test_token_file_mode_0600_in_tmp(tmp_path: Path) -> None:
    d = tmp_path / "home" / "ableton"
    token = config.new_token()
    assert len(token) == 64 and int(token, 16) >= 0  # 32 bytes, hex
    assert config.new_token() != token
    path = Path(config.write_token(str(d), token))
    assert path == d / "session-token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert path.read_text().strip() == token
    # rewriting replaces the token and keeps the mode; no temporary file is left behind
    config.write_token(str(d), "cd" * 32)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(p.name for p in d.iterdir()) == ["session-token"]
    config.remove_token(str(d))
    assert not path.exists()


def test_home_dir_follows_musicascript_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MUSICASCRIPT_HOME", str(tmp_path))
    assert config.ableton_dir() == os.path.join(str(tmp_path), "ableton")


def test_config_defaults_and_validation(tmp_path: Path) -> None:
    cfg, warnings = config.load_config(str(tmp_path))
    assert cfg == {"port": 9201, "test_set_name": "MusicaScript-Test.als"} and not warnings
    (tmp_path / "bridge.json").write_text(json.dumps({"port": 9300, "test_set_name": "X.als"}))
    assert config.load_config(str(tmp_path))[0] == {"port": 9300, "test_set_name": "X.als"}
    for bad in ({"port": 11000}, {"port": 9877}, {"port": 80}, {"port": True}):
        (tmp_path / "bridge.json").write_text(json.dumps(bad))
        cfg, warnings = config.load_config(str(tmp_path))
        assert cfg["port"] == 9201 and warnings
    for bad_name in ("../x.als", "a/b.als", "x.txt", ".als", "a\x00.als"):
        (tmp_path / "bridge.json").write_text(json.dumps({"test_set_name": bad_name}))
        cfg, warnings = config.load_config(str(tmp_path))
        assert cfg["test_set_name"] == "MusicaScript-Test.als" and warnings
    (tmp_path / "bridge.json").write_text("not json")
    assert config.load_config(str(tmp_path))[1]
    assert config.DEFAULT_PORT not in config.RESERVED_PORTS


# ------------------------------------------------------------------ guard
def test_guard_accepts_only_the_test_set() -> None:
    assert check_test_set(FakeSong(), "MusicaScript-Test.als")["ok"]
    r = check_test_set(FakeSong(file_path="/x/My Song.als"), "MusicaScript-Test.als")
    assert not r["ok"] and r["file_name"] == "My Song.als"
    assert not check_test_set(FakeSong(file_path=""), "MusicaScript-Test.als")["ok"]
    r = check_test_set(FakeSong(sentinel="Audio 1"), "MusicaScript-Test.als")
    assert not r["ok"] and "track 1" in r["reason"]
    # a Windows-style path with the right name elsewhere does not pass
    assert not check_test_set(
        FakeSong(file_path="C:\\MusicaScript-Test.als\\Other.als"), "MusicaScript-Test.als"
    )["ok"]
    song = FakeSong()
    song.tracks = []
    assert not check_test_set(song, "MusicaScript-Test.als")["ok"]


def test_guard_fails_closed_on_lom_errors() -> None:
    class Broken(FakeSong):
        @property
        def tracks(self):  # type: ignore[override]
            raise RuntimeError("LOM went away")

        @tracks.setter
        def tracks(self, v):  # type: ignore[override]
            pass

    r = check_test_set(Broken(), "MusicaScript-Test.als")
    assert r["ok"] is False and "RuntimeError" in r["reason"]

    class NoPath:
        tracks: list[Any] = []

    assert check_test_set(NoPath(), "MusicaScript-Test.als")["ok"] is False


# ------------------------------------------------------------------ protocol
def test_wrong_or_missing_token_closes_before_anything_runs() -> None:
    song = FakeSong()
    d = _dispatcher(song)
    for token in ("", "ab" * 31 + "ac", "AB" * 32, TOKEN + "x"):
        resp, close = _call(d, "set_tempo", {"bpm": 99}, token=token)
        assert close and resp["error"]["code"] == "auth"
    resp, close = d.handle_line(json.dumps({"id": 1, "cmd": "hello"}).encode())
    assert close and resp["error"]["code"] == "auth"
    # unknown commands with a wrong token also get only the auth error
    resp, close = _call(d, "eval", token="nope")
    assert close and resp["error"]["code"] == "auth"
    assert song.tempo == 120.0


def test_token_must_be_32_bytes() -> None:
    with pytest.raises(ValueError):
        protocol.Dispatcher("ab" * 16, "x.als", LiveCommands(FakeSong()))


def test_unknown_command_is_refused() -> None:
    d = _dispatcher()
    for cmd in ("eval", "exec", "song.tempo", "__init__", "cmd_set_tempo", "COMMANDS", ""):
        resp, close = _call(d, cmd)
        assert resp["error"]["code"] == "unknown_command" and not close
    resp, _ = d.handle_line(json.dumps({"id": 1, "token": TOKEN, "cmd": ["hello"]}).encode())
    assert resp["error"]["code"] == "unknown_command"


def test_oversized_and_malformed_requests() -> None:
    d = _dispatcher()
    big = _req("hello", {"pad": "x" * protocol.MAX_REQUEST_BYTES})
    resp, close = d.handle_line(big)
    assert close and resp["error"]["code"] == "too_large"
    for line in (b"{", b"[1,2]", b"\xff\xfe", b'"hello"'):
        resp, close = d.handle_line(line)
        assert close and resp["error"]["code"] == "bad_request"
    resp, close = _call(d, "set_tempo", None)  # args default to {} -> bpm missing
    assert resp["error"]["code"] == "bad_request" and not close
    resp, _ = d.handle_line(
        json.dumps({"id": 2, "token": TOKEN, "cmd": "hello", "args": [1]}).encode()
    )
    assert resp["error"]["code"] == "bad_request"


def test_too_many_notes_refused() -> None:
    d = _dispatcher()
    track = _call(d, "create_track", {"kind": "midi", "name": "t"})[0]["result"]["track"]
    notes = [{"pitch": 60, "start": 0, "duration": 1, "velocity": 100}] * 4097
    resp, _ = _call(
        d, "create_midi_clip", {"track": track, "start": 0, "length": 4, "notes": notes}
    )
    assert resp["error"]["code"] == "too_large"


def test_response_size_limit() -> None:
    out = protocol.encode({"id": 3, "ok": True, "result": {"x": "y" * protocol.MAX_RESPONSE_BYTES}})
    assert json.loads(out)["error"]["code"] == "too_large" and len(out) < 1000


@pytest.mark.parametrize(
    ("song", "fragment"),
    [
        (FakeSong(file_path="/x/Real Project.als"), "not the configured test Set"),
        (FakeSong(file_path=""), "not saved"),
        (FakeSong(sentinel="1-MIDI"), "track 1"),
    ],
)
def test_guard_refuses_every_write_and_guarded_read(song: FakeSong, fragment: str) -> None:
    d = _dispatcher(song)
    writes = {
        "set_tempo": {"bpm": 100},
        "set_signature": {"numerator": 3, "denominator": 4},
        "create_track": {"kind": "midi", "name": "x"},
        "create_midi_clip": {"track": {"index": 0, "name": "x"}, "start": 0, "length": 1},
        "insert_device": {"track": {"index": 0, "name": "x"}, "device": "Operator"},
        "list_params": {},
        "set_param": {},
        "set_output_routing": {},
        "undo": {},
        "verify_test_set": {},
    }
    assert set(writes) | {"hello", "info", "capabilities"} == set(LiveCommands.COMMANDS)
    for cmd, args in writes.items():
        resp, close = _call(d, cmd, args)
        assert resp["error"]["code"] == "not_test_set", cmd
        assert fragment in resp["error"]["message"]
        assert not close
    assert song.tempo == 120.0 and len(song.tracks) == 1 and song.undo_count == 0
    # hello still reports why, so `musica ableton check` can tell the user
    resp, _ = _call(d, "hello")
    assert resp["ok"] and resp["result"]["test_set"]["ok"] is False


def test_guard_is_rechecked_on_every_write() -> None:
    song = FakeSong()
    d = _dispatcher(song)
    assert _call(d, "set_tempo", {"bpm": 100})[0]["ok"]
    song.file_path = "/x/Another.als"  # the user switched Sets
    assert _call(d, "set_tempo", {"bpm": 90})[0]["error"]["code"] == "not_test_set"
    assert song.tempo == 100.0


# ------------------------------------------------------------------ commands
def test_full_command_sequence_on_fake_song() -> None:
    song = FakeSong()
    d = _dispatcher(song)
    hello = _call(d, "hello")[0]["result"]
    assert hello["test_set"]["ok"] and hello["live_version"] == "12.x"
    caps = _call(d, "capabilities")[0]["result"]
    assert caps["create_midi_clip"] and caps["insert_device"] and not caps["write_automation"]
    assert _call(d, "set_tempo", {"bpm": 97.5})[0]["result"] == {"bpm": 97.5}
    sig = _call(d, "set_signature", {"numerator": 7, "denominator": 8})[0]["result"]
    assert sig == {"numerator": 7, "denominator": 8}
    t = _call(d, "create_track", {"kind": "midi", "name": "lead"})[0]["result"]["track"]
    assert t == {"index": 1, "name": "lead", "kind": "midi"}
    a = _call(d, "create_track", {"kind": "audio", "name": "drone"})[0]["result"]["track"]
    assert a["index"] == 2 and song.tracks[2].has_midi_input is False
    ref = {"index": 1, "name": "lead"}
    notes = [{"pitch": 60 + i, "start": i, "duration": 0.5, "velocity": 100} for i in range(4)]
    clip = _call(d, "create_midi_clip", {"track": ref, "start": 8, "length": 4, "notes": notes})
    assert clip[0]["result"] == {"clip": {"start": 8.0, "length": 4.0}, "note_count": 4}
    assert song.tracks[1].arrangement_clips[0].notes[0] == (60, 0.0, 0.5, 100)
    # a MIDI clip on the audio track is refused
    r = _call(d, "create_midi_clip", {"track": {"index": 2, "name": "drone"}, "start": 0,
                                      "length": 1, "notes": []})[0]  # fmt: skip
    assert r["error"]["code"] == "bad_request"
    dev = _call(d, "insert_device", {"track": ref, "device": "Operator"})[0]["result"]["device"]
    assert dev == {"track": ref, "index": 0, "name": "Operator"}
    params = _call(d, "list_params", {"device": dev})[0]["result"]["params"]
    assert [p["name"] for p in params] == ["Device On", "Volume"]
    r = _call(d, "set_param", {"device": dev, "name": "Volume", "value": -6.0})[0]
    assert r["result"] == {"name": "Volume", "value": -6.0}
    # only names the device reports; values inside its range
    assert (
        _call(d, "set_param", {"device": dev, "name": "Cutoff", "value": 1})[0]["error"]["code"]
        == "not_found"
    )
    assert (
        _call(d, "set_param", {"device": dev, "name": "Volume", "value": 99})[0]["error"]["code"]
        == "bad_request"
    )
    out = _call(d, "set_output_routing", {"track": ref, "target": "Sends Only"})[0]["result"]
    assert out == {"output": "Sends Only"}
    assert (
        _call(d, "set_output_routing", {"track": ref, "target": "Ext. Out"})[0]["error"]["code"]
        == "not_found"
    )
    assert _call(d, "undo")[0]["result"] == {"undone": True} and song.undo_count == 1


def test_command_argument_validation() -> None:
    song = FakeSong()
    d = _dispatcher(song)
    _call(d, "create_track", {"kind": "midi", "name": "lead"})
    ref = {"index": 1, "name": "lead"}
    bad = [
        ("set_tempo", {"bpm": float("nan")}),
        ("set_tempo", {"bpm": 5}),
        ("set_tempo", {"bpm": True}),
        ("set_tempo", {"bpm": "120"}),
        ("set_signature", {"numerator": 4, "denominator": 3}),
        ("create_track", {"kind": "return", "name": "r"}),
        ("create_track", {"kind": "midi", "name": SENTINEL}),
        ("create_track", {"kind": "midi", "name": "x" * 65}),
        ("create_track", {"kind": "midi", "name": "a\nb"}),
        ("insert_device", {"track": ref, "device": "Some VST"}),
        ("insert_device", {"track": ref, "device": "Operator", "index": 5}),
        ("create_midi_clip", {"track": ref, "start": -1, "length": 1, "notes": []}),
        ("create_midi_clip", {"track": ref, "start": 0, "length": 1,
                              "notes": [{"pitch": 128, "start": 0, "duration": 1, "velocity": 1}]}),
        ("create_midi_clip", {"track": ref, "start": 0, "length": 1,
                              "notes": [{"pitch": 60, "start": 0, "duration": 1, "velocity": 0}]}),
    ]  # fmt: skip
    for cmd, args in bad:
        assert _call(d, cmd, args)[0]["error"]["code"] == "bad_request", (cmd, args)
    # the sentinel track is never modified, and a stale reference is refused
    sentinel = {"index": 0, "name": SENTINEL}
    assert (
        _call(d, "insert_device", {"track": sentinel, "device": "Operator"})[0]["error"]["code"]
        == "bad_request"
    )
    stale = {"index": 1, "name": "renamed"}
    assert (
        _call(d, "insert_device", {"track": stale, "device": "Operator"})[0]["error"]["code"]
        == "not_found"
    )
    assert len(song.tracks[1].devices) == 0
    assert "Operator" in NATIVE_DEVICES


def test_lom_exception_becomes_live_error() -> None:
    song = FakeSong()

    def boom(index: int) -> None:
        raise RuntimeError("secret detail")

    song.create_midi_track = boom  # type: ignore[method-assign]
    msgs: list[str] = []
    d = protocol.Dispatcher(TOKEN, "MusicaScript-Test.als", LiveCommands(song), msgs.append)
    resp, close = _call(d, "create_track", {"kind": "midi", "name": "x"})
    assert resp["error"] == {"code": "live_error", "message": "Live raised RuntimeError"}
    assert not close and msgs


def test_missing_lom_methods_are_unsupported() -> None:
    """An older Live without Track.create_midi_clip / insert_device: probed, then refused."""
    from types import SimpleNamespace

    song = FakeSong()
    song.tracks = [
        SimpleNamespace(name=SENTINEL),  # type: ignore[list-item]
        SimpleNamespace(name="lead", devices=[], has_midi_input=True),  # type: ignore[list-item]
    ]
    d = _dispatcher(song)
    caps = _call(d, "capabilities")[0]["result"]
    assert not caps["create_midi_clip"] and not caps["insert_device"]
    ref = {"index": 1, "name": "lead"}
    r = _call(d, "create_midi_clip", {"track": ref, "start": 0, "length": 1, "notes": []})[0]
    assert r["error"]["code"] == "unsupported"
    r = _call(d, "insert_device", {"track": ref, "device": "Operator"})[0]
    assert r["error"]["code"] == "unsupported"


def test_bridge_has_no_dynamic_code_paths() -> None:
    """Allow-list only: no eval/exec/compile/__import__, and attribute names are literals except
    the handler lookup in protocol.py (its name comes from COMMANDS, never from the request)."""
    for path in BRIDGE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec", "compile", "__import__"}, path.name
                if node.func.id in {"getattr", "setattr", "hasattr", "delattr"}:
                    name = node.args[1]
                    if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
                        # the one dynamic lookup: the handler name from the COMMANDS table
                        assert path.name == "protocol.py" and node.func.id == "getattr"
            # Live-only modules are imported in surface.py only
            if path.name != "surface.py":
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    mods = [node.module or ""]
                else:
                    mods = []
                for m in mods:
                    assert m.split(".")[0] not in {"Live", "_Framework", "ableton"}, path.name


def test_bridge_avoids_new_syntax() -> None:
    """Live's embedded Python version is unknown: no match, walrus or `X | Y` annotations."""
    for path in BRIDGE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Match | ast.NamedExpr), path.name
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                assert node.returns is None, path.name
                assert all(a.annotation is None for a in node.args.args), path.name
            assert not isinstance(node, ast.AnnAssign), path.name
        assert "from __future__" not in path.read_text(encoding="utf-8")


# ------------------------------------------------------------------ socket server
@pytest.fixture
def running() -> Iterator[tuple[server.BridgeServer, FakeSong]]:
    song = FakeSong()
    srv = server.BridgeServer(_dispatcher(song), port=0)
    srv.start()
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            srv.poll()
            time.sleep(0.002)

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    yield srv, song
    stop.set()
    th.join(5)
    srv.stop()


def _conn(srv: server.BridgeServer) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
    return s


def _readline(s: socket.socket) -> dict[str, Any]:
    buf = b""
    while not buf.endswith(b"\n"):  # one byte at a time: never read past the line
        chunk = s.recv(1)
        if not chunk:
            break
        buf += chunk
    return json.loads(buf)


def test_server_listens_on_loopback_only() -> None:
    with pytest.raises(ValueError):
        server.BridgeServer(_dispatcher(), host="0.0.0.0")


def test_server_round_trip_and_auth_close(running) -> None:
    srv, song = running
    assert srv.listener.getsockname()[0] == "127.0.0.1"
    s = _conn(srv)
    s.sendall(_req("set_tempo", {"bpm": 101}, rid=7) + b"\n" + _req("hello", rid=8) + b"\n")
    assert _readline(s) == {"id": 7, "ok": True, "result": {"bpm": 101.0}}
    assert _readline(s)["id"] == 8
    s.sendall(_req("set_tempo", {"bpm": 50}, token="bad") + b"\n")
    assert _readline(s)["error"]["code"] == "auth"
    assert s.recv(10) == b""  # closed by the bridge
    s.close()
    assert song.tempo == 101.0


def test_server_closes_oversized_line(running) -> None:
    srv, song = running
    s = _conn(srv)
    try:
        s.sendall(b"x" * (protocol.MAX_REQUEST_BYTES + 10))
    except OSError:
        pass
    resp = _readline(s)
    assert resp["error"]["code"] == "too_large"
    assert s.recv(10) == b""
    s.close()


def test_server_limits_clients(running) -> None:
    srv, _ = running
    socks = [_conn(srv) for _ in range(server.MAX_CLIENTS)]
    time.sleep(0.05)
    extra = _conn(srv)
    extra.settimeout(2)
    try:
        assert extra.recv(10) == b""
    except (ConnectionResetError, TimeoutError):
        pass
    for s in socks + [extra]:
        s.close()
