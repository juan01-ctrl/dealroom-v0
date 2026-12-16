import pytest
from test_live_test_findings import BRIEF


@pytest.mark.parametrize(
    ("message", "amount", "quote", "expected"),
    [
        ("Another creator quoted $1400.", 1400, "1400", "1300.00"),
        ("We expect 1400 views.", 1400, "1400", "1300.00"),
        ("Otra creadora cotizó $1400.", 1400, "1400", "1300.00"),
        ("Last year we paid $1400.", 1400, "1400", "1300.00"),
        ("They quoted $1400. We offer $1400.", 1400, "1400", "1400.00"),
        ("They quoted $1400. We can do $1450.", 1450, "1450", "1450.00"),
    ],
)
@pytest.mark.parametrize("model", [False, True])
def test_non_offer_preserves_state(
    conversation, fixed_workflow_clock, message, amount, quote, expected, model
):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    before = chat.snapshot["deal"]
    state = chat.state
    reading = {"act": "counter", "budget": {"amount": amount, "quote": quote, "kind": "offer"}}
    reply = chat.say(message, reading=reading if model else None)
    after = chat.snapshot["deal"]
    assert after["terms"]["brand_amount"] == expected
    if message == "Another creator quoted $1400.":
        assert "comparison" in reply and "budget" in reply
    if expected == "1300.00":
        assert after["quote"]["total"] == before["quote"]["total"]
        assert after["offer_id"] == before["offer_id"]
        assert chat.state["highest_brand_amount"] == state["highest_brand_amount"]
        assert chat.state["stage"] == state["stage"]
