"""Source formatter: canonical indentation, spacing and line wrapping. Comment-preserving.

Guarantee (tested on every .msc in the repository): format(format(s)) == format(s), and s and
format(s) compile to the same Music IR (up to source locations).

The unit of formatting is a *statement*: one physical line, extended over the following lines
while a `(` or `[` is still open, or while the next code line starts with `|` (a bus effect
chain). A statement whose only comment is at its end is joined onto one line, normalised, and
wrapped at WIDTH columns if it is longer:

- a top-level `|` chain breaks before each `|`;
- otherwise the longest top-level bracket group (`(...)`, `[...]`, `{...}`) breaks after its
  opening bracket: its items go on one indented line if they fit, else packed into lines when
  every item is flat (no brackets), else one item per line, each wrapped the same way.

A statement with a comment inside it keeps its line breaks and is only re-indented, so no comment
ever moves. Only whitespace is changed, and only where the grammar ignores it (never inside a
string or a token), which is why formatting cannot change the meaning of a program.
"""

from __future__ import annotations

import re

INDENT = "  "
WIDTH = 100
_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
_OPEN = "([{"
_CLOSE = ")]}"
_PAIR = {")": "(", "]": "[", "}": "{"}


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


def _has_stray_nul(code: str) -> bool:
    return "\x00" in _STRING.sub("", code)


def _norm_code(code: str) -> str:
    # protect strings
    strings: list[str] = []

    def keep(m: re.Match[str]) -> str:
        strings.append(m.group(0))
        return f"\x00{len(strings) - 1}\x00"

    s = _STRING.sub(keep, code)
    if _has_stray_nul(code):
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
    s = re.sub(r"\x00(\d+)\x00", lambda m: strings[int(m.group(1))], s)
    # a line that is only a `|` continuation or ends with `,` has no trailing space
    return s.strip()


def _masked(code: str) -> str:
    """`code` with every string literal emptied, so brackets inside strings are not counted."""
    return _STRING.sub('""', code)


def _net(code: str, opens: str, closes: str) -> int:
    m = _masked(code)
    return sum(m.count(c) for c in opens) - sum(m.count(c) for c in closes)


def _lead(code: str, chars: str) -> int:
    return len(code) - len(code.lstrip(chars))


# ---------------------------------------------------------------- wrapping


def _scan(text: str) -> list[tuple[int, int]] | None:
    """Top-level bracket groups of `text` as (open, close) index pairs, in order. Unmatched
    closers before any group and an unmatched trailing opener (a block `{`) are skipped; any
    other mismatch, or an unterminated string, returns None (the text is left unwrapped)."""
    groups: list[tuple[int, int]] = []
    stack: list[tuple[str, int]] = []
    in_str = False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in _OPEN:
            stack.append((ch, i))
        elif ch in _CLOSE:
            if not stack:
                if groups:
                    return None
            elif stack[-1][0] != _PAIR[ch]:
                return None
            else:
                _, start = stack.pop()
                if not stack:
                    groups.append((start, i))
        i += 1
    if in_str:
        return None
    return groups


def _split_top(text: str, sep: str) -> list[str]:
    """`text` split at `sep` characters outside strings and brackets (parts stripped)."""
    parts: list[str] = []
    depth = 0
    in_str = False
    start = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth = max(depth - 1, 0)
        elif ch == sep and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
        i += 1
    parts.append(text[start:].strip())
    return parts


def _flat(item: str) -> bool:
    m = _masked(item)
    return not any(c in m for c in _OPEN + _CLOSE)


def _fits(text: str, level: int) -> bool:
    return len(INDENT) * level + len(text) <= WIDTH


def _wrap(text: str, level: int) -> list[str]:
    """`text` (one normalised statement or a piece of one) as indented lines of at most WIDTH
    columns where a break is possible. Joining the lines with spaces and normalising gives
    `text` back, up to spaces next to a broken `{`/`}` (whitespace the grammar ignores)."""
    ind = INDENT * level
    if _fits(text, level):
        return [ind + text]
    groups = _scan(text)
    if groups is None:
        return [ind + text]
    pipes = _split_top(text, "|")
    if len(pipes) > 1 and all(pipes):
        out = _wrap(pipes[0], level)
        for p in pipes[1:]:
            out += _wrap("| " + p, level + 1)
        return out
    best: tuple[int, int] | None = None
    best_len = 0
    for o, c in groups:
        inner = text[o + 1 : c].strip()
        # the stripped length, so a re-joined `{ ... }` (spaces added) picks the same group
        if inner and len(inner) > best_len and all(_split_top(inner, ",")):
            best, best_len = (o, c), len(inner)
    if best is None:
        return [ind + text]
    o, c = best
    head, tail = text[: o + 1].rstrip(), text[c:]
    items = _split_top(text[o + 1 : c], ",")
    return _wrap(head, level) + _layout(items, level + 1) + _wrap(tail, level)


