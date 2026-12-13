"""Text seat-map rendering for the /seats <...> <time> form.

Mobile-first layout: the map is emitted as an HTML <code> block so Telegram
renders it in a monospace font (aligned columns, no mid-row wrapping like
double-width emoji caused). Glyphs are single-width ASCII: O = available,
X = booked, ? = unknown; a space marks a seat-number gap (aisle). Rows are
chunked to fit a phone screen, and messages are paginated under Telegram's
4096-char limit with balanced <code> tags.
"""
from __future__ import annotations

import html
from collections import OrderedDict

from .bms_client import MovieListing, ShowInfo
from .seat_decoder import Seat, SeatState, SeatSummary

_GLYPHS = {
    SeatState.AVAILABLE: "O",
    SeatState.NOT_AVAILABLE: "X",
    SeatState.UNKNOWN: "?",
}

_SEATS_PER_LINE = 16
_MAX_MESSAGE_CHARS = 4000


def _num(seat: Seat) -> int | None:
    digits = "".join(c for c in seat.number if c.isdigit())
    return int(digits) if digits else None


def _row_glyphs(row_seats: list[Seat]) -> list[str]:
    """Glyphs in physical slot order, one space per empty slot (aisle).

    Uses decoder positions when present so gangway slots (whose seat numbers
    may still be consecutive across the aisle) render as gaps; falls back to
    seat-number gaps otherwise. Leading gangway slots are trimmed.
    """
    glyphs: list[str] = []
    if row_seats and all(s.position >= 0 for s in row_seats):
        ordered = sorted(row_seats, key=lambda s: s.position)
        prev = ordered[0].position
        for seat in ordered:
            glyphs.extend(" " * max(0, seat.position - prev))
            glyphs.append(_GLYPHS[seat.state])
            prev = seat.position + 1
        return glyphs

    def sort_key(seat: Seat) -> tuple[int, str]:
        n = _num(seat)
        return (n if n is not None else 10**9, seat.number)

    prev = None
    for seat in sorted(row_seats, key=sort_key):
        n = _num(seat)
        if prev is not None and n is not None and n > prev + 1:
            glyphs.append(" ")
        glyphs.append(_GLYPHS[seat.state])
        if n is not None:
            prev = n
    return glyphs


def _chunked_lines(label: str, glyphs: list[str]) -> list[str]:
    """One row -> 1+ lines of <= _SEATS_PER_LINE glyphs, aligned under the label."""
    indent = " " * (len(label) + 2)
    lines: list[str] = []
    for start in range(0, len(glyphs), _SEATS_PER_LINE):
        chunk = "".join(glyphs[start:start + _SEATS_PER_LINE])
        lines.append(f"{label}: {chunk}" if start == 0 else f"{indent}{chunk}")
    return lines or [f"{label}:"]


def _map_lines(seats: tuple[Seat, ...]) -> list[str]:
    by_category: OrderedDict[str, dict[str, list[Seat]]] = OrderedDict()
    for seat in seats:
        by_category.setdefault(seat.category or "General", {}).setdefault(
            seat.row, []
        ).append(seat)

    lines: list[str] = []
    for category, rows in by_category.items():
        lines.append(category.upper())
        label_width = max((len(r) for r in rows), default=1)
        for row in sorted(rows):
            lines.extend(_chunked_lines(row.rjust(label_width), _row_glyphs(rows[row])))
        lines.append("")
    return lines


def format_seat_map(
    *,
    listing: MovieListing,
    show: ShowInfo,
    venue_name: str,
    venue_code: str,
    show_date_label: str,
    seats: tuple[Seat, ...],
    summary: SeatSummary,
    booking_url: str = "",
) -> list[str]:
    """HTML messages (each <=4096 chars, <code> balanced) rendering the layout."""
    heading = f"🎬 {listing.title or listing.event_code} ({listing.event_code})"
    if listing.subtitle:
        heading += f" — {listing.subtitle}"
    header_lines = [
        html.escape(heading),
        html.escape(
            f"{venue_name or venue_code} ({venue_code}) on {show_date_label} · {show.time}"
            + (f" ({show.screen})" if show.screen else "")
        ),
        html.escape(f"{summary.available}/{summary.total} seats available"),
        html.escape("O available · X booked · ? unknown"),
    ]
    if booking_url:
        header_lines.append(html.escape(f"🎟 Book now: {booking_url}"))

    map_lines = _map_lines(seats)
    messages: list[str] = []
    prefix = "\n".join(header_lines) + "\n"
    current = ""
    for line in map_lines:
        escaped = html.escape(line)
        candidate_len = len(prefix) + len("<code>") + len(current) + len(escaped) + len("\n</code>")
        if current and candidate_len > _MAX_MESSAGE_CHARS:
            messages.append(prefix + "<code>" + current.rstrip("\n") + "\n</code>")
            prefix = ""
            current = ""
        current += escaped + "\n"
    body = current.rstrip("\n")
    if body or not messages:
        messages.append(prefix + "<code>" + body + "\n</code>")
    return messages
