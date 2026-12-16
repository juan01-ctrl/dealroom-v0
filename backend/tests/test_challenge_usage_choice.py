"""Asking about paid usage keeps the standing offer (release audit, finding G).

"Can we add 30 days of paid usage for free?" asks a question. The reply prices the option and
asks which one the brand wants; the offer on the table does not change, and a bare "deal" closes
neither price until the brand picks one.
"""

import pytest
from test_challenge_known_failures import BRIEF, LUCIA, NOW, reading

from app.challenge import negotiation

PACKAGE = BRIEF.replace("One Instagram Reel", "Two Instagram Reels and one set of Stories")
INQUIRIES = [
    "Can we add 30 days of paid usage for free?",
    "Could you include 30 days of paid usage at no extra cost?",
    "How much would 30 days of paid usage cost?",
    "¿Podemos sumar 30 días de pauta gratis?",
]


def conversation(*messages, readings=None):
    """Each turn's outcome, starting from the two-Reels-and-Stories quote of USD 2,850."""
    outcomes = [negotiation.negotiate(PACKAGE, 1, LUCIA, NOW)]
    for number, message in enumerate(messages, 2):
        previous = outcomes[-1]
        outcomes.append(
            negotiation.negotiate(
                message,
                number,
                LUCIA,
                NOW,
                previous=previous["sheet"],
                last_reply=previous["reply"],
                model_reading=(readings or {}).get(message),
            )
        )
    return outcomes[1:]


def total(outcome):
    return outcome["sheet"]["quote"]["total"]


def usage(outcome):
    return outcome["sheet"]["terms"].get("paid_usage_days") or 0


@pytest.mark.parametrize("message", INQUIRIES)
def test_a_usage_inquiry_keeps_the_offer_and_asks(message):
    (query,) = conversation(message)
    assert (total(query), usage(query)) == ("2850.00", 0)
    assert query.get("preserve_offer") and not query.get("accept")
    assert query["sheet"]["pending_question"]["kind"] == "choose_usage"
    assert "855" in query["reply"]
    assert "3,705" in query["reply"] or "3.705" in query["reply"]


@pytest.mark.parametrize("assent", ["deal", "Deal!", "yes", "sí", "ok, sounds good"])
def test_a_bare_assent_closes_neither_price(assent):
    _, ambiguous = conversation(INQUIRIES[0], assent)
    assert not ambiguous.get("accept")
    assert (total(ambiguous), usage(ambiguous)) == ("2850.00", 0)
    assert ambiguous["sheet"]["pending_question"]["kind"] == "choose_usage"


def test_a_model_acceptance_cannot_close_during_the_choice():
    accept = reading("deal", act="accept", accept_target="current_offer")
    _, ambiguous = conversation(INQUIRIES[0], "deal", readings={"deal": accept})
    assert not ambiguous.get("accept")


def test_repeated_assent_lapses_to_the_standing_offer():
    _, _, lapsed = conversation(INQUIRIES[0], "deal", "deal")
    assert not lapsed.get("accept")
    assert (total(lapsed), usage(lapsed)) == ("2850.00", 0)
    assert lapsed["sheet"]["pending_question"]["kind"] == "close_offer"
    *_, closed = conversation(INQUIRIES[0], "deal", "deal", "yes")
    assert closed.get("accept") and total(closed) == "2850.00"


@pytest.mark.parametrize("choice", ["Add it.", "With the paid usage, please.", "Sí, sumala."])
def test_choosing_paid_usage_publishes_that_quote_first(choice):
    _, selected, closed = conversation(INQUIRIES[0], choice, "deal")
    assert not selected.get("accept")
    assert (total(selected), usage(selected)) == ("3705.00", 30)
    assert closed.get("accept") and (total(closed), usage(closed)) == ("3705.00", 30)


@pytest.mark.parametrize("choice", ["Keep it organic.", "Without the paid usage.", "Sin pauta."])
def test_choosing_organic_keeps_the_offer_and_asks_for_a_yes(choice):
    _, kept, closed = conversation(INQUIRIES[0], choice, "yes")
    assert not kept.get("accept")
    assert (total(kept), usage(kept)) == ("2850.00", 0)
    assert closed.get("accept") and (total(closed), usage(closed)) == ("2850.00", 0)


def test_naming_the_organic_price_with_a_deal_closes_it():
    _, closed = conversation(INQUIRIES[0], "Deal at $2,850.")
    assert closed.get("accept") and (total(closed), usage(closed)) == ("2850.00", 0)


def test_naming_the_paid_price_with_a_deal_closes_it():
    # The reply priced the paid option in full, so "Deal at $3,705" accepts terms the brand
    # has seen, as "Deal at $2,850" does for the organic one (memory eval M01).
    _, closed = conversation(INQUIRIES[0], "Deal at $3,705.")
    assert closed.get("accept")
    assert (total(closed), usage(closed)) == ("3705.00", 30)


def test_stored_paid_deal_records_one_agreement_on_the_paid_terms(conversation):
    chat = conversation()
    chat.say(PACKAGE)
    chat.say(INQUIRIES[0])
    chat.say("Deal at $3,705.")
    assert len(agreements(chat)) == 1
    assert chat.agreement["amount"] == "3705.00"
    assert chat.agreement["terms"]["paid_usage_days"] == 30


@pytest.mark.parametrize("message", ["Deal at $3,600.", "Deal at $3,705 if approved."])
def test_a_paid_deal_off_the_priced_option_records_nothing(conversation, message):
    chat = conversation()
    chat.say(PACKAGE)
    chat.say(INQUIRIES[0])
    chat.say(message)
    assert agreements(chat) == []


