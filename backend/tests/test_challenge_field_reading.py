"""The model reads date, category and language; code validates the values and says why it can't
use one. Clarifying questions carry that reason and are never repeated word for word."""

import itertools

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation
from app.challenge.fields import nonexistent_date
from app.challenge.reader import validate_read


def decide(source, profile="lucia", previous=None, reading=None):
    return negotiation.negotiate(
        source, 15, PROFILES[profile], NOW, previous=previous, model_reading=reading
    )


def read(raw, message, profile="lucia"):
    return validate_read(raw, message, PROFILES[profile]["rates"], today=NOW.date())


def chat(messages, readings=None, profile="lucia"):
    previous, replies = None, []
    for index, message in enumerate(messages):
        raw = (readings or {}).get(index)
        outcome = decide(message, profile, previous, read(raw, message, profile) if raw else None)
        previous = outcome["sheet"]
        replies.append(outcome["reply"])
    return previous, replies


# Code validates what the model read.


@pytest.mark.parametrize(
    ("message", "raw", "expected"),
    [
        ("we sell watches", {"code": "unlisted", "product": "watches", "quote": "we sell watches"}, "other"),
        ("es para una marca de relojes", {"code": "unlisted", "product": "relojes", "quote": "marca de relojes"}, "other"),
        ("we make running shoes", {"code": "fitness_apparel", "product": "running shoes", "quote": "running shoes"}, "fitness_apparel"),
        # Legacy display labels are discarded. Only the source can name the product.
        ("we sell watches", {"code": "unlisted", "product": "jewelry", "quote": "we sell watches"}, "other"),
        ("we sell watches", {"code": "unlisted", "product": "watches", "quote": "we sell clocks"}, None),
        ("1 Reel please", {"code": "unlisted", "product": "reel", "quote": "1 Reel"}, None),
    ],
)  # fmt: skip
def test_category_is_kept_only_when_the_brand_wrote_it(message, raw, expected):
    reading = read({"act": "info", "category": raw}, message)
    assert reading.category == expected


@pytest.mark.parametrize(
    ("message", "raw", "expected"),
    [
        ("live March 3, 2027", {"year": 2027, "month": 3, "day": 3, "quote": "March 3, 2027"}, "2027-03-03"),
        ("el 3 de marzo de 2027", {"year": 2027, "month": 3, "day": 3, "quote": "3 de marzo de 2027"}, "2027-03-03"),
        ("feb 20", {"year": None, "month": 2, "day": 20, "quote": "feb 20"}, "2027-02-20"),
        ("2027-04-05", {"year": 2027, "month": 4, "day": 5, "quote": "2027-04-05"}, "2027-04-05"),
        # A year or day the quote doesn't show is dropped, not trusted.
        ("live March 3", {"year": 2028, "month": 3, "day": 3, "quote": "March 3"}, None),
        ("live March 3, 2027", {"year": 2027, "month": 3, "day": 4, "quote": "March 3, 2027"}, None),
        ("live March 3, 2027", {"year": 2027, "month": 4, "day": 3, "quote": "March 3, 2027"}, None),
    ],
)  # fmt: skip
def test_date_is_kept_only_when_the_quote_states_it(message, raw, expected):
    reading = read({"act": "info", "publication_date": raw}, message)
    assert (reading.publication_date.isoformat() if reading.publication_date else None) == expected
    assert "publication_date" not in reading.issues


@pytest.mark.parametrize(
    ("message", "raw", "suggestions"),
    [
        ("feb 30", {"year": None, "month": 2, "day": 30, "quote": "feb 30"}, ["2027-02-28", "2027-03-01"]),
        ("the date is feb 30 of 2027", {"year": 2027, "month": 2, "day": 30, "quote": "feb 30 of 2027"}, ["2027-02-28", "2027-03-01"]),
        ("el 31 de abril", {"year": None, "month": 4, "day": 31, "quote": "31 de abril"}, ["2027-04-30", "2027-05-01"]),
    ],
)  # fmt: skip
def test_a_day_the_calendar_lacks_comes_back_with_the_nearest_real_days(message, raw, suggestions):
    reading = read({"act": "info", "publication_date": raw}, message)
    assert reading.publication_date is None
    issue = reading.issues["publication_date"]
    assert issue.reason == "nonexistent_date"
    assert [day.isoformat() for day in issue.suggestions] == suggestions


@pytest.mark.parametrize(
    "message",
    ["feb 30", "February 30, 2027", "30 de febrero", "31 de abril de 2027", "2027-02-30", "june 31st"],
)
def test_grammar_names_a_nonexistent_date_too(message):
    assert nonexistent_date(message, NOW.date()).reason == "nonexistent_date"


@pytest.mark.parametrize("message", ["feb 28", "March 3, 2027", "Feb 29"])
def test_real_dates_are_not_flagged(message):
    assert nonexistent_date(message, NOW.date()) is None


def test_language_needs_a_language_word_and_other_languages_are_an_issue():
    assert (
        read(
            {"act": "info", "content_language": {"code": "es", "quote": "in spanish"}}, "in spanish"
        ).content_language
        == "es"
    )
    assert (
        read(
            {"act": "info", "content_language": {"code": "es", "quote": "for Mexico"}}, "for Mexico"
        ).content_language
        is None
    )
    reading = read(
        {"act": "info", "content_language": {"code": "other", "quote": "in Portuguese"}}, "in Portuguese"
    )
    assert reading.issues["content_language"].reason == "unsupported_language"  # fmt: skip


# The conversation that looped on Dec 9: every turn now makes progress.

WATCHES = [
    "Hi, I have a proposal for a YouTube video for my brand.",
    "ok",
    "a tiktok video",
    "feb 30, it is for a watches brand",
    "feb 30, watches brand, in spanish",
    "the product category is watches, the date is march 3 2027",
]


