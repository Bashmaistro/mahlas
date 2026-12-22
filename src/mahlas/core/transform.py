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
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from mahlas.core import aliasgen
from mahlas.core.casing import apply_alias_case, derive_original, fold
from mahlas.core.detectors.pii import detect_pii, make_fake
from mahlas.core.detectors.secrets import PLACEHOLDER_RE, detect_secrets
from mahlas.core.matcher import Automaton
from mahlas.core.spans import Kind, Span, resolve_by_priority, resolve_leftmost_longest, rewrite
from mahlas.core.split import is_boundary, is_hex_literal, iter_subwords

MatchMode = Literal["substring", "boundary"]
SUBSTRING_CATEGORIES = frozenset({"org", "person", "product", "codename", "domain"})
PLACEHOLDER_PREFIX = "MAHLAS_SECRET_"
LOOKAHEAD = 2  # is_boundary(text, end) reads text[end] and text[end + 1]
UNKNOWN_SOURCE = "unknown"
OPAQUE_RUN_LEN = 24  # long letter+digit runs (hashes, ids) are not words
CACHE_MIN_CHARS = 64
PENDING_MAX = 5_000
CONTEXT_RADIUS = 100
Segments = list[tuple[str, str | None]]
JOIN_MIN_CHARS = 8  # a spelling other than the known one: this many letters at least...
JOIN_MIN_PIECE = 3  # ...in pieces at least this long
# One separator between two letters. Never a newline or a dot (I1, hostnames, attributes).
_JOINER = re.compile(r"(?<=[^\W\d_])[ \t_-](?=[^\W\d_])")
_OPAQUE_RUN = re.compile(
    r"(?=[A-Za-z0-9+/=_-]{24})(?=[A-Za-z+/=_-]*\d)(?=[0-9+/=_-]*[A-Za-z])[A-Za-z0-9+/=_-]+"
)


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
    | tuple[Literal["safe"], str]  # a word upstream wrote itself (learned SAFE)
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


