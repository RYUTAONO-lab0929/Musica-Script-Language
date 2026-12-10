"""Hardening of the MusicaScript bridge and adapter after review of PR #269 (#25): pre-auth
errors, one bad client never stopping the others, SO_REUSEADDR, connection deadlines,
disconnects mid-build, set_param read-back, and what `hello` reveals. Fake Live only."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from _ableton_fakes import FakeSong, commands, note_spec, protocol, server

from musicascript.runtime.ableton import BridgeBackend, BridgeError, FakeBackend, apply_plan
from musicascript.runtime.ableton.types import DeviceRef, DeviceSpec, LivePlan, PlannedTrack

TOKEN = "ab" * 32


def _dispatcher(song: FakeSong | None = None) -> Any:
    live = commands.LiveCommands(song or FakeSong(), note_spec, "12.x")
    return protocol.Dispatcher(TOKEN, "MusicaScript-Test.als", live)


def _req(cmd: str, args: dict[str, Any] | None = None, rid: int = 1) -> bytes:
    return json.dumps({"id": rid, "token": TOKEN, "cmd": cmd, "args": args or {}}).encode()


def _conn(srv: Any) -> socket.socket:
    return socket.create_connection(("127.0.0.1", srv.port), timeout=5)


def _poll_until(srv: Any, cond: Callable[[], bool], tries: int = 400) -> None:
    for _ in range(tries):
        srv.poll()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def _recv_line(s: socket.socket, srv: Any) -> dict[str, Any]:
    """Poll the server (no thread) until `s` has one response line."""
    s.setblocking(False)
    buf = b""
    for _ in range(800):
        srv.poll()
        try:
            chunk = s.recv(65536)
        except BlockingIOError:
            time.sleep(0.005)
            continue
        if not chunk:
            break
        buf += chunk
        if b"\n" in buf:
            break
    s.setblocking(True)
    return dict(json.loads(buf.split(b"\n", 1)[0]))


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ------------------------------------------------------------------ 1. pre-auth errors
def test_pre_auth_errors_never_escape_handle_line() -> None:
    d = _dispatcher()
    deep = b"[" * 200_000 + b"]" * 200_000  # RecursionError inside json.loads
    lines = (deep, b'{"id": 1, "token": "\\ud800", "cmd": "hello"}', b'{"token": "\xc3\xa9"}')
    for line in lines:
        resp, close = d.handle_line(line)
        assert close and resp["ok"] is False
        assert resp["error"]["code"] in {"bad_request", "auth"}


def test_unexpected_handler_error_is_bad_request_and_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = _dispatcher()

    def boom(line: bytes) -> Any:
        raise KeyError("internal")

    monkeypatch.setattr(d, "_handle_line", boom)
    resp, close = d.handle_line(b"{}")
    assert close and resp["error"]["code"] == "bad_request"


def test_malformed_lines_do_not_starve_a_valid_client() -> None:
    srv = server.BridgeServer(_dispatcher(), port=0)
    srv.start()
    try:
        bad = []
        for i in range(3):  # 3 of the 4 slots: deep nesting and lone-surrogate tokens
            s = _conn(srv)
            junk = b"[" * 100_000 if i % 2 else b'{"token": "\\ud800", "cmd": "hello"}'
            s.sendall(junk + b"\n")
            bad.append(s)
        good = _conn(srv)
        good.sendall(_req("hello", rid=42) + b"\n")
        resp = _recv_line(good, srv)
        assert resp["id"] == 42 and resp["ok"] is True
        _poll_until(srv, lambda: len(srv.clients) == 1)  # the bad ones were closed
        for s in bad:
            s.close()
        good.close()
    finally:
        srv.stop()


def test_a_client_whose_handling_raises_is_closed_and_others_served(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disp = _dispatcher()
    real = disp.handle_line

    def flaky(line: bytes) -> Any:
        if b"explode" in line:
            raise RuntimeError("bug")
        return real(line)

    monkeypatch.setattr(disp, "handle_line", flaky)
    srv = server.BridgeServer(disp, port=0)
    srv.start()
    try:
        bad = _conn(srv)
        bad.sendall(b"explode\n")
        good = _conn(srv)
        good.sendall(_req("hello", rid=9) + b"\n")
        assert _recv_line(good, srv)["id"] == 9
        _poll_until(srv, lambda: len(srv.clients) == 1)
        bad.settimeout(2)
        assert bad.recv(10) == b""
        bad.close()
        good.close()
    finally:
        srv.stop()


# ------------------------------------------------------------------ 2. SO_REUSEADDR
def test_restart_on_the_same_port_right_away() -> None:
    srv = server.BridgeServer(_dispatcher(), port=0)
    port = srv.start()
    assert srv.listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR)
    c = _conn(srv)
    c.sendall(_req("hello") + b"\n")
    assert _recv_line(c, srv)["ok"]
    srv.stop()  # the bridge closes first, so its side of the connection is in TIME_WAIT
    c.close()
    again = server.BridgeServer(_dispatcher(), port=port)
    try:
        assert again.start() == port
        c2 = _conn(again)
        c2.sendall(_req("hello") + b"\n")
        assert _recv_line(c2, again)["ok"]
        c2.close()
    finally:
        again.stop()


# ------------------------------------------------------------------ 3. deadlines
def test_silent_connection_is_closed_after_the_first_line_deadline() -> None:
    clock = _Clock()
    srv = server.BridgeServer(_dispatcher(), port=0, clock=clock)
    srv.start()
    try:
        idle = _conn(srv)
        _poll_until(srv, lambda: len(srv.clients) == 1)
        clock.now += server.FIRST_LINE_TIMEOUT - 0.5
        srv.poll()
        assert len(srv.clients) == 1
        clock.now += 1.0
        srv.poll()
        assert srv.clients == []
        idle.settimeout(2)
        assert idle.recv(10) == b""
        idle.close()
    finally:
        srv.stop()


def test_idle_connection_is_closed_after_the_idle_timeout() -> None:
    clock = _Clock()
    srv = server.BridgeServer(_dispatcher(), port=0, clock=clock)
    srv.start()
    try:
        c = _conn(srv)
        c.sendall(_req("hello") + b"\n")
        assert _recv_line(c, srv)["ok"]
        clock.now += server.FIRST_LINE_TIMEOUT + 10  # past the first-line deadline: open
        srv.poll()
        assert len(srv.clients) == 1
        clock.now += server.IDLE_TIMEOUT
        srv.poll()
        assert srv.clients == []
        c.close()
    finally:
        srv.stop()


# ------------------------------------------------------------------ 4. disconnect mid-build
def _plan() -> LivePlan:
    return LivePlan(
        tempo_bpm=100.0,
        signature=None,
        tracks=(
            PlannedTrack(ir_track="a", name="a", kind="midi"),
            PlannedTrack(ir_track="b", name="b", kind="midi"),
        ),
    )


def test_runner_keeps_the_report_when_the_connection_drops() -> None:
    class Dropping(FakeBackend):
        def create_track(self, kind: Any, name: str) -> Any:
            if name == "b":
                raise BridgeError("the connection to the bridge broke", "closed")
            return super().create_track(kind, name)

    fake = Dropping()
    fake.connect(FakeBackend.TOKEN)
    report = apply_plan(_plan(), fake)
    assert report.aborted and "closed" in report.aborted and not report.ok
    ops = [(o["op"], o["status"]) for o in report.operations]
    assert ("set_tempo", "ok") in ops and ("create_track", "ok") in ops
    assert ops[-1] == ("create_track", "error")
    json.dumps(report.to_dict())


def test_runner_keeps_the_report_when_the_guard_call_breaks() -> None:
    class Gone(FakeBackend):
        calls = 0

        def verify_test_set(self) -> None:
            self.calls += 1
            if self.calls > 1:
                raise BridgeError("not connected", "closed")

    fake = Gone()
    fake.connect(FakeBackend.TOKEN)
    report = apply_plan(_plan(), fake)
    assert report.aborted and report.aborted.startswith("stopped before track a")
    assert [o["op"] for o in report.operations] == ["verify_test_set", "set_tempo"]


def _resetting_listener() -> tuple[socket.socket, threading.Thread]:
    """A loopback listener that resets every connection after reading one request."""
    lst = socket.socket()
    lst.bind(("127.0.0.1", 0))
    lst.listen(1)

    def serve() -> None:
        conn, _ = lst.accept()
        conn.recv(65536)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
        conn.close()  # RST

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    return lst, th


def test_client_wraps_a_reset_in_bridge_error(tmp_path: Any) -> None:
    lst, th = _resetting_listener()
    try:
        b = BridgeBackend(lst.getsockname()[1], home=tmp_path, timeout=5)
        b._token = "a" * 64
        b._open()
        with pytest.raises(BridgeError) as e:
            b.call("hello")
            b.call("hello")  # a send after the reset fails too, also as BridgeError
        assert e.value.code in {"closed", "timeout"}
        assert b._sock is None
    finally:
        th.join(5)
        lst.close()


# ------------------------------------------------------------------ 6. set_param read-back
def test_set_param_readback_mismatch_is_reported() -> None:
    class Quantising(FakeBackend):
        def set_param(self, device: DeviceRef, name: str, value: float) -> float:
            return round(super().set_param(device, name, value))

    fake = Quantising()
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
                params=(("Volume", -6.4), ("Device On", 1.0)),
            ),
        ),
    )
    report = apply_plan(plan, fake)
    found = [d for d in report.degradations if d.feature == "param_readback"]
    assert len(found) == 1 and "-6.4" in found[0].detail and "-6" in found[0].detail


# ------------------------------------------------------------------ 7. nits
def test_encode_never_raises() -> None:
    out = json.loads(protocol.encode({"id": 5, "ok": True, "result": {"x": float("nan")}}))
    assert out["id"] == 5 and out["error"]["code"] == "internal_error"
    out = json.loads(protocol.encode({"id": 6, "ok": True, "result": {"x": object()}}))
    assert out["error"]["code"] == "internal_error"


def test_hello_hides_the_file_name_when_the_guard_fails() -> None:
    d = _dispatcher(FakeSong(file_path="/Users/x/Secret Album Mix.als"))
    resp, _ = d.handle_line(_req("hello"))
    assert resp["result"]["test_set"] == {"ok": False, "code": "wrong_set"}
    assert "Secret" not in json.dumps(resp)
    resp, _ = d.handle_line(_req("verify_test_set"))
    assert resp["error"]["code"] == "not_test_set" and "Secret" not in json.dumps(resp)
    ok = _dispatcher().handle_line(_req("hello"))[0]["result"]["test_set"]
    assert ok == {"ok": True, "code": "", "file_name": "MusicaScript-Test.als"}
    for song, code in (
        (FakeSong(file_path=""), "not_saved"),
        (FakeSong(sentinel="Audio"), "no_sentinel"),
    ):
        resp, _ = _dispatcher(song).handle_line(_req("hello"))
        assert resp["result"]["test_set"] == {"ok": False, "code": code}
