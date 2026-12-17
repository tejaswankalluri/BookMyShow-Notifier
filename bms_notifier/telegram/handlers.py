"""Command handlers — port of handlers/message.handler.js.

Commands: /start, /enroll <ET…> <VENUE> <DD-MM-YYYY>, /wl, /venue.
Deliberate fixes vs the original: invalid-input text says /enroll (was /reg);
the enroll window is today..today+7 inclusive by calendar date (moment's
isBetween(now, now+7d) on a midnight-parsed date rejected same-day dates).
"""
from __future__ import annotations

import asyncio
import hmac
import io
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from ..db.repository import RequestRepository, RequestRow
from ..services.bms_client import VenueSchedule, build_booking_url, format_show_line
from ..services.notify import resolve_listing
from ..services.screen_match import filter_shows
from ..services.seat_decoder import SeatSummary
from ..services.seat_image import render_seat_layout_png
from ..services.seat_map import format_seat_map
from ..services.time_match import filter_shows_by_time
from ..venues import VENUE_MESSAGES, VENUE_NAMES

log = logging.getLogger(__name__)

# Shown to anyone who hasn't unlocked (and to wrong-password attempts).
ACCESS_DENIED_MESSAGE = """\
Due to high demand, public access to this bot is currently disabled.
This bot is only enabled for internal use.

If you were given an access password, unlock with: /unlock <password>
Otherwise, please check back later."""

START_MESSAGE = """\
Available commands are:

/unlock <password> - Unlock access (only needed if asked for a password)

/track <venue_code> <date_string> <movie name...> - Watch a venue/date for
a movie by (fuzzy) name before it has an event code, e.g.
/track PRHN 17-12-2026 Avengers Doomsday screen:PCX watch:unblock

/wl - Get your waiting list (shows the id of each enrollment)

/delete <id> - Remove an enrollment from your waiting list, e.g. /delete 4

/seats <movie_code> <venue_code> <date_string> - Show seat availability
per showtime for a listed movie

/enroll <movie_code> <venue_code> <date_string> [seats:N] [cat:NAME]
[screen:TEXT] [time:HH:MM] [watch:unblock] - Enroll for notification
for given movie at given venue on given date.
Optional seats:N = alert only when N adjacent seats are available;
cat:NAME = only seats in that category (e.g. cat:GOLD);
screen:TEXT = only shows on a matching screen, e.g. screen:PCX or
screen:SCREEN 6 (fuzzy match on screen name/type);
time:HH:MM = only that showtime, e.g. time:12:55 or time:2:00PM;
watch:unblock = also alert whenever previously blocked seats become
available again after booking opens (enrollment stays active).

- Example Usage: /enroll ET00310790 PVKC 22-04-2021 seats:2 cat:GOLD screen:PCX
  time:20:30 watch:unblock

- Date string should be in DD-MM-YYYY format

- Movie Code is present in the URL of the movie's page on in.bookmyshow.com.

- Sample URL with movie code at end: https://in.bookmyshow.com/kochi/movies/spider-man-no-way-home/ET00310790"""

@dataclass(frozen=True)
class EnrollSpec:
    movie_code: str
    venue_code: str
    show_date: date
    min_adjacent_seats: int = 0
    seat_category: str = ""
    watch_unblock: bool = False
    screen_preference: str = ""
    time_preference: str = ""
    movie_query: str = ""  # /track fuzzy title query ('' = matched by event code)


