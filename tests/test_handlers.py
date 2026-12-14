"""Handler tests with fake Update/Context objects (no Telegram network)."""
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from bms_notifier.db.repository import RequestRepository
from bms_notifier.telegram.handlers import (
    ACCESS_DENIED_MESSAGE,
    delete_enrollment,
    enroll,
    parse_track,
    seats,
    start,
    track,
    unlock,
    venue_list,
    waiting_list,
)
from bms_notifier.venues import VENUE_MESSAGES, VENUE_NAMES

TODAY = date(2026, 12, 13)
BOOKING = (
    "https://in.bookmyshow.com/movies/hyderabad/seat-layout/ET00526528/PRHN/"
)
BOOKING_S1 = BOOKING + "s1/20261214"
BOOKING_S2 = BOOKING + "s2/20261214"


class FakeMessage:
    def __init__(self, text: str | None = None) -> None:
        self.text = text
        self.replies: list[str] = []
        self.photos: list[tuple[bytes, str | None]] = []
        self.kwargs = {}

    async def reply_text(self, text: str, **kwargs) -> None:
        self.kwargs = kwargs
        self.replies.append(text)

    async def reply_photo(self, photo, caption: str | None = None, **kwargs) -> None:
        data = photo.read() if hasattr(photo, "read") else bytes(photo)
        self.photos.append((data, caption))


def make_update(text: str | None, chat_id: int = 7):
    message = FakeMessage(text)
    return SimpleNamespace(
        effective_message=message,
        effective_chat=SimpleNamespace(id=chat_id),
    ), message


class FakeBms:
    """Schedule lookup returning None (unknown) unless preset."""

    city_slug = "hyderabad"

    def __init__(self, schedule=None, summaries=None, layout=None) -> None:
        self.schedule = schedule
        self.summaries = summaries or {}
        self.layout = layout

    async def fetch_schedule(self, venue_code: str, show_date: date):
        return self.schedule

    async def fetch_seat_summaries(self, listing, venue_code: str):
        return self.summaries

    async def fetch_seat_layout(self, session_id: str, venue_code: str):
        return self.layout

    async def fetch_seat_layout_rows(self, session_id: str, venue_code: str):
        if self.layout is None:
            return None
        from bms_notifier.services.seat_decoder import LayoutRow

        rows: dict[str, list] = {}
        for seat in self.layout:
            rows.setdefault(seat.row, []).append(seat)
        return tuple(
            LayoutRow(label=row, seats=tuple(seats)) for row, seats in rows.items()
        )


def make_context(repo: RequestRepository, bms=None, password: str = ""):
    return SimpleNamespace(
        application=SimpleNamespace(
            bot_data={
                "repo": repo,
                "today_provider": lambda: TODAY,
                "bms": bms or FakeBms(),
                "bot_password": password,
            }
        )
    )


@pytest.fixture
async def repo(tmp_path: Path) -> RequestRepository:
    r = RequestRepository(tmp_path / "test.db")
    await r.init()
    return r


async def test_password_gate_blocks_then_unlocks(repo: RequestRepository) -> None:
    ctx = make_context(repo, password="s3cret")
    # Locked out: every gated command gets the disabled message
    for handler, text in [
        (start, "/start"),
        (enroll, "/enroll ET00526528 PRHN 14-12-2026"),
        (waiting_list, "/wl"),
        (delete_enrollment, "/delete 1"),
        (seats, "/seats ET00526528 PRHN 14-12-2026"),
        (venue_list, "/venue"),
    ]:
        update, message = make_update(text)
        await handler(update, ctx)  # type: ignore[arg-type]
        assert message.replies == [ACCESS_DENIED_MESSAGE], text

    # Wrong password: still denied, not authorized
    update, message = make_update("/unlock wrong")
    await unlock(update, ctx)  # type: ignore[arg-type]
    assert message.replies == [ACCESS_DENIED_MESSAGE]
    assert not await repo.is_authorized(7)

    # No password supplied: denied
    update, message = make_update("/unlock")
    await unlock(update, ctx)  # type: ignore[arg-type]
    assert message.replies == [ACCESS_DENIED_MESSAGE]

    # Correct password: unlocked, then commands work
    update, message = make_update("/unlock s3cret")
    await unlock(update, ctx)  # type: ignore[arg-type]
    assert message.replies == ["✅ Access unlocked. Send /start to see commands."]
    assert await repo.is_authorized(7)

    update, message = make_update("/start")
    await start(update, ctx)  # type: ignore[arg-type]
    assert "/enroll" in message.replies[0]

    # Already unlocked: friendly no-op
    update, message = make_update("/unlock s3cret")
    await unlock(update, ctx)  # type: ignore[arg-type]
    assert message.replies == ["You're already unlocked. Send /start to see commands."]


