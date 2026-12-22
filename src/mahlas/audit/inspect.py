"""``mahlas inspect``: what left the machine vs. what it was locally (ARCHITECTURE §12).

Kept egress payloads are pseudonymized. The local view is rebuilt by reversing
them with the vault (aliases and PII fakes are persisted). Secret values are
never on disk, so secrets stay as placeholders here too.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mahlas.core.detectors.secrets import PLACEHOLDER_RE
from mahlas.core.spans import Kind
from mahlas.core.transform import Transformer

THINKING = {"thinking", "redacted_thinking", "advisor_tool_result"}  # verbatim blocks


def strings(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """``(json path, string)`` for every string value outside thinking blocks."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from strings(v, f"{path}[{i}]")
    elif isinstance(node, dict):
        typ = node.get("type")
        if isinstance(typ, str) and typ in THINKING:  # a schema may have a property "type"
            return
        for k, v in node.items():
            yield from strings(v, f"{path}.{k}" if path else k)


@dataclass
class Replacement:
    local: str
    sent: str
    kind: str
    count: int


@dataclass
class ChangedLine:
    path: str
    line: int
    local: str
    sent: str


@dataclass
class Inspection:
    meta: dict[str, Any]
    replacements: list[Replacement] = field(default_factory=list)
    changes: list[ChangedLine] = field(default_factory=list)
    strings: int = 0


_KIND = {Kind.TERM: "term", Kind.SECRET: "secret", Kind.PII: "pii"}


def inspect_payload(path: Path, t: Transformer) -> Inspection:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = Inspection(data.get("meta", {}))
    pairs: Counter[tuple[str, str, str]] = Counter()
    for jpath, sent in strings(data.get("egress", {})):
        out.strings += 1
        # Secret values live only in the proxy's memory: here placeholders stay as they are.
        for m in PLACEHOLDER_RE.finditer(sent):
            pairs[("(secret, not stored)", m.group(), "secret")] += 1
        spans = [sp for sp in t._reverse_spans(sent) if sp.kind != Kind.SECRET]
        if not spans:
            continue
        local = t.reverse(sent)
        for sp in spans:
            surface = sent[sp.start : sp.end]
            pairs[(t.reverse(surface), surface, _KIND.get(sp.kind, "term"))] += 1
        for i, (a, b) in enumerate(zip(local.split("\n"), sent.split("\n"), strict=True), 1):
            if a != b:
                out.changes.append(ChangedLine(jpath, i, a, b))
    out.replacements = [
        Replacement(local, sent, kind, n) for (local, sent, kind), n in pairs.most_common()
    ]
    return out


def find(kept: list[Path], which: str) -> Path | None:
    if not kept:
        return None
    if which == "last":
        return kept[-1]
    matches = [p for p in kept if p.stem.endswith(which) or which in p.stem]
    return matches[-1] if matches else None
