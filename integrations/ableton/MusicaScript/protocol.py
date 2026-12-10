"""Wire protocol: one JSON object per line, in both directions.

Request:  {"id": <int>, "token": "<hex>", "cmd": "<name>", "args": {...}}
Response: {"id": <int or null>, "ok": true, "result": {...}}
       or {"id": <int or null>, "ok": false, "error": {"code": "<code>", "message": "..."}}

Order of checks for each request, before anything runs: size limit, JSON object shape,
token (constant-time compare; a failure closes the connection), command allow-list, Test Set
guard for guarded commands (re-checked on every guarded command, so every write batch sees a
fresh check). Pure logic, no sockets and no Live imports.
"""

import hmac
import json

from .commands import CommandError
from .guard import check_test_set

PROTOCOL_VERSION = 1
MAX_REQUEST_BYTES = 512 * 1024  # one line, newline excluded
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_ID = 2**53


def _error(req_id, code, message):
    return {"id": req_id, "ok": False, "error": {"code": code, "message": message}}


def encode(response):
    """One response line (bytes). A response over the limit becomes a `too_large` error, and
    one that cannot be serialised (NaN, infinity, a non-JSON value from Live) an
    `internal_error`, so encoding never raises."""
    try:
        data = json.dumps(response, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        data = json.dumps(
            _error(_safe_id(response), "internal_error", "the response could not be encoded")
        ).encode("utf-8")
    if len(data) + 1 > MAX_RESPONSE_BYTES:
        data = json.dumps(
            _error(_safe_id(response), "too_large", "the response exceeds the size limit")
        ).encode("utf-8")
    return data + b"\n"


def _safe_id(response):
    rid = response.get("id") if isinstance(response, dict) else None
    if isinstance(rid, bool) or not isinstance(rid, int) or abs(rid) > MAX_ID:
        return None
    return rid


def _token_bytes(token):
    """The token as ASCII bytes, or b"" for anything else (never raises)."""
    if not isinstance(token, str):
        return b""
    try:
        return token.encode("ascii")
    except UnicodeError:  # e.g. a lone surrogate such as "\ud800"
        return b""


class Dispatcher:
    """Turns one request line into (response dict, close_connection)."""

    def __init__(self, token, test_set_name, commands, log=None):
        if not isinstance(token, str) or len(token) < 64:
            raise ValueError("the session token must have at least 32 bytes (64 hex chars)")
        self._token = token.encode("ascii")
        self.test_set_name = test_set_name
        self.commands = commands
        self.log = log

    def guard(self):
        return check_test_set(self.commands.song, self.test_set_name)

    def handle_line(self, line):
        """Never raises: an unexpected error (deeply nested JSON -> RecursionError, ...) is a
        `bad_request` that closes the connection, so one bad client cannot stop the server."""
        try:
            return self._handle_line(line)
        except Exception as exc:
            if self.log is not None:
                self.log("bad request: " + type(exc).__name__)
            return _error(None, "bad_request", "the request could not be processed"), True

    def _handle_line(self, line):
        if len(line) > MAX_REQUEST_BYTES:
            return _error(None, "too_large", "the request exceeds the size limit"), True
        try:
            req = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return _error(None, "bad_request", "the request is not valid JSON"), True
        if not isinstance(req, dict):
            return _error(None, "bad_request", "the request must be a JSON object"), True
        req_id = req.get("id")
        if isinstance(req_id, bool) or not isinstance(req_id, int) or abs(req_id) > MAX_ID:
            req_id = None
        # constant time on ASCII bytes; a missing, non-ASCII or wrong token closes the
        # connection before the command name is even looked at
        if not hmac.compare_digest(_token_bytes(req.get("token")), self._token):
            return _error(req_id, "auth", "missing or wrong session token"), True
        cmd = req.get("cmd")
        args = req.get("args", {})
        if not isinstance(cmd, str) or cmd not in self.commands.COMMANDS:
            return _error(req_id, "unknown_command", "the command is not allow-listed"), False
        if not isinstance(args, dict):
            return _error(req_id, "bad_request", "args must be an object"), False
        method_name, guarded = self.commands.COMMANDS[cmd]
        guard = self.guard()
        if guarded and not guard["ok"]:
            return _error(req_id, "not_test_set", guard["code"] + ": " + guard["reason"]), False
        try:
            result = getattr(self.commands, method_name)(args, guard)
        except CommandError as exc:
            return _error(req_id, exc.code, exc.message), False
        except Exception as exc:  # a LOM error: report its type only, keep serving
            if self.log is not None:
                self.log("command " + cmd + " failed: " + type(exc).__name__ + ": " + str(exc))
            return _error(req_id, "live_error", "Live raised " + type(exc).__name__), False
        return {"id": req_id, "ok": True, "result": result}, False
