"""Command handlers — port of handlers/message.handler.js.

Commands: /start, /enroll <ET…> <VENUE> <DD-MM-YYYY>, /wl, /venue.
Deliberate fixes vs the original: invalid-input text says /enroll (was /reg);
the enroll window is today..today+7 inclusive by calendar date (moment's
isBetween(now, now+7d) on a midnight-parsed date rejected same-day dates).
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta

from telegram import Update
from telegram.ext import ContextTypes

from ..db.repository import RequestRepository, RequestRow
from ..services.bms_client import VenueSchedule, format_show_line
from ..venues import VENUE_MESSAGES, VENUE_NAMES

log = logging.getLogger(__name__)

START_MESSAGE = """\
Available commands are:

/wl - Get your waiting list (shows the id of each enrollment)

/delete <id> - Remove an enrollment from your waiting list, e.g. /delete 4

/seats <movie_code> <venue_code> <date_string> - Show seat availability
per showtime for a listed movie

/enroll <movie_code> <venue_code> <date_string> - Enroll for notification
for given movie at given venue on given date

- Example Usage: /enroll ET00310790 PVKC 22-04-2021

- Date string should be in DD-MM-YYYY format

- Movie Code is present in the URL of the movie's page on in.bookmyshow.com.

- Sample URL with movie code at end: https://in.bookmyshow.com/kochi/movies/spider-man-no-way-home/ET00310790"""

def parse_enroll(
    text: str, today: date, command: str = "enroll"
) -> tuple[str, str, date] | str:
    """Parse '/enroll ET… VENUE DD-MM-YYYY' (also reused by /seats).

    Returns (movie_code, venue_code, show_date) or an error message string
    ready to send back to the user.
    """
    usage = f"input should be /{command} MOVIECODE VENUECODE DATE"
    parts = text.split()
    if len(parts) != 4:
        return f"Invalid Input. {usage}"
    _, movie_code, venue_code, date_str = parts
    if not movie_code.startswith("ET"):
        return f"Invalid Movie code. {usage}"
    if len(venue_code) != 4:
        return f"Invalid Venue code. {usage}"
    try:
        show_date = datetime.strptime(date_str, "%d-%m-%Y").date()
    except ValueError:
        return "Invalid date. date should be a week from now. format(DD-MM-YYYY)"
    if not (today <= show_date <= today + timedelta(days=7)):
        return "Invalid date. date should be a week from now. format(DD-MM-YYYY)"
    return movie_code, venue_code, show_date


def _repo(context: ContextTypes.DEFAULT_TYPE) -> RequestRepository:
    return context.application.bot_data["repo"]


def _today(context: ContextTypes.DEFAULT_TYPE) -> date:
    provider: Callable[[], date] = context.application.bot_data.get(
        "today_provider", date.today
    )
    return provider()


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(START_MESSAGE)


