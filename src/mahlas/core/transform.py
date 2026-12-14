"""Forward / reverse transform engine (ARCHITECTURE §4.8, §4.9, §5.4, §6).

Pure text in, text out. No HTTP or protocol knowledge lives here.

State that must survive a restart (alias variants, surface pairs, PII fakes) is
appended to :attr:`Transformer.journal`; the vault drains it. Secret values live
only in :class:`SecretStore` (process memory, redacting ``repr``).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from mahlas.core import aliasgen
from mahlas.core.casing import apply_alias_case, derive_original, fold
from mahlas.core.detectors.pii import detect_pii, make_fake
from mahlas.core.detectors.secrets import detect_secrets
from mahlas.core.matcher import Automaton
from mahlas.core.spans import Kind, Span, resolve_by_priority, resolve_leftmost_longest, rewrite
from mahlas.core.split import is_boundary

MatchMode = Literal["substring", "boundary"]
SUBSTRING_CATEGORIES = frozenset({"org", "person", "product", "codename", "domain"})
PLACEHOLDER_PREFIX = "MAHLAS_SECRET_"
LOOKAHEAD = 2  # is_boundary(text, end) reads text[end] and text[end + 1]


@dataclass(frozen=True, slots=True)
class TermInfo:
    norm: str
    category: str
    mode: MatchMode
    source: str


@dataclass(frozen=True, slots=True)
class Variant:
    alias: str
    term: str
    base: str
    """Original surface used to derive casings never observed (§4.6)."""


JournalEntry = (
    tuple[Literal["variant"], str, str, str]  # term, alias, base
    | tuple[Literal["surface"], str, str]  # original surface, alias surface
    | tuple[Literal["fake"], str, str, str]  # kind, original, fake
)


class SecretStore:
    """Secret values, in RAM only (I8). ``repr`` never shows a value."""

    __slots__ = ("_by_ph", "_by_value")

    def __init__(self) -> None:
        self._by_value: dict[str, str] = {}
        self._by_ph: dict[str, str] = {}

    def __repr__(self) -> str:
        return f"SecretStore(<{len(self._by_value)} redacted>)"

    __str__ = __repr__

    def __len__(self) -> int:
        return len(self._by_value)

    def placeholder(self, value: str) -> str | None:
        return self._by_value.get(value)

    def value(self, placeholder: str) -> str | None:
        return self._by_ph.get(placeholder)

    def add(self, value: str, placeholder: str) -> None:
        self._by_value[value] = placeholder
        self._by_ph[placeholder] = value

    def values(self) -> Iterable[str]:
        return self._by_value.keys()

    def placeholders(self) -> Iterable[str]:
        return self._by_ph.keys()


def _occurrences(text: str, value: str) -> list[int]:
    out: list[int] = []
    i = text.find(value)
    while i >= 0:
        out.append(i)
        i = text.find(value, i + 1)
    return out


def default_mode(norm: str, category: str, substring_min_len: int = 5) -> MatchMode:
    if len(norm) >= substring_min_len and category in SUBSTRING_CATEGORIES:
        return "substring"
    return "boundary"


class Transformer:
    def __init__(
        self,
        key: bytes,
        *,
        extra_secret_patterns: Iterable[re.Pattern[str]] = (),
        substring_min_len: int = 5,
        min_term_len: int = 3,
    ) -> None:
        self._key = key
        self.extra_secret_patterns = list(extra_secret_patterns)
        self.substring_min_len = substring_min_len
        self.min_term_len = min_term_len

        self.terms: dict[str, TermInfo] = {}
        self.safe: set[str] = set()
        self.variants: dict[str, list[Variant]] = {}
        self.by_alias: dict[str, Variant] = {}
        self.aliases = aliasgen.AliasIndex()
        self.o2a: dict[str, str] = {}
        self.a2o: dict[str, str] = {}
        self.fake_o2f: dict[tuple[str, str], str] = {}
        self.fake_f2o: dict[str, str] = {}
        self.secrets = SecretStore()
        self.journal: list[JournalEntry] = []

        self.version = 0
        self._built = -1
        self._terms_auto: Automaton[str] = Automaton([])
        self._known_auto: Automaton[tuple[str, str]] = Automaton([])
        self._rev_auto: Automaton[tuple[str, str]] = Automaton([])
        self._rev_prefixes: frozenset[str] = frozenset()
        self._rev_max = 0

    # ------------------------------------------------------------ policy

    def add_term(
        self,
        term: str,
        category: str = "other",
        match: MatchMode | None = None,
        source: str = "user",
    ) -> TermInfo:
        norm = fold(term)
        if len(norm) < self.min_term_len:
            raise ValueError(f"term shorter than {self.min_term_len} characters")
        info = TermInfo(
            norm, category, match or default_mode(norm, category, self.substring_min_len), source
        )
        self.terms[norm] = info
        self.safe.discard(norm)
        if norm not in self.variants:
            self._new_variant(norm, base=term)
        self.version += 1
        return info

    def add_safe(self, term: str) -> None:
        norm = fold(term)
        if norm not in self.terms:
            self.safe.add(norm)

    def term_id(self, norm: str) -> str:
        """Stable, non-reversible id for error messages and audit (never the term)."""
        return (
            "term-" + hmac.new(self._key, f"id\x00{norm}".encode(), hashlib.sha256).hexdigest()[:8]
        )

    # ------------------------------------------------------------ vault loading

    def load_variant(self, term: str, alias: str, base: str) -> None:
        v = Variant(alias, term, base)
        self.variants.setdefault(term, []).append(v)
        self.by_alias[alias] = v
        self.aliases.add(alias)
        self.version += 1

    def load_surface(self, original: str, alias: str) -> None:
        self.o2a[original] = alias
        self.a2o[alias] = original

    def load_fake(self, kind: str, original: str, fake: str) -> None:
        self.fake_o2f[(kind, original)] = fake
        self.fake_f2o[fake] = original
        self.version += 1

    # ------------------------------------------------------------ registration

    def _forbidden_alias(self, word: str) -> bool:
        if word in self.safe:
            return True
        return any(t in word or word in t for t in self.terms)

    def _new_variant(self, norm: str, base: str) -> Variant:
        n = len(self.variants.get(norm, []))
        seed = norm if n == 0 else f"{norm}#{n}"
        alias = aliasgen.generate(self._key, seed, self.aliases, forbidden=self._forbidden_alias)
        if len(alias) < len(norm):  # pragma: no cover - generate() guarantees this
            raise AssertionError("alias shorter than term")
        self.load_variant(norm, alias, base)
        self.journal.append(("variant", norm, alias, base))
        return self.by_alias[alias]

    def _alias_surface(self, norm: str, surface: str) -> str:
        known = self.o2a.get(surface)
        if known is not None:
            return known
        for v in self.variants.get(norm, []):
            cand = apply_alias_case(surface, v.alias)
            if cand not in self.a2o:
                break
        else:  # every variant's casing is taken (Turkish I/ı/İ/i collisions)
            v = self._new_variant(norm, base=surface)
            cand = apply_alias_case(surface, v.alias)
        self.load_surface(surface, cand)
        self.journal.append(("surface", surface, cand))
        return cand

    def _placeholder(self, value: str) -> str:
        ph = self.secrets.placeholder(value)
        if ph is not None:
            return ph
        counter = 0
        while True:
            digest = hmac.new(
                self._key, f"secret\x00{counter}\x00{value}".encode(), hashlib.sha256
            ).digest()
            ph = PLACEHOLDER_PREFIX + digest[:3].hex().upper()
            if self.secrets.value(ph) is None:
                break
            counter += 1
        self.secrets.add(value, ph)
        self.version += 1
        return ph

    def _fake(self, kind: str, original: str) -> str:
        known = self.fake_o2f.get((kind, original))
        if known is not None:
            return known
        counter = 0
        while True:
            fake = make_fake(self._key, kind, original, counter)
            # Prefix/substring-free among fakes, so reverse needs no context check.
            if fake != original and not any(fake in f or f in fake for f in self.fake_f2o):
                break
            counter += 1
        self.load_fake(kind, original, fake)
        self.journal.append(("fake", kind, original, fake))
        return fake

    # ------------------------------------------------------------ automata

    def _ensure(self) -> None:
        if self._built == self.version:
            return
        self._terms_auto = Automaton((n, n) for n in self.terms)
        known: list[tuple[str, tuple[str, str]]] = [
            (v, ("secret", "")) for v in self.secrets.values()
        ]
        known += [(orig, ("pii", kind)) for (kind, orig) in self.fake_o2f]
        self._known_auto = Automaton(known)
        rev: list[tuple[str, tuple[str, str]]] = [(a, ("alias", a)) for a in self.by_alias]
        rev += [(fold(p), ("ph", p)) for p in self.secrets.placeholders()]
        rev += [(fold(f), ("fake", f)) for f in self.fake_f2o]
        self._rev_auto = Automaton(rev)
        self._rev_prefixes = frozenset(k[:i] for k, _ in rev for i in range(1, len(k)))
        self._rev_max = self._rev_auto.max_len
        self._built = self.version

    # ------------------------------------------------------------ forward

    def _term_spans(self, text: str, folded: str) -> Iterable[tuple[int, int, str]]:
        for s, e, norm in self._terms_auto.iter(folded):
            if self.terms[norm].mode == "boundary" and not (
                is_boundary(text, s) and is_boundary(text, e)
            ):
                continue
            yield s, e, norm

    def forward_spans(self, text: str) -> list[Span]:
        self._ensure()
        spans: list[Span] = []
        for s, e, (typ, ref) in self._known_auto.iter(text):
            kind = Kind.SECRET if typ == "secret" else Kind.PII
            spans.append(Span(s, e, kind, "secret" if typ == "secret" else ref))
        new_secrets: set[str] = set()
        new_pii: dict[str, str] = {}
        for d in detect_secrets(text, self.extra_secret_patterns):
            spans.append(Span(d.start, d.end, Kind.SECRET, "secret"))
            new_secrets.add(text[d.start : d.end])
        for d in detect_pii(text):
            spans.append(Span(d.start, d.end, Kind.PII, d.kind))
            new_pii.setdefault(text[d.start : d.end], d.kind)
        # A value detected once is replaced everywhere in this text, context or not,
        # exactly as the known-value automaton does on later texts. Replacing
        # originals anywhere keeps forward, reverse and the leak guard consistent.
        for value in sorted(new_secrets):
            for s in _occurrences(text, value):
                spans.append(Span(s, s + len(value), Kind.SECRET, "secret"))
        for value, pkind in sorted(new_pii.items()):
            for s in _occurrences(text, value):
                spans.append(Span(s, s + len(value), Kind.PII, pkind))
        for s, e, norm in self._term_spans(text, fold(text)):
            spans.append(Span(s, e, Kind.TERM, norm))
        return resolve_by_priority(spans)

    def _forward_one(self, sp: Span, surface: str) -> str:
        if sp.kind == Kind.TERM:
            return self._alias_surface(sp.ref, surface)
        if sp.kind == Kind.SECRET:
            return self._placeholder(surface)
        return self._fake(sp.ref, surface)

    def forward_segments(self, text: str) -> list[tuple[str, str | None]]:
        """``(original, replacement)`` segments; ``replacement`` is None for kept text.

        Joining the originals gives ``text`` back; joining replacements (or originals
        where None) gives the forward output. A replacement changes the neighbours of
        the text around it, which can turn a boundary-mode term next to it into a
        real sub-word, so kept segments are re-scanned for terms until stable.
        """
        segs: list[tuple[str, str | None]] = []
        pos = 0
        for sp in self.forward_spans(text):
            surface = text[sp.start : sp.end]
            segs += [(text[pos : sp.start], None), (surface, self._forward_one(sp, surface))]
            pos = sp.end
        segs.append((text[pos:], None))
        for _ in range(4):
            if len(segs) == 1:
                break
            out = "".join(o if r is None else r for o, r in segs)
            hits = list(self._term_spans(out, fold(out)))
            if not hits:
                break
            new: list[tuple[str, str | None]] = []
            changed = False
            at = 0
            for orig, repl in segs:
                width = len(orig if repl is None else repl)
                inside = [
                    Span(s - at, e - at, Kind.TERM, n)
                    for s, e, n in hits
                    if repl is None and at <= s and e <= at + width
                ]
                at += width
                chosen = resolve_by_priority(inside)
                if not chosen:
                    new.append((orig, repl))
                    continue
                changed = True
                p = 0
                for sp in chosen:
                    surface = orig[sp.start : sp.end]
                    new += [(orig[p : sp.start], None), (surface, self._forward_one(sp, surface))]
                    p = sp.end
                new.append((orig[p:], None))
            segs = [sg for sg in new if sg[0] or sg[1]]
            if not changed:
                break
        return segs

    def forward(self, text: str) -> str:
        if not text:
            return text
        return "".join(o if r is None else r for o, r in self.forward_segments(text))

    # ------------------------------------------------------------ reverse

    def _reverse_spans(self, text: str, raw: list[tuple[int, int]] | None = None) -> list[Span]:
        """Resolved reverse spans. ``raw`` collects every key occurrence before
        boundary checks (the stream reverser holds those back near the end)."""
        self._ensure()
        cands: list[Span] = []
        for s, e, (typ, key) in self._rev_auto.iter(fold(text)):
            if raw is not None:
                raw.append((s, e))
            if typ == "alias":
                v = self.by_alias[key]
                info = self.terms.get(v.term)
                mode = info.mode if info else "boundary"
                if mode == "boundary" and not (is_boundary(text, s) and is_boundary(text, e)):
                    continue
                cands.append(Span(s, e, Kind.TERM, key))
            elif text[s:e] != key:
                continue
            elif typ == "ph":
                cands.append(Span(s, e, Kind.SECRET, key))
            else:  # fakes are prefix- and substring-free, see _fake()
                cands.append(Span(s, e, Kind.PII, key))
        return resolve_leftmost_longest(cands)

    def _reverse_one(self, sp: Span, surface: str) -> str:
        if sp.kind == Kind.TERM:
            known = self.a2o.get(surface)
            if known is not None:
                return known
            original = derive_original(surface, self.by_alias[sp.ref].base)
            if original not in self.o2a:
                # Remember the pair so forward() maps this original back to this
                # exact alias surface, whatever variant it belongs to (I3).
                self.load_surface(original, surface)
                self.journal.append(("surface", original, surface))
            return original
        if sp.kind == Kind.SECRET:
            value = self.secrets.value(sp.ref)
            # A placeholder from an earlier process: its value is gone. Leave it.
            return value if value is not None else surface
        return self.fake_f2o[sp.ref]

    def reverse(self, text: str) -> str:
        if not text:
            return text
        return rewrite(text, self._reverse_spans(text), self._reverse_one)

    def text_reverser(self) -> TextReverser:
        return TextReverser(self)

    # ------------------------------------------------------------ leak guard

    def leaks(self, text: str) -> list[str]:
        """Ids of original sensitive values present in ``text`` (I6). Never the values."""
        if not text:
            return []
        self._ensure()
        hits = [self.term_id(norm) for _, _, norm in self._term_spans(text, fold(text))]
        for _, _, (typ, ref) in self._known_auto.iter(text):
            hits.append("secret" if typ == "secret" else f"pii:{ref}")
        return hits


class TextReverser:
    """Streaming reverse with holdback (ARCHITECTURE §5.4).

    For any chunking, the concatenated output equals ``reverse(concat(chunks))`` (I7).
    Correctness rests on the alias set being prefix- and overlap-free (§4.5).
    """

    def __init__(self, t: Transformer) -> None:
        self._t = t
        self._buf = ""
        self._ctx = ""  # last character already consumed: left context for boundaries

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        return self._emit(final=False)

    def flush(self) -> str:
        return self._emit(final=True)

    def _emit(self, final: bool) -> str:
        t = self._t
        t._ensure()
        text = self._ctx + self._buf
        off = len(self._ctx)
        n = len(text)
        if n == off:
            return ""
        raw: list[tuple[int, int]] = []
        spans = [sp for sp in t._reverse_spans(text, raw) if sp.start >= off]
        cut = n
        if not final:
            # A key occurrence too close to the end may change its boundary verdict.
            for s, e in raw:
                if s >= off and e + LOOKAHEAD > n:
                    cut = min(cut, s)
            folded = fold(text)
            for j in range(min(t._rev_max - 1, n - off), 0, -1):
                if folded[n - j :] in t._rev_prefixes:
                    cut = min(cut, n - j)
                    break
            changed = True
            while changed:
                changed = False
                for sp in spans:
                    if sp.start < cut and (sp.end > cut or sp.end + LOOKAHEAD > n):
                        cut = sp.start
                        changed = True
        out = rewrite(
            text[off:cut],
            [Span(sp.start - off, sp.end - off, sp.kind, sp.ref) for sp in spans if sp.end <= cut],
            t._reverse_one,
        )
        if cut > off:
            self._ctx = text[cut - 1]
        self._buf = text[cut:]
        return out
