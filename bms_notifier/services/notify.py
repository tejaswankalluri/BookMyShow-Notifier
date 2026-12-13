"""Scheduled jobs — port of services/bms.service.js.

remainder_job:  every 2 min (EventBridge cron in serverless.yml), check every
                enrollment; on match notify the user and delete the row.
daily_cleanup:  daily 00:00 UTC; delete expired rows. The original matched
                `date == "YYYY-MM-DD"` against a DateTime field and likely
                never deleted anything; this deletes date < today.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date

from ..db.repository import RequestRepository, RequestRow
from ..venues import VENUE_NAMES
from .bms_client import BmsClient, MovieListing, format_show_line
from .seat_decoder import SeatSummary

log = logging.getLogger(__name__)

SendMessage = Callable[[int, str], Awaitable[None]]


def format_notification(
    listing: MovieListing,
    venue_name: str,
    venue_code: str,
    show_date: date,
    seat_summaries: dict[str, SeatSummary | None] | None = None,
) -> str:
    """Enriched alert using the same schedule payload that detected the match.

    Per-show seat availability (from GETSEATLAYOUT) is included when fetched;
    shows without a summary degrade to just time/screen.
    """
    venue = venue_name or VENUE_NAMES.get(venue_code) or venue_code
    title = listing.title or listing.event_code
    heading = f"🎬 {title} ({listing.event_code})"
    if listing.subtitle:
        heading += f" — {listing.subtitle}"
    lines = [
        f"{heading} tickets are open!",
        f"{venue} ({venue_code}) on {show_date.strftime('%d %b %Y')}",
    ]
    if listing.shows:
        lines.append("Showtimes:")
        for show in listing.shows[:8]:
            summary = (seat_summaries or {}).get(show.session_id)
            lines.append(format_show_line(show, summary))
    elif listing.show_times:
        lines.append(f"Showtimes: {', '.join(listing.show_times)}")
    return "\n".join(lines)


async def _check_one(
    row: RequestRow,
    repo: RequestRepository,
    bms: BmsClient,
    send: SendMessage,
    semaphore: asyncio.Semaphore,
) -> bool:
    async with semaphore:
        try:
            schedule = await bms.fetch_schedule(row.venue_code, row.date)
        except Exception:  # noqa: BLE001 - one bad row must not fail the job
            log.exception("check failed for request id=%s", row.id)
            return False
        listing = schedule.find(row.movie_code) if schedule else None
        log.debug("check id=%s movie=%s venue=%s date=%s matched=%s",
                  row.id, row.movie_code, row.venue_code, row.date, listing is not None)
        if listing is None:
            return False
        try:
            summaries = await bms.fetch_seat_summaries(listing, row.venue_code)
        except Exception:  # noqa: BLE001 - seat info is enrichment only
            log.warning("seat summaries failed id=%s", row.id)
            summaries = {}
        await send(
            row.chat_id,
            format_notification(
                listing, schedule.venue_name, row.venue_code, row.date, summaries
            ),
        )
        await repo.delete(row.id)
        return True


async def remainder_job(
    repo: RequestRepository,
    bms: BmsClient,
    send: SendMessage,
    concurrency: int = 5,
) -> int:
    """Check all enrollments. Returns the number notified."""
    rows = await repo.list_all()
    if not rows:
        return 0
    semaphore = asyncio.Semaphore(max(1, concurrency))
    results = await asyncio.gather(
        *(_check_one(row, repo, bms, send, semaphore) for row in rows),
        return_exceptions=True,
    )
    notified = 0
    for row, result in zip(rows, results, strict=True):
        if isinstance(result, BaseException):
            log.error("remainder check failed id=%s: %r", row.id, result)
        elif result:
            notified += 1
    log.info("remainder job: checked=%s notified=%s", len(rows), notified)
    return notified


async def daily_cleanup(repo: RequestRepository, today: date | None = None) -> int:
    """Delete enrollments whose show date is in the past. Returns rows deleted."""
    deleted = await repo.delete_before(today or date.today())
    log.info("daily cleanup: deleted expired=%s", deleted)
    return deleted
