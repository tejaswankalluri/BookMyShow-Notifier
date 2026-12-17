from datetime import date, timedelta

from bms_notifier.telegram.handlers import EnrollSpec, parse_enroll

TODAY = date(2026, 12, 13)


def fmt(d: date) -> str:
    return d.strftime("%d-%m-%Y")


def err(text: str, today: date = TODAY) -> str:
    result = parse_enroll(text, today)
    assert isinstance(result, str), f"expected error, got {result!r}"
    return result


def test_valid() -> None:
    result = parse_enroll(f"/enroll ET00310790 PVKC {fmt(TODAY + timedelta(days=2))}", TODAY)
    assert result == EnrollSpec("ET00310790", "PVKC", TODAY + timedelta(days=2))


def test_today_and_day14_allowed() -> None:
    assert isinstance(parse_enroll(f"/enroll ET1 PVKC {fmt(TODAY)}", TODAY), EnrollSpec)
    assert isinstance(
        parse_enroll(f"/enroll ET1 PVKC {fmt(TODAY + timedelta(days=14))}", TODAY), EnrollSpec
    )


def test_wrong_arg_count() -> None:
    assert err("/enroll ET1 PVKC").startswith("Invalid Input")
    assert err("/enroll ET1 PVKC 13-12-2026 extra").startswith("Invalid option")


def test_seat_preferences() -> None:
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 seats:2 cat:gold", TODAY)
    assert result == EnrollSpec("ET1", "PRHN", date(2026, 12, 14), 2, "GOLD")
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 cat:SILVER", TODAY)
    assert isinstance(result, EnrollSpec)
    assert result.seat_category == "SILVER" and result.min_adjacent_seats == 0


def test_watch_unblock_option() -> None:
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 watch:unblock", TODAY)
    assert isinstance(result, EnrollSpec)
    assert result.watch_unblock is True
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 seats:2 watch:unblock", TODAY)
    assert isinstance(result, EnrollSpec)
    assert result.watch_unblock is True and result.min_adjacent_seats == 2


def test_screen_option() -> None:
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 screen:PCX", TODAY)
    assert isinstance(result, EnrollSpec)
    assert result.screen_preference == "PCX"
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 screen:hdr-barco seats:2", TODAY)
    assert isinstance(result, EnrollSpec)
    assert result.screen_preference == "hdr-barco" and result.min_adjacent_seats == 2


def test_time_option() -> None:
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 time:12:55", TODAY)
    assert isinstance(result, EnrollSpec)
    assert result.time_preference == "12:55"
    result = parse_enroll("/enroll ET1 PRHN 14-12-2026 screen:PCX time:2:00PM", TODAY)
    assert isinstance(result, EnrollSpec)
    assert result.time_preference == "2:00PM" and result.screen_preference == "PCX"


def test_bad_time_option() -> None:
    assert err("/enroll ET1 PRHN 14-12-2026 time:").startswith("Invalid time")


def test_bad_screen_option() -> None:
    assert err("/enroll ET1 PRHN 14-12-2026 screen:").startswith("Invalid screen")


def test_bad_watch_option() -> None:
    assert err("/enroll ET1 PRHN 14-12-2026 watch:foo").startswith("Invalid watch")


def test_bad_seat_preferences() -> None:
    assert err("/enroll ET1 PRHN 14-12-2026 seats:0").startswith("Invalid seats")
    assert err("/enroll ET1 PRHN 14-12-2026 seats:x").startswith("Invalid seats")
    assert err("/enroll ET1 PRHN 14-12-2026 cat:").startswith("Invalid cat")
    assert err("/enroll ET1 PRHN 14-12-2026 foo:1").startswith("Invalid option")


def test_bad_movie_code() -> None:
    assert err("/enroll XX123 PVKC 14-12-2026").startswith("Invalid Movie code")


def test_bad_venue_code() -> None:
    assert err("/enroll ET123 PVK 14-12-2026").startswith("Invalid Venue code")


def test_bad_date_format() -> None:
    assert err("/enroll ET123 PVKC 2026-12-14").startswith("Invalid date")
    assert err("/enroll ET123 PVKC 32-13-2026").startswith("Invalid date")


def test_past_and_far_future_rejected() -> None:
    past = fmt(TODAY - timedelta(days=1))
    far = fmt(TODAY + timedelta(days=15))
    assert err(f"/enroll ET123 PVKC {past}").startswith("Invalid date")
    assert err(f"/enroll ET123 PVKC {far}").startswith("Invalid date")
