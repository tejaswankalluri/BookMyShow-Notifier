"""SQLite repository for enrollment `requests`.

Mirrors prisma/schema.prisma's single `request` model:
{id, chatId, movieCode, venueCode, date, createdAt} with a composite index.
Dates are stored as ISO `YYYY-MM-DD` (the Prisma DateTime/UTC-midnight
conversion is dropped deliberately — see README).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import aiosqlite

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    movie_code TEXT    NOT NULL,
    venue_code TEXT    NOT NULL,
    date       TEXT    NOT NULL,
    created_at TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_requests_chat_movie_venue
    ON requests (chat_id, movie_code, venue_code);
"""


@dataclass(frozen=True)
class RequestRow:
    id: int
    chat_id: int
    movie_code: str
    venue_code: str
    date: date
    created_at: str


def _to_row(row: tuple) -> RequestRow:
    return RequestRow(
        id=row[0],
        chat_id=row[1],
        movie_code=row[2],
        venue_code=row[3],
        date=date.fromisoformat(row[4]),
        created_at=row[5],
    )


class RequestRepository:
    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)

    async def init(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self._db_path) as db:
            await db.executescript(_SCHEMA)
            await db.commit()

    async def exists(self, chat_id: int, movie_code: str, venue_code: str, show_date: date) -> bool:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT 1 FROM requests WHERE chat_id=? AND movie_code=?"
                " AND venue_code=? AND date=? LIMIT 1",
                (chat_id, movie_code, venue_code, show_date.isoformat()),
            )
            return await cursor.fetchone() is not None

    async def create(self, chat_id: int, movie_code: str, venue_code: str, show_date: date) -> int:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "INSERT INTO requests (chat_id, movie_code, venue_code, date) VALUES (?, ?, ?, ?)",
                (chat_id, movie_code, venue_code, show_date.isoformat()),
            )
            await db.commit()
            return int(cursor.lastrowid or 0)

    async def list_for_chat(self, chat_id: int) -> list[RequestRow]:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT id, chat_id, movie_code, venue_code, date, created_at"
                " FROM requests WHERE chat_id=? ORDER BY date, id",
                (chat_id,),
            )
            return [_to_row(r) for r in await cursor.fetchall()]

    async def list_all(self) -> list[RequestRow]:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT id, chat_id, movie_code, venue_code, date, created_at"
                " FROM requests ORDER BY date, id"
            )
            return [_to_row(r) for r in await cursor.fetchall()]

    async def delete(self, request_id: int) -> None:
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute("DELETE FROM requests WHERE id=?", (request_id,))
            await db.commit()

    async def delete_for_chat(self, request_id: int, chat_id: int) -> RequestRow | None:
        """Delete one of the chat's own enrollments; return it, or None.

        Scoped by chat_id so /delete <id> can never remove another
        user's enrollment.
        """
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT id, chat_id, movie_code, venue_code, date, created_at"
                " FROM requests WHERE id=? AND chat_id=?",
                (request_id, chat_id),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            await db.execute(
                "DELETE FROM requests WHERE id=? AND chat_id=?", (request_id, chat_id)
            )
            await db.commit()
            return _to_row(row)

    async def delete_before(self, before: date) -> int:
        """Delete expired rows (date < `before`). Returns rows deleted."""
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "DELETE FROM requests WHERE date < ?", (before.isoformat(),)
            )
            await db.commit()
            return int(cursor.rowcount or 0)
