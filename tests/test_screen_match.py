from bms_notifier.services.bms_client import MovieListing, ShowInfo
from bms_notifier.services.screen_match import filter_shows, show_matches_screen

LISTING = MovieListing(
    event_code="ET1", title="Movie", language="Telugu", dimension="2D"
)
PCX = ShowInfo(
    time="11:00 AM", session_id="s6", screen="SCREEN 6", attributes="PCX Screen"
)
DOLBY = ShowInfo(
    time="02:00 PM", session_id="s1", screen="SCREEN 1", attributes="Dolby Cinema"
)
BARCO = ShowInfo(
    time="05:00 PM", session_id="s4", screen="SCREEN 4",
    attributes="BARCO 4K SMART LASER",
)
PLAIN = ShowInfo(time="08:00 PM", session_id="s2", screen="SCREEN 2", attributes="")


def test_empty_preference_matches_all() -> None:
    assert show_matches_screen(PLAIN, LISTING, "")
    assert filter_shows((PCX, PLAIN), LISTING, "") == (PCX, PLAIN)


def test_type_match() -> None:
    assert show_matches_screen(PCX, LISTING, "PCX")
    assert not show_matches_screen(PLAIN, LISTING, "PCX")
    assert show_matches_screen(DOLBY, LISTING, "Dolby Cinema")
    assert not show_matches_screen(BARCO, LISTING, "Dolby Cinema")


def test_screen_number_match() -> None:
    assert show_matches_screen(PCX, LISTING, "SCREEN 6")
    assert show_matches_screen(PCX, LISTING, "screen 6")
    assert not show_matches_screen(PCX, LISTING, "SCREEN 4")


def test_digit_tokens_must_match_exactly() -> None:
    assert not show_matches_screen(PLAIN, LISTING, "SCREEN 12")
    assert show_matches_screen(BARCO, LISTING, "4K")
    assert not show_matches_screen(PLAIN, LISTING, "4K")


def test_filter_keeps_only_matching() -> None:
    shows = (PCX, DOLBY, BARCO, PLAIN)
    assert filter_shows(shows, LISTING, "PCX") == (PCX,)
    assert filter_shows(shows, LISTING, "laser") == (BARCO,)
    assert filter_shows(shows, LISTING, "IMAX") == ()
