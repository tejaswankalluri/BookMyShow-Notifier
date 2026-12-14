from datetime import date, timedelta
from pathlib import Path

import pytest

from bms_notifier.db.repository import RequestRepository
from bms_notifier.services.bms_client import MovieListing, ShowInfo, VenueSchedule
from bms_notifier.services.notify import daily_cleanup, remainder_job
from bms_notifier.services.seat_decoder import SeatSummary

TODAY = date(2026, 12, 13)


class FakeBms:
    city_slug = "hyderabad"

    def __init__(self, available: set[str]) -> None:
        self.available = available

    async def fetch_schedule(self, venue_code: str, show_date: date) -> VenueSchedule | None:
        movies = tuple(
            MovieListing(
                event_code=code,
                title=f"Movie {code}",
                language="Telugu",
                dimension="2D",
                show_times=("11:00 AM", "02:00 PM"),
                shows=(
                    ShowInfo(time="11:00 AM", session_id="s1", screen="SCREEN 2"),
                    ShowInfo(time="02:00 PM", session_id="s2", screen="SCREEN 1"),
                ),
            )
            for code in sorted(self.available)
        )
        return VenueSchedule(venue_name="Prasads Multiplex: Hyderabad", movies=movies)

    async def fetch_seat_summaries(self, listing, venue_code: str):
        summary = SeatSummary(total=10, available=3, by_category={"GOLD": 3})
        return {show.session_id: summary for show in listing.shows}


@pytest.fixture
async def repo(tmp_path: Path) -> RequestRepository:
    r = RequestRepository(tmp_path / "test.db")
    await r.init()
    return r


async def test_remainder_notifies_and_deletes_match(repo: RequestRepository) -> None:
    await repo.create(42, "ET_MATCH", "PRHN", TODAY)
    await repo.create(42, "ET_LATER", "PRHN", TODAY)
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 1
    assert sent == [(
        42,
        "🎬 Movie ET_MATCH (ET_MATCH) — Telugu · 2D tickets are open!\n"
        "Prasads Multiplex: Hyderabad (PRHN) on 13 Dec 2026\n"
        "Showtimes:\n"
        "11:00 AM (SCREEN 2): 3 seats available\n"
        "🎟 https://in.bookmyshow.com/movies/hyderabad/seat-layout/ET_MATCH/PRHN/s1/20261213\n"
        "02:00 PM (SCREEN 1): 3 seats available\n"
        "🎟 https://in.bookmyshow.com/movies/hyderabad/seat-layout/ET_MATCH/PRHN/s2/20261213",
    )]
    remaining = await repo.list_all()
    assert [r.movie_code for r in remaining] == ["ET_LATER"]


class FakeSeatBms(FakeBms):
    async def fetch_seat_layout(self, session_id: str, venue_code: str):
        from bms_notifier.services.seat_decoder import Seat, SeatState

        return (
            Seat(row="K", number="1", state=SeatState.AVAILABLE, category="GOLD"),
            Seat(row="K", number="2", state=SeatState.AVAILABLE, category="GOLD"),
            Seat(row="K", number="3", state=SeatState.NOT_AVAILABLE, category="GOLD"),
        )


async def test_seat_preferences_met_notifies(repo: RequestRepository) -> None:
    await repo.create(42, "ET_MATCH", "PRHN", TODAY, min_adjacent_seats=2, seat_category="GOLD")
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeSeatBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 1
    assert "best adjacent: 2 in row K" in sent[0][1]
    assert await repo.list_all() == []


async def test_seat_preferences_unmet_keeps_watching(repo: RequestRepository) -> None:
    await repo.create(42, "ET_MATCH", "PRHN", TODAY, min_adjacent_seats=3, seat_category="GOLD")
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeSeatBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 0
    assert sent == []
    assert len(await repo.list_all()) == 1  # still watching


async def test_remainder_no_rows(repo: RequestRepository) -> None:
    async def send(chat_id: int, text: str) -> None:
        raise AssertionError("must not send")

    assert await remainder_job(repo, FakeBms(set()), send) == 0  # type: ignore[arg-type]


class FakeScreenBms(FakeBms):
    async def fetch_schedule(self, venue_code: str, show_date: date):
        from bms_notifier.services.bms_client import MovieListing, ShowInfo, VenueSchedule

        listing = MovieListing(
            event_code="ET_MATCH",
            title="Movie ET_MATCH",
            language="Telugu",
            dimension="2D",
            shows=(
                ShowInfo(
                    time="11:00 AM", session_id="s1", screen="SCREEN 6",
                    attributes="PCX Screen",
                ),
                ShowInfo(time="02:00 PM", session_id="s2", screen="SCREEN 2", attributes=""),
            ),
        )
        return VenueSchedule(venue_name="Prasads Multiplex: Hyderabad", movies=(listing,))


