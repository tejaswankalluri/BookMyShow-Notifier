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
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id           INTEGER NOT NULL,
    movie_code        TEXT    NOT NULL,
    venue_code        TEXT    NOT NULL,
    date              TEXT    NOT NULL,
    created_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    min_adjacent_seats INTEGER NOT NULL DEFAULT 0,
    seat_category     TEXT    NOT NULL DEFAULT '',
    watch_unblock     INTEGER NOT NULL DEFAULT 0,
    opening_alerted   INTEGER NOT NULL DEFAULT 0,
    screen_preference TEXT    NOT NULL DEFAULT '',
    time_preference   TEXT    NOT NULL DEFAULT '',
    movie_query       TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_requests_chat_movie_venue
    ON requests (chat_id, movie_code, venue_code);

CREATE TABLE IF NOT EXISTS seat_snapshots (
    session_id TEXT PRIMARY KEY,
    state_blob BLOB NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS unblock_alerts (
    request_id INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    last_alerted_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (request_id, session_id)
);

CREATE TABLE IF NOT EXISTS authorized_users (
    chat_id INTEGER PRIMARY KEY,
    authorized_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# Columns added after the initial schema; applied to pre-existing DBs in init().
_MIGRATIONS = (
    "ALTER TABLE requests ADD COLUMN min_adjacent_seats INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE requests ADD COLUMN seat_category TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE requests ADD COLUMN watch_unblock INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE requests ADD COLUMN opening_alerted INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE requests ADD COLUMN screen_preference TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE requests ADD COLUMN time_preference TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE requests ADD COLUMN movie_query TEXT NOT NULL DEFAULT ''",
)

_COLUMNS = (
    "id, chat_id, movie_code, venue_code, date, created_at,"
    " min_adjacent_seats, seat_category, watch_unblock, opening_alerted,"
    " screen_preference, time_preference, movie_query"
)


@dataclass(frozen=True)
class RequestRow:
    id: int
    chat_id: int
    movie_code: str
    venue_code: str
    date: date
    created_at: str
    min_adjacent_seats: int = 0
    seat_category: str = ""
    watch_unblock: bool = False
    opening_alerted: bool = False
    screen_preference: str = ""
    time_preference: str = ""
    movie_query: str = ""  # fuzzy title query for /track enrollments ('' = by event code)

    @property
    def has_seat_preferences(self) -> bool:
        return self.min_adjacent_seats > 0 or bool(self.seat_category)

    def preference_label(self) -> str:
        bits = []
        if self.min_adjacent_seats > 0:
            bits.append(f"seats:{self.min_adjacent_seats}")
        if self.seat_category:
            bits.append(f"cat:{self.seat_category}")
        if self.screen_preference:
            bits.append(f"screen:{self.screen_preference}")
        if self.time_preference:
            bits.append(f"time:{self.time_preference}")
        if self.watch_unblock:
            bits.append("watch:unblock")
        return " ".join(bits)


def _to_row(row: tuple) -> RequestRow:
    return RequestRow(
        id=row[0],
        chat_id=row[1],
        movie_code=row[2],
        venue_code=row[3],
        date=date.fromisoformat(row[4]),
        created_at=row[5],
        min_adjacent_seats=row[6] if len(row) > 6 else 0,
        seat_category=row[7] if len(row) > 7 else "",
        watch_unblock=bool(row[8]) if len(row) > 8 else False,
        opening_alerted=bool(row[9]) if len(row) > 9 else False,
        screen_preference=row[10] if len(row) > 10 else "",
        time_preference=row[11] if len(row) > 11 else "",
        movie_query=row[12] if len(row) > 12 else "",
    )


class RequestRepository:
    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)

    async def init(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self._db_path) as db:
            await db.executescript(_SCHEMA)
            # Migrate pre-existing DBs created before seat preferences existed.
            cursor = await db.execute("PRAGMA table_info(requests)")
            existing = {row[1] for row in await cursor.fetchall()}
            for statement in _MIGRATIONS:
                column = statement.split("ADD COLUMN ")[1].split()[0]
                if column not in existing:
                    await db.execute(statement)
            await db.commit()

    async def exists(
        self,
        chat_id: int,
        movie_code: str,
        venue_code: str,
        show_date: date,
        min_adjacent_seats: int = 0,
        seat_category: str = "",
        watch_unblock: bool = False,
        screen_preference: str = "",
        time_preference: str = "",
        movie_query: str = "",
    ) -> bool:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT 1 FROM requests WHERE chat_id=? AND movie_code=?"
                " AND venue_code=? AND date=? AND min_adjacent_seats=? AND seat_category=?"
                " AND watch_unblock=? AND screen_preference=? AND time_preference=?"
                " AND movie_query=? LIMIT 1",
                (chat_id, movie_code, venue_code, show_date.isoformat(),
                 min_adjacent_seats, seat_category, int(watch_unblock),
                 screen_preference, time_preference, movie_query),
            )
            return await cursor.fetchone() is not None

    async def create(
        self,
        chat_id: int,
        movie_code: str,
        venue_code: str,
        show_date: date,
        min_adjacent_seats: int = 0,
        seat_category: str = "",
        watch_unblock: bool = False,
        screen_preference: str = "",
        time_preference: str = "",
        movie_query: str = "",
    ) -> int:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "INSERT INTO requests (chat_id, movie_code, venue_code, date,"
                " min_adjacent_seats, seat_category, watch_unblock, screen_preference,"
                " time_preference, movie_query)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (chat_id, movie_code, venue_code, show_date.isoformat(),
                 min_adjacent_seats, seat_category, int(watch_unblock),
                 screen_preference, time_preference, movie_query),
            )
            await db.commit()
            return int(cursor.lastrowid or 0)

    async def list_for_chat(self, chat_id: int) -> list[RequestRow]:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                f"SELECT {_COLUMNS} FROM requests WHERE chat_id=? ORDER BY date, id",
                (chat_id,),
            )
            return [_to_row(r) for r in await cursor.fetchall()]

    async def list_all(self) -> list[RequestRow]:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                f"SELECT {_COLUMNS} FROM requests ORDER BY date, id"
            )
            return [_to_row(r) for r in await cursor.fetchall()]

    async def delete(self, request_id: int) -> None:
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute("DELETE FROM requests WHERE id=?", (request_id,))
            await db.execute("DELETE FROM unblock_alerts WHERE request_id=?", (request_id,))
            await db.commit()

    async def set_matched_movie_code(self, request_id: int, movie_code: str) -> None:
        """Pin a /track enrollment to the event code it matched (keeps the
        fuzzy query for display; matching becomes exact from then on)."""
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "UPDATE requests SET movie_code=? WHERE id=?", (movie_code, request_id)
            )
            await db.commit()

    async def mark_opening_alerted(self, request_id: int) -> None:
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "UPDATE requests SET opening_alerted=1 WHERE id=?", (request_id,)
            )
            await db.commit()

    async def list_unblock_watchers(self) -> list[RequestRow]:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                f"SELECT {_COLUMNS} FROM requests WHERE watch_unblock=1 ORDER BY date, id"
            )
            return [_to_row(r) for r in await cursor.fetchall()]

    # --- per-seat unblock watcher state ---

    async def get_seat_snapshot(self, session_id: str) -> bytes | None:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT state_blob FROM seat_snapshots WHERE session_id=?", (session_id,)
            )
            row = await cursor.fetchone()
            return bytes(row[0]) if row else None

    async def put_seat_snapshot(self, session_id: str, blob: bytes) -> None:
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "INSERT INTO seat_snapshots (session_id, state_blob, updated_at)"
                " VALUES (?, ?, datetime('now'))"
                " ON CONFLICT(session_id) DO UPDATE SET"
                " state_blob=excluded.state_blob, updated_at=excluded.updated_at",
                (session_id, blob),
            )
            await db.commit()

    async def delete_seat_snapshot(self, session_id: str) -> None:
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "DELETE FROM seat_snapshots WHERE session_id=?", (session_id,)
            )
            await db.commit()

    async def get_unblock_alert_time(self, request_id: int, session_id: str) -> str | None:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT last_alerted_at FROM unblock_alerts"
                " WHERE request_id=? AND session_id=?",
                (request_id, session_id),
            )
            row = await cursor.fetchone()
            return str(row[0]) if row else None

    async def record_unblock_alert(self, request_id: int, session_id: str) -> None:
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "INSERT INTO unblock_alerts (request_id, session_id, last_alerted_at)"
                " VALUES (?, ?, datetime('now'))"
                " ON CONFLICT(request_id, session_id) DO UPDATE SET"
                " last_alerted_at=excluded.last_alerted_at",
                (request_id, session_id),
            )
            await db.commit()

    async def delete_for_chat(self, request_id: int, chat_id: int) -> RequestRow | None:
        """Delete one of the chat's own enrollments; return it, or None.

        Scoped by chat_id so /delete <id> can never remove another
        user's enrollment.
        """
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                f"SELECT {_COLUMNS} FROM requests WHERE id=? AND chat_id=?",
                (request_id, chat_id),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            await db.execute(
                "DELETE FROM requests WHERE id=? AND chat_id=?", (request_id, chat_id)
            )
            await db.execute(
                "DELETE FROM unblock_alerts WHERE request_id=?", (request_id,)
            )
            await db.commit()
            return _to_row(row)

    # --- password gate (authorized_users) ---

    async def is_authorized(self, chat_id: int) -> bool:
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT 1 FROM authorized_users WHERE chat_id=? LIMIT 1", (chat_id,)
            )
            return await cursor.fetchone() is not None

    async def authorize_chat(self, chat_id: int) -> None:
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "INSERT OR IGNORE INTO authorized_users (chat_id) VALUES (?)", (chat_id,)
            )
            await db.commit()

    async def delete_before(self, before: date) -> int:
        """Delete expired rows (date < `before`). Returns rows deleted."""
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "DELETE FROM requests WHERE date < ?", (before.isoformat(),)
            )
            deleted = int(cursor.rowcount or 0)
            await db.commit()
            return deleted
