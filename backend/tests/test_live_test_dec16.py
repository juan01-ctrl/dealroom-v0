"""Findings from eight hard conversations on the hosted app (2026-12-16, deploy 47e7b82).

Each test is a turn that went wrong there, with the model's reading as the turn log stored it.
"""

from datetime import date

from test_challenge_qualification import PROFILES

from app.challenge.reader import validate_read
from app.challenge.workflow import with_format_codes

TODAY = date(2026, 12, 16)
LUCIA, TOMAS = PROFILES["lucia"]["rates"], PROFILES["tomas"]["rates"]


def read(raw, message, rates=LUCIA, **kwargs):
    return validate_read(
        {"act": "change", "intent": "business", "language": "en"} | raw,
        message,
        rates,
        today=TODAY,
        trusted=True,
        **kwargs,
    )


TYPOS = "oh sry!! its goign live febuary 20th, in spnish, no ads just organic posting"


def test_a_misspelled_month_is_the_month_the_model_read():
    reading = read(
        {"publication_date": {"day": 20, "month": 2, "year": None, "quote": "goign live febuary 20th"}},
        TYPOS,
    )
    assert reading.publication_date == date(2027, 2, 20)


def test_a_different_month_in_the_quote_still_contradicts_the_model():
    reading = read(
        {"publication_date": {"day": 20, "month": 2, "year": None, "quote": "live on march 20th"}},
        "going live on march 20th",
    )
    assert reading.publication_date is None and "publication_date" in reading.dropped


def test_a_misspelled_language_is_the_language_the_model_read():
    reading = read({"content_language": {"code": "es", "quote": "in spnish"}}, TYPOS)
    assert reading.content_language == "es"


def test_a_misspelled_language_the_creator_cannot_do_is_still_an_issue():
    reading = read(
        {"content_language": {"code": "en", "quote": "in portugese"}}, "one reel in portugese"
    )
    assert reading.content_language is None
    assert reading.issues["content_language"].value == "pt"


def test_misspelled_formats_are_the_formats_the_model_read():
    message = "hiii lucia!! we wanna do a reeel + stoires set with u, budjet is arround 1500 usd"
    reading = read(
        {
            "package": {
                "quote": "we wanna do a reeel + stoires set with u",
                "items": [
                    {"format": "instagram_reel", "quantity": 1, "quote": "a reeel"},
                    {"format": "stories_set_of_three", "quantity": 1, "quote": "stoires set"},
                ],
            }
        },
        message,
    )
    assert reading.deliverables == [
        {"code": "instagram_reel", "quantity": 1},
        {"code": "stories_set_of_three", "quantity": 1},
    ]


def test_the_package_on_the_table_restated_needs_no_quote():
    """C8: the model answered "2 Shorts" with a placeholder quote and was dropped, so the
    grammar's wrong edit stood alone."""
    current = [{"code": "youtube_short", "quantity": 2}]
    reading = read(
        {
            "package": {"quote": "x", "items": [{"format": "youtube_short", "quantity": 2}]},
            "paid_usage": {"days": 30, "quote": "add 30 days of paid usage on both Shorts"},
        },
        "Also, please add 30 days of paid usage on both Shorts.",
        TOMAS,
        current_items=current,
    )
    assert reading.deliverables == current and "package" not in reading.dropped


def test_a_format_named_by_its_label_is_its_code():
    raw = {"package": {"quote": "q", "items": [{"format": "Instagram Reel", "quantity": 1}]}}
    assert with_format_codes(raw, LUCIA)["package"]["items"][0]["format"] == "instagram_reel"
    other = {"package": {"quote": "q", "items": [{"format": "podcast", "quantity": 1}]}}
    assert with_format_codes(other, LUCIA)["package"]["items"][0]["format"] == "podcast"
    assert with_format_codes({"act": "other"}, LUCIA) == {"act": "other"}
