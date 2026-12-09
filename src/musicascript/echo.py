"""Shortening of user text echoed in messages (#103, #108).

Shared by the language diagnostics (`musicascript.lang.diagnostics`) and the Music IR
validators (`musicascript.ir.models`), which may see externally loaded IR JSON; it lives here
so that `ir` does not depend on `lang`.
"""

from __future__ import annotations

from collections.abc import Iterable

# #103: user-written names (and other user text) echoed in a message are shortened so that a
# diagnostic stays small however long the name is, and control characters are escaped so that
# user text (a string literal may hold a newline) can never start a line of its own in
# `Diagnostic.format()` output. Text whose escaped form has up to SHOWN_NAME_LEN characters
# (the section/part name limit of MS209) is echoed in full.
SHOWN_NAME_LEN = 64
_SHORT_HEAD = 40  # characters kept (escaped form) from a longer text
SHOWN_LIST_LEN = 16  # names listed in a hint such as "sections: a, b, ..."
_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _escape(c: str) -> str:
    """One character as echoed: C0/C1 controls and DEL as `\\n`, `\\r`, `\\t` or `\\xNN`,
    the Unicode line/paragraph separators and lone surrogates (only possible in text loaded
    from JSON; they cannot be written out as UTF-8) as `\\uNNNN`, anything else unchanged."""
    o = ord(c)
    if o < 0x20 or 0x7F <= o < 0xA0:
        return _ESCAPES.get(c, f"\\x{o:02x}")
    if o in (0x2028, 0x2029) or 0xD800 <= o <= 0xDFFF:
        return f"\\u{o:04x}"
    return c


def shorten(text: str) -> str:
    """`text` with control characters escaped; if that is longer than SHOWN_NAME_LEN
    characters, only its first 40 (never splitting an escape) followed by
    `... (<length> chars)`, the length counting characters of `text`, e.g.
    `SSSS... (100000 chars)`."""
    shown: list[str] = []
    size = 0
    for c in text:
        e = _escape(c)
        if size + len(e) > SHOWN_NAME_LEN:  # too long: cut back to the head
            head: list[str] = []
            kept = 0
            for piece in shown:
                if kept + len(piece) > _SHORT_HEAD:
                    break
                head.append(piece)
                kept += len(piece)
            return f"{''.join(head)}... ({len(text)} chars)"
        shown.append(e)
        size += len(e)
    return "".join(shown)


def shorten_list(names: Iterable[str]) -> str:
    """Comma-separated `names`, each shortened; past SHOWN_LIST_LEN names the rest are
    counted (`, ... (n more)`). An empty input gives an empty string."""
    items = list(names)
    shown = ", ".join(shorten(n) for n in items[:SHOWN_LIST_LEN])
    if len(items) > SHOWN_LIST_LEN:
        shown += f", ... ({len(items) - SHOWN_LIST_LEN} more)"
    return shown
