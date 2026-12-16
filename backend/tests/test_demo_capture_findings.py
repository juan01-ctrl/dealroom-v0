"""Findings from the capture of the demo conversations on the hosted app (2026-12-16).

Each test is a conversation that went wrong on the deploy, run through the store with the
model scripted to read the message the way Claude did.
"""

REEL_BRIEF = (
    "We're a fitness apparel brand. One Instagram Reel in Spanish on {date}, organic, "
    "no exclusivity, net 30."
)


def brief(text=REEL_BRIEF):
    from datetime import UTC, datetime, timedelta

    return text.format(date=(datetime.now(UTC).date() + timedelta(days=60)).strftime("%B %d, %Y"))


def test_a_first_message_with_a_question_is_answered_not_failed(conversation):
    """KeyError 'interpretation': the lookup for the brand's question ran before the turn's
    language was known, so every first message Claude read as asking something failed."""
    asked = []

    async def answerer(questions, *, policy, quote, language):
        asked.append((questions, language))
        return []

    chat = conversation(creator="lucia", brand="Glow Lab")
    text = (
        "Hey! We'd love to do something with Lucía for our launch, maybe a video or a few "
        "posts. What do you think?"
    )
    reply = chat.say(
        text,
        reading={
            "act": "question",
            "questions": [{"topic": "other", "quote": "What do you think?"}],
        },
        answerer=answerer,
    )
    assert reply and "more time" not in reply, reply
    assert [turn["result"] for turn in chat.turns] == ["published"], chat.turns
    assert all(language == "en" for _, language in asked), asked
