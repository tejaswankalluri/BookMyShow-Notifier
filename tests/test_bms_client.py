from datetime import date
from typing import Any

from bms_notifier.config import Settings
from bms_notifier.services.bms_client import (
    BmsClient,
    build_booking_url,
    is_challenge,
    parse_event_codes,
    parse_schedule,
)

TODAY = date(2026, 12, 13)


class FakeResponse:
    def __init__(self, status: int = 200, payload: Any = None, headers: dict | None = None,
                 content: bytes = b"{}") -> None:
        self.status_code = status
        self._payload = payload
        self.headers = headers or {"content-type": "application/json; charset=utf-8"}
        self.content = content

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, response: FakeResponse | None = None, exc: Exception | None = None) -> None:
        self.response = response
        self.exc = exc
        self.calls: list[dict] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        if self.exc:
            raise self.exc
        assert self.response is not None
        return self.response

    async def close(self) -> None:
        pass


def _client(session: FakeSession) -> BmsClient:
    return BmsClient(Settings(telegram_bot_token="x:test"), session=session)


def test_build_booking_url() -> None:
    assert build_booking_url("hyderabad", "ET00526528", "PRHN", "260233", TODAY) == (
        "https://in.bookmyshow.com/movies/hyderabad/seat-layout/"
        "ET00526528/PRHN/260233/20261213"
    )


def test_parse_event_codes_from_fixture(venue_payload: dict) -> None:
    codes = parse_event_codes(venue_payload)
    assert "ET00526528" in codes
    assert len(codes) == 3


def test_parse_schedule_from_fixture(venue_payload: dict) -> None:
    schedule = parse_schedule(venue_payload)
    assert schedule is not None
    assert schedule.venue_name == "Prasads Multiplex: Hyderabad"
    listing = schedule.find("ET00526528")
    assert listing is not None
    assert listing.title == "Idupu Kayitham"
    assert listing.language == "Telugu"
    assert listing.dimension == "2D"
    assert listing.subtitle == "Telugu · 2D"
    assert listing.show_times[:2] == ("11:00 AM", "02:00 PM")
    assert listing.shows[0].time == "11:00 AM"
    assert listing.shows[0].session_id == "260233"
    assert schedule.find("ET99999999") is None
    assert parse_schedule(None) is None
    assert parse_schedule({}) is None


async def test_fetch_schedule_via_session(venue_payload: dict) -> None:
    client = _client(FakeSession(FakeResponse(payload=venue_payload)))
    schedule = await client.fetch_schedule("PRHN", TODAY)
    assert schedule is not None
    assert schedule.find("ET00526528") is not None


def test_parse_event_codes_garbage() -> None:
    assert parse_event_codes(None) == set()
    assert parse_event_codes({}) == set()
    assert parse_event_codes({"ShowDetails": []}) == set()
    payload = {"ShowDetails": [{"Event": [{"ChildEvents": [{"EventCode": "ET1"}]}]}]}
    assert parse_event_codes(payload) == {"ET1"}
    assert parse_event_codes({"ShowDetails": [{"Event": [{"ChildEvents": [{}]}]}]}) == set()


def test_is_challenge() -> None:
    assert is_challenge(403, {"cf-mitigated": "challenge"}, "")
    assert is_challenge(403, {}, "Just a moment... checking your browser")
    assert not is_challenge(200, {}, "{}")
    assert not is_challenge(403, {}, "some other error")


async def test_check_booking_matches_fixture(venue_payload: dict) -> None:
    session = FakeSession(FakeResponse(payload=venue_payload))
    client = _client(session)
    assert await client.check_booking("ET00526528", "PRHN", TODAY) is True
    assert await client.check_booking("ET99999999", "PRHN", TODAY) is False
    # v3 URL + params + impersonation wired correctly
    call = session.calls[0]
    assert call["url"].endswith("/api/v3/mobile/showtimes/byvenue")
    assert call["params"] == {"venueCode": "PRHN", "dateCode": "20261213", "regionCode": "HYD"}
    assert call["impersonate"] == "chrome"
    assert call["headers"]["x-app-code"] == "WEBV2"


async def test_challenge_returns_unknown_not_empty() -> None:
    session = FakeSession(FakeResponse(
        status=403, headers={"content-type": "text/html"},
        content=b"Just a moment... verify you are human",
    ))
    client = _client(session)
    assert await client.fetch_event_codes("PRHN", TODAY) is None
    assert await client.check_booking("ET1", "PRHN", TODAY) is False


async def test_transport_error_returns_unknown() -> None:
    client = _client(FakeSession(exc=ConnectionError("boom")))
    assert await client.fetch_event_codes("PRHN", TODAY) is None