def squeeze(folded: str) -> tuple[str, list[int]]:
    """``folded`` without single word separators, and where (in the result) each one was."""
    removed = [m.start() for m in _JOINER.finditer(folded)]
    if not removed:
        return folded, []
    cuts = [-1, *removed, len(folded)]
    out = "".join(folded[a + 1 : b] for a, b in zip(cuts, cuts[1:], strict=False))
    return out, [pos - k for k, pos in enumerate(removed)]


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
        strict: bool = False,
        is_safe_word: Callable[[str], bool] | None = None,
        in_real_word: Callable[[str], bool] | None = None,
        cache_size: int = 20_000,
    ) -> None:
        self._key = key
        self.strict = strict
        self.is_safe_word = is_safe_word
        self.in_real_word = in_real_word
        """Is this text a part of some ordinary word? Reverse matches inside words, so such an
        alias would change text that was never pseudonymized (I2)."""
        self.cache_size = cache_size
        self.extra_secret_patterns = list(extra_secret_patterns)
        self.substring_min_len = substring_min_len
        self.min_term_len = min_term_len

        self.terms: dict[str, TermInfo] = {}
        self.safe: set[str] = set()
        self._spelling_of: dict[str, str] = {}
        """Another spelling of a term seen in text -> the term it was found through."""
        self.variants: dict[str, list[Variant]] = {}
        self.by_alias: dict[str, Variant] = {}
        self.aliases = aliasgen.AliasIndex()
        self.o2a: dict[str, str] = {}
        self.a2o: dict[str, str] = {}
        self.fake_o2f: dict[tuple[str, str], str] = {}
        self.fake_f2o: dict[str, str] = {}
        self.secrets = SecretStore()
        self.journal: list[JournalEntry] = []
        self.learned_safe: set[str] = set()
        """Words the model wrote itself: already known upstream, so SAFE for this session."""
        self._unknown_memo: dict[str, bool] = {}
        self.collect_unknown = False
        """Record new UNKNOWN terms with a context window for the background classifier."""
        self.pending_unknown: dict[str, tuple[str, list[str]]] = {}

        # Change counters. ``epoch`` invalidates the forward and leak caches; unknown
        # terms never bump it (see forward_segments).
        self.epoch = 0
        self._v_terms = self._v_known = self._v_rev = 0
        self._b_terms = self._b_known = self._b_rev = self._b_prefix = -1
        self._fwd_cache: OrderedDict[str, Segments] = OrderedDict()
        self._leak_cache: OrderedDict[str, list[str]] = OrderedDict()
        self._cache_epoch = 0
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
        if source != UNKNOWN_SOURCE:
            self._v_terms += 1
            self.epoch += 1
            self._unknown_memo.pop(norm, None)
        return info

    def add_safe(self, term: str, *, override: bool = False) -> None:
        """Mark ``term`` SAFE. ``override`` (a user decision) also drops a SENSITIVE term."""
        norm = fold(term)
        if norm in self.terms:
            if not override:
                return
            del self.terms[norm]
            self._v_terms += 1
        self.safe.add(norm)
        self._unknown_memo.pop(norm, None)
        self.epoch += 1

    def term_id(self, norm: str) -> str:
        """Stable, non-reversible id for error messages and audit (never the term)."""
        return (
            "term-" + hmac.new(self._key, f"id\x00{norm}".encode(), hashlib.sha256).hexdigest()[:8]
        )

    # ------------------------------------------------------------ vault loading

    def retire_bad_aliases(self) -> int:
        """Drop loaded aliases that are part of a real word (made before that was checked). Their
        terms get a new alias on next use."""
        if self.in_real_word is None:
            return 0
        bad = {a for a in self.by_alias if self.in_real_word(a)}
        for alias in bad:
            term = self.by_alias.pop(alias).term
            left = [v for v in self.variants[term] if v.alias != alias]
            if left:
                self.variants[term] = left
            else:
                del self.variants[term]
        for original, surface in list(self.o2a.items()):
            if fold(surface) in bad:
                del self.o2a[original]
                del self.a2o[surface]
        if bad:
            self.aliases = aliasgen.AliasIndex()
            for alias in self.by_alias:
                self.aliases.add(alias)
            self._v_rev += 1
            self.epoch += 1
        return len(bad)

    def load_variant(self, term: str, alias: str, base: str) -> None:
        v = Variant(alias, term, base)
        self.variants.setdefault(term, []).append(v)
        self.by_alias[alias] = v
        self.aliases.add(alias)
        self._v_rev += 1

    def load_surface(self, original: str, alias: str) -> None:
        self.o2a[original] = alias
        self.a2o[alias] = original

    def load_fake(self, kind: str, original: str, fake: str) -> None:
        self.fake_o2f[(kind, original)] = fake
        self.fake_f2o[fake] = original
        self._v_known += 1
        self._v_rev += 1
        self.epoch += 1

    # ------------------------------------------------------------ registration

    def _forbidden_alias(self, word: str) -> bool:
        if word in self.safe or word in self.learned_safe:
            return True
        if self.is_safe_word is not None and self.is_safe_word(word):
            return True  # an alias must not be a real word
        if self.in_real_word is not None and self.in_real_word(word):
            return True  # ... nor a part of one (reverse would change that word)
        n = len(word)
        subs = {word[i:j] for i in range(n) for j in range(i + self.min_term_len, n + 1)}
        if any(sub in self.terms for sub in subs):
            return True
        return any(word in t for t, info in self.terms.items() if info.source != UNKNOWN_SOURCE)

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
        self._v_known += 1
        self._v_rev += 1
        self.epoch += 1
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
        """Automata used by forward and the leak guard (sensitive terms, known values)."""
        if self._b_terms != self._v_terms:
            self._terms_auto = Automaton(
                (squeeze(n)[0], n)
                for n, info in self.terms.items()
                if info.source != UNKNOWN_SOURCE
            )
            self._b_terms = self._v_terms
        if self._b_known != self._v_known:
            known: list[tuple[str, tuple[str, str]]] = [
                (v, ("secret", "")) for v in self.secrets.values()
            ]
            known += [(orig, ("pii", kind)) for (kind, orig) in self.fake_o2f]
            self._known_auto = Automaton(known)
            self._b_known = self._v_known

    def _ensure_rev(self) -> None:
        if self._b_rev == self._v_rev:
            return
        rev: list[tuple[str, tuple[str, str]]] = [(a, ("alias", a)) for a in self.by_alias]
        rev += [(fold(p), ("ph", p)) for p in self.secrets.placeholders()]
        rev += [(fold(f), ("fake", f)) for f in self.fake_f2o]
        self._rev_auto = Automaton(rev)
        self._rev_max = self._rev_auto.max_len
        self._b_rev = self._v_rev

    def _ensure_prefixes(self) -> None:
        self._ensure_rev()
        if self._b_prefix == self._v_rev:
            return
        self._rev_prefixes = frozenset(k[:i] for k in self._rev_auto.keys for i in range(1, len(k)))
        self._b_prefix = self._v_rev

    # ------------------------------------------------------------ unknown terms

    def is_unknown(self, norm: str) -> bool:
        """Strict mode: a sub-word that is pseudonymized because nothing says it is safe."""
        memo = self._unknown_memo.get(norm)
        if memo is not None:
            return memo
        info = self.terms.get(norm)
        if info is not None:
            result = info.source == UNKNOWN_SOURCE  # sticky for the session (D8)
        else:
            result = not (
                len(norm) < self.min_term_len
                or norm.isdigit()
                or norm in self.safe
                or norm in self.learned_safe
                or self._looks_like_alias(norm)
                or (self.is_safe_word is not None and self.is_safe_word(norm))
            )
        self._unknown_memo[norm] = result
        return result

    def _is_matchable(self, norm: str) -> bool:
        info = self.terms.get(norm)
        if info is None:
            return norm in self._spelling_of
        return info.source != UNKNOWN_SOURCE

    def _looks_like_alias(self, norm: str) -> bool:
        if not norm or norm[0] not in aliasgen.ONSET_FIRST:
            return False
        return any(norm[:i] in self.by_alias for i in range(aliasgen.MIN_ALIAS_LEN, len(norm) + 1))

    def _unknown_spans(self, text: str) -> Iterable[Span]:
        opaque = [(m.start(), m.end()) for m in PLACEHOLDER_RE.finditer(text)]
        for m in _OPAQUE_RUN.finditer(text):
            opaque.append((m.start(), m.end()))
        for s, e in iter_subwords(text):
            if e - s < self.min_term_len or text[s].isdigit() or is_hex_literal(text, s, e):
                continue
            if opaque and any(a <= s and e <= b for a, b in opaque):
                continue
            norm = fold(text[s:e])
            if self.is_unknown(norm):
                yield Span(s, e, Kind.UNKNOWN, norm)

    def _note_unknown(self, norm: str, surface: str, text: str, s: int, e: int) -> None:
        if not self.collect_unknown or norm in self.terms:
            return  # only terms seen for the first time
        if len(self.pending_unknown) >= PENDING_MAX and norm not in self.pending_unknown:
            return
        self._add_context(self.pending_unknown, norm, surface, text, s, e)

    @staticmethod
    def _add_context(
        out: dict[str, tuple[str, list[str]]], norm: str, surface: str, text: str, s: int, e: int
    ) -> None:
        window = text[max(0, s - CONTEXT_RADIUS) : e + CONTEXT_RADIUS]
        for d in sorted(detect_secrets(window), key=lambda d: -d.start):
            window = window[: d.start] + "****" + window[d.end :]
        entry = out.setdefault(norm, (surface, []))
        if len(entry[1]) < 3:
            entry[1].append(" ".join(window.split()))

    def new_unknown(self, text: str) -> dict[str, tuple[str, list[str]]]:
        """Words of ``text`` that would be hidden only because nothing is known about them, with
        their contexts (secrets masked). Words that already have an alias are not new. Nothing
        is replaced or remembered."""
        out: dict[str, tuple[str, list[str]]] = {}
        if not self.strict:
            return out
        for sp in self.forward_spans(text):
            if sp.kind == Kind.UNKNOWN and sp.ref not in self.terms:
                self._add_context(out, sp.ref, text[sp.start : sp.end], text, sp.start, sp.end)
        return out

    def mask_secrets(self, text: str) -> str:
        """``text`` for the local model: secrets and PII values blanked, names kept."""
        for sp in reversed(self.forward_spans(text)):
            if sp.kind in (Kind.SECRET, Kind.PII):
                text = text[: sp.start] + "****" + text[sp.end :]
        return text

    def is_decided(self, norm: str) -> bool:
        """A term, or a word that is marked safe or that the model upstream wrote itself."""
        return norm in self.terms or norm in self.safe or norm in self.learned_safe

    def release(self, norms: Iterable[str]) -> None:
        """Let new unknown words through for this session. One that was sent under an alias
        keeps it (D8), and so does every sensitive term."""
        for norm in norms:
            if norm not in self.terms:
                self.learned_safe.add(norm)
                self._unknown_memo[norm] = False
                self._fwd_cache.clear()

    def learn_safe(self, text: str, replaced: list[Span]) -> None:
        """Words in model-written text outside replaced spans are known upstream."""
        if not self.strict:
            return
        spans = sorted(replaced, key=lambda sp: sp.start)
        i = 0
        for s, e in iter_subwords(text):
            while i < len(spans) and spans[i].end <= s:
                i += 1
            if i < len(spans) and spans[i].start < e:
                continue  # overlaps a replaced span
            norm = fold(text[s:e])
            if norm not in self.terms and self.is_unknown(norm):
                self.learned_safe.add(norm)
                self._unknown_memo[norm] = False
                # Persisted, so a restarted proxy forwards the same history bytes:
                # thinking blocks are bound to that history (prefix check).
                self.journal.append(("safe", norm))

    def learn(self, text: str) -> str:
        """Learn from model-written text that is passed on as it is. Returns ``text``."""
        if self.strict and text:
            self.learn_safe(text, self._reverse_spans(text))
        return text

    # ------------------------------------------------------------ forward

    def _term_spans(self, text: str, folded: str) -> Iterable[tuple[int, int, str]]:
        """Sensitive terms in ``text``, however their words are joined (§4.4). The
        yielded name is the spelling found, which may differ from the known term."""
        squeezed, gaps = squeeze(folded)
        seen: set[tuple[int, int, str]] = set()
        for s, e, norm in self._terms_auto.iter(squeezed):
            start = s + bisect_right(gaps, s)
            end = e - 1 + bisect_right(gaps, e - 1) + 1
            spelled = folded[start:end]
            if spelled != norm:
                pieces = _JOINER.split(spelled)
                if sum(map(len, pieces)) < JOIN_MIN_CHARS:
                    continue
                if min(map(len, pieces)) < JOIN_MIN_PIECE:
                    continue
            if self.terms[norm].mode == "boundary" and not (
                is_boundary(text, start) and is_boundary(text, end)
            ):
                continue
            if (start, end, spelled) not in seen:
                seen.add((start, end, spelled))
                if spelled not in self.terms:
                    self._spelling_of[spelled] = norm
                yield start, end, spelled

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
        if self.strict:
            spans.extend(self._unknown_spans(text))
        return resolve_by_priority(spans)

    def _forward_one(self, sp: Span, surface: str) -> str:
        if sp.kind == Kind.UNKNOWN:
            if sp.ref not in self.terms:
                self.add_term(surface, "other", "boundary", source=UNKNOWN_SOURCE)
            return self._alias_surface(sp.ref, surface)
        if sp.kind == Kind.TERM:
            if sp.ref not in self.terms:  # a new spelling: a term of its own, own alias
                info = self.terms[self._spelling_of[sp.ref]]
                self.add_term(surface, info.category, info.mode, source=info.source)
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
        self._check_cache_epoch()
        cached = self._fwd_cache.get(text) if len(text) >= CACHE_MIN_CHARS else None
        if cached is not None:
            self._fwd_cache.move_to_end(text)
            return cached
        segs = self._forward_segments(text)
        if len(text) >= CACHE_MIN_CHARS:
            # Valid until the epoch changes: unknown terms found later cannot occur
            # in this text as plain words, since all its sub-words were classified now.
            self._fwd_cache[text] = segs
            if len(self._fwd_cache) > self.cache_size:
                self._fwd_cache.popitem(last=False)
        return segs

    def _check_cache_epoch(self) -> None:
        if self._cache_epoch != self.epoch:
            self._fwd_cache.clear()
            self._leak_cache.clear()
            self._cache_epoch = self.epoch

    def _forward_segments(self, text: str) -> Segments:
        segs: Segments = []
        pos = 0
        for sp in self.forward_spans(text):
            surface = text[sp.start : sp.end]
            if sp.kind == Kind.UNKNOWN:
                self._note_unknown(sp.ref, surface, text, sp.start, sp.end)
            segs += [(text[pos : sp.start], None), (surface, self._forward_one(sp, surface))]
            pos = sp.end
        segs.append((text[pos:], None))
        for _ in range(4):
            if len(segs) == 1:
                break
            out = "".join(o if r is None else r for o, r in segs)
            hits = [(s, e, n) for s, e, n in self._term_spans(out, fold(out))]
            if self.strict:
                hits += [(sp.start, sp.end, sp.ref) for sp in self._unknown_spans(out)]
            if not hits:
                break
            new: list[tuple[str, str | None]] = []
            changed = False
            at = 0
            for orig, repl in segs:
                width = len(orig if repl is None else repl)
                inside = [
                    Span(s - at, e - at, Kind.TERM if self._is_matchable(n) else Kind.UNKNOWN, n)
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
                    if sp.kind == Kind.UNKNOWN:
                        self._note_unknown(sp.ref, surface, orig, sp.start, sp.end)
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
        self._ensure_rev()
        matches = list(self._rev_auto.iter(fold(text)))
        cands: list[Span] = []
        # Placeholders and fakes are exact, self-delimiting keys. A replacement can glue
        # a pseudonym to one (``MAHLAS_SECRET_1ED5BFvumetu``: the secret took the ``-``
        # that separated the words), so their edges count as sub-word boundaries.
        starts: set[int] = set()
        ends: set[int] = set()
        for s, e, (typ, key) in matches:
            if typ == "alias" or text[s:e] != key:
                continue
            starts.add(s)
            ends.add(e)
            cands.append(Span(s, e, Kind.SECRET if typ == "ph" else Kind.PII, key))
        for s, e, (typ, key) in matches:
            if raw is not None:
                raw.append((s, e))
            if typ != "alias":
                continue
            v = self.by_alias[key]
            info = self.terms.get(v.term)
            mode = info.mode if info else "boundary"
            if mode == "boundary" and not (
                (is_boundary(text, s) or s in ends) and (is_boundary(text, e) or e in starts)
            ):
                continue
            cands.append(Span(s, e, Kind.TERM, key))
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
        spans = self._reverse_spans(text)
        self.learn_safe(text, spans)
        return rewrite(text, spans, self._reverse_one)

    def text_reverser(self) -> TextReverser:
        return TextReverser(self)

    # ------------------------------------------------------------ leak guard

    def leaks(self, text: str) -> list[str]:
        """Ids of original sensitive values present in ``text`` (I6). Never the values."""
        if not text:
            return []
        self._check_cache_epoch()
        cached = self._leak_cache.get(text) if len(text) >= CACHE_MIN_CHARS else None
        if cached is not None:
            return cached
        hits = self._leaks(text)
        if len(text) >= CACHE_MIN_CHARS:
            self._leak_cache[text] = hits
            if len(self._leak_cache) > self.cache_size:
                self._leak_cache.popitem(last=False)
        return hits

    def _leaks(self, text: str) -> list[str]:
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
        # Text already consumed, kept as left context: a placeholder or fake that went out
        # earlier still makes the edge of a pseudonym right after it a boundary.
        self._ctx = ""
        self._seen: list[str] = []  # upstream text, for learn_safe at flush

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        self._seen.append(chunk)
        return self._emit(final=False)

    def flush(self) -> str:
        out = self._emit(final=True)
        if self._t.strict and self._seen:
            whole = "".join(self._seen)
            self._t.learn_safe(whole, self._t._reverse_spans(whole))
        return out

    def _emit(self, final: bool) -> str:
        t = self._t
        t._ensure_prefixes()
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
            pending: set[int] = set()  # where an unfinished key may begin
            for j in range(min(t._rev_max - 1, n - off), 0, -1):
                if folded[n - j :] in t._rev_prefixes:
                    pending.add(n - j)
            if pending:
                cut = min(cut, min(pending))
            # A pseudonym followed by an unfinished placeholder or fake: its right edge
            # becomes a boundary only once that key is complete.
            for s, e in raw:
                if s >= off and e in pending:
                    cut = min(cut, s)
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
        keep = max(t._rev_max, 1)
        self._ctx = text[max(0, cut - keep) : cut]
        self._buf = text[cut:]
        return out
