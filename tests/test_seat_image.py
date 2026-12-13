import io

from PIL import Image

from bms_notifier.services.bms_client import MovieListing, ShowInfo
from bms_notifier.services.seat_decoder import (
    LayoutRow,
    Seat,
    SeatState,
    SeatSummary,
)
from bms_notifier.services.seat_image import render_seat_layout_png

A, N, U = SeatState.AVAILABLE, SeatState.NOT_AVAILABLE, SeatState.UNKNOWN
LISTING = MovieListing(event_code="ET1", title="Test Movie", language="Telugu", dimension="2D")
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


def render(seats: tuple[Seat, ...]) -> bytes:
    return render_seat_layout_png(
        listing=LISTING,
        show=SHOW,
        venue_name="Prasads Multiplex: Hyderabad",
        venue_code="PRHN",
        show_date_label="14 Dec 2026",
        seats=seats,
        summary=SeatSummary.from_seats(seats),
    )


def test_renders_valid_png() -> None:
    png = render((seat("A", 1), seat("A", 2, N), seat("A", 3, U)))
    assert png.startswith(b"\x89PNG")
    img = Image.open(io.BytesIO(png))
    assert img.format == "PNG"
    assert img.width >= 320 and img.height >= 240
    assert img.mode == "RGB"


def test_aisle_gap_widens_row() -> None:
    dense = render(tuple(seat("A", i) for i in range(1, 21)))
    gapped = render(
        tuple(seat("A", i) for i in list(range(1, 11)) + list(range(21, 31)))
    )
    dense_w = Image.open(io.BytesIO(dense)).width
    gapped_w = Image.open(io.BytesIO(gapped)).width
    assert gapped_w > dense_w


def test_rows_grid_preserves_aisle_and_spacer() -> None:
    # Row A: seats at slots 1-14 and 17-20 (aisle at 15-16); spacer; row B.
    row_a = LayoutRow(
        "A",
        tuple(
            seat("A", i + 1, position=i + 1) for i in range(14)
        )
        + tuple(seat("A", 15 + i, position=17 + i) for i in range(4)),
    )
    row_b = LayoutRow("B", (seat("B", 1, position=1),))
    seats = row_a.seats + row_b.seats
    with_spacer = render_seat_layout_png(
        listing=LISTING, show=SHOW, venue_name="V", venue_code="PRHN",
        show_date_label="14 Dec 2026", seats=seats,
        summary=SeatSummary.from_seats(seats),
        rows=(row_a, LayoutRow("", ()), row_b),
    )
    without_spacer = render_seat_layout_png(
        listing=LISTING, show=SHOW, venue_name="V", venue_code="PRHN",
        show_date_label="14 Dec 2026", seats=seats,
        summary=SeatSummary.from_seats(seats),
        rows=(row_a, row_b),
    )
    h_spacer = Image.open(io.BytesIO(with_spacer)).height
    h_plain = Image.open(io.BytesIO(without_spacer)).height
    assert h_spacer > h_plain  # spacer row adds a pitch of vertical space
    # Slot grid: last seat at slot 5 -> wider than 3 contiguous seats
    contiguous = render_seat_layout_png(
        listing=LISTING, show=SHOW, venue_name="V", venue_code="PRHN",
        show_date_label="14 Dec 2026", seats=seats,
        summary=SeatSummary.from_seats(seats),
        rows=(
            LayoutRow(
                "A",
                tuple(seat("A", i + 1, position=i) for i in range(10)),
            ),
            row_b,
        ),
    )
    assert Image.open(io.BytesIO(with_spacer)).width > Image.open(
        io.BytesIO(contiguous)
    ).width


def test_multiple_categories_and_rows() -> None:
    seats = (
        seat("A", 1, category="GOLD"),
        seat("A", 2, category="GOLD"),
        seat("B", 1, category="SILVER"),
    )
    img = Image.open(io.BytesIO(render(seats)))
    assert img.width > 0 and img.height > 0