async def test_screen_preference_filters_shows(repo: RequestRepository) -> None:
    await repo.create(42, "ET_MATCH", "PRHN", TODAY, screen_preference="PCX")
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeScreenBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 1
    assert "11:00 AM" in sent[0][1]
    assert "02:00 PM" not in sent[0][1]  # non-PCX show excluded
    assert "/s1/" in sent[0][1] and "/s2/" not in sent[0][1]


async def test_screen_preference_no_match_keeps_watching(repo: RequestRepository) -> None:
    await repo.create(42, "ET_MATCH", "PRHN", TODAY, screen_preference="IMAX")
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeScreenBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 0
    assert sent == []
    assert len(await repo.list_all()) == 1


async def test_time_preference_filters_shows(repo: RequestRepository) -> None:
    await repo.create(42, "ET_MATCH", "PRHN", TODAY, time_preference="11:00")
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 1
    assert "11:00 AM" in sent[0][1]
    assert "02:00 PM" not in sent[0][1]
    assert "/s1/" in sent[0][1] and "/s2/" not in sent[0][1]


class FakeWatchBms(FakeBms):
    """Watch-aware fake: schedules + layouts for the opening-alert path."""

    async def fetch_seat_layout(self, session_id: str, venue_code: str):
        from bms_notifier.services.seat_decoder import Seat, SeatState

        return (
            Seat(row="K", number="1", state=SeatState.AVAILABLE, category="GOLD"),
            Seat(row="K", number="2", state=SeatState.NOT_AVAILABLE, category="GOLD"),
        )


async def test_watch_unblock_opening_alert_keeps_enrollment_and_seeds(
    repo: RequestRepository,
) -> None:
    row_id = await repo.create(42, "ET_MATCH", "PRHN", TODAY, watch_unblock=True)
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeWatchBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 1
    assert "tickets are open!" in sent[0][1]
    rows = await repo.list_all()
    assert len(rows) == 1  # enrollment survives for unblock watching
    assert rows[0].opening_alerted is True
    # Baseline snapshots seeded for both shows
    assert await repo.get_seat_snapshot("s1") is not None
    assert await repo.get_seat_snapshot("s2") is not None

    # Second remainder tick: opening alert must not repeat
    notified2 = await remainder_job(repo, FakeWatchBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified2 == 0
    assert len(sent) == 1
    assert (await repo.list_all())[0].id == row_id


async def test_track_fuzzy_match_pins_code_and_alerts(repo: RequestRepository) -> None:
    await repo.create(
        42, "", "PRHN", TODAY, watch_unblock=True, movie_query="avengers doomsday"
    )
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    class TrackBms(FakeBms):
        async def fetch_schedule(self, venue_code: str, show_date: date):
            from bms_notifier.services.bms_client import MovieListing, VenueSchedule

            listing = MovieListing(
                event_code="ET00526336",
                title="Avengers: Doomsday",
                language="English",
                dimension="DOLBY CINEMA 3D",
                shows=(
                    ShowInfo(time="11:00 AM", session_id="s1", screen="SCREEN 1"),
                ),
            )
            return VenueSchedule(venue_name="ALLU Cinemas: Kokapet", movies=(listing,))

        async def fetch_seat_layout(self, session_id: str, venue_code: str):
            from bms_notifier.services.seat_decoder import Seat, SeatState

            return (Seat(row="K", number="1", state=SeatState.AVAILABLE, category="GOLD"),)

    notified = await remainder_job(repo, TrackBms(set()), send)  # type: ignore[arg-type]
    assert notified == 1
    assert "Avengers: Doomsday (ET00526336)" in sent[0][1]
    rows = await repo.list_all()
    assert len(rows) == 1  # watch:unblock keeps it alive
    assert rows[0].movie_code == "ET00526336"  # pinned on match
    assert rows[0].movie_query == "avengers doomsday"
    assert rows[0].opening_alerted is True


async def test_track_no_match_keeps_watching(repo: RequestRepository) -> None:
    await repo.create(42, "", "PRHN", TODAY, watch_unblock=True, movie_query="nonexistent film")
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    notified = await remainder_job(repo, FakeWatchBms({"ET_MATCH"}), send)  # type: ignore[arg-type]
    assert notified == 0
    assert sent == []
    rows = await repo.list_all()
    assert len(rows) == 1 and rows[0].movie_code == ""


async def test_daily_cleanup_removes_expired_only(repo: RequestRepository) -> None:
    await repo.create(1, "ET_OLD", "PRHN", TODAY - timedelta(days=2))
    await repo.create(1, "ET_TODAY", "PRHN", TODAY)
    deleted = await daily_cleanup(repo, today=TODAY)
    assert deleted == 1
    assert [r.movie_code for r in await repo.list_all()] == ["ET_TODAY"]