def _encrypted_seat_data() -> str:
    import base64

    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    from bms_notifier.services.seat_decoder import SEAT_LAYOUT_ENCRYPTION_KEY

    plaintext = "GOLD:A:0000000003||1:N:A1011+47:A2012+46:A3013+45|"
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext.encode()) + padder.finalize()
    encryptor = Cipher(
        algorithms.AES(SEAT_LAYOUT_ENCRYPTION_KEY), modes.CBC(bytes(16))
    ).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode()


async def test_fetch_seats_decodes_and_summarizes() -> None:
    payload = {"BookMyShow": {"blnSuccess": "true", "strData": _encrypted_seat_data()}}
    session = FakeSession(FakeResponse(payload=payload))
    client = _client(session)
    summary = await client.fetch_seats("260233", "PRHN")
    assert summary is not None
    assert summary.total == 3
    assert summary.available == 1
    assert summary.by_category == {"GOLD": 1}
    call = session.calls[0]
    assert call["url"].endswith("/doTrans.aspx")
    assert call["data"]["strCommand"] == "GETSEATLAYOUT"
    assert call["data"]["strParam1"] == "260233"
    assert call["data"]["strVenueCode"] == "PRHN"


class SequencedSession:
    """Challenge on chrome, success (fixture) on firefox."""

    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[dict] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        if kwargs.get("impersonate") == "chrome":
            return FakeResponse(
                status=403, headers={"content-type": "text/html"},
                content=b"Just a moment... checking your browser",
            )
        return FakeResponse(payload=self.payload)

    async def close(self) -> None:
        pass


async def test_challenge_fallback_to_next_impersonate(venue_payload: dict) -> None:
    session = SequencedSession(venue_payload)
    client = BmsClient(
        Settings(telegram_bot_token="x:test", bms_impersonate="chrome",
                 bms_impersonate_fallbacks=("firefox", "safari")),
        session=session,
    )
    codes = await client.fetch_event_codes("PRHN", TODAY)
    assert codes is not None and "ET00526528" in codes
    assert [c["impersonate"] for c in session.calls] == ["chrome", "firefox"]


async def test_all_challenged_sets_cooldown(venue_payload: dict) -> None:
    challenge = FakeResponse(
        status=403, headers={"content-type": "text/html"},
        content=b"Just a moment...",
    )

    class AlwaysChallenge(FakeSession):
        async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
            self.calls.append({"method": method, "url": url, **kwargs})
            return challenge

    session = AlwaysChallenge()
    client = BmsClient(
        Settings(telegram_bot_token="x:test", bms_impersonate="chrome",
                 bms_impersonate_fallbacks=("firefox",),
                 bms_challenge_cooldown_seconds=300),
        session=session,
    )
    assert await client.fetch_event_codes("PRHN", TODAY) is None
    calls_after_first = len(session.calls)
    assert calls_after_first == 2  # chrome + firefox
    # Cooldown: no further network attempts
    assert await client.fetch_event_codes("PRHN", TODAY) is None
    assert len(session.calls) == calls_after_first


async def test_fetch_seat_layout_returns_decoded_seats() -> None:
    payload = {"BookMyShow": {"blnSuccess": True, "strData": _encrypted_seat_data()}}
    client = _client(FakeSession(FakeResponse(payload=payload)))
    seats = await client.fetch_seat_layout("260233", "PRHN")
    assert seats is not None
    assert [s.label for s in seats] == ["N45", "N46", "N47"]


async def test_fetch_seat_layout_rows_preserves_order_and_positions() -> None:
    payload = {"BookMyShow": {"blnSuccess": True, "strData": _encrypted_seat_data()}}
    client = _client(FakeSession(FakeResponse(payload=payload)))
    rows = await client.fetch_seat_layout_rows("260233", "PRHN")
    assert rows is not None
    assert [r.label for r in rows] == ["N"]
    # Stream order (positions 0,1,2), not numeric-label order
    assert [(s.number, s.position) for s in rows[0].seats] == [
        ("47", 0), ("46", 1), ("45", 2),
    ]


async def test_fetch_seats_failures_return_none() -> None:
    # blnSuccess false
    payload = {"BookMyShow": {"blnSuccess": "false", "strData": None}}
    client = _client(FakeSession(FakeResponse(payload=payload)))
    assert await client.fetch_seats("260233", "PRHN") is None
    # corrupt strData
    payload = {"BookMyShow": {"blnSuccess": True, "strData": "!!!not-base64!!!"}}
    client = _client(FakeSession(FakeResponse(payload=payload)))
    assert await client.fetch_seats("260233", "PRHN") is None
    # transport error
    client = _client(FakeSession(exc=ConnectionError("boom")))
    assert await client.fetch_seats("260233", "PRHN") is None
    # no session id: no request made
    session = FakeSession(FakeResponse(payload=payload))
    assert await _client(session).fetch_seats("", "PRHN") is None
    assert session.calls == []
