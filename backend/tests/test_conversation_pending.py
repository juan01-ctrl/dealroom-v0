"""Pending states through the store: something the deal is waiting on is a fact about the deal.

Two rules are checked here, each with several wordings:

- While the creator is deciding, a brand message that changes nothing leaves the review open.
- A request the creator does not offer is asked about once. After that the conversation goes
  on: questions are answered, a package is quoted, and a brand that insists gets its request
  passed to the creator once.
"""

from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
from test_conversation_closing import brief, guard_violations

BLOCKER = "Before I can quote"


def day(ahead=60):
    return (datetime.now(UTC).date() + timedelta(days=ahead)).isoformat()


def under_review(conversation):
    """The brand's final USD 800 is with Lucía; the last published price was USD 1,050."""
    chat = conversation()
    chat.say(brief())
    chat.say("USD 800 is our final offer.")
    chat.say("USD 800 is our final offer.")
    assert chat.waiting_for_creator
    return chat


@pytest.mark.parametrize(
    "message",
    [
        "ok",
        "Perfecto.",
        "yes",
        "ok, we'll wait",
        "Gracias, quedo atenta.",
        "Any update?",
        "When will she answer?",
        "Why is it held?",
        "Does she have a favourite gym brand?",
        "Deal.",
    ],
)
def test_a_message_that_changes_nothing_leaves_the_creator_review_open(conversation, message):
    chat = under_review(conversation)
    waiting = chat.approval["id"]
    reply = chat.say(message)
    assert chat.waiting_for_creator
    assert chat.approval["id"] == waiting
    # The reply is about the review, never the earlier price put back on the table.
    assert "Lucía" in reply
    assert "1,050" not in reply and "budget" not in reply
    assert not chat.snapshot.get("agreement")
    # Her decision still lands on the offer she was asked about.
    assert "USD 800" in chat.approve()
    chat.say("Deal.")
    assert chat.agreement["amount"] == "800.00"
    assert not guard_violations(chat)


def test_a_question_asked_during_the_review_is_noted_once_for_the_creator(conversation):
    chat = under_review(conversation)
    reply = chat.say("Does she have a favourite gym brand?")
    assert "question" in reply
    assert chat.notes == ["Does she have a favourite gym brand?"]


@pytest.mark.parametrize(
    ("change", "status"),
    [
        # A bigger package is a new offer with its own price.
        ("Add 3 Stories to the package.", "quoted"),
        # Asked as a question, the same change goes to her with the price the brand holds.
        ("Can we add a Story?", "awaiting_review"),
    ],
)
def test_a_changed_package_replaces_the_offer_under_review(conversation, change, status):
    chat = under_review(conversation)
    waiting = chat.approval["id"]
    chat.say(change)
    assert chat.snapshot["deal"]["status"] == status
    assert not chat.waiting_for_creator or chat.approval["id"] != waiting
    stale = chat.query("SELECT state FROM challenge_approval WHERE id=%s", waiting)
    assert stale[0]["state"] == "superseded"


def test_the_published_price_named_during_the_review_ends_it(conversation):
    chat = under_review(conversation)
    reply = chat.say("ok let's do 1,050 then")
    assert not chat.waiting_for_creator
    assert "USD 1,050" in reply
    assert chat.snapshot["deal"]["status"] == "quoted"


@pytest.mark.parametrize("message", ["No thanks.", "Never mind, we'll pass.", "Not interested anymore."])
def test_a_no_during_the_review_ends_the_request(conversation, message):
    chat = under_review(conversation)
    chat.say(message)
    assert not chat.waiting_for_creator
    assert chat.snapshot["deal"]["status"] == "withdrawn"


# A request outside what the creator offers.

EVENT = "Hello, we make gaming keyboards. We want Tomás to attend our product launch event in person."


def asked_about_the_event(conversation):
    chat = conversation(creator="tomas", brand="Northwind")
    reply = chat.say(EVENT + " How much would that cost?")
    assert "in-person" in reply and "?" in reply
    return chat


def replies(chat):
    return [message["text"] for message in chat.agent_messages]


