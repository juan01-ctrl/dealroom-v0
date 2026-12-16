import pytest
from test_live_test_findings import BRIEF


@pytest.mark.parametrize("reading", [None, {"act": "pushback"}])
@pytest.mark.parametrize(
    "text",
    [
        "Can you send the media kit? That is too high for us.",
        "That is too high for us. Can you send the media kit?",
    ],
)
def test_mixed_turn_covers_both(conversation, fixed_workflow_clock, reading, text):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    reply = chat.say(text, reading=reading)
    assert chat.snapshot["deal"]["quote"]["total"] == "1575.00"
    assert "media kit" in reply.lower()
    assert "same package" in reply and "net 30" not in reply


def test_plain_note(conversation, fixed_workflow_clock):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    reply = chat.say(
        "Quick note: the leggings launch with a discount code for lower back support.",
        reading={"act": "info"},
    )
    assert chat.snapshot["deal"]["quote"]["total"] == "1650.00"
    assert "USD" not in reply
    assert reply == "Thanks for the heads-up."
