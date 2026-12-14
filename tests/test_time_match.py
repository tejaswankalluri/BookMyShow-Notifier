from bms_notifier.services.bms_client import ShowInfo
from bms_notifier.services.time_match import (
    filter_shows_by_time,
    normalize_time,
    show_matches_time,
)

S1 = ShowInfo(time="12:55 PM", session_id="8030", screen="SCREEN 1")
S2 = ShowInfo(time="11:10 PM", session_id="8033", screen="SCREEN 1")


def test_normalize() -> None:
    assert normalize_time("12:55 PM") == "12:55"
    assert normalize_time("12:55") == "12:55"
    assert normalize_time("2:00PM") == "14:00"
    assert normalize_time("02:00 PM") == "14:00"
    assert normalize_time("11:10 PM") == "23:10"
    assert normalize_time("12:00 AM") == "00:00"
    assert normalize_time("12:00 PM") == "12:00"


def test_match_and_filter() -> None:
    assert show_matches_time(S1, "12:55")
    assert show_matches_time(S1, "12:55PM")
    assert not show_matches_time(S1, "23:10")
    assert show_matches_time(S2, "23:10")
    assert filter_shows_by_time((S1, S2), "12:55") == (S1,)
    assert filter_shows_by_time((S1, S2), "") == (S1, S2)
    assert filter_shows_by_time((S1, S2), "09:30") == ()
