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
# Wrapping recurses once per nesting level and rescans the text at each level, so a statement
# nested deeper than MAX_WRAP_NESTING, or whose wrap cost (`_wrap_cost`: its characters other
# than spaces times its nesting depth) exceeds WRAP_BUDGET, is left on one line. Both are decided
# once per statement from quantities re-joining a wrapped statement cannot change (it only adds
# spaces next to a broken `{`/`}`), so the decision, and the output, is the same on every run.
# MAX_WRAP_NESTING keeps the recursion (about two frames per level) far from Python's limit;
# the compiler rejects expressions nested deeper than 400 anyway (MS903).
MAX_WRAP_NESTING = 100
WRAP_BUDGET = 2_000_000
_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
_OPEN = "([{"
_CLOSE = ")]}"
_PAIR = {")": "(", "]": "[", "}": "{"}
# Lark's whitespace (common.WS). Other characters Python counts as whitespace or line breaks
# (`\v`, `\x85`, U+2028, ...) are not whitespace to the parser, so they are never removed.
_WS = " \t\f\r"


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
        return code.strip(_WS)
    s = re.sub(r"[ \t\f\r]+", " ", s.strip(_WS))
    s = re.sub(r"[ \t\f\r]*,[ \t\f\r]*", ", ", s)
    s = re.sub(r"[ \t\f\r]*\|[ \t\f\r]*", " | ", s)
    s = re.sub(r"[ \t\f\r]*->[ \t\f\r]*", " -> ", s)
    # a lone `=` (let/def/instrument/bus), never part of the v0.2 comparisons <= >= == !=
    s = re.sub(r"(?<![<>=!])[ \t\f\r]*(?<![<>=!])=(?!=)[ \t\f\r]*", " = ", s)
    s = re.sub(r"\[[ \t\f\r]+", "[", s)
    s = re.sub(r"[ \t\f\r]+\]", "]", s)
    s = re.sub(r"\([ \t\f\r]+", "(", s)
    s = re.sub(r"[ \t\f\r]+\)", ")", s)
    s = re.sub(r"[ \t\f\r]*\{[ \t\f\r]*$", " {", s)
    s = s.replace(", ]", "]")
    s = re.sub(r"\x00(\d+)\x00", lambda m: strings[int(m.group(1))], s)
    # a line that is only a `|` continuation or ends with `,` has no trailing space
    return s.strip(_WS)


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
            parts.append(text[start:i].strip(_WS))
            start = i + 1
        i += 1
    parts.append(text[start:].strip(_WS))
    return parts


def _flat(item: str) -> bool:
    m = _masked(item)
    return not any(c in m for c in _OPEN + _CLOSE)


def _fits(text: str, level: int) -> bool:
    return len(INDENT) * level + len(text) <= WIDTH


def _nesting(text: str) -> int:
    depth = deepest = 0
    for ch in _masked(text):
        if ch in _OPEN:
            depth += 1
            deepest = max(deepest, depth)
        elif ch in _CLOSE:
            depth = max(depth - 1, 0)
    return deepest


def _wrap_cost(text: str) -> int:
    """An upper-bound proxy of the work `_wrap` does on `text`, unchanged by re-joining."""
    return (len(text) - text.count(" ")) * max(_nesting(text), 1)


def _closes_a_block_midway(text: str) -> bool:
    """True when a `}` after the statement's leading ones closes a block opened before the
    statement (e.g. `pan: 0.5 } part b on s { ... }`). The statement's lines are then not all
    at its own block depth, which `_wrap` assumes."""
    m = _masked(text)
    depth = 0
    for ch in m[_lead(m, "}") :]:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return True
    return False


def _wrap_statement(text: str, level: int) -> list[str]:
    """`_wrap`, or the statement unwrapped on one line when it is too deep, too costly, or
    closes an enclosing block partway through (#139 review)."""
    one = [INDENT * level + text]
    if (
        _fits(text, level)
        or _nesting(text) > MAX_WRAP_NESTING
        or _wrap_cost(text) > WRAP_BUDGET
        or _closes_a_block_midway(text)
    ):
        return one
    try:
        return _wrap(text, level, level)
    except RecursionError:  # not reached below MAX_WRAP_NESTING; a last safety net
        return one


