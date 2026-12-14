"""Per-seat unblock watching for Hyderabad-style blocked-seat releases.

Idea adapted from the standalone `bms-ticket-watcher` zip (state-machine
`new`/`reopen` events), but at per-seat granularity using our decoded
GETSEATLAYOUT layouts instead of its show-level availStatus pill:

- First successful layout for a (watcher, session) is stored as a baseline
  snapshot (zlib-compressed seat states) — no alert.
- Each later poll diffs the new layout against the snapshot and reports
  seats that transitioned blocked/not-available -> available ("unblocked").
- If the enrollment has seat preferences (seats:N / cat:NAME), only newly
  unblocked seats satisfying them are reported, and an unblock alert only
  fires when the *newly freed* seats meet the preference (e.g. an adjacent
  run formed by the release).
- Snapshots are shared across enrollments watching the same session, and
  the baseline is seeded from the opening alert moment so pre-existing
  availability never looks like a release.

Alerts are throttled per (enrollment, session) via unblock_alerts timestamps.
"""
from __future__ import annotations

import asyncio
import logging
import zlib
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

from ..db.repository import RequestRepository, RequestRow
from ..venues import VENUE_NAMES
from .bms_client import BmsClient, MovieListing, ShowInfo, build_booking_url
from .screen_match import filter_shows
from .seat_decoder import Seat, SeatState
from .seat_match import max_adjacent_run
from .time_match import filter_shows_by_time
from .title_match import find_by_title

log = logging.getLogger(__name__)

SendMessage = Callable[[int, str], Awaitable[None]]


def seat_key(seat: Seat) -> str:
    """Stable physical-seat identity across polls (mirrors decoder dedupe)."""
    return f"{seat.segment}|{seat.row_id}|{seat.number}|{seat.position}"


def encode_snapshot(seats: tuple[Seat, ...]) -> bytes:
    """Compact seat-state map: 'key=state' lines, zlib-compressed."""
    lines = []
    for s in seats:
        if s.state is SeatState.AVAILABLE:
            code = "A"
        elif s.state is SeatState.NOT_AVAILABLE:
            code = "X"
        else:
            code = "?"
        lines.append(f"{seat_key(s)}={code}")
    return zlib.compress("\n".join(lines).encode("utf-8"), level=9)


def decode_snapshot(blob: bytes) -> dict[str, str]:
    try:
        text = zlib.decompress(blob).decode("utf-8")
    except (zlib.error, UnicodeDecodeError):
        return {}
    states: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, code = line.rpartition("=")
        if sep:
            states[key] = code
    return states


@dataclass(frozen=True)
class UnblockedSeat:
    seat: Seat


def _in_category(seat: Seat, category: str) -> bool:
    return not category or seat.category.strip().upper() == category.strip().upper()


def find_unblocked(
    previous: dict[str, str],
    current: tuple[Seat, ...],
    *,
    category: str = "",
) -> list[Seat]:
    """Seats available now that were blocked/not-available in `previous`.

    Unknown->available also counts (a seat held in an unknown state that
    becomes bookable is still a release); seats absent from the previous
    snapshot are not transitions. Category filter applies when set.
    """
    freed: list[Seat] = []
    for seat in current:
        if seat.state is not SeatState.AVAILABLE:
            continue
        prev = previous.get(seat_key(seat))
        if prev is None or prev == "A":
            continue
        if not _in_category(seat, category):
            continue
        freed.append(seat)
    return freed


def _meets_preference(
    freed: list[Seat], row: RequestRow
) -> tuple[list[Seat], int, str]:
    """(relevant freed seats, best adjacent run among them, row)."""
    if not row.has_seat_preferences:
        return freed, 0, ""
    run, best_row = max_adjacent_run(tuple(freed), row.seat_category)
    relevant = freed
    if row.min_adjacent_seats > 0 and run < row.min_adjacent_seats:
        relevant = []
    return relevant, run, best_row


def format_unblock_alert(
    *,
    listing: MovieListing,
    show: ShowInfo,
    venue_name: str,
    venue_code: str,
    show_date: date,
    freed: list[Seat],
    best_run: int,
    best_row: str,
    city_slug: str,
) -> str:
    venue = venue_name or VENUE_NAMES.get(venue_code) or venue_code
    title = listing.title or listing.event_code
    heading = f"🎬 {title} ({listing.event_code})"
    if listing.subtitle:
        heading += f" — {listing.subtitle}"
    by_category = Counter(s.category or "General" for s in freed)
    breakdown = ", ".join(f"{cat}: {n}" for cat, n in sorted(by_category.items()))
    noun = "seat" if len(freed) == 1 else "seats"
    lines = [
        f"🔓 {heading} — {len(freed)} {noun} just unblocked!",
        f"{venue} ({venue_code}) on {show_date.strftime('%d %b %Y')} · {show.time}"
        + (f" ({show.screen})" if show.screen else ""),
        f"Newly available: {breakdown}",
    ]
    if best_run > 0 and best_row:
        lines.append(f"Best adjacent (new): {best_run} in row {best_row}")
    preview = ", ".join(s.label for s in freed[:12])
    if len(freed) > 12:
        preview += f", +{len(freed) - 12} more"
    lines.append(f"Seats: {preview}")
    if show.session_id:
        url = build_booking_url(
            city_slug, listing.event_code, venue_code, show.session_id, show_date
        )
        lines.append(f"🎟 Book now: {url}")
    return "\n".join(lines)


