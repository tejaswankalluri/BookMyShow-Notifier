"""GETSEATLAYOUT seat decoder — ported from bms-notifier's bms_decoder.py.

The seat service (`POST services-in.bookmyshow.com/doTrans.aspx`,
strCommand=GETSEATLAYOUT) returns `strData`: base64 AES-CBC ciphertext
(zero IV, key published in BookMyShow's public web client). The plaintext is
`areas||rows`, where each seat token is `<area><status><internal>+<number>`.
Status: 0 = absent/gangway (skipped), 1 = available, 2 = not available,
anything else = unknown (never counted as available).
"""
from __future__ import annotations

import base64
import binascii
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

SEAT_LAYOUT_ENCRYPTION_KEY = b"kYp3s6v9y$B&E)H+MbQeThWmZq4t7w!z"
_ZERO_IV = bytes(16)


class SeatLayoutDecodeError(ValueError):
    pass


class SeatState(StrEnum):
    AVAILABLE = "available"
    NOT_AVAILABLE = "not_available"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Seat:
    row: str
    number: str
    state: SeatState
    category: str = ""
    segment: str = ""
    row_id: str = ""

    @property
    def label(self) -> str:
        number = self.number.strip().upper()
        numeric = "".join(c for c in number if c.isdigit())
        suffix = number[len(numeric):]
        if numeric and numeric + suffix == number:
            number = f"{int(numeric)}{suffix}"
        return f"{self.row.strip().upper()}{number}"


@dataclass(frozen=True)
class SeatSummary:
    total: int
    available: int
    by_category: dict[str, int]  # available seats per category

    @classmethod
    def from_seats(cls, seats: tuple[Seat, ...]) -> SeatSummary:
        by_category = dict(
            Counter(
                s.category or "General"
                for s in seats
                if s.state is SeatState.AVAILABLE
            )
        )
        return cls(
            total=len(seats),
            available=sum(s.state is SeatState.AVAILABLE for s in seats),
            by_category=by_category,
        )


def decrypt_seat_layout(encoded: str) -> str:
    if not encoded:
        raise SeatLayoutDecodeError("seat-layout response did not contain strData")
    try:
        ciphertext = base64.b64decode(encoded, validate=True)
        if not ciphertext or len(ciphertext) % 16:
            raise SeatLayoutDecodeError("seat-layout ciphertext has an invalid length")
        decryptor = Cipher(
            algorithms.AES(SEAT_LAYOUT_ENCRYPTION_KEY), modes.CBC(_ZERO_IV)
        ).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plaintext = unpadder.update(padded) + unpadder.finalize()
        return plaintext.decode("utf-8")
    except SeatLayoutDecodeError:
        raise
    except (ValueError, UnicodeDecodeError, binascii.Error, InvalidTag) as exc:
        raise SeatLayoutDecodeError("seat-layout decryption failed") from exc


def parse_decrypted_seats(plaintext: str) -> tuple[Seat, ...]:
    """Parse the compact GETSEATLAYOUT plaintext conservatively."""
    if "||" not in plaintext:
        raise SeatLayoutDecodeError("seat-layout plaintext is missing its section delimiter")
    area_text, row_text = plaintext.split("||", 1)
    areas = _parse_areas(area_text)
    # Dedupe on physical identity (area, row_id, internal number); visible
    # labels repeat across areas and must stay distinct.
    seats: dict[tuple[str, str, str], Seat] = {}
    for raw_row in row_text.split("|"):
        if not raw_row:
            continue
        parts = raw_row.split(":")
        if len(parts) < 3:
            raise SeatLayoutDecodeError("seat-layout contains a truncated row")
        row_id, row = parts[0].strip(), parts[1].strip().upper()
        if not row or not row_id:
            # Spacer/gangway pseudo-rows (e.g. "0::A000:A0+0") have an empty
            # row label and only status-0 tokens; skip those. A row with real
            # seats but no label is a format change worth failing on.
            if all(_is_gangway_token(t) for t in parts[2:]):
                continue
            raise SeatLayoutDecodeError("seat-layout contains an unidentified row")
        for raw_seat in parts[2:]:
            if not raw_seat:
                continue
            seat = _parse_seat_token(raw_seat, row_id=row_id, row=row, areas=areas)
            if seat is None:
                continue
            key = (seat.segment, row_id, seat_internal_number(raw_seat))
            existing = seats.get(key)
            if existing is None or _state_rank(seat.state) > _state_rank(existing.state):
                seats[key] = seat
    if not seats:
        raise SeatLayoutDecodeError("seat-layout plaintext did not contain any seats")
    return tuple(sorted(seats.values(), key=_seat_sort_key))


def _is_gangway_token(raw_seat: str) -> bool:
    encoded = raw_seat.split("+")[0]
    return len(encoded) >= 2 and encoded[1] in "0123456789" and int(encoded[1]) == 0


def seat_internal_number(raw_seat: str) -> str:
    encoded = raw_seat.split("+")[0]
    return encoded[2:]


def decode_seats(encoded: str) -> tuple[Seat, ...]:
    return parse_decrypted_seats(decrypt_seat_layout(encoded))


def _parse_areas(value: str) -> dict[str, tuple[str, str]]:
    areas: dict[str, tuple[str, str]] = {}
    for raw_area in value.split("|"):
        parts = raw_area.split(":")
        if len(parts) < 3:
            continue
        description, area_id, area_code = parts[:3]
        if area_id:
            areas[area_id] = (description.strip(), area_code.strip())
    return areas


def _parse_seat_token(
    value: str,
    *,
    row_id: str,
    row: str,
    areas: dict[str, tuple[str, str]],
) -> Seat | None:
    parts = value.split("+")
    encoded = parts[0]
    if len(encoded) < 2 or encoded[1] not in "0123456789":
        raise SeatLayoutDecodeError("seat-layout contains a malformed seat")
    area_id = encoded[0]
    status_code = int(encoded[1])
    if status_code == 0:
        return None  # gangway / absent
    internal_number = encoded[2:]
    cinema_number = parts[1].strip() if len(parts) > 1 else ""
    visible_number = (
        cinema_number if cinema_number and cinema_number not in {"0", "00"} else internal_number
    )
    if not visible_number:
        raise SeatLayoutDecodeError("seat-layout contains an unidentified seat")
    state = {
        1: SeatState.AVAILABLE,
        2: SeatState.NOT_AVAILABLE,
    }.get(status_code, SeatState.UNKNOWN)
    category, _area_code = areas.get(area_id, ("", ""))
    return Seat(
        row=row,
        number=visible_number,
        state=state,
        category=category,
        segment=area_id,
        row_id=row_id,
    )


def _state_rank(state: SeatState) -> int:
    return {
        SeatState.AVAILABLE: 0,
        SeatState.UNKNOWN: 1,
        SeatState.NOT_AVAILABLE: 2,
    }[state]


def _seat_sort_key(seat: Seat) -> tuple[str, int, str, str, str]:
    try:
        return seat.row, int(seat.number), seat.number, seat.segment, seat.row_id
    except ValueError:
        return seat.row, 10**9, seat.number, seat.segment, seat.row_id
