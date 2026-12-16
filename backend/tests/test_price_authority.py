import pytest
from test_live_test_findings import BRIEF


@pytest.mark.parametrize("budget", [None, {"amount": 9999, "quote": "9999", "kind": "offer"}])
def test_finality_requires_evidence(conversation, fixed_workflow_clock, budget):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    reading = {"act": "final_offer"}
    if budget:
        reading["budget"] = budget
    chat.say("Thanks for the details.", reading=reading)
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
