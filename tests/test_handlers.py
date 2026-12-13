"""Handler tests with fake Update/Context objects (no Telegram network)."""
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from bms_notifier.db.repository import RequestRepository
from bms_notifier.telegram.handlers import (
    delete_enrollment,
    enroll,
    seats,
    start,
    venue_list,
    waiting_list,
)
from bms_notifier.venues import VENUE_MESSAGES, VENUE_NAMES

TODAY = date(2026, 12, 13)


class FakeMessage:
    def __init__(self, text: str | None = None) -> None:
        self.text = text
        self.replies: list[str] = []

    async def reply_text(self, text: str) -> None:
        self.replies.append(text)


def make_update(text: str | None, chat_id: int = 7):
    message = FakeMessage(text)
    return SimpleNamespace(
        effective_message=message,
        effective_chat=SimpleNamespace(id=chat_id),
    ), message


class FakeBms:
    """Schedule lookup returning None (unknown) unless preset."""

    def __init__(self, schedule=None, summaries=None) -> None:
        self.schedule = schedule
        self.summaries = summaries or {}

    async def fetch_schedule(self, venue_code: str, show_date: date):
        return self.schedule

    async def fetch_seat_summaries(self, listing, venue_code: str):
        return self.summaries


def make_context(repo: RequestRepository, bms=None):
    return SimpleNamespace(
        application=SimpleNamespace(
            bot_data={
                "repo": repo,
                "today_provider": lambda: TODAY,
                "bms": bms or FakeBms(),
            }
        )
    )


@pytest.fixture
async def repo(tmp_path: Path) -> RequestRepository:
    r = RequestRepository(tmp_path / "test.db")
    await r.init()
    return r


async def test_start_lists_commands(repo: RequestRepository) -> None:
    update, message = make_update("/start")
    await start(update, make_context(repo))  # type: ignore[arg-type]
    assert "/enroll" in message.replies[0]
    assert "/wl" in message.replies[0]


async def test_enroll_valid_then_duplicate(repo: RequestRepository) -> None:
    ctx = make_context(repo)
    update, message = make_update("/enroll ET00310790 PVKC 15-12-2026")
    await enroll(update, ctx)  # type: ignore[arg-type]
    assert message.replies == ["Registerd movie"]

    update2, message2 = make_update("/enroll ET00310790 PVKC 15-12-2026")
    await enroll(update2, ctx)  # type: ignore[arg-type]
    assert message2.replies == ["Already Exist"]
    assert len(await repo.list_for_chat(7)) == 1


async def test_enroll_invalid_feedback(repo: RequestRepository) -> None:
    update, message = make_update("/enroll ET00310790 PVKC")
    await enroll(update, make_context(repo))  # type: ignore[arg-type]
    assert message.replies[0].startswith("Invalid Input")


async def test_waiting_list(repo: RequestRepository) -> None:
    id_pvkc = await repo.create(7, "ET00310790", "PVKC", date(2026, 12, 15))
    id_prhn = await repo.create(7, "ET00526528", "PRHN", date(2026, 12, 14))
    update, message = make_update("/wl")
    await waiting_list(update, make_context(repo))  # type: ignore[arg-type]
    text = message.replies[0]
    assert text.startswith("Your waiting list:")
    assert f"#{id_prhn} ET00526528 at Prasads: Hyderabad (PRHN) on 14 Dec 2026" in text
    assert f"#{id_pvkc} ET00310790 at PVKC on 15 Dec 2026" in text  # unknown venue: code only
    assert "/delete <id>" in text


async def test_waiting_list_empty(repo: RequestRepository) -> None:
    update, message = make_update("/wl")
    await waiting_list(update, make_context(repo))  # type: ignore[arg-type]
    assert message.replies == ["Your waiting list is empty."]


async def test_waiting_list_enriched_with_listing(repo: RequestRepository) -> None:
    from bms_notifier.services.bms_client import MovieListing, VenueSchedule

    schedule = VenueSchedule(
        venue_name="Prasads Multiplex: Hyderabad",
        movies=(
            MovieListing(
                event_code="ET00526528",
                title="Idupu Kayitham",
                language="Telugu",
                dimension="2D",
                show_times=("11:00 AM", "02:00 PM"),
            ),
        ),
    )
    row_id = await repo.create(7, "ET00526528", "PRHN", date(2026, 12, 14))
    update, message = make_update("/wl")
    await waiting_list(update, make_context(repo, FakeBms(schedule)))  # type: ignore[arg-type]
    text = message.replies[0]
    assert f"#{row_id} Idupu Kayitham (ET00526528) — Telugu · 2D" in text
    assert "Prasads Multiplex: Hyderabad (PRHN) on 14 Dec 2026" in text
    assert "Showtimes: 11:00 AM, 02:00 PM" in text