async def test_password_gate_open_when_unset(repo: RequestRepository) -> None:
    ctx = make_context(repo)  # no password configured
    update, message = make_update("/unlock anything")
    await unlock(update, ctx)  # type: ignore[arg-type]
    assert message.replies == ["Access is open — no password needed. Send /start."]
    update, message = make_update("/start")
    await start(update, ctx)  # type: ignore[arg-type]
    assert "/enroll" in message.replies[0]


def test_parse_track() -> None:
    from bms_notifier.telegram.handlers import EnrollSpec

    result = parse_track("/track PRHN 14-12-2026 Avengers Doomsday", TODAY)
    assert result == EnrollSpec(
        movie_code="", venue_code="PRHN", show_date=date(2026, 12, 14),
        movie_query="Avengers Doomsday",
    )
    result = parse_track(
        "/track PRHN 14-12-2026 Avengers Doomsday screen:PCX watch:unblock", TODAY
    )
    assert isinstance(result, EnrollSpec)
    assert result.movie_query == "Avengers Doomsday"
    assert result.screen_preference == "PCX" and result.watch_unblock is True


def test_parse_track_errors() -> None:
    assert isinstance(parse_track("/track PRHN", TODAY), str)
    assert isinstance(parse_track("/track PRH 14-12-2026 Foo", TODAY), str)
    assert isinstance(parse_track("/track PRHN 99-99-9999 Foo", TODAY), str)
    assert isinstance(parse_track("/track PRHN 14-12-2026 screen:PCX", TODAY), str)


async def test_track_command(repo: RequestRepository) -> None:
    ctx = make_context(repo)
    update, message = make_update("/track PRHN 14-12-2026 Avengers Doomsday")
    await track(update, ctx)  # type: ignore[arg-type]
    assert message.replies == [
        "Tracking 'Avengers Doomsday' at PRHN on 14-12-2026. "
        "You'll be notified when a matching movie is listed."
    ]
    rows = await repo.list_for_chat(7)
    assert [(r.movie_code, r.movie_query) for r in rows] == [("", "Avengers Doomsday")]

    update, message = make_update("/track PRHN 14-12-2026 Avengers Doomsday")
    await track(update, ctx)  # type: ignore[arg-type]
    assert message.replies == ["Already Exist"]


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
    assert "Shows: 11:00 AM, 02:00 PM" in text


async def test_waiting_list_filters_and_tags(repo: RequestRepository) -> None:
    from bms_notifier.services.bms_client import MovieListing, ShowInfo, VenueSchedule

    schedule = VenueSchedule(
        venue_name="ALLU Cinemas: Kokapet",
        movies=(
            MovieListing(
                event_code="ET00526401",
                title="Dune: Part Three",
                language="English",
                dimension="DOLBY CINEMA 2D",
                shows=(
                    ShowInfo(time="12:55 PM", session_id="8030", screen="SCREEN 1",
                             attributes="DOLBY CINEMA"),
                    ShowInfo(time="11:10 PM", session_id="8033", screen="SCREEN 1",
                             attributes="DOLBY CINEMA"),
                ),
            ),
        ),
    )
    row_id = await repo.create(
        7, "ET00526401", "ALUC", date(2026, 12, 20),
        watch_unblock=True, screen_preference="Dolby Cinema",
        time_preference="12:55",
    )
    await repo.mark_opening_alerted(row_id)
    update, message = make_update("/wl")
    await waiting_list(update, make_context(repo, FakeBms(schedule)))  # type: ignore[arg-type]
    text = message.replies[0]
    assert f"#{row_id} Dune: Part Three (ET00526401)" in text
    assert "[screen:Dolby Cinema, time:12:55, 🔓 unblock watch]" in text
    assert "Watching for seat releases" in text
    assert "12:55 PM (DOLBY CINEMA)" in text
    assert "11:10 PM" not in text  # filtered out by time:
    assert "• 12:55 PM" in text


