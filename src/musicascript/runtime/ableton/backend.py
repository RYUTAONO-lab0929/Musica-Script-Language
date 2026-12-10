"""Live control backends (ADR-0004): the `LiveBackend` protocol, the socket client of the
MusicaScript bridge Remote Script, and an in-memory fake for tests.

`BridgeBackend` talks newline-delimited JSON to the bridge on 127.0.0.1 only. It reads the
per-session token from `<MUSICASCRIPT_HOME>/ableton/session-token` (written by the bridge
when Live loads it) and the optional `bridge.json` next to it (port, test Set name). It was
verified against Live 12.4.16 by the ADR-0004 smoke test (tests/test_ableton_local.py,
docs/evidence/15-ableton-live.md).
"""

from __future__ import annotations

import itertools
import json
import math
import os
import socket
import stat
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol, TypeVar

from .types import (
    DEFAULT_PORT,
    DEFAULT_TEST_SET_NAME,
    SENTINEL_TRACK_NAME,
    AuthError,
    BridgeError,
    Capabilities,
    ClipRef,
    DeviceRef,
    DeviceSpec,
    LiveInfo,
    LiveNote,
    NotTestSetError,
    ParamInfo,
    ParamTarget,
    TestSetMarker,
    TrackKind,
    TrackRef,
    UnsupportedError,
)

_T = TypeVar("_T")
# What a malformed reply can raise while its fields are read (`float(10**400)` and
# `int(float("inf"))` raise OverflowError).
_SHAPE_ERRORS = (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError)

LOOPBACK = "127.0.0.1"
MAX_RESPONSE_BYTES = 1024 * 1024  # same limit as the bridge
MAX_TOKEN_FILE_BYTES = 1024
MAX_CONFIG_BYTES = 4096
RESERVED_PORTS = (11000, 11001, 9877, 9878)
# The bridge reports only a reason code when the Test Set guard fails (never the open Set's
# file name); these are the texts shown to the user.
GUARD_REASONS = {
    "not_saved": "the open Set is not saved",
    "wrong_set": "the open Set is not the configured test Set",
    "no_sentinel": f"track 1 of the open Set is not named {SENTINEL_TRACK_NAME}",
    "read_error": "the bridge could not read the open Set",
}


class LiveBackend(Protocol):
    def connect(self, token: str | None = None, test_set: TestSetMarker | None = None) -> LiveInfo:
        """Authenticate, then run the Test Set guard. Raises AuthError / NotTestSetError."""
        ...

    def verify_test_set(self) -> None: ...
    def capabilities(self) -> Capabilities: ...
    def set_tempo(self, bpm: float) -> float: ...
    def set_signature(self, num: int, den: int) -> tuple[int, int]: ...
    def create_track(self, kind: TrackKind, name: str) -> TrackRef: ...
    def insert_device(self, track: TrackRef, device: DeviceSpec) -> DeviceRef: ...
    def list_params(self, device: DeviceRef) -> list[ParamInfo]: ...
    def set_param(self, device: DeviceRef, name: str, value: float) -> float: ...
    def create_midi_clip(
        self, track: TrackRef, start_beat: float, length_beats: float, notes: Sequence[LiveNote]
    ) -> ClipRef: ...
    def create_audio_clip(
        self, track: TrackRef, asset_path: Path, start_beat: float
    ) -> ClipRef: ...
    def write_automation(
        self, target: ParamTarget, points: Sequence[tuple[float, float]]
    ) -> None: ...
    def set_output_routing(self, track: TrackRef, target: str) -> str: ...
    def undo(self) -> bool: ...
    def close(self) -> None: ...


# --------------------------------------------------------------------------- local files
def home_dir() -> Path:
    env = os.environ.get("MUSICASCRIPT_HOME")
    return Path(env).expanduser() if env else Path.home() / ".musicascript"


def ableton_dir(home: Path | None = None) -> Path:
    return (home if home is not None else home_dir()) / "ableton"


