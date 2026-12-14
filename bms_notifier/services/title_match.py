"""Fuzzy movie-title matching for /track enrollments.

/track watches a venue+date for a movie *name* (no event code needed — the
code doesn't exist until BMS lists the film). Matching is the same scorer as
screen matching (normalized substring, then fuzzy window with exact digit
tokens): 'avengers doomsday' matches 'Avengers: Doomsday', 'dune part 3'
matches 'Dune: Part Three' only if digit tokens align ('3' vs 'three' will
not match — use the words BMS uses, e.g. 'dune part three').
"""
from __future__ import annotations

import difflib
import re

from .bms_client import MovieListing

FUZZY_THRESHOLD = 0.85


def _norm(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).split())


def title_matches(query: str, title: str) -> bool:
    """True when `query` fuzzy-matches a listing title."""
    n, h = _norm(query), _norm(title)
    if not n or not h:
        return False
    if n in h or h in n or n.replace(" ", "") in h.replace(" ", ""):
        return True
    nt, ht = n.split(), h.split()
    digit_words = {t for t in nt if any(ch.isdigit() for ch in t)}
    for size in {len(nt) - 1, len(nt), len(nt) + 1}:
        if size < 1:
            continue
        for i in range(max(1, len(ht) - size + 1)):
            words = ht[i:i + size]
            if not digit_words <= set(words):
                continue
            if difflib.SequenceMatcher(None, n, " ".join(words)).ratio() >= FUZZY_THRESHOLD:
                return True
    return False


def find_by_title(
    movies: tuple[MovieListing, ...], query: str
) -> MovieListing | None:
    """First listing whose title fuzzy-matches `query` (or None)."""
    if not query:
        return None
    return next((m for m in movies if title_matches(query, m.title)), None)