async def test_seats_command_shows_availability(repo: RequestRepository) -> None:
    from bms_notifier.services.bms_client import MovieListing, ShowInfo, VenueSchedule
    from bms_notifier.services.seat_decoder import SeatSummary

    schedule = VenueSchedule(
        venue_name="Prasads Multiplex: Hyderabad",
        movies=(
            MovieListing(
                event_code="ET00526528",
                title="Idupu Kayitham",
                language="Telugu",
                dimension="2D",
                shows=(
                    ShowInfo(time="11:00 AM", session_id="s1", screen="SCREEN 2"),
                    ShowInfo(time="02:00 PM", session_id="s2", screen="SCREEN 1"),
                ),
            ),
        ),
    )
    summaries = {
        "s1": SeatSummary(total=120, available=38, by_category={"GOLD": 20, "SILVER": 18}),
        "s2": None,
    }
    update, message = make_update("/seats ET00526528 PRHN 14-12-2026")
    await seats(update, make_context(repo, FakeBms(schedule, summaries)))  # type: ignore[arg-type]
    text = message.replies[0]
    assert "Idupu Kayitham (ET00526528) — Telugu · 2D" in text
    assert "Prasads Multiplex: Hyderabad (PRHN) on 14 Dec 2026" in text
    assert "11:00 AM (SCREEN 2): 38 seats available of 120 [GOLD: 20, SILVER: 18]" in text
    assert "02:00 PM (SCREEN 1): seat info unavailable" in text


async def test_seats_command_not_listed_and_invalid(repo: RequestRepository) -> None:
    update, message = make_update("/seats ET00526528 PRHN 14-12-2026")
    await seats(update, make_context(repo))  # type: ignore[arg-type]
    assert message.replies == ["Couldn't reach BookMyShow right now. Try again in a bit."]

    update, message = make_update("/seats ET00526528 PRHN")
    await seats(update, make_context(repo))  # type: ignore[arg-type]
    assert message.replies[0].startswith("Invalid Input. input should be /seats")


async def test_delete_enrollment(repo: RequestRepository) -> None:
    row_id = await repo.create(7, "ET00310790", "PVKC", date(2026, 12, 15))
    ctx = make_context(repo)

    # Missing / malformed id -> usage
    update, message = make_update("/delete")
    await delete_enrollment(update, ctx)  # type: ignore[arg-type]
    assert message.replies[0].startswith("Usage: /delete <id>")
    update, message = make_update("/delete abc")
    await delete_enrollment(update, ctx)  # type: ignore[arg-type]
    assert message.replies[0].startswith("Usage: /delete <id>")

    # Not yours -> not found, row intact
    update, message = make_update(f"/delete {row_id}", chat_id=999)
    await delete_enrollment(update, ctx)  # type: ignore[arg-type]
    assert "No enrollment with id" in message.replies[0]
    assert len(await repo.list_all()) == 1

    # Owner deletes -> confirmation with details, row gone
    update, message = make_update(f"/delete {row_id}")
    await delete_enrollment(update, ctx)  # type: ignore[arg-type]
    assert message.replies == [f"Deleted #{row_id}: ET00310790 at PVKC on 15-12-2026"]
    assert await repo.list_all() == []


def test_venue_names_parsed() -> None:
    assert len(VENUE_NAMES) == 102
    assert VENUE_NAMES["PRHN"] == "Prasads: Hyderabad"
    assert VENUE_NAMES["YDSN"] == "Yadagiri Theatre: Santosh Nagar"


async def test_venue_sends_two_messages_with_prhn(repo: RequestRepository) -> None:
    update, message = make_update("/venue")
    await venue_list(update, make_context(repo))  # type: ignore[arg-type]
    assert message.replies == list(VENUE_MESSAGES)
    joined = "\n".join(message.replies)
    assert "PRHN" in joined and "YDSN" in joined  # first and last venue codes
    assert "102." in joined