async def enroll(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None or message.text is None:
        return
    parsed = parse_enroll(message.text, _today(context))
    if isinstance(parsed, str):
        await message.reply_text(parsed)
        return
    movie_code, venue_code, show_date = parsed
    repo = _repo(context)
    try:
        if await repo.exists(chat_id, movie_code, venue_code, show_date):
            await message.reply_text("Already Exist")
            return
        await repo.create(chat_id, movie_code, venue_code, show_date)
    except Exception:  # noqa: BLE001 - original swallowed errors silently
        log.exception("enroll failed chat_id=%s", chat_id)
        return
    await message.reply_text("Registerd movie")


async def waiting_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None:
        return
    try:
        rows = await _repo(context).list_for_chat(chat_id)
    except Exception:  # noqa: BLE001
        log.exception("waiting list failed chat_id=%s", chat_id)
        return
    schedules = await _fetch_schedules(context, rows)
    await message.reply_text(format_waiting_list(rows, schedules))


async def _fetch_schedules(
    context: ContextTypes.DEFAULT_TYPE, rows: list[RequestRow]
) -> dict[tuple[str, date], VenueSchedule | None]:
    """One BMS lookup per (venue, date) group, to enrich /wl with titles.

    Best-effort: any failure (blocked, timeout) just falls back to codes.
    """
    bms = context.application.bot_data.get("bms")
    if bms is None or not rows:
        return {}
    keys = sorted({(r.venue_code, r.date) for r in rows})
    results = await asyncio.gather(
        *(bms.fetch_schedule(venue, show_date) for venue, show_date in keys),
        return_exceptions=True,
    )
    schedules: dict[tuple[str, date], VenueSchedule | None] = {}
    for key, result in zip(keys, results, strict=True):
        if isinstance(result, BaseException):
            log.warning("wl enrichment failed %s: %r", key, result)
            schedules[key] = None
        else:
            schedules[key] = result
    return schedules


def format_waiting_list(
    rows: list[RequestRow],
    schedules: dict[tuple[str, date], VenueSchedule | None] | None = None,
) -> str:
    """Human-readable /wl output (was a raw JSON dump in the Node version).

    When the live BMS schedule knows the movie, show its title/language/
    dimension and showtimes; otherwise fall back to the enrolled codes.
    """
    if not rows:
        return "Your waiting list is empty."
    lines = ["Your waiting list:"]
    for r in rows:
        schedule = (schedules or {}).get((r.venue_code, r.date))
        listing = schedule.find(r.movie_code) if schedule else None
        venue_name = (
            (schedule.venue_name if schedule else "")
            or VENUE_NAMES.get(r.venue_code)
            or ""
        )
        venue = f"{venue_name} ({r.venue_code})" if venue_name else r.venue_code
        when = r.date.strftime("%d %b %Y")
        # Lead with the enrollment id so /delete <id> can reference it.
        if listing is not None and listing.title:
            heading = f"{listing.title} ({r.movie_code})"
            if listing.subtitle:
                heading += f" — {listing.subtitle}"
            line = f"#{r.id} {heading} at {venue} on {when}"
            if listing.show_times:
                line += f"\n   Showtimes: {', '.join(listing.show_times)}"
            lines.append(line)
        else:
            lines.append(f"#{r.id} {r.movie_code} at {venue} on {when}")
    lines.append("\nRemove one with /delete <id>")
    return "\n".join(lines)


async def delete_enrollment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """'/delete <id>' (alias /cancel) — remove one of the user's enrollments."""
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None or message.text is None:
        return
    parts = message.text.split()
    request_id = -1
    if len(parts) == 2:
        try:
            request_id = int(parts[1])
        except ValueError:
            request_id = -1
    if request_id < 0:
        await message.reply_text("Usage: /delete <id> — use the id shown by /wl, e.g. /delete 4")
        return
    try:
        deleted = await _repo(context).delete_for_chat(request_id, chat_id)
    except Exception:  # noqa: BLE001
        log.exception("delete failed chat_id=%s id=%s", chat_id, request_id)
        return
    if deleted is None:
        await message.reply_text(
            f"No enrollment with id {request_id} in your waiting list. Send /wl to see your ids."
        )
        return
    await message.reply_text(
        f"Deleted #{deleted.id}: {deleted.movie_code} at {deleted.venue_code} "
        f"on {deleted.date.strftime('%d-%m-%Y')}"
    )


async def seats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """'/seats ET… VENUE DD-MM-YYYY' — per-showtime seat availability."""
    message = update.effective_message
    if message is None or message.text is None:
        return
    parsed = parse_enroll(message.text, _today(context), command="seats")
    if isinstance(parsed, str):
        await message.reply_text(parsed)
        return
    movie_code, venue_code, show_date = parsed
    bms = context.application.bot_data.get("bms")
    if bms is None:
        await message.reply_text("Seat lookup is unavailable right now. Try again in a bit.")
        return
    try:
        schedule = await bms.fetch_schedule(venue_code, show_date)
    except Exception:  # noqa: BLE001
        log.exception("seats lookup failed venue=%s", venue_code)
        schedule = None
    if schedule is None:
        await message.reply_text("Couldn't reach BookMyShow right now. Try again in a bit.")
        return
    listing = schedule.find(movie_code)
    if listing is None:
        await message.reply_text(
            f"Movie {movie_code} is not listed at {venue_code} on "
            f"{show_date.strftime('%d-%m-%Y')} yet. Enroll with /enroll to get notified."
        )
        return
    summaries = await bms.fetch_seat_summaries(listing, venue_code)
    venue = schedule.venue_name or VENUE_NAMES.get(venue_code) or venue_code
    heading = f"🎬 {listing.title or movie_code} ({movie_code})"
    if listing.subtitle:
        heading += f" — {listing.subtitle}"
    lines = [heading, f"{venue} ({venue_code}) on {show_date.strftime('%d %b %Y')}"]
    if listing.shows:
        for show in listing.shows[:8]:
            summary = summaries.get(show.session_id)
            line = format_show_line(show, summary)
            if summary is not None:
                line += f" of {summary.total}"
                if summary.by_category:
                    breakdown = ", ".join(
                        f"{cat}: {n}" for cat, n in summary.by_category.items()
                    )
                    line += f" [{breakdown}]"
            else:
                line += ": seat info unavailable"
            lines.append(line)
    elif listing.show_times:
        lines.append(f"Showtimes: {', '.join(listing.show_times)}")
    await message.reply_text("\n".join(lines))


async def venue_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    for part in VENUE_MESSAGES:
        await message.reply_text(part)
