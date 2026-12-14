"""Conversations from a hands-on browser test (Dec 2026) that went wrong before these fixes."""

import pytest
from test_challenge_memory import conversation

from app.challenge.grammar.deliverables import detect_deliverables
from app.challenge.grammar.intent import is_refusal
from app.challenge.terms import acceptance_target

BRIEF = (
    "Hi! We'd love to work with Lucía on our new cold brew launch. We're looking for 1 Instagram "
    "Reel + 3 Stories, in Spanish, going live February 4, 2027. Organic only, no paid usage. Our "
    "budget is $800. Would that work?"
)
PAID_REEL = (
    "Thanks! Actually, we'd also like 60 days of paid usage for the Reel so we can run it as an ad. "
    "What would the total be?"
)
QUOTED = {"status": "quoted", "offer_id": "x", "quote": {"total": "1650.00", "offer_terms": {}}}


def test_a_price_for_everything_keeps_the_paid_usage_on_the_reel():
    outcome = conversation(
        BRIEF,
        PAID_REEL,
        "That's above what we planned. Could we do USD 1,800 for everything, including the 60 days "
        "of paid usage?",
    )
    assert outcome["sheet"]["terms"]["usage_deliverables"] == ["instagram_reel"]
    assert "2,640" not in outcome["reply"]


def test_paid_usage_for_everything_still_widens_the_license():
    outcome = conversation(BRIEF, PAID_REEL, "Could we have the paid usage for everything instead?")
    assert outcome["sheet"]["terms"]["usage_deliverables"] is None


def test_mentioning_the_agreed_paid_usage_does_not_ask_for_its_duration_again():
    outcome = conversation(
        BRIEF,
        PAID_REEL,
        "Wait, the paid usage is only for the Reel, not the Stories. Can you meet us at USD 2,100?",
    )
    assert "paid_usage_days" not in outcome["sheet"]["unresolved"]
    assert outcome["sheet"]["terms"]["paid_usage_days"] == 60


def test_a_bare_period_answers_the_duration_question():
    asked = conversation(BRIEF, "We'd also want to run the Reel as an ad. What would that cost?")
    assert asked["sheet"]["unresolved"] == ["paid_usage_days"]
    answered = conversation(
        BRIEF, "We'd also want to run the Reel as an ad. What would that cost?", "60 days, worldwide."
    )
    assert answered["sheet"]["terms"]["paid_usage_days"] == 60
    assert "paid_usage_days" not in answered["sheet"]["unresolved"]


@pytest.mark.parametrize(
    ("message", "count"),
    [
        ("1 Reel + 2 Stories", 2),
        ("1 Instagram Reel and 2 Instagram Stories", 2),
        ("un Reel y dos historias", 2),
    ],
)
def test_single_stories_by_count_are_never_dropped(message, count):
    lines, _ = detect_deliverables(message)
    assert {"code": "instagram_story", "quantity": count} in lines


def test_three_stories_are_still_a_set():
    lines, _ = detect_deliverables("1 Reel + 3 Stories")
    assert {"code": "stories_set_of_three", "quantity": 1} in lines
    assert not any(line["code"] == "instagram_story" for line in lines)


@pytest.mark.parametrize(
    "message",
    [
        "Thanks, but that doesn't work for us. We'll pass this time.",
        "Unfortunately that won't work for us.",
        "Gracias, no nos sirve.",
    ],
)
def test_a_polite_no_is_a_refusal(message):
    assert is_refusal(message)


@pytest.mark.parametrize(
    "message",
    ["We accept USD 1,650 with those terms.", "Perfecto, aceptamos USD 1,650 con esas condiciones."],
)
def test_accepting_in_a_sentence_closes_instead_of_holding_the_rate(message):
    # The amount is the quoted total and "those terms" are the offer's: a yes (live-retest step 7).
    assert acceptance_target(message, QUOTED) == "offer"
    assert acceptance_target(message.replace("1,650", "1,600"), QUOTED) != "offer"
