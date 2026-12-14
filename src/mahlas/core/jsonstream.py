"""Incremental reverse of a JSON document that arrives in fragments (ARCHITECTURE §5.4, v2).

Tool-call arguments stream as raw JSON text (Anthropic ``input_json_delta``,
OpenAI ``tool_calls[].function.arguments``). Instead of buffering the whole
document, this tokenizer passes structure through as it arrives and reverses
string *values* (never keys) through a :class:`TextReverser` per string. Output
strings are re-encoded as JSON, so originals containing ``"`` or ``\\`` stay valid.

The concatenated output parses to the same value as reversing the complete
document at once, for any fragmentation.
"""

from __future__ import annotations

import json

from mahlas.core.transform import TextReverser, Transformer

_HEX = frozenset("0123456789abcdefABCDEF")


def _encode(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)[1:-1]


def _safe_escape_cut(raw: str) -> int:
    """Length of the prefix of string-content ``raw`` that ends on a complete
    escape and does not end with a high surrogate escape still waiting for its low half."""
    cut = _escape_cut(raw)
    p = cut - 6
    if p >= 0 and raw[p : p + 2] == "\\u" and _odd_backslashes(raw, p):
        hexes = raw[p + 2 : cut]
        if all(c in _HEX for c in hexes) and 0xD800 <= int(hexes, 16) <= 0xDBFF:
            return p
    return cut


def _escape_cut(raw: str) -> int:
    i = len(raw)
    # Trailing run of backslashes: an odd count means an escape has started.
    j = i
    while j > 0 and raw[j - 1] == "\\":
        j -= 1
    if (i - j) % 2 == 1:
        return i - 1
    # An incomplete \uXXXX: an escaping backslash, 'u', then fewer than 4 hex digits.
    for p in range(max(0, i - 5), i):
        if raw[p] == "\\" and _odd_backslashes(raw, p) and p + 1 < i and raw[p + 1] == "u":
            hexes = raw[p + 2 : i]
            if len(hexes) < 4 and all(c in _HEX for c in hexes):
                return p
    return i


def _odd_backslashes(raw: str, pos: int) -> bool:
    """``raw[pos]`` is a backslash that starts an escape (preceded by an even run)."""
    n = 0
    k = pos
    while k >= 0 and raw[k] == "\\":
        n += 1
        k -= 1
    return n % 2 == 1


class JsonStreamReverser:
    def __init__(self, t: Transformer) -> None:
        self._t = t
        self._stack: list[str] = []  # "{" or "["
        self._expect_key = False
        self._in_string = False
        self._is_key = False
        self._raw = ""  # undecoded content of the current value string
        self._rev: TextReverser | None = None

    def feed(self, chunk: str) -> str:
        out: list[str] = []
        i = 0
        n = len(chunk)
        while i < n:
            if self._in_string:
                i = self._string(chunk, i, out)
                continue
            c = chunk[i]
            if c == '"':
                self._in_string = True
                self._is_key = bool(self._stack) and self._stack[-1] == "{" and self._expect_key
                out.append(c)
                if not self._is_key:
                    self._rev = self._t.text_reverser()
                    self._raw = ""
            else:
                if c in "{[":
                    self._stack.append(c)
                    self._expect_key = c == "{"
                elif c in "}]":
                    if self._stack:
                        self._stack.pop()
                    self._expect_key = False
                elif c == ",":
                    self._expect_key = bool(self._stack) and self._stack[-1] == "{"
                elif c == ":":
                    self._expect_key = False
                out.append(c)
            i += 1
        return "".join(out)

    def _string(self, chunk: str, i: int, out: list[str]) -> int:
        """Consume string content from ``chunk[i:]``; return the new index."""
        j = i
        n = len(chunk)
        # Find the closing quote, honouring escapes (including ones split from earlier).
        escaped = _ends_in_open_escape(self._raw) if not self._is_key else self._key_escape
        while j < n:
            c = chunk[j]
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                break
            j += 1
        piece = chunk[i:j]
        if self._is_key:
            out.append(piece)
            self._key_escape = escaped
        else:
            self._raw += piece
            out.append(self._emit(final=j < n))
        if j < n:  # closing quote
            out.append('"')
            self._in_string = False
            self._key_escape = False
            if self._is_key:
                self._expect_key = False
            self._rev = None
            self._raw = ""
            return j + 1
        return j

    _key_escape = False

    def _emit(self, final: bool) -> str:
        assert self._rev is not None
        cut = len(self._raw) if final else _safe_escape_cut(self._raw)
        ready, self._raw = self._raw[:cut], self._raw[cut:]
        text = json.loads('"' + ready + '"') if ready else ""
        if final:
            return _encode(self._rev.feed(text) + self._rev.flush())
        return _encode(self._rev.feed(text)) if text else ""

    def close(self) -> str:
        """End of document. A well-formed document has nothing left; a truncated one
        returns its pending string content so nothing is silently dropped."""
        if self._in_string and not self._is_key and self._rev is not None:
            return self._emit(final=True)
        return ""


def _ends_in_open_escape(raw: str) -> bool:
    j = len(raw)
    while j > 0 and raw[j - 1] == "\\":
        j -= 1
    return (len(raw) - j) % 2 == 1
