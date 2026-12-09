"""Characters that XML 1.0 does not allow, removed from a tree before it is written (#123).

User text reaches the MusicXML and MEI writers (title, part names, IR version and source
hash from external IR JSON, ...). XML 1.0 allows only TAB, LF and CR from the C0 controls and
neither U+FFFE/U+FFFF nor surrogates; `xml.etree` writes such characters unchanged, so a
document holding one is not well-formed (and a lone surrogate cannot be encoded as UTF-8 at
all). `clean_tree` replaces each with U+FFFD in every text, tail and attribute value of the
finished tree, so no element the writers add later can be missed; a tree without such
characters is left untouched, so its output is byte-identical.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from musicascript.echo import shorten

REPLACEMENT = "�"
# C0 controls except TAB, LF, CR; all surrogates (only lone ones can occur in a str read from
# JSON); the noncharacters U+FFFE and U+FFFF.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


def _clean(text: str | None, found: list[str], count: list[int]) -> str | None:
    if text is None:
        return None
    new, n = _NOT_XML.subn(REPLACEMENT, text)
    if n:
        if not found:
            found.append(text)
        count[0] += n
    return new


def clean_tree(root: ET.Element) -> str | None:
    """Replace XML-invalid characters under `root` in place; a warning, or None if none."""
    found: list[str] = []
    count = [0]
    for el in root.iter():
        el.text = _clean(el.text, found, count)
        el.tail = _clean(el.tail, found, count)
        for k, v in el.attrib.items():
            el.attrib[k] = _clean(v, found, count) or ""
    if not count[0]:
        return None
    return (
        f"{count[0]} character(s) not allowed in XML 1.0 replaced with U+FFFD "
        f'(first in "{shorten(found[0])}")'
    )