def test_grammar_alone_never_sends_the_same_question_twice():
    _, replies = chat(WATCHES)
    assert "Which one would you like" in replies[1]
    assert "Feb 30 isn't on the calendar: did you mean February 28, 2027 or March 1, 2027?" in replies[3]
    for before, after in itertools.pairwise(replies):
        assert before != after


def test_with_the_model_an_unlisted_category_is_quoted_without_review():
    readings = {
        3: {
            "act": "info",
            "publication_date": {"year": None, "month": 2, "day": 30, "quote": "feb 30"},
            "category": {"code": "unlisted", "product": "watches", "quote": "watches brand"},
        },
        4: {
            "act": "info",
            "publication_date": {"year": None, "month": 2, "day": 30, "quote": "feb 30"},
            "category": {"code": "unlisted", "product": "watches", "quote": "watches brand"},
            "content_language": {"code": "es", "quote": "in spanish"},
        },
        5: {
            "act": "info",
            "publication_date": {"year": 2027, "month": 3, "day": 3, "quote": "march 3 2027"},
            "category": {"code": "unlisted", "product": "watches", "quote": "category is watches"},
        },
    }
    sheet, replies = chat(WATCHES, readings)
    assert "category" not in replies[3]
    assert replies[4].startswith("Feb 30 isn't on the calendar")
    assert sheet["status"] == "quoted"
    assert sheet["terms"]["category"] == "other"
    assert sheet["terms"]["publication_date"] == "2027-03-03"
    assert sheet["quote"]["total"] == "1000.00"


def test_a_blocked_category_read_only_by_the_model_goes_to_review_not_a_decline():
    message = "1 Reel in English, live March 3 2027, organic, net 30. It's for our snack bar chain."
    raw = {
        "act": "info",
        "category": {"code": "fast_food", "product": "snack bar chain", "quote": "our snack bar chain"},
    }
    outcome = decide(message, reading=read(raw, message))
    assert outcome["sheet"]["status"] != "declined"  # fmt: skip


def test_the_grammar_wins_and_two_different_dates_are_asked():
    message = "1 Reel in English, live March 3 2027, organic, no exclusivity, net 30. We sell watches."
    raw = {
        "act": "info",
        "publication_date": {"year": 2027, "month": 3, "day": 3, "quote": "March 3 2027"},
    }
    assert (
        decide(message, reading=read(raw, message))["sheet"]["terms"]["publication_date"] == "2027-03-03"
    )
    other = {
        "act": "info",
        "publication_date": {"year": 2027, "month": 3, "day": 4, "quote": "March 3 2027"},
    }
    # A model date the quote doesn't support is dropped; the grammar's stays.
    assert (
        decide(message, reading=read(other, message))["sheet"]["terms"]["publication_date"]
        == "2027-03-03"
    )


def test_a_field_asked_twice_gets_a_clearer_shape():
    _, replies = chat(["1 TikTok for our watches", "soon", "soon"])
    assert "publication date with day, month and year" in replies[2] or "still need" in replies[2]
    assert replies[1] != replies[2]


@pytest.mark.parametrize(
    ("message", "kind", "quote"),
    [
        ("Two Instagram Reels in Spanish now. Deal.", "raw_assets", "Deal"),
        ("I accept your earlier offer.", "raw_assets", "I accept your earlier offer"),
        ("Aceptamos la oferta anterior.", "raw_assets", "Aceptamos la oferta anterior"),
        ("Please publish on 2027-02-07 instead.", "newsletter", "Please publish on 2027-02-07"),
        ("1 Short, live 2027-01-10.", "performance", "1 Short"),
    ],
)
def test_a_requirement_whose_quote_does_not_say_its_kind_is_dropped(message, kind, quote):
    raw = {"act": "info", "requirements": [{"kind": kind, "quote": quote}]}
    assert read(raw, message).requirements == []


@pytest.mark.parametrize(
    ("message", "kind", "quote"),
    [
        ("We also need the raw footage.", "raw_assets", "raw footage"),
        ("Please send a newsletter mention too.", "newsletter", "a newsletter mention"),
        ("We need you to guarantee 200 sales.", "performance", "guarantee 200 sales"),
    ],
)
def test_a_requirement_the_brand_asks_for_is_kept(message, kind, quote):
    raw = {"act": "info", "requirements": [{"kind": kind, "quote": quote}]}
    assert len(read(raw, message).requirements) == 1


@pytest.mark.parametrize(
    "message",
    [
        "We sell coffee. 1 Reel in Portuguese, live March 10 2027, organic, no exclusivity, net 30.",
        "Vendemos café. 1 Reel en portugués, el 10 de marzo de 2027, orgánico, sin exclusividad, 30 días.",
    ],
)
def test_a_language_the_creator_does_not_make_is_named_without_the_model(message):
    reply = decide(message)["reply"]
    assert "Spanish or English" in reply or "español o en inglés" in reply


def test_an_audience_language_is_not_the_content_language():
    from app.challenge.languages import content_languages

    assert content_languages("Reel in English for a Portuguese-speaking audience") == {
        "en": "in English"
    }
    assert content_languages("1 Reel in French subtitles") == {}


@pytest.mark.parametrize("code", ["en", "es", "other"])
def test_the_language_the_quote_names_wins_over_a_wrong_code(code):
    message = "We sell coffee. 1 Reel, Portuguese, live March 10 2027."
    reading = read({"act": "info", "content_language": {"code": code, "quote": "Portuguese"}}, message)
    assert reading.content_language is None
    assert reading.issues["content_language"].reason == "unsupported_language"