def _parse_stored_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace(" ", "T"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


async def _check_watcher(
    row: RequestRow,
    repo: RequestRepository,
    bms: BmsClient,
    send: SendMessage,
    semaphore: asyncio.Semaphore,
    *,
    alert_cooldown_seconds: int,
    now: datetime | None = None,
) -> bool:
    """One watcher x one schedule lookup. Returns True if an alert was sent."""
    async with semaphore:
        try:
            schedule = await bms.fetch_schedule(row.venue_code, row.date)
        except Exception:  # noqa: BLE001
            log.exception("unblock check failed id=%s", row.id)
            return False
        if schedule is None:
            return False
        listing = (
            find_by_title(schedule.movies, row.movie_query)
            if row.movie_query
            else schedule.find(row.movie_code)
        )
        if listing is None:
            return False
        if row.movie_query and listing.event_code != row.movie_code:
            await repo.set_matched_movie_code(row.id, listing.event_code)
        matched = filter_shows(listing.shows, listing, row.screen_preference)
        matched = filter_shows_by_time(matched, row.time_preference)
        listing = MovieListing(
            event_code=listing.event_code,
            title=listing.title,
            language=listing.language,
            dimension=listing.dimension,
            show_times=listing.show_times,
            shows=matched,
        )
        if (row.screen_preference or row.time_preference) and not listing.shows:
            return False

        sent_any = False
        for show in listing.shows[:8]:
            if not show.session_id:
                continue
            seats = await bms.fetch_seat_layout(show.session_id, row.venue_code)
            if seats is None:
                continue
            blob = encode_snapshot(seats)
            previous_blob = await repo.get_seat_snapshot(show.session_id)
            if previous_blob is None:
                # Baseline only — never alert on first sight.
                await repo.put_seat_snapshot(show.session_id, blob)
                continue
            previous = decode_snapshot(previous_blob)
            freed = find_unblocked(
                previous, seats, category=row.seat_category
            )
            # Always advance the snapshot, alert or not.
            await repo.put_seat_snapshot(show.session_id, blob)
            if not freed:
                continue
            relevant, best_run, best_row = _meets_preference(freed, row)
            if row.has_seat_preferences and not relevant:
                log.debug(
                    "unblock prefs unmet id=%s session=%s freed=%s cat=%s seats=%s",
                    row.id, show.session_id, len(freed),
                    row.seat_category, row.min_adjacent_seats,
                )
                continue
            last = await repo.get_unblock_alert_time(row.id, show.session_id)
            last_ts = _parse_stored_ts(last)
            current = now or datetime.now(UTC)
            if last_ts is not None and (current - last_ts).total_seconds() < alert_cooldown_seconds:
                log.debug(
                    "unblock alert throttled id=%s session=%s (%.0fs ago)",
                    row.id, show.session_id, (current - last_ts).total_seconds(),
                )
                continue
            await send(
                row.chat_id,
                format_unblock_alert(
                    listing=listing,
                    show=show,
                    venue_name=schedule.venue_name,
                    venue_code=row.venue_code,
                    show_date=row.date,
                    freed=relevant,
                    best_run=best_run,
                    best_row=best_row,
                    city_slug=bms.city_slug,
                ),
            )
            await repo.record_unblock_alert(row.id, show.session_id)
            sent_any = True
        return sent_any


async def unblock_job(
    repo: RequestRepository,
    bms: BmsClient,
    send: SendMessage,
    *,
    concurrency: int = 5,
    alert_cooldown_seconds: int = 600,
) -> int:
    """Poll all watch:unblock enrollments. Returns the number alerted."""
    rows = await repo.list_unblock_watchers()
    if not rows:
        return 0
    semaphore = asyncio.Semaphore(max(1, concurrency))
    results = await asyncio.gather(
        *(
            _check_watcher(
                row, repo, bms, send, semaphore,
                alert_cooldown_seconds=alert_cooldown_seconds,
            )
            for row in rows
        ),
        return_exceptions=True,
    )
    alerted = 0
    for row, result in zip(rows, results, strict=True):
        if isinstance(result, BaseException):
            log.error("unblock check failed id=%s: %r", row.id, result)
        elif result:
            alerted += 1
    if alerted:
        log.info("unblock job: watchers=%s alerted=%s", len(rows), alerted)
    return alerted
