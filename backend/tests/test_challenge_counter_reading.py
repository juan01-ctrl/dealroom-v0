"""Counters from the Haiku stress runs that corrupted the package or the price.

Each message here came from a simulated brand. Before the fix, the package grew, a day of the
month became a count, or the agent asked for a budget the brand had just named.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation

LUCIA = PROFILES["lucia"]
TOMAS = PROFILES["tomas"]
REEL = (
    "We're launching running leggings and want one Spanish Reel on February 9, 2027, "
    "organic only, no exclusivity, net 30."
)
INTEGRATION = (
    "Somos una marca de sillas de oficina ergonómicas y queremos una integración en YouTube más "
    "dos Shorts en español para el 9 de febrero de 2027, orgánico, sin exclusividad y pago a 30 "
    "días. Tenemos un presupuesto de USD 3.800."
)


def lines(outcome: dict) -> dict[str, int]:
    quote = outcome["sheet"].get("quote")
    assert quote, outcome["reply"]
    return {line["code"]: line["quantity"] for line in quote["offer_terms"]["deliverables"]}


@pytest.mark.parametrize(
    "message",
    [
        "Yes, just the one Instagram Reel, Spanish, Feb 9 - that's the deliverable. If you can do 900 I can get it approved today.",
        "Just the one Reel, Feb 9.",
        "One Reel, 9 de febrero.",
    ],
)
def test_a_day_of_the_month_is_not_a_count(message):
    # A05: "Feb 9" next to "the one Reel" was read as a recount, and 9 Reels were quoted.
    sheet = negotiation.negotiate(REEL, 1, LUCIA, NOW)["sheet"]
    assert lines(negotiation.negotiate(message, 2, LUCIA, NOW, previous=sheet)) == {"instagram_reel": 1}


@pytest.mark.parametrize(
    "message",
    [
        "Dale, 5.025 ya es otra cosa. Si lo dejamos en USD 4.700 por integración + 2 Shorts, te cierro hoy.",
        "USD 4.700 por integración más 2 Shorts.",
        "another creator with similar reach quoted us 4,000 for the same package. Can we do USD 4,700?",
    ],
)
def test_other_and_another_add_nothing_unless_they_name_an_item(message):
    # A07: "ya es otra cosa" added 2 Shorts twice; A05: "another creator" asked for the scope again.
    sheet = negotiation.negotiate(INTEGRATION, 1, TOMAS, NOW)["sheet"]
    assert lines(negotiation.negotiate(message, 2, TOMAS, NOW, previous=sheet)) == {
        "youtube_integration": 1,
        "youtube_short": 2,
    }


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Can we add another Short?", 3),
        ("Sumá otro Short.", 3),
        ("We'd like one more YouTube Short too.", 3),
    ],
)
def test_another_item_still_adds_one(message, expected):
    sheet = negotiation.negotiate(INTEGRATION, 1, TOMAS, NOW)["sheet"]
    assert (
        lines(negotiation.negotiate(message, 2, TOMAS, NOW, previous=sheet))["youtube_short"] == expected
    )


@pytest.mark.parametrize(
    "message",
    [
        "Your USD 5,300 is too much. Can we do USD 4,300?",
        "Los USD 5.300 se nos van de lo aprobado. Si cerramos en USD 4.300, ¿te sirve?",
        "We can't do USD 5,300. How about USD 4,300?",
    ],
)
def test_our_price_quoted_back_is_not_a_second_budget(message):
    # F03, G03: the brand repeats our price next to its counter, and we asked for "the exact budget".
    sheet = negotiation.negotiate(INTEGRATION, 1, TOMAS, NOW)["sheet"]
    assert sheet["quote"]["total"] == "5300.00"
    outcome = negotiation.negotiate(message, 2, TOMAS, NOW, previous=sheet)
    assert outcome["sheet"]["status"] == "quoted", outcome["reply"]
    assert outcome["sheet"]["terms"]["brand_amount"] == "4300.00"


def test_two_new_amounts_still_need_the_brand_to_pick_one():
    sheet = negotiation.negotiate(INTEGRATION, 1, TOMAS, NOW)["sheet"]
    outcome = negotiation.negotiate("We can do USD 4,100 or USD 4,300.", 2, TOMAS, NOW, previous=sheet)
    assert outcome["sheet"]["status"] != "quoted" or outcome["sheet"]["terms"]["brand_amount"] not in {
        "4100.00",
        "4300.00",
    }
