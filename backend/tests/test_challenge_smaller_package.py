"""What a reply says about the smaller package, and which numbers are a brand's budget.

The smaller package is named by what actually changes against the offer: fewer items, shorter
paid usage, less exclusivity. It is never described as "the same content" when items were
dropped, never as "the same rights" when exclusivity was cut, and never said to fit a budget it
is above. A package already published at a price is not offered again for more.

A reference number (an order, an invoice, a ticket) is never a budget.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation

LUCIA = PROFILES["lucia"]
REEL = "One Instagram Reel in English, live Feb 9, 2027, organic only. We sell running apparel."
EXCLUSIVE = REEL + " 60 days of category exclusivity. Budget is USD 1,650."


def run(*messages, previous=None, start=1):
    sheet, outcome, last = previous, None, None
    for turn, message in enumerate(messages, start):
        outcome = negotiation.negotiate(message, turn, LUCIA, NOW, previous=sheet, last_reply=last)
        sheet, last = outcome["sheet"], outcome["reply"] or last
    return outcome


def items(offer):
    return [(line["code"], line["quantity"]) for line in offer["offer_terms"]["deliverables"]]


@pytest.fixture
def quoted():
    outcome = run(REEL + " Budget is USD 1,200.")
    assert outcome["sheet"]["quote"]["total"] == "1200.00", outcome["reply"]
    return outcome["sheet"]


@pytest.mark.parametrize(
    "message",
    [
        "Can you check the status for order 48213?",
        "Before we go on: can you check order #48213? Also, what's her audience split?",
        "Invoice 48213 is still unpaid on our side, can you look?",
        "Our PO number is 77120, please put it on the agreement.",
        "Ticket 55512 was opened for the shipment, any news?",
        "Reference no. 90210 for our records.",
    ],
)
def test_a_reference_number_is_never_a_budget(quoted, message):
    outcome = run(message, previous=quoted, start=2)
    sheet = outcome["sheet"]
    assert sheet["terms"].get("brand_amount") in (None, quoted["terms"].get("brand_amount"))
    # A payment question may go to Lucía; when the quote stays, its price does not move.
    assert (sheet.get("quote") or quoted["quote"])["total"] == "1200.00", outcome["reply"]
    assert "works for the same scope" not in outcome["reply"]


@pytest.mark.parametrize("message", ["Deal at 900.", "1,000?", "We can do 1,100 for it."])
def test_a_bare_figure_is_still_a_counter(quoted, message):
    outcome = run(message, previous=quoted, start=2)
    assert outcome["sheet"]["terms"]["brand_amount"] is not None, outcome["reply"]


def test_a_smaller_package_with_fewer_items_is_named_not_called_the_same_content():
    outcome = run(
        REEL + " Budget is USD 600.",
        "We could stretch to $1,500 if you throw in a set of Stories and 30 days of paid usage.",
        "yeah",
    )
    sheet, reply = outcome["sheet"], outcome["reply"]
    alternative = sheet["scope_alternative"]
    assert items(alternative) == [("instagram_reel", 1)]
    assert "the same content" not in reply
    assert "an Instagram Reel with organic use only" in reply, reply


def test_a_smaller_package_with_less_exclusivity_says_so():
    outcome = run(EXCLUSIVE)
    sheet, reply = outcome["sheet"], outcome["reply"]
    alternative = sheet["scope_alternative"]
    assert alternative["offer_terms"]["exclusivity_days"] < 60, reply
    assert "the same rights" not in reply
    assert "organic use only would be" not in reply
    days = alternative["offer_terms"]["exclusivity_days"]
    assert f"{days} days of category exclusivity" in reply, reply


def test_a_smaller_package_is_never_said_to_fit_a_budget_it_is_above():
    outcome = run(EXCLUSIVE, "Our budget is USD 800.")
    reply = outcome["reply"]
    assert "still fits" not in reply, reply
    assert "sigue entrando" not in reply


def test_a_package_published_at_a_lower_price_is_not_offered_again_for_more():
    special = run(REEL + " Budget is USD 600.", "$700 is our final offer.")
    published = special["sheet"]["quote"]
    assert items(published) == [("instagram_reel", 1)]
    outcome = run(
        "We could stretch to $1,500 if you throw in a set of Stories and 30 days of paid usage.",
        "yeah",
        previous=special["sheet"],
        start=3,
    )
    alternative = outcome["sheet"]["scope_alternative"]
    assert items(alternative) == [("instagram_reel", 1)]
    assert alternative["offer_terms"]["paid_usage_days"] == 0
    assert float(alternative["total"]) <= float(published["total"]), outcome["reply"]


def test_the_smaller_package_reads_naturally_in_spanish():
    outcome = run(
        "Un Reel de Instagram en español para el 9 de febrero de 2027, solo orgánico, con 60 días "
        "de exclusividad en la categoría. Vendemos ropa deportiva. Presupuesto: USD 1.650."
    )
    reply = outcome["reply"]
    assert "los mismos derechos" not in reply
    assert "días de exclusividad" in reply, reply
