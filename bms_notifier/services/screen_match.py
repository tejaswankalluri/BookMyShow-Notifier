"""Screen-preference matching for enrollments (`screen:PCX`, `screen:SCREEN 6`).

Adapted from the standalone ticket-watcher zip's screen matching: a fuzzy
(score >= threshold) substring match of the preference text against the
show's screen label + attributes + format heading. Digit-bearing tokens
("2d", "4k", "6") must match exactly so e.g. `screen:2` doesn't hit
`SCREEN 12` via fuzzy scoring.
"""
from __future__ import annotations

import difflib
import re

from .bms_client import MovieListing, ShowInfo

FUZZY_THRESHOLD = 0.85


def _norm(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).split())


def _fuzzy_contains(needle: str, haystack: str) -> bool:
    n, h = _norm(needle), _norm(haystack)
    if not n or not h:
        return False
    if n in h or n.replace(" ", "") in h.replace(" ", ""):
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


def show_matches_screen(show: ShowInfo, listing: MovieListing, preference: str) -> bool:
    """True when `preference` matches this show's screen label/type/format."""
    if not preference:
        return True
    haystack = " ".join(
        p for p in (show.screen, show.attributes, listing.dimension,
                    listing.subtitle, listing.title) if p
    )
    return _fuzzy_contains(preference, haystack)


def filter_shows(
    shows: tuple[ShowInfo, ...], listing: MovieListing, preference: str
) -> tuple[ShowInfo, ...]:
    if not preference:
        return shows
    return tuple(s for s in shows if show_matches_screen(s, listing, preference))
