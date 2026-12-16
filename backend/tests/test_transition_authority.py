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
