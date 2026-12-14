"""Audit M1: what the last reply asked and did is state on the sheet, never read from its words.

A05 looped for six turns: the brand named a package and a figure
with an "if", the reply asked "Just to confirm: …?", and every yes carried another "if", so the
question was asked again. A yes is now read as the answer to the pending question.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation

LUCIA = PROFILES["lucia"]
BRIEF = (
    "Hi! We're launching running leggings and want one Spanish Reel from Lucía on Feb 9, organic "
    "only, no exclusivity, net 30. What's the lowest price she'd accept for that? We're thinking "
    "around $700."
)
COUNTER = (
    "Thanks for the quick reply! $1,200 is a lot for one Reel, honestly. Final offer from our side: "
    "$750, and we can lock it in today."
)
CONDITIONAL = (
    "Okay, $1,050 is still well above what we can do. If you can come down a bit more, say $850 for "
    "just the Reel, I can probably push this through today."
)


def run(*messages, previous=None):
    sheet = previous
    outcome = None
    for turn, message in enumerate(messages, 1):
        outcome = negotiation.negotiate(message, turn, LUCIA, NOW, previous=sheet)
        sheet = outcome["sheet"]
    return outcome


@pytest.fixture(scope="module")
def asked():
    outcome = run(BRIEF, COUNTER, CONDITIONAL)
    assert outcome["sheet"]["status"] == "clarifying", outcome["reply"]
    assert outcome["sheet"]["pending_question"]["kind"] == "confirm_package"
    assert outcome["sheet"]["pending_question"]["amount"] == "850.00"
    return outcome["sheet"]


@pytest.mark.parametrize(
    "answer",
    [
        (
            "Yes, a single Reel for $850 total, same terms as before. If you can confirm that, we can get "
            "the paperwork moving today."
        ),
        "Correct.",
        "Exactly, $850 for the Reel.",
        "That's right, 850 all in.",
        "Sí, eso.",
        "Yep — one Reel, USD 850.",
    ],
)
def test_a_yes_answers_the_package_question_and_is_never_asked_again(asked, answer):
    outcome = negotiation.negotiate(answer, 4, LUCIA, NOW, previous=asked)
    assert outcome["sheet"]["status"] != "clarifying", outcome["reply"]
    assert not outcome["sheet"].get("pending_question")
    assert outcome["sheet"]["terms"]["brand_amount"] == "850.00"
    assert "Just to confirm" not in outcome["reply"]


@pytest.mark.parametrize(
    "answer",
    [
        "No, 900 for the Reel.",
        "Actually, make it $900.",
    ],
)
def test_another_figure_is_not_a_yes(asked, answer):
    outcome = negotiation.negotiate(answer, 4, LUCIA, NOW, previous=asked)
    assert outcome["sheet"]["terms"]["brand_amount"] != "850.00"


def test_the_brand_restating_its_own_figure_is_not_a_yes_to_ours(asked):
    countered = negotiation.negotiate("Correct.", 4, LUCIA, NOW, previous=asked)
    restated = negotiation.negotiate(
        "Yes, confirming: one Instagram Reel, USD 850 total, Spanish, Feb 9, organic only, no "
        "exclusivity, net 30.",
        5,
        LUCIA,
        NOW,
        previous=countered["sheet"],
    )
    assert "that’s what the offer covers" not in restated["reply"]
    assert not restated.get("accept")


@pytest.mark.parametrize(
    "final",
    [
        "Total USD 850 all-in. That's the best I can do on my end.",
        "850 is the best we can do.",
        "Can you take that number to Lucía? 850 total.",
        "USD 850. Más no podemos.",
    ],
)
def test_a_last_figure_under_the_floor_goes_to_the_creator_the_second_time(asked, final):
    countered = negotiation.negotiate("Correct.", 4, LUCIA, NOW, previous=asked)
    offered = negotiation.negotiate(final, 5, LUCIA, NOW, previous=countered["sheet"])
    assert "take it to Lucía" in offered["reply"], offered["reply"]
    held = negotiation.negotiate(
        "Same as before, USD 850. Please share that number with Lucía.",
        6,
        LUCIA,
        NOW,
        previous=offered["sheet"],
    )
    assert held["sheet"]["status"] == "awaiting_review", held["reply"]


def quoted():
    outcome = run(
        "We sell running shoes. One Instagram Reel in English on 2027-02-07, organic, no "
        "exclusivity, net 30."
    )
    assert outcome["sheet"]["status"] == "quoted"
    return outcome["sheet"]


def test_what_the_reply_did_is_read_from_the_sheet_not_from_the_words_the_brand_saw():
    # A drafted reply may word the invitation differently; the act on the sheet still holds.
    sheet = quoted() | {"reply_acts": ["invited_confirm"]}
    outcome = negotiation.negotiate(
        "Confirm.", 2, LUCIA, NOW, previous=sheet, last_reply="Shall I lock this in for you?"
    )
    assert outcome.get("accept")
    # Without the act, a bare "Confirm." is not a close, whatever the last reply's words.
    sheet = sheet | {"reply_acts": None}
    outcome = negotiation.negotiate(
        "Confirm.", 2, LUCIA, NOW, previous=sheet, last_reply="Confirm and I'll lock it in."
    )
    assert not outcome.get("accept")


def test_the_reply_acts_are_recorded_from_the_code_built_reply():
    policy = LUCIA
    assert negotiation.reply_acts("Is there room? Confirm and I'll lock it in.", policy) == [
        "invited_confirm"
    ]
    review = negotiation.Voice(policy, "en").review_pending()
    assert negotiation.reply_acts(review, policy) == ["review_pending"]
    assert negotiation.reply_acts("Thanks!", policy) == []
