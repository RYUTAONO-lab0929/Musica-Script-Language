"""ElementTree parsing that refuses DTD entity tricks (#192 L3).

Shared by the corpus readers (`musicascript.corpus.formats`, also used for user score files)
and the MEI self-check (`musicascript.export.mei`). Like `datasets/imslp/verify.py`, a
document is refused when it declares an entity (general or parameter, internal or external),
which covers billion-laughs expansion and external-entity (XXE) documents. A document with an
internal DTD subset (`<!DOCTYPE x [ ... ]>`) is refused as well. A bare external DOCTYPE
reference such as MusicXML's `<!DOCTYPE score-partwise PUBLIC "..." "http://.../partwise.dtd">`
is still accepted: expat never fetches it, and real MusicXML files carry one.

The check is a separate expat pass that stops at the first start tag. The DTD always comes
before the root element, so the pass costs almost nothing and rejects a hostile document
before any entity is expanded.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import xml.parsers.expat


class UnsafeXML(ValueError):
    """The document declares entities, has an internal DTD subset, or declares an encoding
    that expat cannot read (a multi-byte one such as Shift_JIS), so it cannot be checked."""


class _RootReached(Exception):
    pass


def check_prolog(data: bytes) -> None:
    """Raise `UnsafeXML` if the prolog of `data` declares entities or an internal DTD subset.

    Malformed input is not reported here; the real parse that follows reports it.
    """
    parser = xml.parsers.expat.ParserCreate()

    def doctype(_name: str, _sysid: str | None, _pubid: str | None, internal: int) -> None:
        if internal:
            raise UnsafeXML("XML with an internal DTD subset is not accepted")

    def entity(*_: object) -> None:
        raise UnsafeXML("XML entity declarations are not accepted")

    def root(*_: object) -> None:
        raise _RootReached

    parser.StartDoctypeDeclHandler = doctype
    parser.EntityDeclHandler = entity
    parser.StartElementHandler = root
    try:
        parser.Parse(data, True)
    except (_RootReached, xml.parsers.expat.ExpatError):
        return
    except UnsafeXML:
        raise
    except ValueError as e:
        # pyexpat raises a plain ValueError ("multi-byte encodings are not supported") for a
        # declared encoding such as Shift_JIS or EUC-JP (#192 N2). The prolog could not be
        # checked, so the document is refused (fail closed) as UnsafeXML, which every caller
        # already reports (FormatError in the corpus readers, a problem in check_mei).
        raise UnsafeXML(f"XML in an unsupported encoding is not accepted ({e})") from None


def fromstring(data: bytes) -> ET.Element:
    """`ET.fromstring` after `check_prolog`. Raises `UnsafeXML` or `ET.ParseError`."""
    check_prolog(data)
    return ET.fromstring(data)
