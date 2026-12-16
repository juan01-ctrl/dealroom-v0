import pytest
from test_live_test_findings import BRIEF


@pytest.mark.parametrize("budget", [None, {"amount": 9999, "quote": "9999", "kind": "offer"}])
def test_finality_requires_evidence(conversation, fixed_workflow_clock, budget):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    reading = {"act": "final_offer"}
    if budget:
        reading["budget"] = budget
    reply = chat.say("Thanks for the details.", reading=reading)
    assert "USD" not in reply
    assert chat.snapshot["deal"]["quote"]["total"] == "1650.00"
    assert not chat.agreement


@pytest.mark.parametrize("reading", [None, {"act": "pushback"}])
def test_push_requires_price_target(conversation, fixed_workflow_clock, reading):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    chat.say(
        "Quick note: the leggings launch with a discount code for lower back support.", reading=reading
    )
    assert chat.snapshot["deal"]["quote"]["total"] == "1650.00"


def test_counter_identity(conversation, fixed_workflow_clock):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    chat.say("We can do $1450. That is our final offer.")
    first = chat.snapshot["deal"]["quote"]["total"]
    assert first == "1550.00"
    chat.say("We can do $1400. That is our final offer.")
    second = chat.snapshot["deal"]["quote"]["total"]
    assert second == "1475.00"
    chat.say("We can do $1400. That is our final offer.")
    assert chat.snapshot["deal"]["quote"]["total"] == "1400.00"
    assert not chat.agreement
