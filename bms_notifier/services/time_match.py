"""Showtime-preference matching for enrollments (`time:12:55PM`, `time:14:00`).

Accepts 24h (`14:00`) or 12h (`2:00PM`, `02:00 PM`) forms and normalizes
both sides to 24h `HH:MM` — same normalization /seats uses for its time arg.
"""
from __future__ import annotations

import re

from .bms_client import ShowInfo


def normalize_time(value: str) -> str:
    """'12:55 PM' / '12:55' / '14:00' -> 'HH:MM' 24h; unparseable -> uppercased raw."""
    m = re.search(r"(\d{1,2}):(\d{2})\s*([AaPp][Mm])?", value or "")
    if not m:
        return "".join(str(value or "").split()).upper()
    hour, minute = int(m.group(1)), int(m.group(2))
    suffix = (m.group(3) or "").upper()
    if suffix == "PM" and hour < 12:
        hour += 12
    elif suffix == "AM" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def show_matches_time(show: ShowInfo, preference: str) -> bool:
    """True when the show's start time equals the (normalized) preference."""
    if not preference:
        return True
    return normalize_time(show.time) == normalize_time(preference)


def filter_shows_by_time(
    shows: tuple[ShowInfo, ...], preference: str
) -> tuple[ShowInfo, ...]:
    if not preference:
        return shows
    return tuple(s for s in shows if show_matches_time(s, preference))
