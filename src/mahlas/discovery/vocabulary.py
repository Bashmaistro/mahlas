"""Vocabulary: which sub-words are ordinary words (SAFE) and which are person names.

Sources (ARCHITECTURE §8 step 4-5):
- English and Turkish word frequencies from ``wordfreq``, cut at a Zipf threshold so
  rare words (and many brand names) stay out.
- ``vocab/programming.txt``: abbreviations, keywords, common library names.
- ``vocab/names_*.txt``: first names and surnames. A name is never SAFE, even if it
  is a frequent word, unless it is in :data:`AMBIGUOUS_NAMES` (names that are first
  of all ordinary words, like *deniz* "sea" or *mark*).

Everything is compared in an ASCII-folded form, so Turkish written without
diacritics (``musteri``) matches ``müşteri``.
"""

from __future__ import annotations

import bisect
from functools import lru_cache
from importlib import resources

from mahlas.core.casing import fold

_ASCII = str.maketrans("çğışöüâîû", "cgisouaiu")

AMBIGUOUS_NAMES = frozenset(
    """
    deniz nur kaya demir celik yildiz kara kurt aslan sari turk tas gok oz sen toprak bulut
    gunes isik temiz yurt metin baris onur umit umut lale nehir doga ekin bahar sevgi guven
    zafer keskin kalkan erdem ufuk eylul ruya hilal gul sevim yaman tunc kus alp ata kilic
    kaplan oral can ay su mark will grant bill rose frank carol june april may hope faith joy
    art young white green king hall hill parker turner baker cook wright brown
    """.split()
)

# Turkish suffixes, longest first. Stripped repeatedly while the stem stays >= 3 chars.
_TR_SUFFIXES = sorted(
    """
    lar ler lari leri larin lerin larda lerde lardan lerden lara lere da de ta te dan den tan
    ten in un nin nun ina une ine na ne ya ye yi yu ni nu im um nim num imiz umuz iniz unuz si
    su sini sunu sinin sunun dir dur tir tur yor iyor uyor dim dum tim tum din dun dik duk tik
    tuk mis mus mak mek ma me ci cu ci cik cuk lik luk siz suz li lu ici ucu sel ki
    """.split(),
    key=len,
    reverse=True,
)
_EN_SUFFIXES = ["ings", "ing", "ers", "ies", "ied", "er", "ed", "es", "ly", "s"]


def ascii_fold(word: str) -> str:
    return fold(word).translate(_ASCII)


def _read(name: str) -> list[str]:
    text = resources.files("mahlas.discovery.vocab").joinpath(name).read_text(encoding="utf-8")
    words: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0]
        words += line.split()
    return words


def _top_by_zipf(lang: str, min_zipf: float, limit: int = 200_000) -> list[str]:
    import wordfreq

    words = wordfreq.top_n_list(lang, limit)  # sorted by frequency, most frequent first
    end = bisect.bisect_right(words, -min_zipf, key=lambda w: -wordfreq.zipf_frequency(w, lang))
    return words[:end]


class Vocabulary:
    def __init__(self, en_zipf: float = 3.0, tr_zipf: float = 3.5) -> None:
        en = {ascii_fold(w) for w in _top_by_zipf("en", en_zipf)}
        tr = {ascii_fold(w) for w in _top_by_zipf("tr", tr_zipf)}
        prog = {ascii_fold(w) for w in _read("programming.txt")}
        self.en = en | prog
        self.tr = tr
        self.words = self.en | self.tr
        self.names = {ascii_fold(w) for w in _read("names_tr.txt") + _read("names_en.txt")}
        self.names -= AMBIGUOUS_NAMES

    def is_name(self, norm: str) -> bool:
        return ascii_fold(norm) in self.names

    def is_word(self, norm: str) -> bool:
        w = ascii_fold(norm)
        if w in self.words:
            return True
        return self._en_stem(w) or self._tr_stem(w)

    def _en_stem(self, w: str) -> bool:
        for suf in _EN_SUFFIXES:
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                stem = w[: -len(suf)]
                if stem in self.en or (suf in ("ies", "ied") and stem + "y" in self.en):
                    return True
                if suf in ("ing", "ed", "er") and stem + "e" in self.en:
                    return True
        return False

    def _tr_stem(self, w: str) -> bool:
        stems = {w}
        for _ in range(4):  # up to four stacked suffixes
            nxt: set[str] = set()
            for s in stems:
                for suf in _TR_SUFFIXES:
                    if s.endswith(suf) and len(s) - len(suf) >= 3:
                        stem = s[: -len(suf)]
                        if stem in self.tr:
                            return True
                        nxt.add(stem)
            if not nxt:
                return False
            stems = nxt
        return False

    def is_safe(self, norm: str) -> bool:
        """An ordinary word that is not a person name."""
        return not self.is_name(norm) and self.is_word(norm)


@lru_cache(maxsize=4)
def get_vocabulary(en_zipf: float = 3.0, tr_zipf: float = 3.5) -> Vocabulary:
    return Vocabulary(en_zipf, tr_zipf)
