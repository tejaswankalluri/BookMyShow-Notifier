"""PNG seat-layout rendering for /seats <...> <time>.

Drawn with Pillow at 2x scale: a screen bar, one labelled section per seat
category, rows of rounded seat rectangles (green = available, grey = booked,
amber = unknown). Seats are placed on the layout's fixed slot grid (the
decoder's token positions, gangway slots left empty), so aisles and row
alignment match BookMyShow's own rendering; spacer rows become blank gaps.
Sent as a Telegram photo; the text seat map remains the fallback if
rendering fails.
"""
from __future__ import annotations

import io
from collections import OrderedDict

from PIL import Image, ImageDraw, ImageFont

from .bms_client import MovieListing, ShowInfo
from .seat_decoder import LayoutRow, Seat, SeatState, SeatSummary

_BG = (255, 255, 255)
_FG = (17, 24, 39)
_SCREEN = (156, 163, 175)
_BANNER = (229, 231, 235)
_COLORS = {
    SeatState.AVAILABLE: (34, 197, 94),
    SeatState.NOT_AVAILABLE: (107, 114, 128),
    SeatState.UNKNOWN: (245, 158, 11),
}

# Rendered at 2x the on-screen design size (60px seats); Telegram downscales
# photos to ~1280px, and the supersampled render downscales cleanly.
_SEAT = 60
_GAP = 16
_PITCH = _SEAT + _GAP
_PADDING = 48
_LABEL_W = 96
_SCREEN_H = 128
_CATEGORY_H = 72
_SECTION_GAP = 36


def _font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except Exception:  # noqa: BLE001 - very old Pillow fallback
        return ImageFont.load_default()  # type: ignore[return-value]


def _num(seat: Seat) -> int | None:
    digits = "".join(c for c in seat.number if c.isdigit())
    return int(digits) if digits else None


def _row_slots(row_seats: list[Seat]) -> list[tuple[int, Seat]]:
    """(slot_index, seat) on the layout's fixed grid.

    Decoder positions (token index) are authoritative when present — gangway
    tokens occupy slots but produce no Seat, so aisles stay empty columns.
    Fallback for position-less seats: numeric seat-number offsets.
    """
    if row_seats and all(s.position >= 0 for s in row_seats):
        return sorted(((s.position, s) for s in row_seats), key=lambda p: p[0])
    numbered = [(_num(s), s) for s in row_seats]
    if all(n is not None for n, _ in numbered) and numbered:
        base = min(n for n, _ in numbered if n is not None)
        return sorted(
            ((n - base, s) for n, s in numbered if n is not None),
            key=lambda p: p[0],
        )
    return list(enumerate(row_seats))


def _sections_from_rows(
    rows: tuple[LayoutRow, ...],
) -> list[tuple[str, list[tuple[str, list[tuple[int, Seat]]]]]]:
    """(category, [(label, slots)]) preserving stream order and spacer rows."""
    sections: list[tuple[str, list[tuple[str, list[tuple[int, Seat]]]]]] = []
    current: list[tuple[str, list[tuple[int, Seat]]]] | None = None
    for layout_row in rows:
        if not layout_row.label and not layout_row.seats:
            if current is None:
                current = []
                sections.append(("General", current))
            current.append(("", []))  # spacer: blank pitch-high gap
            continue
        category = (
            layout_row.seats[0].category if layout_row.seats else "General"
        ) or "General"
        if current is None or sections[-1][0] != category:
            current = []
            sections.append((category, current))
        current.append((layout_row.label, _row_slots(list(layout_row.seats))))
    return sections


def _sections_from_seats(
    seats: tuple[Seat, ...],
) -> list[tuple[str, list[tuple[str, list[tuple[int, Seat]]]]]]:
    by_category: OrderedDict[str, OrderedDict[str, list[Seat]]] = OrderedDict()
    for seat in seats:
        by_category.setdefault(seat.category or "General", {}).setdefault(
            seat.row, []
        ).append(seat)
    return [
        (category, [(row, _row_slots(row_seats)) for row, row_seats in rows.items()])
        for category, rows in by_category.items()
    ]


def render_seat_layout_png(
    *,
    listing: MovieListing,
    show: ShowInfo,
    venue_name: str,
    venue_code: str,
    show_date_label: str,
    seats: tuple[Seat, ...],
    summary: SeatSummary,
    rows: tuple[LayoutRow, ...] | None = None,
) -> bytes:
    """Render the layout to PNG bytes (fixed slot grid when rows are given)."""
    laid_out = _sections_from_rows(rows) if rows is not None else _sections_from_seats(seats)
    max_slots = 1
    total_rows = 0
    for _category, laid_rows in laid_out:
        for _row, slots in laid_rows:
            max_slots = max(max_slots, (max(i for i, _ in slots) + 1) if slots else 1)
            total_rows += 1

    width = _PADDING * 2 + _LABEL_W + max_slots * _PITCH - _GAP
    height = (
        _PADDING
        + _SCREEN_H
        + 56
        + len(laid_out) * (_CATEGORY_H + _SECTION_GAP)
        + total_rows * _PITCH
        + _PADDING
    )

    image = Image.new("RGB", (max(width, 640), max(height, 480)), _BG)
    draw = ImageDraw.Draw(image)
    title_font = _font(48)
    label_font = _font(38)
    seat_font = _font(24)

    # Screen bar (trapezoid) + label
    x0, x1 = _PADDING, image.width - _PADDING
    draw.polygon(
        [(x0 + 80, _PADDING), (x1 - 80, _PADDING),
         (x1, _PADDING + _SCREEN_H), (x0, _PADDING + _SCREEN_H)],
        fill=_SCREEN,
    )
    if show.screen and show.screen.upper().startswith("SCREEN"):
        screen_text = show.screen
    else:
        screen_text = "SCREEN" + (f" · {show.screen}" if show.screen else "")
    draw.text(((x0 + x1) / 2, _PADDING + _SCREEN_H / 2), screen_text,
              font=title_font, fill=(255, 255, 255), anchor="mm")

    y = _PADDING + _SCREEN_H + 56
    for category, rows in laid_out:
        draw.rounded_rectangle(
            [_PADDING, y, x1, y + _CATEGORY_H], radius=16, fill=_BANNER
        )
        cat_available = sum(
            1
            for _row, slots in rows
            for _i, s in slots
            if s.state is SeatState.AVAILABLE
        )
        draw.text(
            (_PADDING + 28, y + _CATEGORY_H / 2),
            f"{category}  ({cat_available} available)",
            font=label_font, fill=_FG, anchor="lm",
        )
        y += _CATEGORY_H + 20
        for row, slots in rows:
            if row:  # spacer rows render as a blank gap of one pitch
                draw.text(
                    (_PADDING + _LABEL_W - 20, y + _SEAT / 2),
                    row, font=label_font, fill=_FG, anchor="rm",
                )
            for slot, seat in slots:
                sx = _PADDING + _LABEL_W + slot * _PITCH
                draw.rounded_rectangle(
                    [sx, y, sx + _SEAT, y + _SEAT],
                    radius=16,
                    fill=_COLORS[seat.state],
                    outline=(31, 41, 55),
                    width=2,
                )
                num = seat.number.strip()
                if num:
                    draw.text(
                        (sx + _SEAT / 2, y + _SEAT / 2),
                        num, font=seat_font, fill=(255, 255, 255), anchor="mm",
                    )
            y += _PITCH
        y += _SECTION_GAP

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()