def _wrap(text: str, level: int, block: int | None) -> list[str]:
    """`text` (one normalised statement or a piece of one) as indented lines of at most WIDTH
    columns where a break is possible. Joining the lines with spaces and normalising gives
    `text` back, up to spaces next to a broken `{`/`}` (whitespace the grammar ignores).

    `block` is the `{ }` depth the lines of `text` have as statements of their own, or None
    inside `( )` / `[ ]` (whose lines the next run joins again). Outside brackets, a broken `{`
    ends a line the way a block opener does, so the next run reads each line after it as a
    statement of its own. To produce exactly those statements, a too-long text outside brackets
    first breaks at every top-level `{ ... }` with items (`_blocks`) and wraps each piece on its
    own (#139 review)."""
    ind = INDENT * level
    if _fits(text, level):
        return [ind + text]
    groups = _scan(text)
    if groups is None:
        return [ind + text]
    if block is not None:
        braces = [(o, c) for o, c in groups if text[o] == "{" and _breakable(text[o + 1 : c])]
        if braces:
            return _blocks(text, braces, level, block)
    pipes = _split_top(text, "|")
    if len(pipes) > 1 and all(pipes):
        out = _wrap(pipes[0], level, block)
        for p in pipes[1:]:
            out += _wrap("| " + p, level + 1, block)
        return out
    best: tuple[int, int] | None = None
    best_len = 0
    for o, c in groups:
        inner = text[o + 1 : c].strip(_WS)
        # the stripped length, so a re-joined `{ ... }` (spaces added) picks the same group
        if inner and len(inner) > best_len and all(_split_top(inner, ",")):
            best, best_len = (o, c), len(inner)
    if best is None:
        return [ind + text]
    o, c = best
    head, tail = text[: o + 1].rstrip(_WS), text[c:]
    items = _split_top(text[o + 1 : c], ",")
    return _wrap(head, level, block) + _layout(items, level + 1, None) + _wrap(tail, level, block)


def _breakable(inner: str) -> bool:
    """A group body that can be broken: not empty, and no empty item between commas."""
    return bool(inner.strip(_WS)) and all(_split_top(inner, ","))


def _blocks(text: str, braces: list[tuple[int, int]], level: int, block: int) -> list[str]:
    """`text` broken at each of its top-level `{ ... }` groups `braces`, as the next run will
    read it: the text up to and including a `{` (at `level`, the first piece; at `block`, the
    pieces that start with a `}`), the group's items as statements at `block + 1`, and the
    text from the closing `}` on at `block`."""
    out: list[str] = []
    pos, lvl = 0, level
    for o, c in braces:
        out += _wrap(text[pos : o + 1].strip(_WS), lvl, block)
        out += _layout(_split_top(text[o + 1 : c], ","), block + 1, block + 1)
        pos, lvl = c, block
    return out + _wrap(text[pos:].strip(_WS), lvl, block)


def _layout(items: list[str], level: int, block: int | None) -> list[str]:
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
        out += _wrap(it + ("," if k < last else ""), level, block)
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
        while k < n and not codes[k].strip(_WS):
            k += 1
        if k < n and codes[k].lstrip(_WS).startswith("|"):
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
        comment = comment.strip(_WS)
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
        inner_comment = any(c.strip(_WS) for c in comments[:-1])
        if inner_comment or any(_has_stray_nul(r) for r in raws):
            self._physical(raws, comments)
            return
        text = _norm_code(" ".join(r.strip(_WS) for r in raws))
        comment = comments[-1].strip(_WS)
        self._emit_blank(text)
        stripped = _masked(text)
        d = max(self.depth - _lead(stripped, "}"), 0)
        lines = _wrap_statement(text, d)  # not empty: a statement starts with code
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
            com = com.strip(_WS)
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
    # only `\n` ends a line for the parser (str.splitlines would also split at `\r`, `\x85`,
    # U+2028, ..., turning the rest of a comment into code); a CRLF line loses its `\r`
    for raw in src.split("\n"):
        raw = raw.removesuffix("\r")
        code, comment = _split_code_comment(raw)
        codes.append(code)
        comments.append(comment)
    f = _Formatter()
    i, n = 0, len(codes)
    while i < n:
        if not codes[i].strip(_WS):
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
    return "\n".join(f.out).rstrip(_WS + "\n") + "\n"
