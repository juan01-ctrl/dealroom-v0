"""A second counter on the same offer gets what is new, not the same paragraph again.

Live re-test: budgets of 1,400 and then 1,300 got word-for-word the same reply.
"""

from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation

BRIEF = (
    "We are a skincare brand. 2 YouTube Shorts in Spanish on December 27, 2026, we will run ads "
    "on them for 2 months, no exclusivity, net 30, cash. Tell me your price."
)


def replies(*messages):
    sheet, out = None, []
    for index, message in enumerate((BRIEF, *messages), start=1):
        kwargs = {"previous": sheet} if sheet else {}
        outcome = negotiation.negotiate(message, index, PROFILES["tomas"], NOW, **kwargs)
        sheet = outcome["sheet"]
        out.append(outcome["reply"])
    return out[1:], sheet


def test_a_second_lower_budget_is_answered_briefly_and_keeps_the_numbers():
    (first, second), sheet = replies(
        "I only have $1400 on my budget.", "Sorry, I made a mistake, my max budget is 1300"
    )
    assert "Special price for 2 YouTube Shorts" in first
    assert "420k YouTube followers" in first
    assert second != first.replace("1,400", "1,300")
    assert "The special price stays at USD 2,375 for this scope." in second
    assert "USD 1,300 is still below Tomás's rate" in second
    assert "USD 1,190" in second
    assert "followers" not in second and "Special price for" not in second
    assert sheet["quote"]["total"] == "2375.00"


def test_a_changed_package_gets_the_full_offer_again():
    (_, second), _ = replies("I only have $1400 on my budget.", "Make it 1 Short then, budget 1000.")
    assert "The special price stays" not in second
