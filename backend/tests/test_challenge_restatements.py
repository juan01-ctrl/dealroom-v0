"""A value the brand repeats is a restatement, never a change nobody understood.

Live re-test: "30 days, as I said." got "could you tell me exactly what should change?".
"""

from test_challenge_qualification import decide

BRIEF = (
    "Our budget is $800 for one Reel + 3 stories, and we want to use it in our ads for 30 days. "
    "Content in English, live January 25 2027, no exclusivity, net 30, cash. We are a sportswear brand."
)


def after_brief(message, profile="lucia"):
    sheet = decide(BRIEF, profile)["sheet"]
    assert sheet["status"] == "quoted"
    return decide(message, profile, previous=sheet)


def test_a_period_already_on_the_offer_is_confirmed_not_questioned():
    for message in ("30 days, as I said.", "30 days", "1 month, like I mentioned"):
        outcome = after_brief(message)
        reply = outcome["reply"]
        assert "what the offer covers" in reply, message
        assert "?" not in reply, message
        assert outcome["sheet"]["quote"]["total"] == "2145.00"


def test_a_period_the_offer_does_not_have_gets_a_specific_question():
    reply = after_brief("45 days")["reply"]
    assert "45 days of what?" in reply
    assert "Paid usage, exclusivity or the payment term?" in reply
    assert "exactly what should change" not in reply


def test_a_labelled_period_is_still_a_change():
    outcome = after_brief("Make it 60 days of paid usage.")
    assert outcome["sheet"]["terms"]["paid_usage_days"] == 60
    assert "what the offer covers" not in outcome["reply"]


def test_a_period_next_to_an_unread_change_still_asks_what_changes():
    reply = after_brief("30 days, and add another one.")["reply"]
    assert "what the offer covers" not in reply
