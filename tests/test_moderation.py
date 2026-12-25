"""moderation.WordFilter: custom blocklist terms match whatever their case."""

from __future__ import annotations

import pytest

pytest.importorskip("better_profanity")

from argus_mint.moderation import WordFilter  # noqa: E402


def test_custom_terms_match_in_any_case():
    words = WordFilter(["ACME", "BadTerm", "# a comment", "  "])
    for text in ("acme", "ACME", "Acme rocks", "a badterm here", "BADTERM"):
        assert words.flags(text), text
    assert not words.flags("a perfectly fine name")
    assert not words.flags("a comment")  # a # line is no term


@pytest.mark.parametrize(
    ("term", "text"),
    [
        ("one two three four five six seven", "it is One two three four five six SEVEN again"),
        ("bad  guild", "a bad guild"),
        ("acme!", "buy acme! now"),
        ("«acme…", "acme"),
        ("plan b", "this is plan b"),
        ("half-elf co.", "Half-Elf Co. of the north"),
    ],
)
def test_a_term_matches_however_it_is_written(term, text):
    words = WordFilter([term])
    assert words.flags(text)
    assert not words.flags("a perfectly fine name")


def test_a_term_that_can_never_match_is_refused():
    with pytest.raises(ValueError, match="can never match"):
        WordFilter(["fine", "!!!"])


@pytest.mark.parametrize("term", ["c++", "A+", "18+"])
def test_a_term_that_would_shrink_to_a_letter_or_two_is_refused(term):
    with pytest.raises(ValueError, match="too short without their punctuation"):
        WordFilter(["fine", term])
