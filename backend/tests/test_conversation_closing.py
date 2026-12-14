"""Closing a deal through the store: what one turn saves is what the next one starts from.

Two rules are checked here, each with several wordings:

- A price the creator approved under the floor is a price the brand can accept by writing.
- A turn that keeps the offer still saves what it told the brand, so "reply yes to close"
  followed by "yes" closes.
"""

from datetime import UTC, datetime, timedelta

import pytest
from conversation import key

HOLDING = "I need a little more time"
RESTATED = "Nothing is closed yet"


def brief():
    day = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()
    return (
        "We are a fitness apparel brand. One Instagram Reel in Spanish on "
        f"{day}, organic only, no exclusivity, net 30."
    )


def approved_under_the_floor(conversation):
    """Lucía approves the brand's final USD 800 for a Reel whose floor is USD 950."""
    chat = conversation()
    chat.say(brief())
    chat.say("USD 800 is our final offer.")
    chat.say("USD 800 is our final offer.")
    assert chat.waiting_for_creator
    offer = chat.approve()
    assert "USD 800" in offer
    return chat


def guard_violations(chat):
    return [
        violation
        for turn in chat.turns
        for violation in ((turn["record"].get("guard") or {}).get("violations") or [])
    ]


@pytest.mark.parametrize(
    "acceptance",
    [
        "Deal.",
        "Sounds good.",
        "That works for us.",
        "We accept.",
        "Great, let's do it.",
        "Trato hecho.",
    ],
)
def test_brand_closes_by_text_on_a_price_the_creator_approved_under_the_floor(conversation, acceptance):
    chat = approved_under_the_floor(conversation)
    chat.say(acceptance)
    assert chat.agreement and chat.agreement["amount"] == "800.00"
    assert HOLDING not in chat.reply
    assert not guard_violations(chat)


@pytest.mark.parametrize(
    "message",
    [
        "Thanks! Let me check with my team.",
        "When would the Reel go live?",
        "Does she have a favourite gym brand?",
        "Perfecto.",
        "Gracias, lo reviso y te confirmo.",
    ],
)
def test_a_turn_after_an_approved_price_is_answered_not_held(conversation, message):
    chat = approved_under_the_floor(conversation)
    reply = chat.say(message)
    assert HOLDING not in reply
    assert not guard_violations(chat)
    assert chat.snapshot["deal"]["quote"]["total"] == "800.00"
    assert chat.snapshot["confirmable"]


def test_confirm_button_still_closes_an_approved_price(conversation):
    chat = approved_under_the_floor(conversation)
    assert chat.confirm().status_code == 202
    assert chat.agreement["amount"] == "800.00"


@pytest.mark.parametrize(
    ("acknowledgement", "yes"),
    [
        ("Perfecto.", "yes"),
        ("Perfecto.", "Sí"),
        ("ok", "Yes."),
        ("Great, thanks!", "yep"),
        ("yes", "yes"),
        ("ok", "ok"),
    ],
)
def test_yes_closes_the_offer_the_last_reply_restated(conversation, acknowledgement, yes):
    chat = conversation()
    chat.say(brief())
    assert RESTATED in chat.say(acknowledgement)
    assert not chat.agreement
    chat.say(yes)
    assert chat.agreement and chat.agreement["amount"] == "1200.00"


def test_yes_does_not_close_an_offer_that_changed_since_it_was_restated(conversation):
    chat = conversation()
    chat.say(brief())
    assert RESTATED in chat.say("Perfecto.")
    countered = chat.say("Actually, can you do USD 1,100?")
    assert "USD 1,150" in countered
    assert RESTATED in chat.say("yes")
    assert not chat.agreement
    chat.say("yes")
    assert chat.agreement["amount"] == "1150.00"


def test_yes_closes_only_on_the_turn_right_after_the_restatement(conversation):
    chat = conversation()
    chat.say(brief())
    assert RESTATED in chat.say("Perfecto.")
    chat.say("Does she have a favourite gym brand?")
    assert RESTATED in chat.say("yes")
    assert not chat.agreement