def test_a_refusal_keeps_the_offer():
    _, refused = conversation(INQUIRIES[0], "No thanks.")
    assert not refused.get("accept")
    assert (total(refused), usage(refused)) == ("2850.00", 0)
    assert refused["sheet"].get("pending_question", {}).get("kind") != "choose_usage"


def test_a_new_message_leaves_the_choice_and_is_read_as_usual():
    _, other = conversation(INQUIRIES[0], "Actually, make it one Reel and the Stories.")
    assert not other.get("accept")
    assert usage(other) == 0
    assert (other["sheet"].get("pending_question") or {}).get("kind") != "choose_usage"


def test_an_explicit_request_still_adds_paid_usage():
    selected, closed = conversation("Please add 30 days of paid usage.", "deal")
    assert (total(selected), usage(selected)) == ("3705.00", 30)
    assert closed.get("accept") and total(closed) == "3705.00"


def test_the_sole_offer_deal_control_still_closes():
    (closed,) = conversation("Deal at $2,850")
    assert closed.get("accept") and total(closed) == "2850.00"


def test_the_choice_is_asked_in_the_brands_language():
    (query,) = conversation(INQUIRIES[-1])
    assert "pauta" in query["reply"] and "USD 3.705" in query["reply"]


# Through the store: what the database holds after each turn, restarts included.


def agreements(chat):
    return chat.query("SELECT a.id FROM challenge_agreement a WHERE a.conversation_id = %s", chat.id)


def test_stored_ambiguous_assent_records_no_agreement(conversation):
    chat = conversation()
    chat.say(PACKAGE)
    chat.say(INQUIRIES[0])
    assert chat.state["pending_question"]["kind"] == "choose_usage"
    assert chat.state["quote"]["total"] == "2850.00"
    reply = chat.say("deal")
    assert "Which would you like" in reply
    assert agreements(chat) == [] and chat.agreement is None
    assert chat.state["quote"]["total"] == "2850.00"


def test_stored_explicit_choice_records_one_agreement_on_the_chosen_terms(conversation):
    chat = conversation()
    chat.say(PACKAGE)
    chat.say(INQUIRIES[0])
    chat.say("Add it.")
    assert chat.state["quote"]["total"] == "3705.00"
    chat.say("deal")
    assert len(agreements(chat)) == 1
    agreement = chat.agreement
    assert agreement["terms"]["paid_usage_days"] == 30
    assert agreement["amount"] == "3705.00"


@pytest.mark.parametrize(
    "answer",
    [
        "Deal at $2,850 if legal signs off.",
        "Deal at $2,850 if you include 30 days of paid usage.",
        "Is $2,850 a deal?",
        "Would $3,705 include exclusivity?",
        "Don't add it.",
        "Can you add it for free?",
        "What does the paid option include?",
        "I can't pay $3,705.",
        "Add it only if it's free.",
        "No la agregues por USD 3.705.",
        "¿Podés sumarla gratis?",
        "Deal at $3,705 if approved.",
        "The paid option is too expensive.",
    ],
)
def test_mentioning_or_questioning_an_option_does_not_select_it(answer):
    _, response, followup = conversation(INQUIRIES[0], answer, "deal")
    for outcome in (response, followup):
        assert not outcome.get("accept")
        assert (total(outcome), usage(outcome)) == ("2850.00", 0)


@pytest.mark.parametrize(
    "query",
    [
        "Can we add 30 days of paid usage at no extra fee?",
        "Can we include 30 days of paid usage at no additional fee?",
        "What is the price for 30 days of paid usage?",
        "Can we add 30 days of paid usage for free and move publication to February 9, 2027?",
        "¿Cuál es el precio de 30 días de pauta?",
        "Can we add 30 days of paid usage without paying more?",
        "Could we get 30 days of paid usage for the same amount?",
        "What about 30 days of paid usage?",
        "Is 30 days of paid usage included?",
        "Thanks. Does this include 30 days of paid usage?",
        "Great! Can we add 30 days of paid usage without increasing our budget?",
        "Does this include 30 days of paid usage?",
        "Could we add 30 days of paid usage without increasing the budget?",
        "Can we have 30 days of paid usage thrown in?",
        "Could we add 30 days of paid usage on the house?",
        "Add 30 days of paid usage only if it costs nothing.",
    ],
)
def test_usage_price_questions_do_not_replace_scope(query):
    first, followup = conversation(query, "deal")
    for outcome in (first, followup):
        assert not outcome.get("accept")
        assert (total(outcome), usage(outcome)) == ("2850.00", 0)


def test_conditional_choice_is_not_committed(conversation):
    chat = conversation()
    for message in (PACKAGE, INQUIRIES[0], "Deal at $2,850 if legal signs off."):
        chat.say(message)
    assert agreements(chat) == []
    assert chat.state["quote"]["total"] == "2850.00"


@pytest.mark.parametrize("message", ["deal", "Deal at $2,850 if legal signs off.", "Is $2,850 a deal?"])
def test_store_rechecks_usage_assent_before_submitting(message):
    import asyncio
    from unittest.mock import MagicMock

    from app.challenge.store import ChatStore

    prior = conversation(INQUIRIES[0])[0]["sheet"]
    action = {"id": "turn", "previous_deal": prior, "transcript": [{"role": "brand", "text": message}]}
    connection = MagicMock()
    store = ChatStore("unused")
    assert not asyncio.run(
        store.close_on_workflow_assent(connection, action, prior, "", {"accept": True})
    )
    connection.transaction.assert_not_called()
