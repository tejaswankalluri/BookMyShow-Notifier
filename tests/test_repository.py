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


async def test_delete_before_only_expired(repo: RequestRepository) -> None:
    await repo.create(1, "ET001", "PRHN", TODAY - timedelta(days=1))
    await repo.create(1, "ET002", "PRHN", TODAY)
    await repo.create(1, "ET003", "PRHN", TODAY + timedelta(days=1))

    deleted = await repo.delete_before(TODAY)
    assert deleted == 1
    remaining = await repo.list_all()
    assert [r.movie_code for r in remaining] == ["ET002", "ET003"]