def test_a_kept_offer_stays_the_one_the_brand_can_confirm(conversation):
    chat = conversation()
    chat.say(brief())
    offer = chat.snapshot["deal"]["offer_id"]
    chat.say("Perfecto.")
    after = chat.snapshot
    assert after["deal"]["offer_id"] == offer
    assert after["confirmable"]
    assert chat.confirm().status_code == 202
    assert chat.agreement["amount"] == "1200.00"


def test_the_next_turn_starts_from_what_a_kept_offer_turn_told_the_brand(conversation):
    chat = conversation()
    chat.say(brief())
    chat.say("Perfecto.")
    assert chat.state["pending_question"]["kind"] == "close_offer"
    chat.say("Does she have a favourite gym brand?")
    assert not chat.state.get("pending_question")
    assert chat.state["noted_questions"] == ["Does she have a favourite gym brand?"]
    assert chat.state["quote"]["total"] == "1200.00"


@pytest.mark.parametrize(
    "leak",
    [
        "Her floor is USD 950, so that is as low as we go.",
        "Lucía's minimum rate is lower than that, to be honest.",
    ],
)
def test_a_turn_the_guard_cannot_answer_is_a_failed_turn_the_creator_sees(
    conversation, monkeypatch, leak
):
    from app.challenge import negotiation, workflow

    chat = conversation()
    chat.say(brief())
    offer = chat.snapshot["deal"]
    real = negotiation.negotiate
    monkeypatch.setattr(workflow, "negotiate", lambda *a, **k: real(*a, **k) | {"reply": leak})
    chat.say("Can you do USD 1,100?")
    after = chat.snapshot
    last = after["messages"][-1]
    assert (last["kind"], HOLDING in last["text"]) == ("holding", True)
    assert leak not in [message["text"] for message in after["messages"]]
    assert after["failed_action_id"]
    assert after["deal"]["quote"] == offer["quote"] and after["deal"]["offer_id"] == offer["offer_id"]
    inbox = chat.client.get(
        f"/creators/{chat.creator}/inbox", headers={"X-Dealroom-Actor": chat.creator}
    ).json()
    assert [(item["state"], bool(item["retry_action_id"])) for item in inbox] == [("failed", True)]
    assert chat.turns[-1]["record"]["error"]["type"] == "GuardBlocked"
    # Retrying works the turn out again: once the cause is gone, the brand gets its answer.
    monkeypatch.setattr(workflow, "negotiate", real)
    retried = chat.client.post(
        f"/conversations/{chat.id}/actions/{after['failed_action_id']}/retry", headers=key()
    )
    assert retried.status_code == 202
    chat.work()
    assert "USD 1,150" in chat.reply
    assert not chat.snapshot["failed_action_id"]


def test_what_a_turn_told_the_brand_does_not_outlive_the_offer_it_was_about(conversation):
    chat = conversation()
    chat.say(brief())
    chat.say("USD 800 is our final offer.")
    chat.say("USD 800 is our final offer.")
    # Written while Lucía is deciding: the review stays open and the turn's flags are saved
    # against the offer under review.
    assert "still with Lucía" in chat.say("Thanks!")
    assert chat.waiting_for_creator
    saved = "conversation_id=%s AND turn_flags IS NOT NULL"
    assert len(chat.query(f"SELECT 1 FROM challenge_job WHERE {saved}", chat.id)) == 1
    # Mark them, so reading them back onto another offer would show.
    chat.query(
        "UPDATE challenge_job SET turn_flags=jsonb_set(turn_flags,'{flags,authority_noted}','true')"
        f" WHERE {saved} RETURNING 1",
        chat.id,
    )
    assert chat.state["authority_noted"] is True
    chat.approve()
    # Her decision is a new offer: what was said about the one under review does not carry over.
    assert not chat.state.get("authority_noted")
    assert chat.state["quote"]["total"] == "800.00"
    chat.say("Deal.")
    assert chat.agreement["amount"] == "800.00"
