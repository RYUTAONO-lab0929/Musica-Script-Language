"""Source formatter: canonical indentation and spacing. Comment-preserving, line-based.

Guarantee (tested): format(format(s)) == format(s) and parse(format(s)) == parse(s) up to spans.
"""

from __future__ import annotations

import re

INDENT = "  "
_STRING = re.compile(r'"(?:\\.|[^"\\])*"')


def _split_code_comment(line: str) -> tuple[str, str]:
    in_str = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and in_str:
            i += 2
            continue
        if ch == '"':
            in_str = not in_str
        elif not in_str and line.startswith("//", i):
            return line[:i], line[i:]
        i += 1
    return line, ""


def _norm_code(code: str) -> str:
    # protect strings
    strings: list[str] = []

    def keep(m: re.Match[str]) -> str:
        strings.append(m.group(0))
        return f"\x00{len(strings) - 1}\x00"

    s = _STRING.sub(keep, code)
    if "\x00" in _STRING.sub("", code):
        # #120: a NUL outside a string (never valid source) would be mistaken for a string
        # placeholder below (IndexError, or int() past Python's digit limit): leave the line
        return code.strip()
    s = re.sub(r"[ \t]+", " ", s.strip())
    s = re.sub(r"\s*,\s*", ", ", s)
    s = re.sub(r"\s*\|\s*", " | ", s)
    s = re.sub(r"\s*->\s*", " -> ", s)
    # a lone `=` (let/def/instrument/bus), never part of the v0.2 comparisons <= >= == !=
    s = re.sub(r"(?<![<>=!])\s*(?<![<>=!])=(?!=)\s*", " = ", s)
    s = re.sub(r"\[\s+", "[", s)
    s = re.sub(r"\s+\]", "]", s)
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+\)", ")", s)
    s = re.sub(r"\s*\{\s*$", " {", s)
    s = s.replace(", ]", "]")
    return re.sub(r"\x00(\d+)\x00", lambda m: strings[int(m.group(1))], s)


def format_source(src: str) -> str:
    out: list[str] = []
    depth = 0
    blank = 0
    for raw in src.splitlines():
        code, comment = _split_code_comment(raw)
        code = _norm_code(code)
        comment = comment.strip()
        if not code and not comment:
            blank += 1
            continue
        if blank and out and not out[-1].endswith("{") and not code.startswith("}"):
            out.append("")
        blank = 0
        stripped = _STRING.sub('""', code)
        opens, closes = stripped.count("{"), stripped.count("}")
        lead_close = len(stripped) - len(stripped.lstrip("}"))
        d = max(depth - lead_close, 0)
        text = code + ((" " + comment) if code and comment else comment)
        out.append(INDENT * d + text)
        depth = max(depth + opens - closes, 0)
    return "\n".join(out).rstrip() + "\n"