def test_a_request_outside_the_menu_is_asked_about_once(conversation):
    chat = asked_about_the_event(conversation)
    for message in (
        "could he do a tiktok instead? he has one",
        "and a plain ugc video?",
        "What's the next step?",
    ):
        reply = chat.say(message)
        assert BLOCKER not in reply
    texts = replies(chat)
    assert all(first != second for first, second in pairwise(texts))
    # An appearance is an inquiry for the creator: its details are asked for once, and the
    # brand is never asked to drop it (that was the old blanket refusal).
    assert sum("city or venue" in text for text in texts) == 1
    assert not any("go ahead without" in text for text in texts)
    assert not guard_violations(chat)


def test_a_question_about_a_format_is_answered_while_a_request_is_open(conversation):
    chat = asked_about_the_event(conversation)
    reply = chat.say("could he do a tiktok instead? he has one")
    assert "TikTok" in reply
    assert "YouTube Short" in reply


@pytest.mark.parametrize(
    "package",
    [
        "ok no event then. 2 YouTube Shorts in Spanish on {day} instead",
        "Forget the event. 2 YouTube Shorts in Spanish on {day}.",
        "Just 2 YouTube Shorts in Spanish on {day} then.",
        "Sin el evento entonces. 2 Shorts de YouTube en español para el {day}.",
    ],
)
def test_dropping_the_request_gets_the_package_quoted(conversation, package):
    chat = asked_about_the_event(conversation)
    reply = chat.say(package.format(day=day()))
    assert chat.snapshot["deal"]["status"] == "quoted", reply
    assert "in-person" not in reply and "presencia" not in reply
    assert not chat.state.get("pending_requirements")
    chat.say("Deal.")
    assert chat.agreement
    assert not guard_violations(chat)


def test_a_package_sent_without_answering_is_quoted_and_says_what_it_leaves_out(conversation):
    chat = asked_about_the_event(conversation)
    reply = chat.say(f"2 YouTube Shorts in Spanish on {day()}, budget USD 3,000.")
    assert chat.snapshot["deal"]["status"] == "quoted", reply
    assert "USD" in reply
    assert "doesn't include in-person appearances" in reply
    # The quote said what it leaves out, so it is one the brand can accept.
    chat.say("Deal.")
    assert chat.agreement
    assert not guard_violations(chat)


def test_a_brand_that_insists_with_the_details_gets_one_request_to_the_creator(conversation):
    chat = asked_about_the_event(conversation)
    reply = chat.say(
        "We really want him at the launch. It's in Córdoba on March 15, 2027, two hours at "
        "night, and the fee would be USD 2,000. Could you check with Tomás?"
    )
    assert BLOCKER not in reply and "go ahead without" not in reply
    assert "passed" in reply and "Tomás" in reply
    # One creator-visible entry with the request, its date and its place. The fee offered for
    # the event is not the brand's budget for content.
    [note] = chat.notes
    assert "2027-03-15" in note and "Córdoba" in note
    assert not (chat.snapshot["deal"]["terms"] or {}).get("brand_amount")
    # Insisting again adds nothing for the creator and does not repeat the sentence.
    again = chat.say("Please, we really want him at the event.")
    assert again != reply
    assert "passed" not in again
    assert len(chat.notes) == 1
    # The conversation is still open for what he does offer.
    quoted = chat.say(f"OK. Then 2 YouTube Shorts in Spanish on {day()}.")
    assert chat.snapshot["deal"]["status"] == "quoted", quoted
    assert not guard_violations(chat)


@pytest.mark.parametrize(
    "insisting",
    ["No, we need him at the event. Please check with him.", "We can pay USD 2,000 for it.", "No."],
)
def test_insisting_without_the_event_details_passes_nothing_yet(conversation, insisting):
    """Old contract: any insistence went to the creator at once. New contract (attendance is an
    inquiry): nothing reaches the creator until the event's date and place are known."""
    chat = asked_about_the_event(conversation)
    reply = chat.say(insisting)
    assert "passed" not in reply
    assert chat.notes == []
    assert not chat.waiting_for_creator
    assert not guard_violations(chat)


@pytest.mark.parametrize(
    "answer", ["Yes, go ahead without it.", "ok", "Sure, that's fine.", "Sí, sin problema."]
)
def test_a_yes_to_going_ahead_without_it_closes_the_question(conversation, answer):
    chat = conversation(creator="tomas", brand="Northwind")
    asked = chat.say(
        f"2 YouTube Shorts in Spanish on {day()} for our gaming headset. We also need the raw footage."
    )
    assert "go ahead without" in asked
    reply = chat.say(answer)
    assert chat.snapshot["deal"]["status"] == "quoted", reply
    assert not chat.state.get("pending_requirements")
