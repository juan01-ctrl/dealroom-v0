from test_live_test_findings import BRIEF

from app.challenge.reader import validate_read


def test_terminal_evidence(conversation, fixed_workflow_clock):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF, reading={"act": "withdraw"})
    assert chat.snapshot["deal"]["status"] == "quoted"
    assert chat.snapshot["deal"]["quote"]["total"] == "1650.00"


def test_requirement_evidence():
    quote = "Our campaign is in December."
    reading = validate_read(
        {"act": "change", "requirements": [{"kind": "in_person", "quote": quote}]},
        quote,
        {},
        trusted=True,
    )
    assert not reading.requirements


def test_paraphrased_withdrawal_pauses_without_extending_offer(conversation, fixed_workflow_clock):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    before = chat.state
    chat.say("We're shelving this campaign.", reading={"act": "withdraw"})
    paused = chat.state
    assert paused["paused"] is True
    assert paused["offer_id"] == before["offer_id"]
    assert paused["valid_until"] == before["valid_until"]
    assert not chat.snapshot["confirmable"]
    chat.say("We'd like to resume.")
    assert not chat.state.get("paused")
    assert chat.state["valid_until"] == before["valid_until"]
