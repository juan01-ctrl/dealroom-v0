"""Amounts and objections through the store.

Three rules are checked here, each with several wordings:

- A figure the brand turns down is the creator's price refused, never the brand's offer.
- An objection with no number is answered in order: the budget is asked for once, then a
  number is asked for plainly, then the rate is stated. No step is said twice in a row.
- A model reading that only restates the offer changes nothing an acceptance depends on.
"""

import pytest
from test_conversation_closing import brief, guard_violations

BUDGET_ASK = (
    "share the budget you have in mind",
    "me comparten el presupuesto",
    # With smaller options named first.
    "tell me the number you have in mind",
    "díganme el número que tienen en mente",
)
NUMBER_ASK = ("I need a number", "necesito un número")
SAID_IT_WORKS = ("works for the same scope", "funciona para el mismo alcance")
CLOSING = ("lock it in", "lo dejamos confirmado")


def has(reply, phrases):
    return any(phrase in reply for phrase in phrases)


def quoted(conversation):
    chat = conversation()
    chat.say(brief())
    assert chat.snapshot["deal"]["quote"]["total"] == "1200.00"
    return chat


@pytest.mark.parametrize(
    "message",
    [
        "We can't accept USD 1,200 for one Reel.",
        "Sorry, 1,200 doesn't work for us.",
        "1,200 is more than we budgeted for this.",
        "Honestly USD 1,200 is way over our budget.",
        "We can't go that high, 1,200 is a lot for us.",
        "$1,200 is a bit steep for a single Reel.",
        "That's more than we can pay. 1,200 won't work.",
        "No podemos pagar USD 1.200 por un Reel.",
        "USD 1.200 se nos va del presupuesto.",
        "1.200 es demasiado para nosotros.",
        "La verdad, USD 1.200 es más de lo que pensábamos.",
    ],
)
def test_a_refused_price_is_never_read_as_the_brands_offer(conversation, message):
    chat = quoted(conversation)
    reply = chat.say(message)
    assert not has(reply, SAID_IT_WORKS)
    assert not has(reply, CLOSING)
    assert chat.state["terms"]["brand_amount"] is None
    # The objection step: the brand is asked for its budget.
    assert has(reply, BUDGET_ASK), reply
    assert not chat.snapshot.get("agreement")
    assert not guard_violations(chat)


def test_a_reader_that_reads_a_no_vetoes_reading_the_price_as_an_offer(conversation):
    chat = quoted(conversation)
    message = "Hmm, 1,200 for one Reel. Not sure about that."
    reading = {
        "act": "decline",
        "budget": {"amount": 1200, "quote": "1,200", "kind": "offer"},
    }
    reply = chat.say(message, reading=reading)
    assert not has(reply, SAID_IT_WORKS)
    assert not has(reply, CLOSING)
    assert chat.state["terms"]["brand_amount"] is None
    assert not chat.snapshot.get("agreement")


@pytest.mark.parametrize(
    "objection",
    [
        "That's more than we had in mind.",
        "Thanks for the quote. It's more than we had in mind for one Reel.",
        "Thanks for the details. We love Lucía's content. Honestly, the price is higher than we expected.",
    ],
)
def test_an_objection_without_a_number_is_answered_in_order(conversation, objection):
    chat = quoted(conversation)
    first = chat.say(objection)
    assert has(first, BUDGET_ASK), first
    second = chat.say("Still too steep for us, to be honest.")
    assert not has(second, BUDGET_ASK)
    assert has(second, NUMBER_ASK), second
    third = chat.say("It's still too much.")
    assert not has(third, BUDGET_ASK) and not has(third, NUMBER_ASK)
    assert "USD 1,200" in third
    assert chat.snapshot["deal"]["quote"]["total"] == "1200.00"
    assert not chat.snapshot.get("agreement")


def test_a_budget_after_the_objection_gets_an_answer_with_a_number(conversation):
    chat = quoted(conversation)
    chat.say("That's more than we had in mind.")
    reply = chat.say("Our budget is USD 1,000.")
    assert not has(reply, BUDGET_ASK) and not has(reply, NUMBER_ASK)
    assert chat.state["terms"]["brand_amount"] == "1000.00"


def restating(message):
    """What a model returns when it reads an acceptance as the current Reel, organic."""
    return {
        "act": "accept",
        "accept_target": "current_offer",
        "package": {"items": [{"format": "instagram_reel", "quantity": 1}], "quote": message},
        "paid_usage": {"days": 0, "quote": message},
    }


def outcome(chat):
    snapshot = chat.snapshot
    return (bool(snapshot.get("agreement")), snapshot["deal"]["status"], snapshot["deal"]["quote"])


@pytest.mark.parametrize(
    "acceptance",
    [
        "Deal.",
        "Sounds good.",
        "Great, we accept. Please send the contract.",
        "Let's lock it in.",
        "Ok, 1,200 then. Deal.",
        "Fine, 1,200 works for us. Deal.",
        "Perfecto, cerramos así.",
    ],
)
def test_a_reading_that_restates_the_offer_gives_the_same_outcome(conversation, acceptance):
    plain = quoted(conversation)
    plain.say(acceptance)
    read = quoted(conversation)
    read.say(acceptance, reading=restating(acceptance))
    assert outcome(read) == outcome(plain)


@pytest.mark.parametrize("closing", ["Fine, {price} works for us. Deal.", "Ok, {price} then. Deal."])
def test_a_reading_that_restates_the_special_price_gives_the_same_outcome(conversation, closing):
    chats = []
    for reading in (False, True):
        chat = quoted(conversation)
        chat.say("Our budget is USD 1,000.")
        total = chat.snapshot["deal"]["quote"]["total"]
        message = closing.format(price=f"{int(float(total)):,}")
        chat.say(message, reading=restating(message) if reading else None)
        chats.append(chat)
    assert outcome(chats[1]) == outcome(chats[0])