async def test_waiting_list_paginates(repo: RequestRepository) -> None:
    from bms_notifier.telegram.handlers import format_waiting_list_messages

    for i in range(90):
        await repo.create(7, f"ET{i:08d}", "PRHN", date(2026, 12, 14))
    rows = await repo.list_for_chat(7)
    messages = format_waiting_list_messages(rows, {})
    assert len(messages) > 1
    assert all(len(m) <= 4000 for m in messages)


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
    assert f"🎟 {BOOKING_S1}" in text
    assert f"🎟 {BOOKING_S2}" in text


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


def _seat_map_schedule():
    from bms_notifier.services.bms_client import MovieListing, ShowInfo, VenueSchedule
    from bms_notifier.services.seat_decoder import Seat, SeatState

    schedule = VenueSchedule(
        venue_name="Prasads Multiplex: Hyderabad",
        movies=(
            MovieListing(
                event_code="ET00526528",
                title="Idupu Kayitham",
                language="Telugu",
                dimension="2D",
                shows=(ShowInfo(time="11:00 AM", session_id="s1", screen="SCREEN 2"),),
            ),
        ),
    )
    layout = (
        Seat(row="K", number="1", state=SeatState.AVAILABLE, category="GOLD"),
        Seat(row="K", number="2", state=SeatState.NOT_AVAILABLE, category="GOLD"),
        Seat(row="K", number="3", state=SeatState.UNKNOWN, category="GOLD"),
    )
    return schedule, layout


async def test_seats_command_seat_map_sends_photo(repo: RequestRepository) -> None:
    schedule, layout = _seat_map_schedule()
    update, message = make_update("/seats ET00526528 PRHN 14-12-2026 11:00")
    await seats(update, make_context(repo, FakeBms(schedule, layout=layout)))  # type: ignore[arg-type]
    assert message.replies == []
    assert len(message.photos) == 1
    png, caption = message.photos[0]
    assert png.startswith(b"\x89PNG")
    assert caption is not None
    assert "Idupu Kayitham (ET00526528)" in caption
    assert "11:00 AM (SCREEN 2)" in caption
    assert "1/3 seats available" in caption
    assert f"🎟 Book now: {BOOKING_S1}" in caption

    # Unknown time lists the available showtimes
    update, message = make_update("/seats ET00526528 PRHN 14-12-2026 09:00")
    await seats(update, make_context(repo, FakeBms(schedule, layout=layout)))  # type: ignore[arg-type]
    assert "No show at '09:00'" in message.replies[0]
    assert "11:00 AM" in message.replies[0]


async def test_seats_command_map_falls_back_to_text(
    repo: RequestRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bms_notifier.telegram.handlers as handlers_module

    def boom(**kwargs):
        raise RuntimeError("render exploded")

    monkeypatch.setattr(handlers_module, "render_seat_layout_png", boom)
    schedule, layout = _seat_map_schedule()
    update, message = make_update("/seats ET00526528 PRHN 14-12-2026 11:00")
    await seats(update, make_context(repo, FakeBms(schedule, layout=layout)))  # type: ignore[arg-type]
    assert message.photos == []
    assert len(message.replies) == 1
    assert "<code>" in message.replies[0]
    assert "K: OX?" in message.replies[0]
    assert f"Book now: {BOOKING_S1}" in message.replies[0]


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