def read_token(directory: Path) -> str:
    """The session token the bridge wrote. Refuses a file others can read or a symlink."""
    path = directory / "session-token"
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise AuthError(
            "no session token: is Live running with the MusicaScript control surface selected?",
            "auth",
        ) from None
    if not stat.S_ISREG(st.st_mode):
        raise AuthError("the session token is not a regular file", "auth")
    if st.st_mode & 0o077:
        raise AuthError("the session token file is readable by others (expected mode 0600)", "auth")
    if st.st_size > MAX_TOKEN_FILE_BYTES:
        raise AuthError("the session token file is too large", "auth")
    token = path.read_text(encoding="ascii", errors="replace").strip()
    if len(token) < 64 or any(c not in "0123456789abcdef" for c in token):
        raise AuthError("the session token file is malformed", "auth")
    return token


def read_bridge_config(directory: Path) -> tuple[int, str]:
    """(port, test Set file name) from `bridge.json`, with the bridge's defaults and rules."""
    port, name = DEFAULT_PORT, DEFAULT_TEST_SET_NAME
    path = directory / "bridge.json"
    if not path.is_file() or path.stat().st_size > MAX_CONFIG_BYTES:
        return port, name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return port, name
    if not isinstance(data, dict):
        return port, name
    p = data.get("port")
    if isinstance(p, int) and not isinstance(p, bool) and 1024 <= p <= 65535:
        if p not in RESERVED_PORTS:
            port = p
    n = data.get("test_set_name")
    if (
        isinstance(n, str)
        and n.endswith(".als")
        and n != ".als"
        and not n.startswith(".")
        and "/" not in n
        and "\\" not in n
        and len(n) <= 255
        and all(ord(c) >= 32 and ord(c) != 127 for c in n)
    ):
        name = n
    return port, name


# --------------------------------------------------------------------------- bridge client
_ERRORS: dict[str, type[BridgeError]] = {
    "auth": AuthError,
    "not_test_set": NotTestSetError,
    "unsupported": UnsupportedError,
}


def _error(code: str, message: str) -> BridgeError:
    return _ERRORS.get(code, BridgeError)(message, code)


def _no_constant(name: str) -> Any:
    """`parse_constant` hook: the bridge never sends NaN or Infinity (it encodes with
    allow_nan=False), so a reply that has them is a protocol error."""
    raise BridgeError(f"the bridge sent {name}, which is not valid JSON", "protocol")


def _finite_float(text: str) -> float:
    """`parse_float` hook: a number too large for a float (e.g. `1e999`) would decode as
    infinity, which the bridge never sends."""
    value = float(text)
    if not math.isfinite(value):
        raise BridgeError("the bridge sent a number out of range", "protocol")
    return value


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _track(data: Any) -> TrackRef:
    return TrackRef(index=int(data["index"]), name=str(data["name"]))