def parse_enroll(
    text: str, today: date, command: str = "enroll"
) -> EnrollSpec | str:
    """Parse '/enroll ET… VENUE DD-MM-YYYY [seats:N] [cat:NAME] [screen:TEXT]
    [time:HH:MM] [watch:unblock]'. Also reused by /seats for its first four tokens.
    Returns an EnrollSpec or an error message string ready to send to the user.
    """
    usage = f"input should be /{command} MOVIECODE VENUECODE DATE"
    options_hint = "[seats:N] [cat:NAME] [screen:TEXT] [time:HH:MM] [watch:unblock]"
    parts = text.split()
    if len(parts) < 4:
        return f"Invalid Input. {usage}"
    _, movie_code, venue_code, date_str = parts[:4]
    if not movie_code.startswith("ET"):
        return f"Invalid Movie code. {usage}"
    if len(venue_code) != 4:
        return f"Invalid Venue code. {usage}"
    try:
        show_date = datetime.strptime(date_str, "%d-%m-%Y").date()
    except ValueError:
        return "Invalid date. date should be within 2 weeks from now. format(DD-MM-YYYY)"
    if not (today <= show_date <= today + timedelta(days=14)):
        return "Invalid date. date should be within 2 weeks from now. format(DD-MM-YYYY)"

    min_adjacent = 0
    category = ""
    watch_unblock = False
    screen_preference = ""
    time_preference = ""
    for token in parts[4:]:
        key, sep, value = token.partition(":")
        if not sep:
            return f"Invalid option '{token}'. {usage} {options_hint}"
        if key == "seats":
            try:
                min_adjacent = int(value)
            except ValueError:
                min_adjacent = 0
            if min_adjacent < 1:
                return "Invalid seats option. seats:N needs a positive number, e.g. seats:2"
        elif key == "cat":
            category = value.strip().upper()
            if not category:
                return "Invalid cat option. cat:NAME needs a category, e.g. cat:GOLD"
        elif key == "screen":
            screen_preference = value.strip()
            if not screen_preference:
                return "Invalid screen option. screen:TEXT needs a value, e.g. screen:PCX"
        elif key == "time":
            time_preference = value.strip()
            if not time_preference:
                return "Invalid time option. time:HH:MM needs a value, e.g. time:12:55"
        elif key == "watch":
            if value.strip().lower() != "unblock":
                return "Invalid watch option. watch:unblock is the only supported value"
            watch_unblock = True
        else:
            return f"Invalid option '{token}'. {usage} {options_hint}"
    return EnrollSpec(
        movie_code=movie_code,
        venue_code=venue_code,
        show_date=show_date,
        min_adjacent_seats=min_adjacent,
        seat_category=category,
        watch_unblock=watch_unblock,
        screen_preference=screen_preference,
        time_preference=time_preference,
    )


def _repo(context: ContextTypes.DEFAULT_TYPE) -> RequestRepository:
    return context.application.bot_data["repo"]


def _today(context: ContextTypes.DEFAULT_TYPE) -> date:
    provider: Callable[[], date] = context.application.bot_data.get(
        "today_provider", date.today
    )
    return provider()


def _bot_password(context: ContextTypes.DEFAULT_TYPE) -> str:
    return str(context.application.bot_data.get("bot_password", "") or "")


