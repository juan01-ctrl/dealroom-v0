"""Regressions from the real-brand stress test (Dec 8): each case broke on main before this PR."""

import pytest
from test_challenge_memory import conversation

from app.challenge.grammar.intent import is_refusal
from app.challenge.terms import acceptance_target, normalize_swaps

REEL = "Hi! Running shoes brand. 1 Reel in English, March 8, 2027. Budget $1,200."
REEL_AND_STORIES = (
    "Hi! Running shoes brand. 1 Reel + 3 Stories in English, March 22, 2027, $1,650, organic."
)


def codes(outcome):
    return sorted((line["code"], line["quantity"]) for line in outcome["sheet"]["terms"]["deliverables"])


@pytest.mark.parametrize(
    "message",
    [
        "3 Stories instead of the Reel",
        "Instead of the Reel, could we do 3 Stories?",
        "en vez del reel hacemos 3 historias",
    ],
)
def test_instead_of_reads_as_a_swap(message):
    assert "swap" in normalize_swaps(message).casefold() or "cambiemos" in normalize_swaps(message)


def test_swap_for_a_second_reel_replaces_the_stories():
    outcome = conversation(REEL_AND_STORIES, "Can we swap the Stories for a second Reel?")
    assert outcome["sheet"]["status"] == "quoted"
    assert codes(outcome) == [("instagram_reel", 2)]


def test_spanish_payment_terms_are_read():
    outcome = conversation(
        "Hola! Marca de zapatillas de running. 1 reel en español para el 10 de marzo de 2027, "
        "USD 1.200, pagar a 45 días."
    )
    assert outcome["sheet"]["terms"]["payment_days"] == 45


def test_rejected_payment_term_is_not_a_second_proposal():
    outcome = conversation(
        "Hi! Cold brew coffee brand. 1 Reel in English, March 25, 2027, $1,200. Net 60.",
        "We really can't do net 30, finance won't allow it. Net 45?",
    )
    assert outcome["sheet"]["terms"]["payment_days"] == 45
    assert "payment_days" not in outcome["sheet"]["unresolved"]


def test_whitelisting_duration_is_read():
    outcome = conversation(
        "Hi! Running shoes brand. 2 Reels in English, March 3, 2027, $2,400.",
        "Could we whitelist both Reels for 60 days?",
    )
    assert outcome["sheet"]["terms"]["paid_usage_days"] == 60


def test_bare_language_word_in_the_opening_is_read():
    outcome = conversation("hey! protein bars brand. 1 reel english march 1 2027 $300")
    assert outcome["sheet"]["terms"]["content_language"] == "en"


@pytest.mark.parametrize(
    "message",
    [
        "Not interested then, thanks.",
        "Thanks for the quote, but it's above what we can do this quarter. Maybe next time!",
        "That's too expensive for us.",
    ],
)
def test_polite_declines_are_refusals(message):
    assert is_refusal(message)


def test_restating_the_quoted_scope_with_deal_accepts_the_offer():
    # A yes that names only the offer's own price and scope is a yes to the offer (step 7).
    sheet = conversation(REEL)["sheet"]
    assert acceptance_target("Fine, $1,200 for the Reel only then. Deal.", sheet) == "offer"
    assert acceptance_target("Deal for 2 Reels", sheet) is None


@pytest.mark.parametrize(
    "question",
    [
        "Also, does Lucía have a media kit with her audience demographics?",
        "What's her engagement rate?",
    ],
)
def test_side_questions_are_acknowledged(question):
    outcome = conversation(
        "Hi, we're a cold brew coffee brand. 1 Reel in English for March 12, 2027, organic, "
        "budget $1,000.",
        question,
    )
    assert "media kit or audience data" in outcome["reply"]
    assert outcome["sheet"]["noted_questions"]
    assert "get back to you" not in outcome["reply"]
    assert "check that with" not in outcome["reply"]


def test_price_questions_are_not_side_questions():
    outcome = conversation(
        "Hi, we're a cold brew coffee brand. 1 Reel in English for March 12, 2027, organic, "
        "budget $1,000.",
        "Is that your best price?",
    )
    assert not outcome["reply"].startswith("Good question")


def test_throw_in_a_story_for_the_same_price_adds_the_story():
    outcome = conversation(REEL, "Could you throw in a Story for the same price?")
    assert ("instagram_story", 1) in codes(outcome)


def test_cross_posting_to_tiktok_keeps_the_reel():
    outcome = conversation(
        "Hi! Cold brew coffee brand. 1 Instagram Reel in English, March 5, 2027. $1,300. "
        "Can it also be cross-posted to TikTok?"
    )
    assert outcome["sheet"]["status"] == "quoted"
    assert codes(outcome) == [("instagram_reel", 1)]


ARCO = (
    "Hola Tomás, somos Arco Audio, auriculares. Queremos un video dedicado de YouTube en español, "
    "publicación el 20 de enero de 2027. Presupuesto USD 8.000, uso orgánico, sin exclusividad, "
    "pago a 30 días."
)


def test_a_deliverable_the_creator_does_not_sell_is_named_with_her_options():
    outcome = conversation(ARCO, language="es")
    reply = outcome["reply"]
    assert outcome["sheet"]["status"] == "clarifying"
    assert "no ofrece un video dedicado de YouTube" in reply
    assert "Reel de Instagram" in reply
    assert "no la de Tomás" in reply
    assert "qué entregables" not in reply


def test_the_brand_can_switch_to_a_deliverable_she_sells():
    outcome = conversation(ARCO, "Ok, entonces un Reel de Instagram.", language="es")
    assert outcome["sheet"]["status"] == "quoted"
    assert codes(outcome) == [("instagram_reel", 1)]


def test_greeting_the_right_creator_adds_no_inbox_note():
    outcome = conversation(
        "Hi Lucía! Running shoes brand. 1 YouTube integration in English, March 3 2027, $2,000."
    )
    assert "doesn't offer a YouTube integration" in outcome["reply"]
    assert "inbox" not in outcome["reply"]
