"""Test Set guard (ADR-0004): the bridge writes only to the dedicated MusicaScript test Set.

Both checks must pass, and any error while reading the Set fails closed:
1. `song.file_path` is non-empty and its file name equals the configured test Set name.
2. Track 0 is named exactly `__MUSICASCRIPT_TEST_SET__`.

Whether `Song.file_path` is readable from a Python Remote Script is [unverified]; the LOM
reference documents it for Max for Live. If it is missing, the guard fails closed.
"""

from .config import SENTINEL_TRACK_NAME


def _basename(path):
    # Accept either separator so that a Windows-style path cannot pass by accident.
    return path.replace("\\", "/").rsplit("/", 1)[-1]


# Reason codes (part of the wire protocol: `hello` reports only these when the guard fails).
NOT_SAVED = "not_saved"
WRONG_SET = "wrong_set"
NO_SENTINEL = "no_sentinel"
READ_ERROR = "read_error"


def public_result(result):
    """What `hello` may tell a client: pass/fail and a reason code. The file name of a Set
    that is not the test Set is never sent."""
    if result["ok"]:
        return {"ok": True, "code": "", "file_name": result["file_name"]}
    return {"ok": False, "code": result["code"]}


def check_test_set(song, test_set_name):
    """A dict: ok (bool), code (str), reason (str), file_name (str or None), sentinel (bool).
    `file_name` is for the bridge itself; see `public_result` for what clients get."""
    result = {"ok": False, "code": "", "reason": "", "file_name": None, "sentinel": False}
    try:
        path = getattr(song, "file_path", None)
        if not isinstance(path, str) or not path:
            result["code"] = NOT_SAVED
            result["reason"] = "the Set is not saved (song.file_path is empty or unavailable)"
            return result
        name = _basename(path)
        result["file_name"] = name
        if name != test_set_name:
            result["code"] = WRONG_SET
            result["reason"] = "the open Set is not the configured test Set"
            return result
        tracks = list(song.tracks)
        first = tracks[0].name if tracks else None
        result["sentinel"] = first == SENTINEL_TRACK_NAME
        if not result["sentinel"]:
            result["code"] = NO_SENTINEL
            result["reason"] = "track 1 is not named " + SENTINEL_TRACK_NAME
            return result
    except Exception as exc:  # fail closed on anything the LOM throws
        result = {"ok": False, "code": READ_ERROR, "reason": "", "file_name": None}
        result["sentinel"] = False
        result["reason"] = "could not read the Set: " + type(exc).__name__
        return result
    result["ok"] = True
    return result
