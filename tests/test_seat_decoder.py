import base64

import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from bms_notifier.services.seat_decoder import (
    SEAT_LAYOUT_ENCRYPTION_KEY,
    SeatLayoutDecodeError,
    SeatState,
    SeatSummary,
    decode_seats,
    decrypt_seat_layout,
    parse_decrypted_seats,
    parse_layout,
)


def encrypt(plaintext: str) -> str:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext.encode()) + padder.finalize()
    encryptor = Cipher(
        algorithms.AES(SEAT_LAYOUT_ENCRYPTION_KEY), modes.CBC(bytes(16))
    ).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode()


def test_rejects_corruptions() -> None:
    for bad in ["", "not-valid-base64", base64.b64encode(b"short").decode(),
                base64.b64encode(bytes(16)).decode()]:
        with pytest.raises(SeatLayoutDecodeError):
            decrypt_seat_layout(bad)
    for bad_plain in ["changed upstream format", "GOLD:A:1||", "GOLD:A:1||1:J:A0+0|"]:
        with pytest.raises(SeatLayoutDecodeError):
            parse_decrypted_seats(bad_plain)


def test_parses_available_booked_unknown_and_gangway() -> None:
    plaintext = (
        "GOLD:A:0000000003:1:N:0||"
        "1:N:A1011+47:A2012+46:A3013+45:A0+0|"
        "2:M:A2011+2:A1012+1|"
    )
    seats = parse_decrypted_seats(plaintext)
    by_label = {s.label: s for s in seats}
    assert len(seats) == 5
    assert by_label["N47"].state is SeatState.AVAILABLE
    assert by_label["N46"].state is SeatState.NOT_AVAILABLE
    assert by_label["N45"].state is SeatState.UNKNOWN
    assert by_label["N47"].category == "GOLD"


def test_decode_roundtrip_and_summary() -> None:
    plaintext = "GOLD:A:0000000003:1:N:0||1:N:A1011+47:A2012+46|"
    encoded = encrypt(plaintext)
    assert decrypt_seat_layout(encoded) == plaintext
    seats = decode_seats(encoded)
    assert [s.label for s in seats] == ["N46", "N47"]
    summary = SeatSummary.from_seats(seats)
    assert summary.total == 2
    assert summary.available == 1
    assert summary.by_category == {"GOLD": 1}


def test_spacer_gangway_row_is_skipped() -> None:
    # Real layouts contain pseudo-rows like "0::A000:A0+0" (empty row label).
    plaintext = "EXECUTIVE:A:0000000002||1:A:A1011+47|0::A000:A0+0|2:B:A2012+46|"
    seats = parse_decrypted_seats(plaintext)
    assert [s.label for s in seats] == ["A47", "B46"]


def test_layout_preserves_slots_and_spacer_rows() -> None:
    # Slot 0 = gangway, slots 1-2 seats, slots 3-4 gangway (aisle), slot 5 seat.
    # Then a spacer pseudo-row, then row B.
    plaintext = (
        "EXECUTIVE:A:0002||"
        "1:A:A000:A1011+1:A1012+2:A0+0:A0+0:A1015+3|"
        "0::A000:A0+0|"
        "2:B:A1011+1|"
    )
    rows = parse_layout(plaintext)
    assert [r.label for r in rows] == ["A", "", "B"]
    seats_a = rows[0].seats
    assert [(s.number, s.position) for s in seats_a] == [("1", 1), ("2", 2), ("3", 5)]
    assert rows[1].seats == ()
    # Flattened view drops the spacer but keeps positions
    flat = parse_decrypted_seats(plaintext)
    assert [s.position for s in flat if s.row == "A"] == [1, 2, 5]


def test_unidentified_row_with_real_seats_still_fails() -> None:
    plaintext = "EXECUTIVE:A:0000000002||0::A1011+47|"
    with pytest.raises(SeatLayoutDecodeError):
        parse_decrypted_seats(plaintext)


def test_repeated_labels_stay_distinct_across_areas() -> None:
    plaintext = (
        "UPPER BALCONY:A:0000000003|LOWER BALCONY:B:0000000002||"
        "11:A:A2010+10|1:A:B1010+10|"
    )
    seats = parse_decrypted_seats(plaintext)
    assert len(seats) == 2
    assert {s.category for s in seats} == {"UPPER BALCONY", "LOWER BALCONY"}