def _layout(items: list[str], level: int) -> list[str]:
    ind = INDENT * level
    one = ", ".join(items)
    if _fits(one, level):
        return [ind + one]
    last = len(items) - 1
    if all(_flat(it) for it in items):
        lines: list[str] = []
        cur = ""
        for k, it in enumerate(items):
            piece = it + ("," if k < last else "")
            if cur and _fits(cur + " " + piece, level):
                cur += " " + piece
            else:
                if cur:
                    lines.append(ind + cur)
                cur = piece
        lines.append(ind + cur)
        return lines
    out: list[str] = []
    for k, it in enumerate(items):
        out += _wrap(it + ("," if k < last else ""), level)
    return out


# ---------------------------------------------------------------- statements


def _statement_end(codes: list[str], start: int) -> tuple[int, bool]:
    """Index after the last physical line of the statement starting at line `start`, and
    whether it ended (False: a bracket is still open at the end of the source)."""
    n = len(codes)
    depth = max(_net(codes[start], "([", ")]"), 0)
    j = start + 1
    while True:
        if depth > 0:
            if j >= n:
                return n, False
            depth = max(depth + _net(codes[j], "([", ")]"), 0)
            j += 1
            continue
        # a following `| fx(...)` line continues a bus chain (blank/comment lines may intervene)
        k = j
        while k < n and not codes[k].strip():
            k += 1
        if k < n and codes[k].lstrip().startswith("|"):
            depth = max(_net(codes[k], "([", ")]"), 0)
            j = k + 1
            continue
        return j, True


class _Formatter:
    def __init__(self) -> None:
        self.out: list[str] = []
        self.depth = 0
        self.blank = 0

    def _emit_blank(self, first_code: str) -> None:
        if (
            self.blank
            and self.out
            and not self.out[-1].endswith("{")
            and not first_code.startswith("}")
        ):
            self.out.append("")
        self.blank = 0

    def line(self, raw_code: str, comment: str) -> None:
        """One physical line formatted on its own (as the formatter always did)."""
        code = _norm_code(raw_code)
        comment = comment.strip()
        if not code and not comment:
            self.blank += 1
            return
        self._emit_blank(code)
        stripped = _masked(code)
        d = max(self.depth - _lead(stripped, "}"), 0)
        text = code + ((" " + comment) if code and comment else comment)
        self.out.append(INDENT * d + text)
        self.depth = max(self.depth + stripped.count("{") - stripped.count("}"), 0)

    def statement(self, raws: list[str], comments: list[str]) -> None:
        if len(raws) == 1 and _has_stray_nul(raws[0]):
            self.line(raws[0], comments[0])
            return
        inner_comment = any(c.strip() for c in comments[:-1])
        if inner_comment or any(_has_stray_nul(r) for r in raws):
            self._physical(raws, comments)
            return
        text = _norm_code(" ".join(r.strip() for r in raws))
        comment = comments[-1].strip()
        self._emit_blank(text)
        stripped = _masked(text)
        d = max(self.depth - _lead(stripped, "}"), 0)
        lines = _wrap(text, d)  # a statement starts with a code line, so text is not empty
        if comment:
            lines[-1] += " " + comment
        self.out += lines
        self.depth = max(self.depth + stripped.count("{") - stripped.count("}"), 0)

    def _physical(self, raws: list[str], comments: list[str]) -> None:
        """A statement with a comment inside: its line breaks are kept; each line is normalised
        and indented by the brackets open before it."""
        first = _norm_code(raws[0])
        self._emit_blank(first)
        base = max(self.depth - _lead(_masked(first), "}"), 0)
        inner = 0  # brackets opened inside the statement so far (block `}` closers excluded)
        braces = 0
        for k, (raw, com) in enumerate(zip(raws, comments, strict=True)):
            code = _norm_code(raw)
            com = com.strip()
            braces += _net(code, "{", "}")
            if k == 0:
                level = base
                inner = max(_net(code.lstrip("}"), _OPEN, _CLOSE), 0)
            else:
                if not code and not com:
                    continue
                m = _masked(code)
                # outside brackets, a continuation line is part of a `|` chain (comments too)
                pipe = 1 if inner == 0 and (code.startswith("|") or not code) else 0
                level = base + max(inner - _lead(m, _CLOSE), 0) + pipe
                inner = max(inner + _net(code, _OPEN, _CLOSE), 0)
            text = code + ((" " + com) if code and com else com)
            self.out.append(INDENT * level + text)
        self.depth = max(self.depth + braces, 0)


def format_source(src: str) -> str:
    codes: list[str] = []
    comments: list[str] = []
    for raw in src.splitlines():
        code, comment = _split_code_comment(raw)
        codes.append(code)
        comments.append(comment)
    f = _Formatter()
    i, n = 0, len(codes)
    while i < n:
        if not codes[i].strip():
            f.line(codes[i], comments[i])
            i += 1
            continue
        j, ended = _statement_end(codes, i)
        if not ended:
            # an unclosed bracket (invalid source): format the rest line by line, unjoined
            for k in range(i, n):
                f.line(codes[k], comments[k])
            break
        f.statement(codes[i:j], comments[i:j])
        i = j
    return "\n".join(f.out).rstrip() + "\n"
