"""Unicode-aware string similarity for non-unique textual attributes (names, organizations, handles).

Pure Python, deterministic, no new dependency. RapidFuzz was evaluated and not
introduced: comparisons only run inside blocks (see ``blocking.py``), so the
inner loop is bounded and memoized, and the audit found no existing
dependency on it. Jaro-Winkler is reused from ``dfap.linkage`` so that
TRINETRA, the legacy pipeline and the search module score names identically.

Every function returns a similarity in [0, 1] (1 = identical). Similarities
are *features*, never probabilities and never sufficient for a merge.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from dfap.linkage import _jaro_winkler_sim

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_SPACE = re.compile(r"\s+")
# Common romanization variants of South-Asian names (applied symmetrically, only for comparison keys).
_TRANSLIT = [(re.compile(p), r) for p, r in (
    (r"ph", "f"), (r"bh", "b"), (r"dh", "d"), (r"th", "t"), (r"kh", "k"), (r"gh", "g"), (r"sh", "s"),
    (r"aa", "a"), (r"ee", "i"), (r"oo", "u"), (r"w", "v"), (r"z", "j"), (r"ck", "k"), (r"q", "k"),
)]


@lru_cache(maxsize=200_000)
def fold(text: str) -> str:
    """NFKC, case-fold, strip accents and punctuation, collapse whitespace. Comparison key only."""
    value = unicodedata.normalize("NFKC", text or "").casefold()
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = _PUNCT.sub(" ", value)
    return _SPACE.sub(" ", value).strip()


@lru_cache(maxsize=200_000)
def transliteration_key(text: str) -> str:
    value = fold(text)
    for pattern, repl in _TRANSLIT:
        value = pattern.sub(repl, value)
    return re.sub(r"(.)\1+", r"\1", value)


def jaro_winkler(a: str, b: str) -> float:
    return _jaro_winkler_sim(a, b) if a and b else 0.0


def levenshtein_distance(a: str, b: str, limit: int | None = None) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        best = i
        for j, cb in enumerate(b, 1):
            value = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb))
            current.append(value)
            best = min(best, value)
        if limit is not None and best > limit:
            return limit + 1
        previous = current
    return previous[-1]


def levenshtein_similarity(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return 1 - levenshtein_distance(a, b) / max(len(a), len(b))


def token_sort_similarity(a: str, b: str) -> float:
    ta, tb = " ".join(sorted(a.split())), " ".join(sorted(b.split()))
    return levenshtein_similarity(ta, tb)


def token_set_similarity(a: str, b: str) -> float:
    sa, sb = set(a.split()), set(b.split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def ngrams(text: str, n: int = 2) -> set[str]:
    padded = f" {text} "
    return {padded[i:i + n] for i in range(max(1, len(padded) - n + 1))}


def ngram_similarity(a: str, b: str, n: int = 2) -> float:
    """Sørensen-Dice coefficient over character n-grams."""
    if not a or not b:
        return 0.0
    ga, gb = ngrams(a, n), ngrams(b, n)
    return 2 * len(ga & gb) / (len(ga) + len(gb))


_SOUNDEX = {**dict.fromkeys("bfpv", "1"), **dict.fromkeys("cgjkqsxz", "2"), **dict.fromkeys("dt", "3"),
            "l": "4", **dict.fromkeys("mn", "5"), "r": "6"}


@lru_cache(maxsize=200_000)
def soundex(word: str) -> str:
    """American Soundex of one ASCII-folded token ('' when the token has no letters)."""
    letters = [ch for ch in fold(word) if "a" <= ch <= "z"]
    if not letters:
        return ""
    first, code, last = letters[0], [], _SOUNDEX.get(letters[0], "")
    for ch in letters[1:]:
        digit = _SOUNDEX.get(ch, "")
        if digit and digit != last:
            code.append(digit)
        if ch not in "hw":
            last = digit
    return (first.upper() + "".join(code) + "000")[:4]


def phonetic_similarity(a: str, b: str) -> float:
    """Share of tokens (order-free) whose Soundex codes agree."""
    ca = sorted(filter(None, (soundex(t) for t in a.split())))
    cb = sorted(filter(None, (soundex(t) for t in b.split())))
    if not ca or not cb:
        return 0.0
    common = len(set(ca) & set(cb))
    return common / max(len(set(ca)), len(set(cb)))


@lru_cache(maxsize=500_000)
def name_features(a: str, b: str) -> dict:
    """Feature-level similarity scores for two names (inputs are raw; folding happens here)."""
    fa, fb = fold(a), fold(b)
    ta, tb = transliteration_key(a), transliteration_key(b)
    return {
        "jaro_winkler": round(jaro_winkler(fa, fb), 4),
        "levenshtein": round(levenshtein_similarity(fa, fb), 4),
        "token_sort": round(token_sort_similarity(fa, fb), 4),
        "token_set": round(token_set_similarity(fa, fb), 4),
        "bigram_dice": round(ngram_similarity(fa, fb), 4),
        "phonetic": round(phonetic_similarity(fa, fb), 4),
        "transliteration_equal": bool(ta and ta == tb),
    }


ALGORITHMS = ("jaro_winkler", "levenshtein", "token_sort", "token_set", "bigram_dice", "phonetic")