class BridgeBackend:
    """Client of the MusicaScript bridge Remote Script."""

    def __init__(
        self,
        port: int | None = None,
        *,
        home: Path | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.dir = ableton_dir(home)
        cfg_port, cfg_name = read_bridge_config(self.dir)
        self.port = port if port is not None else cfg_port
        self.marker = TestSetMarker(file_name=cfg_name)
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = b""
        self._token = ""
        self._ids = itertools.count(1)

    # ---------------------------------------------------------------- transport
    def _open(self) -> None:
        try:
            self._sock = socket.create_connection((LOOPBACK, self.port), timeout=self.timeout)
        except OSError as e:
            raise BridgeError(
                f"cannot reach the bridge on {LOOPBACK}:{self.port} ({type(e).__name__}); is "
                "Live running with the MusicaScript control surface selected?",
                "unreachable",
            ) from None

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def _readline(self) -> bytes:
        assert self._sock is not None
        while b"\n" not in self._buf:
            if len(self._buf) > MAX_RESPONSE_BYTES:
                raise BridgeError("the bridge response exceeds the size limit", "too_large")
            try:
                chunk = self._sock.recv(65536)
            except TimeoutError:
                self.close()
                raise BridgeError("the bridge did not answer in time", "timeout") from None
            except OSError as e:  # reset by the bridge, Live quit, ...
                self.close()
                raise BridgeError(
                    f"the connection to the bridge broke ({type(e).__name__})", "closed"
                ) from None
            if not chunk:
                self.close()
                raise BridgeError("the bridge closed the connection", "closed")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return line

    def call(self, cmd: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._sock is None:
            raise BridgeError("not connected", "closed")
        req_id = next(self._ids)
        req = {"id": req_id, "token": self._token, "cmd": cmd, "args": args or {}}
        data = json.dumps(req, allow_nan=False).encode("utf-8") + b"\n"
        try:
            self._sock.sendall(data)
        except OSError as e:  # broken pipe / reset: Live quit or the script was reloaded
            self.close()
            raise BridgeError(
                f"the connection to the bridge broke ({type(e).__name__})", "closed"
            ) from None
        try:
            resp = json.loads(
                self._readline().decode("utf-8"),
                parse_constant=_no_constant,
                parse_float=_finite_float,
            )
        except (UnicodeDecodeError, ValueError):
            raise BridgeError("the bridge sent invalid JSON", "protocol") from None
        if not isinstance(resp, dict) or resp.get("id") not in (req_id, None):
            raise BridgeError("the bridge answered a different request", "protocol")
        if resp.get("ok") is True and isinstance(resp.get("result"), dict):
            result: dict[str, Any] = resp["result"]
            return result
        err = _obj(resp.get("error"))
        code = str(err.get("code", "bridge_error"))
        if code == "auth":
            self.close()
        raise _error(code, str(err.get("message", "the bridge refused the command")))

    def _reply(
        self, cmd: str, args: dict[str, Any] | None, parse: Callable[[dict[str, Any]], _T]
    ) -> _T:
        """`call`, then read the result with `parse`. A result that lacks a field or has one of
        the wrong type is a protocol error (so the runner aborts with a report), not a crash."""
        r = self.call(cmd, args)
        try:
            return parse(r)
        except _SHAPE_ERRORS:
            raise BridgeError(f"the bridge sent a malformed reply to {cmd}", "protocol") from None

    # ---------------------------------------------------------------- LiveBackend
    def connect(self, token: str | None = None, test_set: TestSetMarker | None = None) -> LiveInfo:
        info = self.hello(token, test_set)
        if not info.test_set_ok:
            raise NotTestSetError(f"refusing to write: {info.test_set_reason}", "not_test_set")
        return info

    def hello(self, token: str | None = None, test_set: TestSetMarker | None = None) -> LiveInfo:
        """Authenticate and read the guard result without requiring it to pass."""
        if test_set is not None:
            self.marker = test_set
        self._token = token if token is not None else read_token(self.dir)
        if self._sock is None:
            self._open()
        r = self.call("hello")
        try:
            protocol = int(r.get("protocol", 0))
        except _SHAPE_ERRORS:
            raise BridgeError("the bridge sent a malformed reply to hello", "protocol") from None
        guard = _obj(r.get("test_set"))
        ok = guard.get("ok") is True
        code = str(guard.get("code", ""))
        reason = "" if ok else GUARD_REASONS.get(code, "refused (unknown reason code)")
        file_name = guard.get("file_name") if ok else None
        # the client re-checks what it expects, so a misconfigured bridge cannot pass
        if ok and file_name != self.marker.file_name:
            ok, reason = False, "the bridge's test Set name differs from the configured one"
        if ok and self.marker.sentinel_track != SENTINEL_TRACK_NAME:
            ok, reason = False, "unexpected sentinel track name"
        return LiveInfo(
            live_version=r.get("live_version") if isinstance(r.get("live_version"), str) else None,
            protocol=protocol,
            test_set_ok=ok,
            test_set_reason=reason,
            file_name=file_name if isinstance(file_name, str) else None,
        )

    def verify_test_set(self) -> None:
        r = self.call("verify_test_set")
        guard = _obj(r.get("test_set"))
        if guard.get("ok") is not True or guard.get("file_name") != self.marker.file_name:
            raise NotTestSetError("the open Set is not the configured test Set", "not_test_set")

    def capabilities(self) -> Capabilities:
        return Capabilities.from_dict(self.call("capabilities"))

    def set_tempo(self, bpm: float) -> float:
        return self._reply("set_tempo", {"bpm": bpm}, lambda r: float(r["bpm"]))

    def set_signature(self, num: int, den: int) -> tuple[int, int]:
        return self._reply(
            "set_signature",
            {"numerator": num, "denominator": den},
            lambda r: (int(r["numerator"]), int(r["denominator"])),
        )

    def create_track(self, kind: TrackKind, name: str) -> TrackRef:
        if kind == "return":
            raise UnsupportedError("return tracks are not supported by the bridge", "unsupported")
        return self._reply(
            "create_track", {"kind": kind, "name": name}, lambda r: _track(r["track"])
        )

    def insert_device(self, track: TrackRef, device: DeviceSpec) -> DeviceRef:
        def parse(r: dict[str, Any]) -> DeviceRef:
            d = r["device"]
            return DeviceRef(track=_track(d["track"]), index=int(d["index"]), name=str(d["name"]))

        return self._reply(
            "insert_device", {"track": track.to_wire(), "device": device.name}, parse
        )

    def list_params(self, device: DeviceRef) -> list[ParamInfo]:
        def parse(r: dict[str, Any]) -> list[ParamInfo]:
            return [
                ParamInfo(
                    index=int(p["index"]),
                    name=str(p["name"]),
                    value=float(p["value"]),
                    min=float(p["min"]),
                    max=float(p["max"]),
                    is_quantized=bool(p.get("is_quantized", False)),
                )
                for p in r["params"]
            ]

        return self._reply("list_params", {"device": device.to_wire()}, parse)

    def set_param(self, device: DeviceRef, name: str, value: float) -> float:
        args = {"device": device.to_wire(), "name": name, "value": value}
        return self._reply("set_param", args, lambda r: float(r["value"]))

    def create_midi_clip(
        self, track: TrackRef, start_beat: float, length_beats: float, notes: Sequence[LiveNote]
    ) -> ClipRef:
        def parse(r: dict[str, Any]) -> ClipRef:
            count = r.get("note_count")
            return ClipRef(
                track=track,
                start_beat=float(r["clip"]["start"]),
                length_beats=float(r["clip"]["length"]),
                note_count=count if isinstance(count, int) else None,
            )

        args = {
            "track": track.to_wire(),
            "start": start_beat,
            "length": length_beats,
            "notes": [n.to_wire() for n in notes],
        }
        return self._reply("create_midi_clip", args, parse)

    def create_audio_clip(self, track: TrackRef, asset_path: Path, start_beat: float) -> ClipRef:
        raise UnsupportedError("arrangement audio clips are not in bridge v1", "unsupported")

    def write_automation(self, target: ParamTarget, points: Sequence[tuple[float, float]]) -> None:
        raise UnsupportedError("automation writing is not in bridge v1", "unsupported")

    def set_output_routing(self, track: TrackRef, target: str) -> str:
        args = {"track": track.to_wire(), "target": target}
        return self._reply("set_output_routing", args, lambda r: str(r["output"]))

    def undo(self) -> bool:
        return self._reply("undo", None, lambda r: bool(r["undone"]))


# --------------------------------------------------------------------------- fake
class FakeBackend:
    """In-memory stand-in with the bridge's rules (token, guard on every write, allow-list of
    parameter names from `list_params`). For tests only; it never talks to Live."""

    TOKEN = "f" * 64
    DEFAULT_PARAMS = (("Device On", 0.0, 1.0, 1.0), ("Volume", -70.0, 6.0, 0.0))

    def __init__(
        self,
        caps: Capabilities | None = None,
        *,
        file_name: str | None = DEFAULT_TEST_SET_NAME,
        sentinel: bool = True,
    ) -> None:
        self.caps = caps if caps is not None else Capabilities.all()
        self.file_name = file_name
        self.sentinel = sentinel
        self.connected = False
        self.tempo = 120.0
        self.signature = (4, 4)
        self.tracks: list[dict[str, Any]] = [
            {"name": SENTINEL_TRACK_NAME, "kind": "midi", "devices": [], "clips": []}
        ]
        self.log: list[str] = []
        self.guard_checks = 0

    def _guard_reason(self) -> str:
        if self.file_name != DEFAULT_TEST_SET_NAME:
            return "the open Set is not the configured test Set"
        if not self.sentinel:
            return f"track 1 is not named {SENTINEL_TRACK_NAME}"
        return ""

    def _write(self, what: str) -> None:
        if not self.connected:
            raise AuthError("not connected", "auth")
        reason = self._guard_reason()
        if reason:
            raise NotTestSetError(reason, "not_test_set")
        self.log.append(what)

    def _require(self, cap: bool, what: str) -> None:
        if not cap:
            raise UnsupportedError(f"{what} is not supported", "unsupported")

    def _ref(self, track: TrackRef) -> dict[str, Any]:
        if not 0 < track.index < len(self.tracks) or self.tracks[track.index]["name"] != track.name:
            raise BridgeError("no track with that index and name", "not_found")
        return self.tracks[track.index]

    def connect(self, token: str | None = None, test_set: TestSetMarker | None = None) -> LiveInfo:
        if token != self.TOKEN:
            raise AuthError("missing or wrong session token", "auth")
        self.connected = True
        reason = self._guard_reason()
        if reason:
            raise NotTestSetError(f"refusing to write: {reason}", "not_test_set")
        return LiveInfo("fake", 1, True, "", self.file_name)

    def verify_test_set(self) -> None:
        self.guard_checks += 1
        reason = self._guard_reason()
        if reason:
            raise NotTestSetError(reason, "not_test_set")

    def capabilities(self) -> Capabilities:
        return self.caps

    def set_tempo(self, bpm: float) -> float:
        self._write("set_tempo")
        self._require(self.caps.set_tempo, "set_tempo")
        self.tempo = bpm
        return self.tempo

    def set_signature(self, num: int, den: int) -> tuple[int, int]:
        self._write("set_signature")
        self._require(self.caps.set_signature, "set_signature")
        self.signature = (num, den)
        return self.signature

    def create_track(self, kind: TrackKind, name: str) -> TrackRef:
        self._write("create_track")
        self._require(kind != "return", "return tracks")
        self.tracks.append({"name": name, "kind": kind, "devices": [], "clips": []})
        return TrackRef(len(self.tracks) - 1, name)

    def insert_device(self, track: TrackRef, device: DeviceSpec) -> DeviceRef:
        self._write("insert_device")
        self._require(self.caps.insert_device, "insert_device")
        t = self._ref(track)
        params = {n: {"min": lo, "max": hi, "value": v} for n, lo, hi, v in self.DEFAULT_PARAMS}
        t["devices"].append({"name": device.name, "params": params})
        return DeviceRef(track, len(t["devices"]) - 1, device.name)

    def _device(self, device: DeviceRef) -> dict[str, Any]:
        t = self._ref(device.track)
        devices = t["devices"]
        if device.index >= len(devices) or devices[device.index]["name"] != device.name:
            raise BridgeError("no device with that index and name", "not_found")
        found: dict[str, Any] = devices[device.index]
        return found

    def list_params(self, device: DeviceRef) -> list[ParamInfo]:
        self._write("list_params")
        params = self._device(device)["params"]
        return [
            ParamInfo(i, n, p["value"], p["min"], p["max"])
            for i, (n, p) in enumerate(params.items())
        ]

    def set_param(self, device: DeviceRef, name: str, value: float) -> float:
        self._write("set_param")
        params = self._device(device)["params"]
        if name not in params:
            raise BridgeError("the device has no unique parameter of that name", "not_found")
        p = params[name]
        if not p["min"] <= value <= p["max"]:
            raise BridgeError("value is outside the parameter's range", "bad_request")
        p["value"] = value
        return float(p["value"])

    def create_midi_clip(
        self, track: TrackRef, start_beat: float, length_beats: float, notes: Sequence[LiveNote]
    ) -> ClipRef:
        self._write("create_midi_clip")
        self._require(self.caps.create_midi_clip, "create_midi_clip")
        t = self._ref(track)
        t["clips"].append({"start": start_beat, "length": length_beats, "notes": list(notes)})
        return ClipRef(track, start_beat, length_beats, len(notes))

    def create_audio_clip(self, track: TrackRef, asset_path: Path, start_beat: float) -> ClipRef:
        self._write("create_audio_clip")
        raise UnsupportedError("arrangement audio clips are not supported", "unsupported")

    def write_automation(self, target: ParamTarget, points: Sequence[tuple[float, float]]) -> None:
        self._write("write_automation")
        raise UnsupportedError("automation writing is not supported", "unsupported")

    def set_output_routing(self, track: TrackRef, target: str) -> str:
        self._write("set_output_routing")
        self._require(self.caps.set_output_routing, "set_output_routing")
        self._ref(track)["output"] = target
        return target

    def undo(self) -> bool:
        self._write("undo")
        return True

    def close(self) -> None:
        self.connected = False
