"""The content language: the model reads any language as a code with its words, code checks the
words and compares the language with what the creator makes. A language that can't be quoted is
always named back to the brand, whether the model read it, misread it or didn't read it at all."""

import pytest
from test_challenge_field_reading import decide, read

from app.challenge.languages import content_languages, language_code

F03 = "We sell coffee. 1 Reel in Portuguese, live March 10 2027, organic, no exclusivity, net 30."
# The same brief with a category the grammar reads, so the second turn can quote without review.
ACTIVEWEAR = (
    "Sportswear label here. 1 Reel in Portuguese, live March 10 2027, organic, no exclusivity, net 30."
)


def language(code, quote):
    return {"act": "info", "content_language": {"code": code, "quote": quote}}


@pytest.mark.parametrize("code", ["pt", "pt-BR", "PT", "Portuguese", "other", "en", "es"])
def test_the_quoted_words_decide_the_language_whatever_code_the_model_picked(code):
    reading = read(language(code, "in Portuguese"), F03)
    assert reading.content_language is None
    assert reading.issues["content_language"].reason == "unsupported_language"
    assert reading.issues["content_language"].value == "pt"


@pytest.mark.parametrize(
    ("code", "quote", "message", "expected"),
    [
        ("en", "in English", "1 Reel in English", "en"),
        ("es", "en inglés", "un reel en inglés", "en"),
        ("es-AR", "en español", "un reel en español", "es"),
        ("other", "in Spanish", "1 Reel in Spanish", "es"),
        # Two languages in one quote: the model's pick settles it only if the quote names it.
        (
            "es",
            "in Spanish for our English-speaking",
            "Reel in Spanish for our English-speaking fans",
            "es",
        ),
    ],
)
def test_a_supported_language_is_read_from_its_words(code, quote, message, expected):
    assert read(language(code, quote), message).content_language == expected


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (language("es", "for Mexico"), "for Mexico"),  # no language named
        (language("pt", "in Portuguese"), "1 Reel in Spanish"),  # words not in the message
        (language("fr", "in Spanish and English"), "in Spanish and English"),  # pick not in quote
    ],
)
def test_a_reading_the_words_do_not_support_is_dropped(raw, message):
    reading = read(raw, message)
    assert reading.content_language is None
    assert "content_language" not in reading.issues


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (F03, {"pt": "in Portuguese"}),
        ("1 Reel em português, March 10 2027", {"pt": "em português"}),
        ("un reel en francés para el 10 de marzo", {"fr": "en francés"}),
        ("One TikTok, PT-BR, March 10 2027", {"pt": "PT-BR"}),
        ("a German-language Reel", {"de": "German-language"}),
        ("1 Reel in Spanish for our Portuguese-speaking audience", {"es": "in Spanish"}),
        ("Reel in English with Portuguese subtitles", {"en": "in English"}),
        ("We are a German brand. 1 Reel in English", {"en": "in English"}),
        ("Let's chat in Portuguese.", {}),
    ],
)
def test_content_languages_are_the_ones_the_content_is_asked_in(message, expected):
    assert content_languages(message) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("pt-BR", "pt"), ("FR", "fr"), ("Deutsch", "de"), ("other", None), ("xx", None)],
)
def test_model_codes_normalize_to_iso(value, expected):
    assert language_code(value) == expected


@pytest.mark.parametrize(
    "reading",
    [
        None,  # gated reader skipped the turn: the grammar alone
        language("en", "in Portuguese"),  # the model mislabeled it
        language("other", "in Portuguese"),
        {"act": "info"},  # the model read nothing
    ],
)
def test_f03_names_the_language_and_the_creators_options_then_quotes(reading):
    for message in (F03, ACTIVEWEAR):
        first = decide(message, reading=read(reading, message) if reading else None)
        assert first["sheet"]["status"] == "clarifying"
        assert (
            "Lucía creates content in Spanish or English, not Portuguese: which one works for you?"
            in first["reply"]
        )
        assert "confirm the content language" not in first["reply"]
    second = decide("Spanish then.", previous=first["sheet"])
    assert second["sheet"]["status"] == "quoted"
    assert second["sheet"]["quote"]["total"] == "1200.00"
    assert second["sheet"]["terms"]["content_language"] == "es"


def test_the_answer_names_the_languages_in_the_brands_language():
    message = "Ropa deportiva. 1 Reel en portugués, para el 10 de marzo de 2027, orgánico, sin exclusividad, pago a 30 días."
    reply = decide(message)["reply"]
    assert "Lucía hace contenido en español o en inglés, no en portugués: ¿cuál les sirve?" in reply


def test_a_one_language_creator_offers_only_that_language():
    message = "We sell keyboards. 1 YouTube Short in French, live March 10 2027, organic, no exclusivity, net 30."
    reply = decide(message, profile="tomas")["reply"]
    assert "Tomás creates content in Spanish, not French: does Spanish work for you?" in reply


def test_english_for_a_spanish_creator_stays_a_policy_decision_not_a_language_issue():
    message = "We sell keyboards. 1 YouTube Short in English, live March 10 2027, organic, no exclusivity, net 30."
    outcome = decide(message, profile="tomas")
    assert "content_language" not in outcome["sheet"].get("field_issues", {})
    assert "not English" not in outcome["reply"]
