"""Seat-preference evaluation for seat-aware enrollments.

An enrollment may carry preferences (`seats:N` = at least N adjacent
available seats, `cat:NAME` = seats in that category). When the movie is
listed, the remainder job only alerts (and deletes the enrollment) once a
show actually satisfies the preferences; until then it keeps watching.
"""
from __future__ import annotations

from dataclasses import dataclass

from .bms_client import ShowInfo
from .seat_decoder import Seat, SeatState


@dataclass(frozen=True)
class SeatMatch:
    show: ShowInfo
    available: int  # within the preferred category, if set
    total: int
    best_run: int  # longest adjacent available run (within category)
    best_row: str = ""
    category: str = ""  # category `available`/`best_run` were computed for


def _num(seat: Seat) -> int | None:
    digits = "".join(c for c in seat.number if c.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def _in_category(seat: Seat, category: str) -> bool:
    if not category:
        return True
    return seat.category.strip().upper() == category.strip().upper()


def max_adjacent_run(seats: tuple[Seat, ...], category: str = "") -> tuple[int, str]:
    """Longest run of physically adjacent available seats in one row.

    Adjacency uses decoder slot positions when available, so a run never
    crosses an aisle (gangway slots) even when seat numbers are consecutive
    across it (e.g. #14 and #15 separated by the centre aisle). Falls back
    to consecutive seat numbers for position-less seats.
    """
    best_run, best_row = 0, ""
    rows: dict[str, list[Seat]] = {}
    for seat in seats:
        if seat.state is SeatState.AVAILABLE and _in_category(seat, category):
            rows.setdefault(seat.row, []).append(seat)
    for row, row_seats in rows.items():
        if all(s.position >= 0 for s in row_seats):
            ordered = sorted(s.position for s in row_seats)
        else:
            ordered = sorted(n for s in row_seats if (n := _num(s)) is not None)
        run, prev = 0, None
        for n in ordered:
            run = run + 1 if prev is not None and n == prev + 1 else 1
            if run > best_run:
                best_run, best_row = run, row
            prev = n
    return best_run, best_row


def evaluate_show(
    seats: tuple[Seat, ...],
    show: ShowInfo,
    *,
    category: str = "",
    min_adjacent: int = 0,
) -> SeatMatch:
    available = sum(
        s.state is SeatState.AVAILABLE and _in_category(s, category) for s in seats
    )
    best_run, best_row = max_adjacent_run(seats, category)
    return SeatMatch(
        show=show,
        available=available,
        total=len(seats),
        best_run=best_run,
        best_row=best_row,
        category=category.strip().upper(),
    )


def preference_met(match: SeatMatch, *, min_adjacent: int = 0) -> bool:
    """Whether an evaluated show satisfies the preferences it was evaluated for."""
    if match.category and match.available < 1:
        return False
    if min_adjacent > 0:
        return match.best_run >= min_adjacent
    return match.available >= 1
