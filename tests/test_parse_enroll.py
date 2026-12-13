from datetime import date, timedelta

from bms_notifier.telegram.handlers import parse_enroll

TODAY = date(2026, 12, 13)


def fmt(d: date) -> str:
    return d.strftime("%d-%m-%Y")


def err(text: str, today: date = TODAY) -> str:
    result = parse_enroll(text, today)
    assert isinstance(result, str), f"expected error, got {result!r}"
    return result


def test_valid() -> None:
    result = parse_enroll(f"/enroll ET00310790 PVKC {fmt(TODAY + timedelta(days=2))}", TODAY)
    assert result == ("ET00310790", "PVKC", TODAY + timedelta(days=2))


def test_today_and_day7_allowed() -> None:
    assert isinstance(parse_enroll(f"/enroll ET1 PVKC {fmt(TODAY)}", TODAY), tuple)
    assert isinstance(
        parse_enroll(f"/enroll ET1 PVKC {fmt(TODAY + timedelta(days=7))}", TODAY), tuple
    )


def test_wrong_arg_count() -> None:
    assert err("/enroll ET1 PVKC").startswith("Invalid Input")
    assert err("/enroll ET1 PVKC 13-12-2026 extra").startswith("Invalid Input")


def test_bad_movie_code() -> None:
    assert err("/enroll XX123 PVKC 14-12-2026").startswith("Invalid Movie code")


def test_bad_venue_code() -> None:
    assert err("/enroll ET123 PVK 14-12-2026").startswith("Invalid Venue code")


def test_bad_date_format() -> None:
    assert err("/enroll ET123 PVKC 2026-12-14").startswith("Invalid date")
    assert err("/enroll ET123 PVKC 32-13-2026").startswith("Invalid date")


def test_past_and_far_future_rejected() -> None:
    past = fmt(TODAY - timedelta(days=1))
    far = fmt(TODAY + timedelta(days=8))
    assert err(f"/enroll ET123 PVKC {past}").startswith("Invalid date")
    assert err(f"/enroll ET123 PVKC {far}").startswith("Invalid date")
