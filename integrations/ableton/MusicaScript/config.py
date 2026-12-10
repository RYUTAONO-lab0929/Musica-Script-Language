"""Bridge configuration, the per-session token and their files.

Files live in `<home>/ableton/`, where `<home>` is `$MUSICASCRIPT_HOME` if set, else
`~/.musicascript` (the same rule as the `musicascript` Python package):

- `session-token`: a fresh random token, written with mode 0600 each time the script starts
  and removed when it stops.
- `bridge.json` (optional, written by the user): `{"port": 9201,
  "test_set_name": "MusicaScript-Test.als"}`. Invalid values fall back to the defaults and
  are reported in Live's log; the file can never widen what the bridge accepts.
"""

import json
import os
import secrets

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9201
# Ports other bridges use (ADR-0004 Decision 1): AbletonOSC 11000/11001, and 9877/9878 seen in
# locally installed third-party bridge code. The bridge never listens on them.
RESERVED_PORTS = (11000, 11001, 9877, 9878)
DEFAULT_TEST_SET_NAME = "MusicaScript-Test.als"
SENTINEL_TRACK_NAME = "__MUSICASCRIPT_TEST_SET__"
TOKEN_BYTES = 32  # >= 32 bytes from the OS CSPRNG (ADR-0004)
TOKEN_FILE = "session-token"
CONFIG_FILE = "bridge.json"
MAX_CONFIG_BYTES = 4096


def home_dir():
    env = os.environ.get("MUSICASCRIPT_HOME")
    if env:
        return os.path.expanduser(env)
    return os.path.join(os.path.expanduser("~"), ".musicascript")


def ableton_dir(home=None):
    return os.path.join(home if home is not None else home_dir(), "ableton")


def valid_port(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1024 <= value <= 65535
        and value not in RESERVED_PORTS
    )


def valid_set_name(value):
    if not isinstance(value, str) or not value.endswith(".als") or len(value) > 255:
        return False
    if value == ".als" or "/" in value or "\\" in value or value.startswith("."):
        return False
    return all(ord(ch) >= 32 and ord(ch) != 127 for ch in value)


def load_config(directory):
    """(config dict, list of warnings). Missing or invalid values use the defaults."""
    cfg = {"port": DEFAULT_PORT, "test_set_name": DEFAULT_TEST_SET_NAME}
    warnings = []
    path = os.path.join(directory, CONFIG_FILE)
    if not os.path.isfile(path):
        return cfg, warnings
    try:
        if os.path.getsize(path) > MAX_CONFIG_BYTES:
            raise ValueError("config file too large")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("config must be a JSON object")
    except (OSError, ValueError) as exc:
        warnings.append("ignoring " + CONFIG_FILE + ": " + type(exc).__name__)
        return cfg, warnings
    if "port" in data:
        if valid_port(data["port"]):
            cfg["port"] = data["port"]
        else:
            warnings.append("ignoring invalid port in " + CONFIG_FILE)
    if "test_set_name" in data:
        if valid_set_name(data["test_set_name"]):
            cfg["test_set_name"] = data["test_set_name"]
        else:
            warnings.append("ignoring invalid test_set_name in " + CONFIG_FILE)
    return cfg, warnings


def new_token():
    """64 hex characters = 32 random bytes from the OS CSPRNG."""
    return secrets.token_hex(TOKEN_BYTES)


def write_token(directory, token):
    """Write `token` to `<directory>/session-token` with mode 0600 (directory 0700).

    The file is created under a fresh temporary name with O_EXCL and mode 0600, then renamed
    over the old one, so it is never readable by other users, not even briefly. Whether a
    Remote Script may write here is [unverified] (ADR-0004 smoke test)."""
    if not os.path.isdir(directory):
        os.makedirs(directory, mode=0o700)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    final = os.path.join(directory, TOKEN_FILE)
    tmp = final + ".tmp-" + secrets.token_hex(8)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, (token + "\n").encode("ascii"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, final)
    return final


def remove_token(directory):
    try:
        os.remove(os.path.join(directory, TOKEN_FILE))
    except OSError:
        pass