async def _is_authorized(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    """Gate check: open when no password configured; otherwise only chats
    that unlocked with /unlock <password> pass (everyone, including
    pre-existing users, must unlock). Scheduled alerts are unaffected."""
    if not _bot_password(context):
        return True
    return await _repo(context).is_authorized(chat_id)


async def _deny(update: Update) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(ACCESS_DENIED_MESSAGE)


async def unlock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """'/unlock <password>' — authorize this chat if the password matches."""
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None or message.text is None:
        return
    if not _bot_password(context):
        await message.reply_text("Access is open — no password needed. Send /start.")
        return
    if await _is_authorized(context, chat_id):
        await message.reply_text("You're already unlocked. Send /start to see commands.")
        return
    parts = message.text.split(maxsplit=1)
    supplied = parts[1].strip() if len(parts) == 2 else ""
    if supplied and hmac.compare_digest(supplied, _bot_password(context)):
        await _repo(context).authorize_chat(chat_id)
        log.info("unlocked chat_id=%s", chat_id)
        await message.reply_text("✅ Access unlocked. Send /start to see commands.")
        return
    await message.reply_text(ACCESS_DENIED_MESSAGE)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None:
        return
    if chat_id is not None and not await _is_authorized(context, chat_id):
        await _deny(update)
        return
    await message.reply_text(START_MESSAGE)


async def enroll(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None or message.text is None:
        return
    if not await _is_authorized(context, chat_id):
        await _deny(update)
        return
    parsed = parse_enroll(message.text, _today(context))
    if isinstance(parsed, str):
        await message.reply_text(parsed)
        return
    repo = _repo(context)
    try:
        if await repo.exists(
            chat_id,
            parsed.movie_code,
            parsed.venue_code,
            parsed.show_date,
            parsed.min_adjacent_seats,
            parsed.seat_category,
            parsed.watch_unblock,
            parsed.screen_preference,
            parsed.time_preference,
        ):
            await message.reply_text("Already Exist")
            return
        await repo.create(
            chat_id,
            parsed.movie_code,
            parsed.venue_code,
            parsed.show_date,
            parsed.min_adjacent_seats,
            parsed.seat_category,
            parsed.watch_unblock,
            parsed.screen_preference,
            parsed.time_preference,
        )
    except Exception:  # noqa: BLE001 - original swallowed errors silently
        log.exception("enroll failed chat_id=%s", chat_id)
        return
    await message.reply_text("Registerd movie")


_FLAG_KEYS = ("seats:", "cat:", "screen:", "time:", "watch:")


def parse_track(text: str, today: date) -> EnrollSpec | str:
    """Parse '/track VENUE DD-MM-YYYY <movie name...> [flags...]'.

    The name is every remaining token except trailing key:value flags
    (seats:/cat:/screen:/time:/watch:), which are parsed like /enroll's.
    """
    usage = "input should be /track VENUE DATE MOVIE_NAME"
    parts = text.split()
    if len(parts) < 4:
        return f"Invalid Input. {usage}"
    _, venue_code, date_str = parts[0], parts[1], parts[2]
    if len(venue_code) != 4:
        return f"Invalid Venue code. {usage}"
    try:
        show_date = datetime.strptime(date_str, "%d-%m-%Y").date()
    except ValueError:
        return "Invalid date. date should be within 2 weeks from now. format(DD-MM-YYYY)"
    if not (today <= show_date <= today + timedelta(days=14)):
        return "Invalid date. date should be within 2 weeks from now. format(DD-MM-YYYY)"

    rest = parts[3:]
    name_tokens: list[str] = []
    flag_tokens: list[str] = []
    for token in rest:
        if token.lower().startswith(_FLAG_KEYS):
            flag_tokens.append(token)
        elif flag_tokens:
            return (
                f"Invalid option '{token}'. {usage} [seats:N] [cat:NAME] "
                "[screen:TEXT] [time:HH:MM] [watch:unblock]"
            )
        else:
            name_tokens.append(token)
    if not name_tokens:
        return f"Invalid Input. {usage} — movie name is missing"

    # Reuse /enroll option parsing on the flag tail via a synthetic command.
    synthetic = " ".join(["/enroll", "ET00000000", venue_code, date_str, *flag_tokens])
    parsed = parse_enroll(synthetic, today, command="track")
    if isinstance(parsed, str):
        return parsed
    return EnrollSpec(
        movie_code="",
        venue_code=venue_code,
        show_date=show_date,
        min_adjacent_seats=parsed.min_adjacent_seats,
        seat_category=parsed.seat_category,
        watch_unblock=parsed.watch_unblock,
        screen_preference=parsed.screen_preference,
        time_preference=parsed.time_preference,
        movie_query=" ".join(name_tokens),
    )


async def track(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """'/track VENUE DD-MM-YYYY <movie name...>' — fuzzy-watch a venue/date
    for a movie that may not be listed yet (no event code needed)."""
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None or message.text is None:
        return
    if not await _is_authorized(context, chat_id):
        await _deny(update)
        return
    parsed = parse_track(message.text, _today(context))
    if isinstance(parsed, str):
        await message.reply_text(parsed)
        return
    repo = _repo(context)
    try:
        if await repo.exists(
            chat_id,
            parsed.movie_code,
            parsed.venue_code,
            parsed.show_date,
            parsed.min_adjacent_seats,
            parsed.seat_category,
            parsed.watch_unblock,
            parsed.screen_preference,
            parsed.time_preference,
            parsed.movie_query,
        ):
            await message.reply_text("Already Exist")
            return
        await repo.create(
            chat_id,
            parsed.movie_code,
            parsed.venue_code,
            parsed.show_date,
            parsed.min_adjacent_seats,
            parsed.seat_category,
            parsed.watch_unblock,
            parsed.screen_preference,
            parsed.time_preference,
            parsed.movie_query,
        )
    except Exception:  # noqa: BLE001
        log.exception("track failed chat_id=%s", chat_id)
        return
    await message.reply_text(
        f"Tracking '{parsed.movie_query}' at {parsed.venue_code} on "
        f"{parsed.show_date.strftime('%d-%m-%Y')}. "
        "You'll be notified when a matching movie is listed."
    )


async def waiting_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None:
        return
    if not await _is_authorized(context, chat_id):
        await _deny(update)
        return
    try:
        rows = await _repo(context).list_for_chat(chat_id)
    except Exception:  # noqa: BLE001
        log.exception("waiting list failed chat_id=%s", chat_id)
        return
    schedules = await _fetch_schedules(context, rows)
    for chunk in format_waiting_list_messages(rows, schedules):
        await message.reply_text(chunk)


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


def _format_waiting_list_entry(
    r: RequestRow, schedule: VenueSchedule | None
) -> str:
    """One /wl entry: title, preference tags, watch state, matching shows only."""
    listing = resolve_listing(schedule, r) if schedule else None
    venue_name = (
        (schedule.venue_name if schedule else "")
        or VENUE_NAMES.get(r.venue_code)
        or ""
    )
    venue = f"{venue_name} ({r.venue_code})" if venue_name else r.venue_code
    when = r.date.strftime("%d %b %Y")

    tags: list[str] = []
    if r.movie_query:
        tags.append(f"track:{r.movie_query}")
    if r.min_adjacent_seats > 0:
        tags.append(f"seats:{r.min_adjacent_seats}")
    if r.seat_category:
        tags.append(f"cat:{r.seat_category}")
    if r.screen_preference:
        tags.append(f"screen:{r.screen_preference}")
    if r.time_preference:
        tags.append(f"time:{r.time_preference}")
    if r.watch_unblock:
        tags.append("🔓 unblock watch")
    tag_text = f" [{', '.join(tags)}]" if tags else ""

    if r.watch_unblock and r.opening_alerted:
        state = "Watching for seat releases"
    elif r.watch_unblock:
        state = "Waiting for booking to open (then watching for releases)"
    elif listing is not None:
        state = "Watching"
    else:
        state = "Waiting for listing"

    if listing is not None and listing.title:
        heading = f"{listing.title} ({r.movie_code})"
        if listing.subtitle:
            heading += f" — {listing.subtitle}"
        lines = [f"#{r.id} {heading} at {venue} on {when}{tag_text}", f"   {state}"]
        shows = filter_shows(listing.shows, listing, r.screen_preference)
        shows = filter_shows_by_time(shows, r.time_preference)
        if listing.shows and not shows and (r.screen_preference or r.time_preference):
            lines.append("   Shows: none matching your filters yet")
        elif shows:
            lines.append("   Shows:")
            for show in shows:
                label = show.time
                detail = show.attributes or show.screen
                if detail:
                    label += f" ({detail})"
                lines.append(f"   • {label}")
        elif listing.show_times:
            lines.append(f"   Shows: {', '.join(listing.show_times)}")
        return "\n".join(lines)
    return f"#{r.id} {r.movie_code} at {venue} on {when}{tag_text}\n   {state}"


def format_waiting_list(
    rows: list[RequestRow],
    schedules: dict[tuple[str, date], VenueSchedule | None] | None = None,
) -> str:
    """Human-readable /wl output (was a raw JSON dump in the Node version).

    Entries show every active preference (seats/cat/screen/time/unblock),
    the watch state, and only the showtimes matching the enrollment's
    screen/time filters. Use format_waiting_list_messages() for sending
    (it paginates under Telegram's 4096-char limit).
    """
    if not rows:
        return "Your waiting list is empty."
    blocks = [
        _format_waiting_list_entry(r, (schedules or {}).get((r.venue_code, r.date)))
        for r in rows
    ]
    return "Your waiting list:\n\n" + "\n\n".join(blocks) + "\n\nRemove one with /delete <id>"


def format_waiting_list_messages(
    rows: list[RequestRow],
    schedules: dict[tuple[str, date], VenueSchedule | None] | None = None,
    limit: int = 4000,
) -> list[str]:
    """format_waiting_list() paginated into <=limit-char Telegram messages."""
    if not rows:
        return ["Your waiting list is empty."]
    footer = "Remove one with /delete <id>"
    header = "Your waiting list:"
    blocks = [
        _format_waiting_list_entry(r, (schedules or {}).get((r.venue_code, r.date)))
        for r in rows
    ]
    messages: list[str] = []
    current = header
    for block in blocks:
        candidate = f"{current}\n\n{block}"
        if len(candidate) > limit and current != header:
            messages.append(current)
            current = block
        else:
            current = candidate
    tail = f"{current}\n\n{footer}"
    if len(tail) <= limit:
        messages.append(tail)
    else:
        messages.append(current)
        messages.append(footer)
    return messages


async def delete_enrollment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """'/delete <id>' (alias /cancel) — remove one of the user's enrollments."""
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None or message.text is None:
        return
    if not await _is_authorized(context, chat_id):
        await _deny(update)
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


def _normalize_time(value: str) -> str:
    """'11:00 AM' / '11:00' / '14:00' -> '11:00' (24h HH:MM) for matching."""
    import re

    m = re.search(r"(\d{1,2}):(\d{2})\s*([AaPp][Mm])?", value)
    if not m:
        return "".join(value.split()).upper()
    hour, minute = int(m.group(1)), int(m.group(2))
    suffix = (m.group(3) or "").upper()
    if suffix == "PM" and hour < 12:
        hour += 12
    elif suffix == "AM" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


async def seats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """'/seats ET… VENUE DD-MM-YYYY [HH:MM]' — availability, or a seat map
    for one showtime when the optional time token is given."""
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None or message.text is None:
        return
    if not await _is_authorized(context, chat_id):
        await _deny(update)
        return
    parts = message.text.split()
    time_arg = parts[4] if len(parts) >= 5 else ""
    parsed = parse_enroll(" ".join(parts[:4]), _today(context), command="seats")
    if isinstance(parsed, str):
        await message.reply_text(parsed)
        return
    movie_code, venue_code, show_date = (
        parsed.movie_code,
        parsed.venue_code,
        parsed.show_date,
    )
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
    venue = schedule.venue_name or VENUE_NAMES.get(venue_code) or venue_code

    if time_arg:
        wanted = _normalize_time(time_arg)
        show = next(
            (s for s in listing.shows if _normalize_time(s.time) == wanted), None
        )
        if show is None:
            times = ", ".join(s.time for s in listing.shows) or "(no showtimes)"
            await message.reply_text(
                f"No show at '{time_arg}' for {movie_code}. Available showtimes: {times}"
            )
            return
        layout_rows = await bms.fetch_seat_layout_rows(show.session_id, venue_code)
        if layout_rows is None:
            await message.reply_text(
                f"Seat info unavailable for {show.time} right now. Try again in a bit."
            )
            return
        layout = tuple(s for row in layout_rows for s in row.seats)
        summary = SeatSummary.from_seats(layout)
        date_label = show_date.strftime("%d %b %Y")
        booking_url = ""
        if show.session_id:
            booking_url = build_booking_url(
                bms.city_slug, movie_code, venue_code, show.session_id, show_date
            )
        try:
            png = render_seat_layout_png(
                listing=listing,
                show=show,
                venue_name=venue,
                venue_code=venue_code,
                show_date_label=date_label,
                seats=layout,
                summary=summary,
                rows=layout_rows,
            )
            heading = f"🎬 {listing.title or movie_code} ({movie_code})"
            if listing.subtitle:
                heading += f" — {listing.subtitle}"
            caption_lines = [
                heading,
                f"{venue} ({venue_code}) on {date_label} · {show.time}"
                + (f" ({show.screen})" if show.screen else ""),
                f"{summary.available}/{summary.total} seats available",
                "🟩 available · ⬛ booked · 🟧 unknown (pinch to zoom)",
            ]
            if booking_url:
                caption_lines.append(f"🎟 Book now: {booking_url}")
            caption = "\n".join(caption_lines)
            await message.reply_photo(photo=io.BytesIO(png), caption=caption)
        except Exception:  # noqa: BLE001 - fall back to the text seat map
            log.exception("seat image render failed; falling back to text map")
            for chunk in format_seat_map(
                listing=listing,
                show=show,
                venue_name=venue,
                venue_code=venue_code,
                show_date_label=date_label,
                seats=layout,
                summary=summary,
                booking_url=booking_url,
            ):
                await message.reply_text(chunk, parse_mode=ParseMode.HTML)
        return

    summaries = await bms.fetch_seat_summaries(listing, venue_code)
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
            if show.session_id:
                url = build_booking_url(
                    bms.city_slug, movie_code, venue_code, show.session_id, show_date
                )
                lines.append(f"🎟 {url}")
    elif listing.show_times:
        lines.append(f"Showtimes: {', '.join(listing.show_times)}")
    await message.reply_text("\n".join(lines))


async def venue_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if message is None or chat_id is None:
        return
    if not await _is_authorized(context, chat_id):
        await _deny(update)
        return
    for part in VENUE_MESSAGES:
        await message.reply_text(part)
