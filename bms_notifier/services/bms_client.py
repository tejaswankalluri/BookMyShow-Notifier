"""BookMyShow venue-showtimes client via curl_cffi fingerprint transport.

Replaces puppeter/ entirely: the old code launched headless Chromium just to
open a JSON URL. The /tmp/opencode spike (curl_cffi 0.17.1, impersonate=
"chrome") proved the v3 endpoint below returns 200 JSON directly, while
plain httpx/HTTP2 gets a Cloudflare 403 challenge.

Old (v2, via Puppeteer):  /api/v2/mobile/showtimes/byvenue
    ?appCode=MOBAND2&appVersion=12.0.7&venueCode=..&dateCode=..
New (v3, direct):         /api/v3/mobile/showtimes/byvenue
    ?venueCode=..&dateCode=..&regionCode=HYD
    + x-app-code/x-region-code/x-region-slug headers
Response shape is unchanged: ShowDetails[0].Event[].ChildEvents[].EventCode.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

from curl_cffi.requests import AsyncSession

from ..config import Settings
from .seat_decoder import SeatLayoutDecodeError, SeatSummary, decode_seats

log = logging.getLogger(__name__)

VENUE_API_URL = "https://in.bookmyshow.com/api/v3/mobile/showtimes/byvenue"
SEAT_SERVICE_URL = "https://services-in.bookmyshow.com/doTrans.aspx"

_CHALLENGE_MARKERS = (
    "just a moment",
    "checking your browser",
    "verify you are human",
    "you have been blocked",
    "attention required",
)


@dataclass(frozen=True)
class ShowInfo:
    """One showtime of a movie variant."""

    time: str
    session_id: str = ""
    screen: str = ""


@dataclass(frozen=True)
class MovieListing:
    """One movie variant (ChildEvent) in a venue schedule."""

    event_code: str
    title: str
    language: str = ""
    dimension: str = ""
    show_times: tuple[str, ...] = ()
    shows: tuple[ShowInfo, ...] = ()

    @property
    def subtitle(self) -> str:
        """'Telugu · 2D' style suffix, empty when unknown."""
        return " · ".join(p for p in (self.language, self.dimension) if p)


@dataclass(frozen=True)
class VenueSchedule:
    venue_name: str
    movies: tuple[MovieListing, ...]

    def find(self, movie_code: str) -> MovieListing | None:
        return next((m for m in self.movies if m.event_code == movie_code), None)


def format_show_line(show: ShowInfo, summary: SeatSummary | None) -> str:
    """'11:00 AM (SCREEN 2): 38 seats available' (seat part omitted if unknown)."""
    label = show.time + (f" ({show.screen})" if show.screen else "")
    if summary is None:
        return label
    if summary.available == 0:
        return f"{label}: no seats available"
    noun = "seat" if summary.available == 1 else "seats"
    return f"{label}: {summary.available} {noun} available"


def _first_detail(payload: Any) -> dict | None:
    if not isinstance(payload, dict):
        return None
    details = payload.get("ShowDetails") or []
    if isinstance(details, list) and details and isinstance(details[0], dict):
        return details[0]
    return None


def parse_schedule(payload: Any) -> VenueSchedule | None:
    """Parse venue name + movie listings (title/language/dimension/showtimes)."""
    detail = _first_detail(payload)
    if detail is None:
        return None
    venues = detail.get("Venues") or {}
    venue_name = str(venues.get("VenueName") or "") if isinstance(venues, dict) else ""
    movies: list[MovieListing] = []
    for event in detail.get("Event") or []:
        if not isinstance(event, dict):
            continue
        title = str(event.get("EventTitle") or "").strip()
        for child in event.get("ChildEvents") or []:
            if not isinstance(child, dict):
                continue
            code = str(child.get("EventCode") or "").strip()
            if not code:
                continue
            shows: list[ShowInfo] = []
            for show in child.get("ShowTimes") or []:
                if not isinstance(show, dict):
                    continue
                t = str(show.get("ShowTime") or "").strip()
                if not t:
                    continue
                shows.append(
                    ShowInfo(
                        time=t,
                        session_id=str(show.get("SessionId") or "").strip(),
                        screen=str(show.get("ScreenName") or "").strip(),
                    )
                )
            times = tuple(dict.fromkeys(s.time for s in shows))
            movies.append(
                MovieListing(
                    event_code=code,
                    title=title or str(child.get("EventName") or "").strip(),
                    language=str(child.get("EventLanguage") or "").strip(),
                    dimension=str(child.get("EventDimension") or "").strip(),
                    show_times=times,
                    shows=tuple(shows),
                )
            )
    return VenueSchedule(venue_name=venue_name, movies=tuple(movies))


def parse_event_codes(payload: Any) -> set[str]:
    """Extract EventCode values from a byvenue payload (defensive)."""
    codes: set[str] = set()
    if not isinstance(payload, dict):
        return codes
    details_list = payload.get("ShowDetails") or []
    if not details_list or not isinstance(details_list, list):
        return codes
    first = details_list[0]
    if not isinstance(first, dict):
        return codes
    for event in first.get("Event") or []:
        if not isinstance(event, dict):
            continue
        for child in event.get("ChildEvents") or []:
            if isinstance(child, dict):
                code = child.get("EventCode")
                if code:
                    codes.add(str(code))
    return codes


def is_challenge(status: int, headers: Any, body_prefix: str) -> bool:
    """Heuristic Cloudflare challenge detection (mirrors spike.py classify)."""
    try:
        mitigated = headers.get("cf-mitigated", "")
    except AttributeError:
        mitigated = ""
    if str(mitigated).lower() == "challenge":
        return True
    low = body_prefix[:4000].lower()
    return status in (403, 429) and any(m in low for m in _CHALLENGE_MARKERS)


class BmsClient:
    """One shared curl_cffi session; cookies stay in-memory only."""

    def __init__(self, settings: Settings, session: Any | None = None) -> None:
        self._settings = settings
        self._session = session if session is not None else AsyncSession(
            timeout=settings.bms_timeout_seconds
        )

    async def aclose(self) -> None:
        await self._session.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Referer": "https://in.bookmyshow.com/",
            "x-app-code": "WEBV2",
            "x-region-code": self._settings.bms_region_code,
            "x-region-slug": self._settings.bms_region_slug,
            "Accept": "application/json",
        }

    async def fetch_schedule(
        self, venue_code: str, show_date: date
    ) -> VenueSchedule | None:
        """Venue schedule incl. movie titles/showtimes, or None when unknown."""
        payload = await self._get_payload(venue_code, show_date)
        return parse_schedule(payload) if payload is not None else None

    async def fetch_event_codes(self, venue_code: str, show_date: date) -> set[str] | None:
        """Return EventCodes for venue/date, or None on any transport/challenge failure.

        None (not an empty set) means "unknown" so callers never notify/delete
        a watch based on a blocked or malformed response.
        """
        payload = await self._get_payload(venue_code, show_date)
        return parse_event_codes(payload) if payload is not None else None

    async def _get_payload(self, venue_code: str, show_date: date) -> Any | None:
        params = {
            "venueCode": venue_code,
            "dateCode": show_date.strftime("%Y%m%d"),
            "regionCode": self._settings.bms_region_code,
        }
        try:
            response = await self._session.request(
                "GET",
                VENUE_API_URL,
                headers=self._headers(),
                params=params,
                impersonate=self._settings.bms_impersonate,
                timeout=self._settings.bms_timeout_seconds,
                allow_redirects=True,
            )
        except Exception as exc:  # noqa: BLE001 - logged, treated as unknown
            log.warning("bms request failed venue=%s date=%s: %s: %s",
                        venue_code, params["dateCode"], type(exc).__name__, exc)
            return None

        body_prefix = response.content[:4000].decode("utf-8", errors="ignore")
        content_type = str(response.headers.get("content-type", "")).lower()
        if response.status_code != 200 or "json" not in content_type:
            challenge = is_challenge(response.status_code, response.headers, body_prefix)
            log.warning(
                "bms non-JSON response venue=%s date=%s status=%s challenge=%s ct=%s",
                venue_code, params["dateCode"], response.status_code, challenge,
                content_type[:40],
            )
            return None
        try:
            return response.json()
        except ValueError:
            log.warning("bms response not JSON venue=%s date=%s", venue_code, params["dateCode"])
            return None

    async def check_booking(self, movie_code: str, venue_code: str, show_date: date) -> bool:
        """True iff `movie_code` is listed for venue/date (port of checkBooking)."""
        codes = await self.fetch_event_codes(venue_code, show_date)
        if codes is None:
            return False
        return movie_code in codes

    async def fetch_seats(self, session_id: str, venue_code: str) -> SeatSummary | None:
        """Seat availability for one show, or None when unknown/unavailable.

        POST GETSEATLAYOUT to the seat service with the same curl_cffi
        impersonation as the venue API (proven in the spike). The response
        `strData` is decrypted by services/seat_decoder.py.
        """
        if not session_id:
            return None
        fields = {
            "lngTransactionIdentifier": "0",
            "strAppCode": "WEB",
            "strCommand": "GETSEATLAYOUT",
            "strFormat": "json",
            "strParam1": session_id,
            "strParam10": "",
            "strParam2": "WEB",
            "strParam3": "",
            "strParam4": "",
            "strParam5": "Y",
            "strParam6": "N",
            "strParam7": "N",
            "strParam8": "",
            "strParam9": "",
            "strVenueCode": venue_code,
        }
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://in.bookmyshow.com",
            "Referer": "https://in.bookmyshow.com/",
            "x-app-code": "WEB",
            "x-location-selection": "manual",
            "x-region-code": self._settings.bms_region_code,
            "x-region-slug": self._settings.bms_region_slug,
        }
        try:
            response = await self._session.request(
                "POST",
                SEAT_SERVICE_URL,
                headers=headers,
                data=fields,
                impersonate=self._settings.bms_impersonate,
                timeout=self._settings.bms_timeout_seconds,
                allow_redirects=True,
            )
        except Exception as exc:  # noqa: BLE001 - logged, treated as unknown
            log.warning("seat request failed venue=%s session=%s: %s: %s",
                        venue_code, session_id, type(exc).__name__, exc)
            return None
        content_type = str(response.headers.get("content-type", "")).lower()
        if response.status_code != 200 or "json" not in content_type:
            body_prefix = response.content[:4000].decode("utf-8", errors="ignore")
            log.warning(
                "seat non-JSON response venue=%s session=%s status=%s challenge=%s",
                venue_code, session_id, response.status_code,
                is_challenge(response.status_code, response.headers, body_prefix),
            )
            return None
        try:
            payload = response.json()
            result = payload["BookMyShow"]
            success = str(result.get("blnSuccess")).lower() == "true"
            encoded = result.get("strData")
        except (KeyError, TypeError, ValueError, AttributeError):
            log.warning("seat response has unexpected envelope venue=%s", venue_code)
            return None
        if not success or not encoded:
            return None
        try:
            seats = decode_seats(str(encoded))
        except SeatLayoutDecodeError as exc:
            log.warning("seat decode failed venue=%s session=%s: %s",
                        venue_code, session_id, exc)
            return None
        return SeatSummary.from_seats(seats)

    async def fetch_seat_summaries(
        self, listing: MovieListing, venue_code: str, limit: int = 8
    ) -> dict[str, SeatSummary | None]:
        """Best-effort seat summary per show (session_id -> summary | None)."""
        shows = [s for s in listing.shows if s.session_id][:limit]
        if not shows:
            return {}
        results = await asyncio.gather(
            *(self.fetch_seats(s.session_id, venue_code) for s in shows),
            return_exceptions=True,
        )
        summaries: dict[str, SeatSummary | None] = {}
        for show, result in zip(shows, results, strict=True):
            if isinstance(result, BaseException):
                log.warning("seat summary failed session=%s: %r", show.session_id, result)
                summaries[show.session_id] = None
            else:
                summaries[show.session_id] = result
        return summaries
