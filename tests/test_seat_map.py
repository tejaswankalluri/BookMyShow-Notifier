import re

from bms_notifier.services.bms_client import MovieListing, ShowInfo
from bms_notifier.services.seat_decoder import Seat, SeatState, SeatSummary
from bms_notifier.services.seat_map import format_seat_map

A, N, U = SeatState.AVAILABLE, SeatState.NOT_AVAILABLE, SeatState.UNKNOWN
LISTING = MovieListing(event_code="ET1", title="Test <Movie>", language="Telugu", dimension="2D")
SHOW = ShowInfo(time="11:00 AM", session_id="s1", screen="SCREEN 2")


def seat(
    row: str,
    number: int,
    state: SeatState = A,
    category: str = "GOLD",
    position: int = -1,
) -> Seat:
    return Seat(
        row=row, number=str(number), state=state, category=category, position=position
    )


def render(seats: tuple[Seat, ...]) -> list[str]:
    return format_seat_map(
        listing=LISTING,
        show=SHOW,
        venue_name="Prasads Multiplex: Hyderabad",
        venue_code="PRHN",
        show_date_label="14 Dec 2026",
        seats=seats,
        summary=SeatSummary.from_seats(seats),
    )


def plain(messages: list[str]) -> str:
    text = "\n".join(messages)
    return re.sub(r"</?code>", "", text)


def test_glyphs_and_aisle_gap() -> None:
    seats = (seat("K", 1), seat("K", 2, N), seat("K", 3, U), seat("K", 6))
    text = plain(render(seats))
    assert "K: OX? O" in text  # gap between 3 and 6 renders as a space


def test_glyphs_use_slot_positions_across_aisle() -> None:
    # Seat numbers consecutive (14, 15) but slots 15-16 are gangway: the
    # second seat must render two slots later, not adjacent.
    seats = (seat("K", 14, position=14), seat("K", 15, position=17))
    text = plain(render(seats))
    assert "K: O  O" in text


def test_long_rows_chunk_to_phone_width() -> None:
    seats = tuple(seat("A", i) for i in range(1, 41))
    text = plain(render(seats))
    lines = [line for line in text.splitlines() if "OOO" in line]
    # 16 seats per line -> 3 lines; label only on the first, indent after
    assert len(lines) == 3
    assert lines[0].startswith("A: ")
    assert lines[1].startswith("   ") and lines[2].startswith("   ")
    assert all(len(line) <= 20 for line in lines)


def test_header_escaped_and_code_balanced() -> None:
    messages = render((seat("A", 1),))
    assert all(m.count("<code>") == m.count("</code>") for m in messages)
    assert all(len(m) <= 4000 for m in messages)
    assert "Test &lt;Movie&gt;" in messages[0]


def test_huge_layout_paginates_within_limit() -> None:
    seats = tuple(
        seat(f"R{r:03d}", n, A if n % 3 else N)
        for r in range(200)
        for n in range(1, 31)
    )
    messages = render(seats)
    assert len(messages) > 1
    assert all(len(m) <= 4000 for m in messages)
    assert all(m.count("<code>") == m.count("</code>") for m in messages)
