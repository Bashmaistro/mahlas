"""Show only the parts of a file that a task needs (ARCHITECTURE §10.5).

A shadow file is a list of shown lines. ``spans[i]`` says which real lines shown line *i* stands
for: ``(n, n + 1)`` for a normal line, ``(a, b)`` for a marker that stands for hidden lines. Full
comment lines can be left out without a marker; they are the gaps between spans.

Nothing here changes a line: lines are shown or not shown, and an edit can only touch what was
shown. Hidden lines always survive.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from pathlib import Path

Spans = list[tuple[int, int]]

MIN_LINES = 80  # shorter files are shown whole
MIN_HIDDEN = 6  # hiding fewer lines says more than it hides
MARKER = re.compile(r"^\[\[ \d+ lines hidden, part (\d+) \]\]\r?$")
_IMPORT = re.compile(
    r"^\s*(import\b|from\s+\S+\s+import\b|using\s+[\w.]+\s*;|#include\b|package\b|namespace\b"
    r"|export\s+\*|(const|var|let)\s+.*=\s*require\()"
)
_C_LIKE = frozenset(
    ".ts .tsx .js .jsx .mjs .cs .java .kt .swift .go .rs .php .dart .m .mm .c .h .cpp .scss "
    ".css".split()
)
_HASH = frozenset(".py .rb .sh .yml .yaml .toml".split())
# Comments that do something. Hiding one could make Claude break it.
_DIRECTIVE = re.compile(
    r"eslint|@ts-|prettier|istanbul|jest|noqa|type:|pylint|mypy|ruff|pragma|#!|coding[:=]|region"
    r"|@flow|@jsx|webpack|go:|\+build|nolint|swiftlint|ktlint|noinspection|TODO|FIXME|<reference",
    re.I,
)


def marker(count: int, number: int) -> str:
    return f"[[ {count} lines hidden, part {number} ]]"


def comment_lines(rel: str, lines: list[str]) -> set[int]:
    """Lines that are nothing but comment. When in doubt a line is not one."""
    ext = Path(rel).suffix.lower()
    out: set[int] = set()
    if ext in _HASH:
        for i, line in enumerate(lines):
            if line.lstrip().startswith("#") and not _DIRECTIVE.search(line):
                out.add(i)
        return out
    if ext not in _C_LIKE:
        return out
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("//") and ext != ".css":
            if not _DIRECTIVE.search(s):
                out.add(i)
            i += 1
            continue
        jsx = s.startswith("{/*")
        if not (s.startswith("/*") or jsx):
            i += 1
            continue
        end = "*/}" if jsx else "*/"
        j = i
        while j < len(lines) and "*/" not in lines[j]:
            j += 1
        if j == len(lines):
            break  # never closed: leave the rest alone
        block = lines[i : j + 1]
        whole = "\n".join(block)
        alone = lines[j].strip().endswith(end) and whole.count("*/") == 1
        if alone and not _DIRECTIVE.search(whole):
            out.update(range(i, j + 1))
        i = j + 1
    return out


def _indent(line: str) -> int | None:
    s = line.strip()
    return None if not s else len(line) - len(line.lstrip())


def blocks(lines: list[str], size: int = 40) -> list[tuple[int, int]]:
    """The file as consecutive pieces of at most about ``size`` lines, cut where indentation is
    lowest, so a piece is a function or a section rather than a random window."""

    def cut(a: int, b: int) -> list[tuple[int, int]]:
        if b - a <= size:
            return [(a, b)]
        inner = [(d, k) for k in range(a + 4, b - 3) if (d := _indent(lines[k])) is not None]
        # Not on a closing bracket: it belongs to the piece before it.
        inner = [(d, k) for d, k in inner if lines[k].lstrip()[:1] not in "}])"]
        if not inner:
            return [(a, b)]
        low = min(d for d, _ in inner)
        mid = (a + b) // 2
        at = min((k for d, k in inner if d == low), key=lambda k: abs(k - mid))
        return cut(a, at) + cut(at, b)

    return cut(0, len(lines)) if lines else []


def enclosing(lines: list[str], at: int) -> set[int]:
    """The lines that open and close the blocks around line ``at``."""
    out: set[int] = set()
    depth = _indent(lines[at])
    if depth is None:
        return out
    k, d = at, depth
    while k > 0 and d > 0:
        k -= 1
        ind = _indent(lines[k])
        if ind is not None and ind < d:
            out.add(k)
            d = ind
            for j in range(at + 1, len(lines)):
                other = _indent(lines[j])
                if other is not None and other <= d:
                    if other == d:
                        out.add(j)
                    break
    return out


def outer(lines: list[str], at: int) -> list[str]:
    """The opening lines of the blocks around line ``at``, outermost first."""
    while at < len(lines) - 1 and not lines[at].strip():
        at += 1
    return [lines[k].strip() for k in sorted(enclosing(lines, at)) if k < at]


def _imports(lines: list[str]) -> set[int]:
    """Import lines, with the rest of a multi-line import: new code often needs one more."""
    out: set[int] = set()
    for i, line in enumerate(lines):
        if not _IMPORT.match(line):
            continue
        out.add(i)
        opener = next((c for c in "{(" if line.count(c) > line.count({"{": "}", "(": ")"}[c])), "")
        if opener:
            closer = {"{": "}", "(": ")"}[opener]
            for j in range(i + 1, min(len(lines), i + 60)):
                out.add(j)
                if closer in lines[j]:
                    break
    return out


def spans_for(
    rel: str, lines: list[str], show: list[tuple[int, int]] | None, hide_comments: bool
) -> Spans:
    """What to show. ``show`` None: every line."""
    n = len(lines)
    comments = comment_lines(rel, lines) if hide_comments else set()
    if show is None or n < MIN_LINES:
        keep = set(range(n))
    else:
        keep = _imports(lines)
        for a, b in show:
            keep.update(range(max(0, a), min(n, b)))
            if a < n:
                keep |= enclosing(lines, a)
        keep |= {n - 1} if n else set()  # the (empty) last line: the end of the file is the end
    out: Spans = []
    i = 0
    while i < n:
        if i in keep:
            if i not in comments:
                out.append((i, i + 1))
            i += 1
            continue
        j = i
        while j < n and j not in keep:
            j += 1
        if j - i < MIN_HIDDEN:
            out += [(k, k + 1) for k in range(i, j) if k not in comments]
        else:
            out.append((i, j))
        i = j
    return out


def render(lines: list[str], spans: Spans) -> str:
    out: list[str] = []
    for number, (a, b) in enumerate(spans):
        out.append(lines[a] if b - a == 1 else marker(b - a, number))
    return "\n".join(out)


class HiddenPartChanged(Exception):
    """A marker was removed, moved, copied or edited."""


def _cut(lines: list[str]) -> tuple[list[str], list[tuple[int, int]]]:
    """Markers, and the line ranges between them."""
    marks = [i for i, line in enumerate(lines) if MARKER.match(line)]
    edges = [-1, *marks, len(lines)]
    return (
        [lines[i].rstrip("\r") for i in marks],
        [(a + 1, b) for a, b in zip(edges, edges[1:], strict=False)],
    )


def splice(
    real: list[str],
    base: list[str],
    edited: list[str],
    spans: Spans,
    reverse: Callable[[str], str],
    eol: str = "",
) -> tuple[list[str], Spans]:
    """The real file with the edits of the shown lines, and the spans of ``edited`` in it.
    ``eol`` ("\\r" in a CRLF file) ends each new line but the last one of the file."""
    base_marks, base_parts = _cut(base)
    new_marks, new_parts = _cut(edited)
    if base_marks != new_marks:
        raise HiddenPartChanged
    ops: list[tuple[int, int, int, int, bool]] = []
    for k, ((a1, a2), (b1, b2)) in enumerate(zip(base_parts, new_parts, strict=True)):
        m = difflib.SequenceMatcher(None, base[a1:a2], edited[b1:b2], autojunk=False)
        ops += [(a1 + i1, a1 + i2, b1 + j1, b1 + j2, t == "equal")
                for t, i1, i2, j1, j2 in m.get_opcodes()]  # fmt: skip
        if k < len(base_marks):
            ops.append((a2, a2 + 1, b2, b2 + 1, True))
    out: list[str] = []
    spans_out: Spans = []
    at = 0  # next real line to copy
    for i1, i2, j1, j2, same in ops:
        if same:
            for i in range(i1, i2):
                a, b = spans[i]
                out += real[at:a]  # hidden comments before this line
                spans_out.append((len(out), len(out) + b - a))
                out += real[a:b]
                at = b
            continue
        if i1 < i2:
            out += real[at : spans[i1][0]]
            at = spans[i1][0]
        elif i1 > 0 and i1 == len(spans):
            out += real[at:]
            at = len(real)
        if j2 > j1:
            for j, line in enumerate(reverse("\n".join(edited[j1:j2])).split("\n"), j1):
                spans_out.append((len(out), len(out) + 1))
                out.append(line + eol if j < len(edited) - 1 else line)
        for i in range(i1, i2):  # drop what was shown, keep hidden comments in between
            a, b = spans[i]
            out += real[at:a]
            at = b
    out += real[at:]
    return out, spans_out


def has_marker(text: str) -> bool:
    return any(MARKER.match(line) for line in text.split("\n"))


def reveal(
    base: str,
    work: str,
    spans: Spans,
    number: int,
    shadow_lines: list[str],
    show: list[tuple[int, int]] | None,
) -> tuple[str, str, Spans] | None:
    """Show more of hidden part ``number``: all of it, or only the real line ranges ``show``.
    ``base`` and ``work`` get the same new lines, so edits made so far stay edits."""
    base_lines = base.split("\n")
    marks = {int(m.group(1)): i for i, x in enumerate(base_lines) if (m := MARKER.match(x))}
    at = marks.get(number)
    if at is None:
        return None
    a, b = spans[at]
    keep = set(range(a, b))
    if show is not None:
        keep = {i for x, y in show for i in range(max(a, x), min(b, y))}
        if not keep:
            return None
    fresh: list[str] = []
    new_spans: Spans = []
    free = max(marks) + 1
    i = a
    while i < b:
        j = i
        while j < b and (j in keep) == (i in keep):
            j += 1
        if i in keep or j - i < MIN_HIDDEN:
            fresh += shadow_lines[i:j]
            new_spans += [(k, k + 1) for k in range(i, j)]
        else:
            fresh.append(marker(j - i, free))
            new_spans.append((i, j))
            free += 1
        i = j

    def put(lines: list[str]) -> str:
        out: list[str] = []
        for line in lines:
            m = MARKER.match(line)
            out += fresh if m and int(m.group(1)) == number else [line]
        return "\n".join(out)

    return put(base_lines), put(work.split("\n")), spans[:at] + new_spans + spans[at + 1 :]
