"""Three gaps a local replay of the live conversations showed with no model reading.

1. A budget named for a smaller package came back after the scope grew and then shrank part-way.
2. "How do we get started?" was noted as a question for the creator.
3. After the reply restated one offer and asked for a yes, "Ok, I accept that" did not close it.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation
from app.challenge.negotiation import Terms, compute_quote, package

FILLER = ("other question", "otra consulta")


def chat(actor, *messages, sheet=None):
    outcomes, last = [], None
    for index, message in enumerate(messages, start=1):
        kwargs = {"previous": sheet, "last_reply": last} if sheet else {}
        outcome = negotiation.negotiate(message, index, PROFILES[actor], NOW, **kwargs)
        sheet, last = outcome["sheet"], outcome.get("reply") or last
        outcomes.append(outcome)
    return outcomes


def approved_video_after_a_low_offer():
    """Tomás approved 9,000 for a dedicated video the brand had offered 7,000 for."""
    held = chat(
        "tomas",
        "Hola Tomás, vendemos mochilas de viaje. Te ofrecemos USD 7.000 por un video dedicado "
        "en YouTube, en español, publicado el 15 de febrero de 2027, orgánico, sin exclusividad, "
        "pago a 30 días, en efectivo.",
    )[0]
    assert held["candidate"]
    terms = held["candidate"]["terms"]
    quote = compute_quote(Terms.model_validate(terms), PROFILES["tomas"], 0) | {
        "offer_terms": package(terms),
        "creator_approval": "00000000-0000-0000-0000-000000000002",
        "approved_reasons": held["candidate"]["reasons"],
    }
    quote |= {"approved_terms": quote["offer_terms"], "approved_total": quote["total"]}
    return held["sheet"] | {"status": "quoted", "quote": quote, "offer_id": "approved"}


def test_a_budget_for_a_smaller_package_stays_stale_when_the_scope_shrinks_part_way():
    grown, shrunk = chat(
        "tomas",
        "Perfecto. Pero queremos 90 días de pauta paga con el video, ¿cómo quedaría?",
        "Mejor que sean 60 días de pauta en vez de 90.",
        sheet=approved_video_after_a_low_offer(),
    )
    assert grown["sheet"]["quote"]["total"] == "14400.00"
    assert shrunk["sheet"]["quote"]["total"] == "12600.00"
    assert shrunk["sheet"]["status"] == "quoted"
    for outcome in (grown, shrunk):
        assert "7.000" not in outcome["reply"]
        assert "margen en el presupuesto" not in outcome["reply"]


def test_a_budget_still_counts_for_a_package_smaller_than_the_one_it_was_named_for():
    first, smaller = chat(
        "lucia",
        "We are a sportswear brand. A Reel + 3 stories in English, live January 25 2027, organic, "
        "no exclusivity, net 30, cash. Our budget is $1,000.",
        "Ok, just the Reel then.",
    )
    assert "USD 1,000 is below" in first["reply"]
    assert "USD 1,000 is still below" in smaller["reply"]
    # Working state: never part of what the brand's browser receives.
    assert first["sheet"]["budget_terms"]
    assert "budget_terms" not in negotiation.brand_sheet(first["sheet"])


@pytest.mark.parametrize(
    "question",
    [
        "How do we get started?",
        "What are the next steps?",
        "How does this work?",
        "¿Cómo seguimos?",
        "¿Cuáles son los próximos pasos?",
    ],
)
def test_a_process_question_is_answered_by_the_next_step_not_noted(question):
    outcome = chat("tomas", f"We are a skincare company and want 2 YouTube Shorts. {question}")[0]
    assert outcome["sheet"]["status"] == "clarifying"
    assert not any(filler in outcome["reply"] for filler in FILLER)
    assert not outcome["sheet"].get("noted_questions")


def test_a_real_question_next_to_a_process_question_is_still_noted():
    outcome = chat(
        "tomas",
        "We are a skincare company and want 2 YouTube Shorts. How do we get started? "
        "Does he have a dog?",
    )[0]
    # The reply names the question it noted, never "your other question".
    assert "“Does he have a dog?”" in outcome["reply"]
    assert outcome["sheet"]["noted_questions"] == ["Does he have a dog?"]


BRIEF = (
    "We are a skincare brand. 2 YouTube Shorts in Spanish on December 27, 2026, and we'd run them "
    "as ads for 2 months, no exclusivity, net 30, cash. Tell me your price."
)
COUNTERED = (
    BRIEF,
    "I only have $1400 on my budget.",
    "Ok, we accept your earlier offer",
)


@pytest.mark.parametrize("yes", ["Ok, I accept that", "I accept that.", "Deal.", "Lo acepto"])
def test_a_yes_to_the_offer_the_reply_just_named_closes_it(yes):
    *_, asked, closed = chat("tomas", *COUNTERED, yes)
    assert "close the right one" in asked["reply"]
    # With a USD 1,400 maximum, "your earlier offer" is the single Short inside it.
    assert (
        "a YouTube Short with the same rights, USD 1,260, within your USD 1,400 budget" in asked["reply"]
    )
    assert not asked.get("accept")
    assert closed.get("accept")
    assert closed["sheet"]["quote"]["total"] == "1260.00"
    assert closed["sheet"]["quote"]["offer_terms"]["deliverables"] == [
        {"code": "youtube_short", "quantity": 1}
    ]


@pytest.mark.parametrize("message", ["Ok, I accept that for 1,400", "I accept the single Short"])
def test_anything_but_a_plain_yes_does_not_close_it(message):
    *_, outcome = chat("tomas", *COUNTERED, message)
    assert not outcome.get("accept")


def test_i_accept_that_stays_ambiguous_when_no_offer_was_just_named():
    *_, outcome = chat("tomas", *COUNTERED[:2], "Ok, I accept that")
    assert not outcome.get("accept")
