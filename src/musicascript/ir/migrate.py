"""Schema migrations for serialised Music IR.

`migrate(data)` upgrades a raw IR dict (as parsed from JSON) from its `schema_version` to
`SCHEMA_VERSION` by walking `MIGRATIONS`, a registry mapping a version to the step that
upgrades it. A step whose target equals its source is terminal (only allowed for the
current version). `load_ir(text)` migrates and then validates with `MusicIR`.

When the schema changes (see docs/MUSIC_IR_SPEC.md "Versioning"), add a step
`"<old>": Migration("<new>", fn)`, make the new version terminal, and keep the old
fixtures in tests/fixtures/ir/ so they keep loading.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any, NamedTuple

from .models import AUDIO_FIELDS_040, LAYOUT_TARGETS, SCHEMA_VERSION, MusicIR

RawIR = dict[str, Any]
Step = Callable[[RawIR], RawIR]


class MigrationError(ValueError):
    """The data cannot be migrated to the current schema version."""


class Migration(NamedTuple):
    to_version: str
    step: Step


def _identity(data: RawIR) -> RawIR:
    return data


def _v010_to_v020(data: RawIR) -> RawIR:
    """0.1.0 -> 0.2.0 is purely additive (`Bus.controls`, `ControlCurve.device`, both
    optional), so every 0.1.0 document is already a valid 0.2.0 document: only the version
    string changes (set by `migrate`). A document that claims 0.1.0 but already uses the
    0.2.0 fields is rejected instead of being silently upgraded."""
    # Only inspect well-typed containers; wrong types are left for MusicIR validation.
    buses = data.get("buses")
    for i, b in enumerate(buses if isinstance(buses, list) else []):
        if isinstance(b, dict) and "controls" in b:
            # #217: the location, not the (unvalidated) bus id
            raise MigrationError(f"schema 0.1.0 has no Bus.controls (buses[{i}])")
    tracks = data.get("tracks")
    for t in tracks if isinstance(tracks, list) else []:
        controls = t.get("controls") if isinstance(t, dict) else None
        for c in controls if isinstance(controls, list) else []:
            if isinstance(c, dict) and "device" in c:
                raise MigrationError("schema 0.1.0 has no ControlCurve.device")
    return data


def _v020_to_v030(data: RawIR) -> RawIR:
    """0.2.0 -> 0.3.0 adds the optional `MusicIR.speakers` layout and gives the track control
    targets `elevation` / `distance` with `device` null the meaning "spatial trajectory".
    In 0.2.0 such a control could only be an instrument parameter (e.g. a plugin parameter
    keyed `distance`), so it is rewritten losslessly to the device-qualified form
    (`device` = the track's instrument), which 0.3.0 still reads as that parameter. A 0.2.0
    document has no layout, so it keeps its legacy panning and renders exactly as before.
    Documents claiming 0.2.0 that already contain `speakers` are rejected."""
    if "speakers" in data:
        raise MigrationError("schema 0.2.0 has no MusicIR.speakers")
    tracks = data.get("tracks")
    for t in tracks if isinstance(tracks, list) else []:
        if not isinstance(t, dict):
            continue
        controls = t.get("controls")
        inst = t.get("instrument")
        for c in controls if isinstance(controls, list) else []:
            if (
                isinstance(c, dict)
                and c.get("target") in LAYOUT_TARGETS
                and c.get("device") is None
                and isinstance(inst, str)
            ):
                c["device"] = inst
    return data


def _v030_to_v040(data: RawIR) -> RawIR:
    """0.3.0 -> 0.4.0 adds optional fields to `AudioEvent` (region `length`, `slice`,
    `reverse`, `loop`, `loop_xfade`, `stretch`, `pitch`, `gain_db`, `fade_in`, `fade_out`,
    `fade_shape`) and restricts `asset` to registry-id characters (no paths). Their defaults
    describe plain playback from `offset`, so the document content is unchanged; only the
    version string changes. (No 0.3.0 runtime played the asset of an audio event: the
    standalone renderer sounded the track instrument instead. From 0.4.0 the asset plays.)
    A document claiming 0.3.0 that already uses a 0.4.0 field is rejected."""
    tracks = data.get("tracks")
    for t in tracks if isinstance(tracks, list) else []:
        events = t.get("events") if isinstance(t, dict) else None
        for e in events if isinstance(events, list) else []:
            if isinstance(e, dict) and e.get("kind") == "audio":
                extra = sorted(AUDIO_FIELDS_040 & set(e))
                if extra:
                    raise MigrationError(f"schema 0.3.0 AudioEvent has no {', '.join(extra)}")
    return data


def _v040_to_v050(data: RawIR) -> RawIR:
    """0.4.0 -> 0.5.0 (language v0.2) is purely additive: `MusicIR.form` (played section
    instances) and `NoteEvent.params` (per-note parameter map), both optional with empty
    defaults, so every 0.4.0 document is a valid 0.5.0 document with no form and no per-note
    parameters: only the version string changes. Every older document passes through this
    step too, so one that already uses either field is rejected here."""
    if "form" in data:
        raise MigrationError("schemas before 0.5.0 have no MusicIR.form")
    tracks = data.get("tracks")
    for t in tracks if isinstance(tracks, list) else []:
        events = t.get("events") if isinstance(t, dict) else None
        for e in events if isinstance(events, list) else []:
            if isinstance(e, dict) and e.get("kind", "note") == "note" and "params" in e:
                raise MigrationError("schemas before 0.5.0 have no NoteEvent.params")
    return data


def _v050_to_v060(data: RawIR) -> RawIR:
    """0.5.0 -> 0.6.0 widens `MusicIR.meta` values to also allow lists of strings (e.g.
    `style: ["baroque", "serial"]`; before, the compiler dropped the strings of a meta list).
    Every 0.5.0 document is a valid 0.6.0 document, so only the version string changes.
    Every older document passes through this step too, so one whose meta already holds a
    list with a string item is rejected here."""
    meta = data.get("meta")
    for v in meta.values() if isinstance(meta, dict) else []:
        if isinstance(v, list) and any(isinstance(x, str) for x in v):
            # #207: a meta key is caller-chosen, so it is not repeated (like `<key>` in
            # `validation_text`)
            raise MigrationError("schemas before 0.6.0 have no string lists in MusicIR.meta")
    return data


MIGRATIONS: dict[str, Migration] = {
    "0.1.0": Migration("0.2.0", _v010_to_v020),
    "0.2.0": Migration("0.3.0", _v020_to_v030),
    "0.3.0": Migration("0.4.0", _v030_to_v040),
    "0.4.0": Migration("0.5.0", _v040_to_v050),
    "0.5.0": Migration("0.6.0", _v050_to_v060),
    "0.6.0": Migration("0.6.0", _identity),
}


# #120: digits allowed in one `schema_version` component. Externally loaded IR may carry any
# string; a longer component would hit Python's int digit limit (4300) in `int()` and raise a
# bare ValueError, so it is rejected as a MigrationError first.
_MAX_SEMVER_DIGITS = 9


def _semver(v: str) -> tuple[int, int, int] | None:
    """`v` as (major, minor, patch) if it is three dot-separated ASCII digit runs, else None.
    Raises MigrationError for a component longer than _MAX_SEMVER_DIGITS digits."""
    parts = v.split(".")
    # isascii(): str.isdigit() also accepts digits such as '²' that int() rejects
    if len(parts) != 3 or not all(p.isascii() and p.isdigit() for p in parts):
        return None
    if any(len(p) > _MAX_SEMVER_DIGITS for p in parts):
        raise MigrationError(
            f"Music IR schema_version has a component longer than {_MAX_SEMVER_DIGITS} digits"
        )
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def migrate(data: RawIR) -> RawIR:
    """Return a migrated deep copy of `data` whose `schema_version` is `SCHEMA_VERSION`.

    Raises MigrationError for non-objects, missing/non-string versions, versions newer than
    this build supports, versions with no registered migration, and broken step chains.
    The input is never mutated. Validation of the result is left to `MusicIR`.
    """
    if not isinstance(data, dict):
        raise MigrationError(f"Music IR must be a JSON object, got {type(data).__name__}")
    version = data.get("schema_version")
    if not isinstance(version, str):
        raise MigrationError("Music IR has no string 'schema_version'")
    parsed, current = _semver(version), _semver(SCHEMA_VERSION)
    if parsed is not None and current is not None and parsed > current:
        raise MigrationError(
            f"Music IR schema_version is newer than this build supports "
            f"({SCHEMA_VERSION}); upgrade musicascript"
        )
    if version not in MIGRATIONS:
        known = ", ".join(sorted(MIGRATIONS))
        raise MigrationError(
            # #207: fixed wording; the caller's value is never repeated
            f"unknown Music IR schema_version (known: {known}; current: {SCHEMA_VERSION})"
        )
    out = copy.deepcopy(data)
    seen: set[str] = set()
    while True:
        if version in seen:
            raise MigrationError(f"migration cycle at schema_version {version}")
        seen.add(version)
        mig = MIGRATIONS.get(version)
        if mig is None:
            raise MigrationError(f"no migration registered from schema_version {version}")
        out = mig.step(out)
        out["schema_version"] = mig.to_version
        if mig.to_version == version:
            break
        version = mig.to_version
    if version != SCHEMA_VERSION:
        raise MigrationError(
            f"migration chain ended at {version}, expected current version {SCHEMA_VERSION}"
        )
    return out


def load_ir(text: str) -> MusicIR:
    """Parse Music IR JSON of any supported schema version, migrate it, then validate."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise MigrationError(f"Music IR is not valid JSON: {e}") from e
    except (ValueError, RecursionError) as e:
        # #120: a number past Python's int digit limit (4300) raises a bare ValueError and
        # deeply nested arrays/objects a RecursionError; both are invalid input, not crashes
        # #217: fixed wording, the parser's message is not repeated
        what = "nested too deeply" if isinstance(e, RecursionError) else "a number is too long"
        raise MigrationError(f"Music IR is not valid JSON: {what}") from e
    return MusicIR.model_validate(migrate(data))
