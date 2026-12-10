"""MusicaScript bridge: a minimal Ableton Live Remote Script (ADR-0004, issue #25).

Live loads this folder from the User Library `Remote Scripts` folder and calls
`create_instance(c_instance)` when the user picks "MusicaScript" as a Control Surface.

Everything that needs Live (`_Framework`, the Live Object Model) lives in `surface.py` and
`commands.py` and is imported lazily or duck-typed, so the protocol, guard, config and server
modules can be unit-tested without Live (tests/test_ableton_bridge.py).

Compatibility: Live's embedded Python version is not known to us **[unverified]**, so this
package uses the standard library only and avoids 3.8+ syntax (no walrus, no `match`, no
`X | Y` annotations, no f-string `=` specifiers).
"""


def create_instance(c_instance):
    # [unverified] the entry point name and signature follow the `_Framework` convention
    # used by Live's own and third-party Remote Scripts; not yet measured on Live 12.
    from .surface import MusicaScriptSurface

    return MusicaScriptSurface(c_instance)
