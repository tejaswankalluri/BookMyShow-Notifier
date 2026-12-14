from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from bms_notifier.db.repository import RequestRepository
from bms_notifier.services.bms_client import MovieListing, ShowInfo, VenueSchedule
from bms_notifier.services.seat_decoder import Seat, SeatState
from bms_notifier.services.unblock_watch import (
    decode_snapshot,
    encode_snapshot,
    find_unblocked,
    seat_key,
    unblock_job,
)

TODAY = date(2026, 12, 13)
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
A, X, U = SeatState.AVAILABLE, SeatState.NOT_AVAILABLE, SeatState.UNKNOWN


def seat(
    row: str,
    number: int,
    state: SeatState,
    category: str = "GOLD",
    position: int = -1,
) -> Seat:
    return Seat(
        row=row, number=str(number), state=state, category=category, position=position
    )


class FakeBms:
    city_slug = "hyderabad"

    def __init__(self, layouts: dict[str, tuple[Seat, ...]], screen: str = "SCREEN 2") -> None:
        self.layouts = layouts
        self.screen = screen

    async def fetch_schedule(self, venue_code: str, show_date: date) -> VenueSchedule:
        listing = MovieListing(
            event_code="ET1",
            title="Movie ET1",
            language="Telugu",
            dimension="2D",
            shows=(ShowInfo(time="11:00 AM", session_id="s1", screen=self.screen),),
        )
        return VenueSchedule(venue_name="Prasads Multiplex: Hyderabad", movies=(listing,))

    async def fetch_seat_layout(self, session_id: str, venue_code: str):
        return self.layouts.get(session_id)


@pytest.fixture
async def repo(tmp_path: Path) -> RequestRepository:
    r = RequestRepository(tmp_path / "test.db")
    await r.init()
    return r


def test_snapshot_roundtrip() -> None:
    seats = (seat("K", 1, A), seat("K", 2, X), seat("K", 3, U))
    blob = encode_snapshot(seats)
    decoded = decode_snapshot(blob)
    assert decoded[seat_key(seats[0])] == "A"
    assert decoded[seat_key(seats[1])] == "X"
    assert decoded[seat_key(seats[2])] == "?"
    assert decode_snapshot(b"garbage") == {}


def test_find_unblocked_only_transitions() -> None:
    prev = encode_snapshot((seat("K", 1, X), seat("K", 2, A), seat("K", 3, U)))
    previous = decode_snapshot(prev)
    current = (
        seat("K", 1, A),   # X -> A : unblocked
        seat("K", 2, A),   # A -> A : was already available
        seat("K", 3, A),   # ? -> A : counts as release
        seat("K", 4, A),   # new seat, no previous state: ignore
        seat("K", 5, X),   # still blocked
    )
    freed = find_unblocked(previous, current)
    assert [s.label for s in freed] == ["K1", "K3"]


async def test_first_poll_baselines_without_alert(repo: RequestRepository) -> None:
    await repo.create(42, "ET1", "PRHN", TODAY, watch_unblock=True)
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    bms = FakeBms({"s1": (seat("K", 1, A), seat("K", 2, X))})
    assert await unblock_job(repo, bms, send) == 0  # type: ignore[arg-type]
    assert sent == []
    assert await repo.get_seat_snapshot("s1") is not None


async def test_unblock_transition_alerts_once(repo: RequestRepository) -> None:
    await repo.create(42, "ET1", "PRHN", TODAY, watch_unblock=True)
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    bms = FakeBms({"s1": (seat("K", 1, X), seat("K", 2, X))})
    assert await unblock_job(repo, bms, send) == 0  # type: ignore[arg-type]
    bms.layouts["s1"] = (seat("K", 1, A), seat("K", 2, X), seat("K", 3, X))
    assert await unblock_job(repo, bms, send) == 1  # type: ignore[arg-type]
    assert len(sent) == 1
    text = sent[0][1]
    assert "just unblocked" in text
    assert "K1" in text
    assert "seat-layout/ET1/PRHN/s1/" in text
    # Same layout again: no repeat alert
    assert await unblock_job(repo, bms, send) == 0  # type: ignore[arg-type]
    assert len(sent) == 1


async def test_cooldown_suppresses_repeat_release(repo: RequestRepository) -> None:
    request_id = await repo.create(42, "ET1", "PRHN", TODAY, watch_unblock=True)
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    bms = FakeBms({"s1": (seat("K", 1, X), seat("K", 2, X))})
    await unblock_job(repo, bms, send)  # type: ignore[arg-type]  (baseline)
    bms.layouts["s1"] = (seat("K", 1, A), seat("K", 2, X))
    assert await unblock_job(repo, bms, send, alert_cooldown_seconds=600) == 1  # type: ignore[arg-type]
    assert len(sent) == 1
    # Another seat frees immediately: within the 600s cooldown -> suppressed
    bms.layouts["s1"] = (seat("K", 1, A), seat("K", 2, A))
    assert await unblock_job(repo, bms, send, alert_cooldown_seconds=600) == 0  # type: ignore[arg-type]
    assert len(sent) == 1
    # Backdate the recorded alert beyond the cooldown -> next release alerts
    import aiosqlite

    async with aiosqlite.connect(repo._db_path) as db:
        await db.execute(
            "UPDATE unblock_alerts SET last_alerted_at = datetime('now', '-61 minutes')"
            " WHERE request_id=?",
            (request_id,),
        )
        await db.commit()
    bms.layouts["s1"] = (seat("K", 1, X), seat("K", 2, A))
    # K1 blocked again (snapshot advances), then frees -> alert fires
    assert await unblock_job(repo, bms, send, alert_cooldown_seconds=600) == 0  # type: ignore[arg-type]
    bms.layouts["s1"] = (seat("K", 1, A), seat("K", 2, A))
    assert await unblock_job(repo, bms, send, alert_cooldown_seconds=600) == 1  # type: ignore[arg-type]
    assert len(sent) == 2


async def test_screen_filtered_unblock(repo: RequestRepository) -> None:
    await repo.create(
        42, "ET1", "PRHN", TODAY, screen_preference="PCX", watch_unblock=True
    )
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    # Show is on SCREEN 2 (not PCX): baseline only, never alerts
    bms = FakeBms({"s1": (seat("K", 1, X),)}, screen="SCREEN 2")
    await unblock_job(repo, bms, send)  # type: ignore[arg-type]
    bms.layouts["s1"] = (seat("K", 1, A),)
    assert await unblock_job(repo, bms, send) == 0  # type: ignore[arg-type]
    assert sent == []


async def test_category_filtered_unblock(repo: RequestRepository) -> None:
    await repo.create(42, "ET1", "PRHN", TODAY, seat_category="SILVER", watch_unblock=True)
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    bms = FakeBms({"s1": (seat("K", 1, X, "GOLD"), seat("K", 2, X, "SILVER"))})
    await unblock_job(repo, bms, send)  # type: ignore[arg-type]
    bms.layouts["s1"] = (seat("K", 1, A, "GOLD"), seat("K", 2, A, "SILVER"))
    assert await unblock_job(repo, bms, send) == 1  # type: ignore[arg-type]
    assert "K2" in sent[0][1]
    assert "K1" not in sent[0][1].split("Seats:")[-1]
