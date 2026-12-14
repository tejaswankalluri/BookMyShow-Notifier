from datetime import date, timedelta
from pathlib import Path

import pytest

from bms_notifier.db.repository import RequestRepository


@pytest.fixture
async def repo(tmp_path: Path) -> RequestRepository:
    r = RequestRepository(tmp_path / "test.db")
    await r.init()
    return r


TODAY = date(2026, 12, 13)


async def test_create_exists_list(repo: RequestRepository) -> None:
    assert not await repo.exists(1, "ET001", "PRHN", TODAY)
    row_id = await repo.create(1, "ET001", "PRHN", TODAY)
    assert row_id > 0
    assert await repo.exists(1, "ET001", "PRHN", TODAY)
    assert not await repo.exists(1, "ET001", "PRHN", TODAY + timedelta(days=1))
    assert not await repo.exists(2, "ET001", "PRHN", TODAY)

    rows = await repo.list_for_chat(1)
    assert [(r.movie_code, r.venue_code, r.date) for r in rows] == [("ET001", "PRHN", TODAY)]
    assert await repo.list_for_chat(999) == []


async def test_delete(repo: RequestRepository) -> None:
    row_id = await repo.create(1, "ET001", "PRHN", TODAY)
    await repo.delete(row_id)
    assert await repo.list_all() == []


async def test_delete_for_chat_scoped(repo: RequestRepository) -> None:
    row_id = await repo.create(1, "ET001", "PRHN", TODAY)
    # Another chat cannot delete it
    assert await repo.delete_for_chat(row_id, chat_id=2) is None
    assert len(await repo.list_all()) == 1
    # Owner can; returns the deleted row
    deleted = await repo.delete_for_chat(row_id, chat_id=1)
    assert deleted is not None
    assert (deleted.id, deleted.movie_code) == (row_id, "ET001")
    assert await repo.list_all() == []
    # Already gone
    assert await repo.delete_for_chat(row_id, chat_id=1) is None


async def test_seat_preferences_roundtrip(repo: RequestRepository) -> None:
    await repo.create(1, "ET001", "PRHN", TODAY, min_adjacent_seats=2, seat_category="GOLD")
    assert await repo.exists(1, "ET001", "PRHN", TODAY, 2, "GOLD")
    assert not await repo.exists(1, "ET001", "PRHN", TODAY)  # different prefs
    row = (await repo.list_all())[0]
    assert row.min_adjacent_seats == 2
    assert row.seat_category == "GOLD"
    assert row.has_seat_preferences
    assert row.preference_label() == "seats:2 cat:GOLD"


async def test_watch_unblock_roundtrip_and_snapshots(repo: RequestRepository) -> None:
    row_id = await repo.create(1, "ET001", "PRHN", TODAY, watch_unblock=True)
    assert await repo.exists(1, "ET001", "PRHN", TODAY, watch_unblock=True)
    assert not await repo.exists(1, "ET001", "PRHN", TODAY)
    row = (await repo.list_all())[0]
    assert row.watch_unblock is True and row.opening_alerted is False
    assert row.preference_label() == "watch:unblock"

    await repo.mark_opening_alerted(row_id)
    assert (await repo.list_all())[0].opening_alerted is True

    assert await repo.get_seat_snapshot("s1") is None
    await repo.put_seat_snapshot("s1", b"blob1")
    assert await repo.get_seat_snapshot("s1") == b"blob1"
    await repo.put_seat_snapshot("s1", b"blob2")
    assert await repo.get_seat_snapshot("s1") == b"blob2"

    assert await repo.get_unblock_alert_time(row_id, "s1") is None
    await repo.record_unblock_alert(row_id, "s1")
    assert await repo.get_unblock_alert_time(row_id, "s1") is not None

    # Deleting the enrollment clears its alert rows
    await repo.delete(row_id)
    assert await repo.get_unblock_alert_time(row_id, "s1") is None


async def test_screen_preference_roundtrip(repo: RequestRepository) -> None:
    await repo.create(1, "ET001", "PRHN", TODAY, screen_preference="PCX")
    assert await repo.exists(1, "ET001", "PRHN", TODAY, screen_preference="PCX")
    assert not await repo.exists(1, "ET001", "PRHN", TODAY)
    row = (await repo.list_all())[0]
    assert row.screen_preference == "PCX"
    assert row.preference_label() == "screen:PCX"


async def test_time_preference_roundtrip(repo: RequestRepository) -> None:
    await repo.create(1, "ET001", "PRHN", TODAY, time_preference="12:55")
    assert await repo.exists(1, "ET001", "PRHN", TODAY, time_preference="12:55")
    assert not await repo.exists(1, "ET001", "PRHN", TODAY)
    row = (await repo.list_all())[0]
    assert row.time_preference == "12:55"
    assert row.preference_label() == "time:12:55"


async def test_movie_query_roundtrip(repo: RequestRepository) -> None:
    row_id = await repo.create(
        1, "", "PRHN", TODAY, watch_unblock=True, movie_query="Avengers Doomsday"
    )
    assert await repo.exists(
        1, "", "PRHN", TODAY, watch_unblock=True, movie_query="Avengers Doomsday"
    )
    assert not await repo.exists(1, "", "PRHN", TODAY, movie_query="Avengers Doomsday")
    row = (await repo.list_all())[0]
    assert row.movie_query == "Avengers Doomsday" and row.movie_code == ""
    await repo.set_matched_movie_code(row_id, "ET00526336")
    pinned = (await repo.list_all())[0]
    assert pinned.movie_code == "ET00526336" and pinned.movie_query == "Avengers Doomsday"


async def test_authorized_users_gate(repo: RequestRepository) -> None:
    assert not await repo.is_authorized(7)
    await repo.authorize_chat(7)
    assert await repo.is_authorized(7)
    await repo.authorize_chat(7)  # idempotent
    assert await repo.is_authorized(7)
    assert not await repo.is_authorized(8)


async def test_init_migrates_old_schema(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE requests (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " chat_id INTEGER NOT NULL, movie_code TEXT NOT NULL, venue_code TEXT NOT NULL,"
        " date TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    conn.execute(
        "INSERT INTO requests (chat_id, movie_code, venue_code, date)"
        " VALUES (9, 'ETOLD', 'PRHN', '2026-12-20')"
    )
    conn.commit()
    conn.close()

    repo = RequestRepository(db_path)
    await repo.init()
    rows = await repo.list_all()
    assert [(r.movie_code, r.min_adjacent_seats, r.seat_category) for r in rows] == [
        ("ETOLD", 0, "")
    ]


async def test_delete_before_only_expired(repo: RequestRepository) -> None:
    await repo.create(1, "ET001", "PRHN", TODAY - timedelta(days=1))
    await repo.create(1, "ET002", "PRHN", TODAY)
    await repo.create(1, "ET003", "PRHN", TODAY + timedelta(days=1))

    deleted = await repo.delete_before(TODAY)
    assert deleted == 1
    remaining = await repo.list_all()
    assert [r.movie_code for r in remaining] == ["ET002", "ET003"]
