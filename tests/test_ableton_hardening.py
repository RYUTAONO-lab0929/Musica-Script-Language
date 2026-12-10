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
from musicascript.runtime.ableton.types import (
    DeviceRef,
    DeviceSpec,
    LivePlan,
    PlannedTrack,
    TrackRef,
)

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


class _NoSend:
    """Wraps a server-side socket whose peer never reads: every send would block."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock

    def send(self, data: bytes) -> int:
        raise BlockingIOError

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


def _stuck_client(clock: _Clock) -> tuple[Any, socket.socket]:
    srv = server.BridgeServer(_dispatcher(), port=0, clock=clock)
    srv.start()
    c = _conn(srv)
    _poll_until(srv, lambda: len(srv.clients) == 1)
    srv.clients[0].sock = _NoSend(srv.clients[0].sock)
    c.sendall(_req("hello") + b"\n")
    _poll_until(srv, lambda: bool(srv.clients[0].outbuf))
    return srv, c


def test_a_client_that_stops_reading_is_closed_after_the_send_stall_timeout() -> None:
    clock = _Clock()
    srv, c = _stuck_client(clock)
    try:
        clock.now += server.SEND_STALL_TIMEOUT - 1
        srv.poll()
        assert len(srv.clients) == 1
        clock.now += 2
        srv.poll()
        assert srv.clients == []
        c.close()
    finally:
        srv.stop()


def test_idle_expiry_applies_while_a_reply_is_queued() -> None:
    clock = _Clock()
    srv, c = _stuck_client(clock)
    try:
        srv.send_stall_timeout = 10 * server.IDLE_TIMEOUT  # isolate the idle deadline
        clock.now += server.IDLE_TIMEOUT + 1
        srv.poll()
        assert srv.clients[0].closing and srv.clients[0].outbuf
        clock.now += srv.send_stall_timeout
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


class _CannedBridge(BridgeBackend):
    """BridgeBackend whose `call` returns a canned (malformed) result without a socket."""

    def __init__(self, result: dict[str, Any], home: Any) -> None:
        super().__init__(home=home)
        self.result = result

    def call(self, cmd: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.result


_DEV = DeviceRef(TrackRef(1, "x"), 0, "Operator")


@pytest.mark.parametrize(
    ("result", "fn"),
    [
        ({}, lambda b: b.set_param(_DEV, "Volume", 0.0)),
        ({"value": None}, lambda b: b.set_param(_DEV, "Volume", 0.0)),
        ({"value": "loud"}, lambda b: b.set_param(_DEV, "Volume", 0.0)),
        ({"bpm": [1]}, lambda b: b.set_tempo(120.0)),
        ({"numerator": 4}, lambda b: b.set_signature(4, 4)),
        ({"track": {"index": "a", "name": "x"}}, lambda b: b.create_track("midi", "x")),
        ({"device": None}, lambda b: b.insert_device(TrackRef(1, "x"), DeviceSpec("Operator"))),
        ({"params": [{"index": 0}]}, lambda b: b.list_params(_DEV)),
        ({"params": 5}, lambda b: b.list_params(_DEV)),
        ({"clip": "x"}, lambda b: b.create_midi_clip(TrackRef(1, "x"), 0.0, 4.0, [])),
        ({}, lambda b: b.set_output_routing(TrackRef(1, "x"), "Master")),
        ({}, lambda b: b.undo()),
        ({"protocol": "one"}, lambda b: b.hello("a" * 64)),
        ({"bpm": 10**400}, lambda b: b.set_tempo(120.0)),
        ({"numerator": float("inf"), "denominator": 4}, lambda b: b.set_signature(4, 4)),
        ({"protocol": float("inf")}, lambda b: b.hello("a" * 64)),
        ({"protocol": float("-inf")}, lambda b: b.hello("a" * 64)),
    ],
)
def test_malformed_replies_are_protocol_errors(
    tmp_path: Any, result: dict[str, Any], fn: Callable[[Any], Any]
) -> None:
    b = _CannedBridge(result, tmp_path)
    b._sock = object()  # type: ignore[assignment]  # hello() must not open a real socket
    with pytest.raises(BridgeError) as e:
        fn(b)
    assert type(e.value) is BridgeError and e.value.code == "protocol"


def _wire_backend(tmp_path: Any, reply: bytes) -> tuple[BridgeBackend, socket.socket]:
    """A BridgeBackend whose socket peer has already queued `reply` as its answer."""
    ours, theirs = socket.socketpair()
    theirs.sendall(reply)
    b = BridgeBackend(home=tmp_path, timeout=5)
    b._sock = ours
    b._token = "a" * 64
    return b, theirs


@pytest.mark.parametrize("const", ["Infinity", "-Infinity", "NaN"])
@pytest.mark.parametrize(
    ("field", "fn"),
    [
        ("bpm", lambda b: b.set_tempo(120.0)),
        ("numerator", lambda b: b.set_signature(4, 4)),
        ("protocol", lambda b: b.hello("a" * 64)),
    ],
)
def test_nan_and_infinity_on_the_wire_are_protocol_errors(
    tmp_path: Any, const: str, field: str, fn: Callable[[Any], Any]
) -> None:
    reply = '{"id": null, "ok": true, "result": {"' + field + '": ' + const + "}}\n"
    b, peer = _wire_backend(tmp_path, reply.encode())
    try:
        with pytest.raises(BridgeError) as e:
            fn(b)
        assert type(e.value) is BridgeError and e.value.code == "protocol"
    finally:
        b.close()
        peer.close()


_HUGE = "1" + "0" * 400


@pytest.mark.parametrize(
    ("result", "fn"),
    [
        ('{"bpm": ' + _HUGE + "}", lambda b: b.set_tempo(120.0)),
        ('{"numerator": ' + _HUGE + '.0, "denominator": 4}', lambda b: b.set_signature(4, 4)),
        ('{"bpm": 1e999}', lambda b: b.set_tempo(120.0)),
        ('{"numerator": 1e999, "denominator": 4}', lambda b: b.set_signature(4, 4)),
        ('{"protocol": 1e999}', lambda b: b.hello("a" * 64)),
    ],
)
def test_huge_numbers_on_the_wire_are_protocol_errors(
    tmp_path: Any, result: str, fn: Callable[[Any], Any]
) -> None:
    reply = '{"id": null, "ok": true, "result": ' + result + "}\n"
    b, peer = _wire_backend(tmp_path, reply.encode())
    try:
        with pytest.raises(BridgeError) as e:
            fn(b)
        assert type(e.value) is BridgeError and e.value.code == "protocol"
    finally:
        b.close()
        peer.close()


def test_runner_aborts_on_an_overflowing_reply(tmp_path: Any) -> None:
    class Bridge(_CannedBridge):
        def call(self, cmd: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
            if cmd == "verify_test_set":
                return {"test_set": {"ok": True, "file_name": self.marker.file_name}}
            return {"bpm": 10**400}

    plan = LivePlan(tempo_bpm=100.0, signature=None, tracks=())
    report = apply_plan(plan, Bridge({}, tmp_path))
    assert report.aborted and "protocol" in report.aborted and not report.ok


def test_runner_aborts_on_a_malformed_reply(tmp_path: Any) -> None:
    class Bridge(_CannedBridge):
        def call(self, cmd: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
            if cmd == "verify_test_set":
                return {"test_set": {"ok": True, "file_name": self.marker.file_name}}
            return {"bpm": "fast"}  # set_tempo reply without a number

    plan = LivePlan(tempo_bpm=100.0, signature=None, tracks=())
    report = apply_plan(plan, Bridge({}, tmp_path))
    assert report.aborted and "protocol" in report.aborted and not report.ok
    assert report.operations[-1]["op"] == "set_tempo"
    assert report.operations[-1]["status"] == "error"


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
