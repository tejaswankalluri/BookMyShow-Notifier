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
from .bms_client import BmsClient, MovieListing, build_booking_url, format_show_line
from .screen_match import filter_shows
from .seat_decoder import SeatSummary
from .seat_match import SeatMatch, evaluate_show, preference_met
from .time_match import filter_shows_by_time
from .title_match import find_by_title
from .unblock_watch import encode_snapshot


def resolve_listing(schedule, row: RequestRow):
    """Listing for an enrollment: exact event code, or fuzzy title (/track)."""
    if schedule is None:
        return None
    if row.movie_query:
        return find_by_title(schedule.movies, row.movie_query)
    return schedule.find(row.movie_code)

log = logging.getLogger(__name__)

SendMessage = Callable[[int, str], Awaitable[None]]


def format_notification(
    listing: MovieListing,
    venue_name: str,
    venue_code: str,
    show_date: date,
    seat_summaries: dict[str, SeatSummary | None] | None = None,
    seat_matches: dict[str, SeatMatch] | None = None,
    city_slug: str = "hyderabad",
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
            line = format_show_line(show, summary)
            match = (seat_matches or {}).get(show.session_id)
            if match is not None and match.best_run > 0:
                line += f" · best adjacent: {match.best_run} in row {match.best_row}"
            lines.append(line)
            if show.session_id:
                url = build_booking_url(
                    city_slug, listing.event_code, venue_code,
                    show.session_id, show_date,
                )
                lines.append(f"🎟 {url}")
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
        listing = resolve_listing(schedule, row)
        log.debug("check id=%s movie=%s venue=%s date=%s matched=%s",
                  row.id, row.movie_code, row.venue_code, row.date, listing is not None)
        if listing is None:
            return False
        if row.movie_query and listing.event_code != row.movie_code:
            # /track match: pin the code so later matching is exact.
            await repo.set_matched_movie_code(row.id, listing.event_code)

        # Screen + time preferences: only matching shows count.
        wanted_shows = filter_shows(listing.shows, listing, row.screen_preference)
        wanted_shows = filter_shows_by_time(wanted_shows, row.time_preference)
        if (row.screen_preference or row.time_preference) and not wanted_shows:
            log.debug(
                "screen/time pref unmet id=%s movie=%s venue=%s screen=[%s] time=[%s];"
                " keep watching",
                row.id, row.movie_code, row.venue_code,
                row.screen_preference, row.time_preference,
            )
            return False
        if wanted_shows != listing.shows:
            listing = MovieListing(
                event_code=listing.event_code,
                title=listing.title,
                language=listing.language,
                dimension=listing.dimension,
                show_times=tuple(dict.fromkeys(s.time for s in wanted_shows)),
                shows=wanted_shows,
            )

        summaries: dict[str, SeatSummary | None] = {}
        matches: dict[str, SeatMatch] = {}
        needs_layouts = row.has_seat_preferences or row.watch_unblock
        if needs_layouts:
            # Seat-aware watch: only alert when a show satisfies the
            # adjacency/category preferences; otherwise keep watching.
            # watch:unblock additionally seeds a seat snapshot baseline so
            # later releases are detected as blocked->available transitions.
            for show in listing.shows[:8]:
                if not show.session_id:
                    continue
                seats = await bms.fetch_seat_layout(show.session_id, row.venue_code)
                if seats is None:
                    continue
                summaries[show.session_id] = SeatSummary.from_seats(seats)
                if row.watch_unblock and not row.opening_alerted:
                    await repo.put_seat_snapshot(
                        show.session_id, encode_snapshot(seats)
                    )
                if not row.has_seat_preferences:
                    continue
                match = evaluate_show(
                    seats,
                    show,
                    category=row.seat_category,
                    min_adjacent=row.min_adjacent_seats,
                )
                if preference_met(match, min_adjacent=row.min_adjacent_seats):
                    matches[show.session_id] = match
            if row.has_seat_preferences and not matches:
                log.debug(
                    "seat prefs unmet id=%s movie=%s venue=%s prefs=[%s]; keep watching",
                    row.id, row.movie_code, row.venue_code, row.preference_label(),
                )
                return False
            if row.opening_alerted:
                return False  # already told them; unblock job owns follow-ups
        else:
            try:
                summaries = await bms.fetch_seat_summaries(listing, row.venue_code)
            except Exception:  # noqa: BLE001 - seat info is enrichment only
                log.warning("seat summaries failed id=%s", row.id)
                summaries = {}

        await send(
            row.chat_id,
            format_notification(
                listing,
                schedule.venue_name,
                row.venue_code,
                row.date,
                summaries,
                matches,
                city_slug=bms.city_slug,
            ),
        )
        if row.watch_unblock:
            # Keep the enrollment alive for unblock watching; the opening
            # alert must not fire again on later remainder ticks.
            await repo.mark_opening_alerted(row.id)
        else:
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
