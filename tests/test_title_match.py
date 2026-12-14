from bms_notifier.services.bms_client import MovieListing
from bms_notifier.services.title_match import find_by_title, title_matches

DOOM = MovieListing(event_code="ET00526336", title="Avengers: Doomsday")
DUNE = MovieListing(event_code="ET00526401", title="Dune: Part Three")
MOVIES = (DOOM, DUNE)


def test_substring_and_fuzzy() -> None:
    assert title_matches("avengers doomsday", "Avengers: Doomsday")
    assert title_matches("Avengers Doomsday", "Avengers: Doomsday")
    assert title_matches("dune part three", "Dune: Part Three")
    assert title_matches("doomsday", "Avengers: Doomsday")
    assert not title_matches("spider man", "Avengers: Doomsday")


def test_digit_tokens_exact() -> None:
    # '3' is not 'three' — digit-bearing tokens must match exactly.
    assert not title_matches("dune part 3", "Dune: Part Three")


def test_find_by_title() -> None:
    assert find_by_title(MOVIES, "avengers doomsday") is DOOM
    assert find_by_title(MOVIES, "dune") is DUNE
    assert find_by_title(MOVIES, "nonexistent film") is None
    assert find_by_title(MOVIES, "") is None
