"""A live conversation on the hosted demo (Claude) in which the agent never negotiated.

Pulso asked Lucía for one Reel and three Stories with a budget of USD 1,300 against a rate of
USD 1,650, then pushed: "That's too high for us", "Can you do better?", "Our budget is really
USD 1,300". The agent repeated USD 1,650 every time, because the pushback step `price_stage`
grants was reset to the published price whenever the brand named no new number. A restated
budget ended in "Sorry, I'm going in circles", and a pasted list marker ("10. We really want…")
was read as an offer of USD 10.

A talent manager moves once when a brand with a reachable budget pushes back, keeps the smaller
package at its own price, and does not go below the creator's floors or name them.
"""

from decimal import Decimal

from test_conversation_pending import guard_violations
from test_live_test_findings import BRIEF

RATE = Decimal("1650.00")


def total(chat) -> Decimal:
    return Decimal(chat.snapshot["deal"]["quote"]["total"])


def opened(conversation):
    chat = conversation(creator="lucia", brand="Pulso")
    first = chat.say(BRIEF)
    assert "USD 1,650" in first and "USD 1,200" in first, first
    return chat


def test_a_push_on_the_first_quote_earns_one_concession(conversation):
    chat = opened(conversation)
    reply = chat.say("We really want both the Reel and the Stories. Can you do better?")
    moved = total(chat)
    assert Decimal(1300) < moved < RATE, reply
    assert f"USD {moved:,.0f}" in reply, reply
    assert "rate stays at" not in reply
    # The smaller package keeps its own price: it was not what the brand pushed on.
    assert chat.snapshot["deal"]["scope_alternative"]["total"] == "1200.00"
    assert not guard_violations(chat)


def test_a_price_objection_without_leaving_is_negotiated_not_closed(conversation):
    chat = opened(conversation)
    reply = chat.say("That's too high for us.")
    assert "thanks for letting me know" not in reply.lower(), reply
    assert total(chat) < RATE, reply
    assert "USD 1,200" in reply, reply


def test_the_concession_is_given_once_per_package(conversation):
    chat = opened(conversation)
    chat.say("Can you do better?")
    moved = total(chat)
    again = chat.say("We really want both. Can you do better?")
    assert total(chat) == moved, again
    assert "going in circles" not in again


def test_a_restated_budget_is_a_push_not_a_loop(conversation):
    chat = opened(conversation)
    chat.say("Can you do better?")
    reply = chat.say("Our budget is really USD 1,300. Can you do better?")
    assert "going in circles" not in reply, reply
    assert total(chat) < RATE
    assert not guard_violations(chat)


def test_a_list_marker_is_not_an_offer(conversation):
    chat = opened(conversation)
    reply = chat.say(
        "10. We really want both the Reel and the Stories. Can you do better?",
        reading={
            "act": "counter",
            "budget": {"amount": 10, "quote": "10", "kind": "offer"},
        },
    )
    assert "USD 10 " not in reply and "USD 10," not in reply, reply
    assert chat.snapshot["deal"]["terms"]["brand_amount"] == "1300.00"


def test_walking_away_on_price_still_gets_a_gracious_close(conversation):
    chat = opened(conversation)
    reply = chat.say("That's too expensive for us, we'll pass.")
    assert "thanks for letting me know" in reply.lower(), reply
    assert "USD 1,200" in reply, reply
    assert total(chat) == RATE
