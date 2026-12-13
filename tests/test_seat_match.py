from bms_notifier.services.bms_client import ShowInfo
from bms_notifier.services.seat_decoder import Seat, SeatState
from bms_notifier.services.seat_match import evaluate_show, max_adjacent_run, preference_met

SHOW = ShowInfo(time="11:00 AM", session_id="s1", screen="SCREEN 2")


def seat(
    row: str, number: str, state: SeatState, category: str = "GOLD", position: int = -1
) -> Seat:
    return Seat(row=row, number=number, state=state, category=category, position=position)


A, N, U = SeatState.AVAILABLE, SeatState.NOT_AVAILABLE, SeatState.UNKNOWN


def test_adjacent_run_breaks_on_booked_and_gaps() -> None:
    seats = (
        seat("K", "1", A), seat("K", "2", A), seat("K", "3", N),
        seat("K", "4", A),
        seat("L", "5", A), seat("L", "6", A), seat("L", "7", A), seat("L", "9", A),
    )
    run, row = max_adjacent_run(seats)
    assert (run, row) == (3, "L")  # 5,6,7 consecutive; 9 breaks (gap)


def test_run_never_crosses_aisle_by_position() -> None:
    # Numbers 1-4 consecutive, but a gangway slot (pos 3) splits them 2+2.
    seats = (
        seat("K", "1", A, position=1),
        seat("K", "2", A, position=2),
        seat("K", "3", A, position=4),
        seat("K", "4", A, position=5),
    )
    assert max_adjacent_run(seats) == (2, "K")


def test_category_filter() -> None:
    seats = (
        seat("A", "1", A, "GOLD"), seat("A", "2", A, "GOLD"),
        seat("A", "3", A, "SILVER"), seat("A", "4", A, "SILVER"),
        seat("A", "5", A, "SILVER"),
    )
    assert max_adjacent_run(seats) == (5, "A")
    assert max_adjacent_run(seats, "SILVER") == (3, "A")
    assert max_adjacent_run(seats, "PLATINUM") == (0, "")


def test_evaluate_and_preference() -> None:
    seats = (
        seat("K", "1", A), seat("K", "2", A), seat("K", "3", N),
        seat("K", "4", U),
    )
    match = evaluate_show(seats, SHOW, category="GOLD", min_adjacent=2)
    assert match.available == 2
    assert match.total == 4
    assert match.best_run == 2 and match.best_row == "K"
    assert preference_met(match, min_adjacent=2)
    assert not preference_met(match, min_adjacent=3)
    # Evaluated for SILVER (no such seats): nothing available, not met
    silver = evaluate_show(seats, SHOW, category="SILVER")
    assert silver.available == 0
    assert not preference_met(silver)
