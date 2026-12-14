"""A term the brand states twice in one message, with different values.

Code finds the disagreement from the message's structure (each clause states the term on its own),
and the value stated last is the brand's word on it, whatever words come between. Questions float
options and are not statements. A model reading that quotes the replaced value never wins over it.
No list of correction words decides anything.
"""

import pytest
from test_challenge_replay_reader import decide, read

from app.challenge.conflicts import find_conflicts

B = "We sell activewear. One Instagram Reel in English, live 2027-02-10, organic, no exclusivity, net 30."
B_ES = (
    "Vendemos ropa deportiva. Un Reel de Instagram en español, sale el 10 de febrero de 2027, "
    "orgánico, sin exclusividad, pago a 30 días."
)


def run(messages, profile="lucia", language="en"):
    sheet, outcome = None, None
    for message in messages:
        outcome = decide(message, profile, previous=sheet, language=language)
        sheet = outcome["sheet"]
    return outcome


def turn(message, raw, previous, profile="lucia", language="en"):
    reading = read(raw, message, profile)
    return decide(message, profile, previous=previous, reading=reading, language=language)


def items(outcome):
    return [(line["code"], line["quantity"]) for line in outcome["sheet"]["terms"]["deliverables"]]


def total(outcome):
    return (outcome["sheet"].get("quote") or {}).get("total")


# What counts as two values for one term, read from structure.


@pytest.mark.parametrize(
    ("message", "priced", "fields"),
    [
        ("Budget 1,000, I mean 1,300.", True, {"brand_amount"}),
        ("We'd rather pay 1,000. No, let's say 1,100.", True, {"brand_amount"}),
        ("1,000... hmm, 1,100 works better.", True, {"brand_amount"}),
        ("Presupuesto USD 900, mejor USD 1.000.", False, {"brand_amount"}),
        ("Two Reels, sorry, one Reel.", False, {"deliverables"}),
        ("Make it 3 TikToks instead. Actually 2.", False, {"deliverables"}),
        ("Quiero 2 reels. Bueno, 1.", False, {"deliverables"}),
        ("3 TikToks; on second thought, 2 TikToks.", False, {"deliverables"}),
        # One value each: not a conflict.
        ("Sorry, we need 3 shorts, not 1.", False, set()),
        ("2 Reels. Add one more Reel.", False, set()),
        ("1 Reel and 1 TikTok. The Reel in English.", False, set()),
        ("quiero sacar un reel y sumar una story", False, set()),
        ("al final es solo un reel y 2 stories", False, set()),
        ("Your 2,000 is too much. 1,800?", True, set()),
        ("Quick yes or no: would 960 work? What about 955?", True, set()),
        ("1 Reel, net 30, live 2027-02-10.", False, set()),
        ("Budget USD 1,200. If you add a Story we could do USD 1,400.", False, set()),
    ],
)
def test_conflicts_come_from_structure(message, priced, fields):
    assert find_conflicts(message, priced=priced, ours={"2000.00"}).fields == fields


@pytest.mark.parametrize(
    ("message", "amount"),
    [
        ("Budget 1,000, I mean 1,300.", "1300.00"),
        ("We'd rather pay 1,000. No, let's say 1,100.", "1100.00"),
        ("1,100. Hmm, 1,000 is better for us.", "1000.00"),
        ("Presupuesto 900, mejor 1.000.", "1000.00"),
        ("1,000, 1,100... ok, 1,000.", "1000.00"),
    ],
)
def test_the_last_amount_stated_is_the_offer(message, amount):
    assert find_conflicts(message, priced=True).last("brand_amount")[0] == amount


# Code alone: the last word counts, nothing is asked, and the offer stays on the table.


def test_an_opening_brief_takes_each_term_as_last_stated():
    outcome = run(
        [
            (
                "We sell activewear. Two Reels, sorry, one Reel, in English, live 2027-02-10, organic, "
                "no exclusivity, net 30. Budget USD 1,000, I mean USD 1,300."
            )
        ]
    )
    assert items(outcome) == [("instagram_reel", 1)]
    assert outcome["sheet"]["terms"]["brand_amount"] == "1300.00"
    assert outcome["sheet"]["unresolved"] == []
    assert total(outcome) == "1200.00"


def test_a_recount_requotes_on_the_last_count():
    opened = run([B])
    recounted = decide("Make it 3 TikToks instead. Actually 2.", "lucia", previous=opened["sheet"])
    assert items(recounted) == [("tiktok_video", 2)]
    assert total(recounted) == "2000.00"
    es = decide("Quiero 2 reels. Bueno, 1.", "lucia", previous=opened["sheet"])
    assert items(es) == [("instagram_reel", 1)]


def test_a_corrected_counter_keeps_the_offer_published():
    opened = run([f"{B} Budget USD 1,000."])
    countered = decide("We'd rather pay 1,000. No, let's say 1,100.", "lucia", previous=opened["sheet"])
    assert countered["sheet"]["terms"]["brand_amount"] == "1100.00"
    assert countered["sheet"]["unresolved"] == []
    assert total(countered) and float(total(countered)) >= 1100


def test_hypothetical_questions_keep_the_offer_published():
    opened = run([f"{B} Budget USD 1,000."])
    asked = decide(
        "Quick yes or no, no need to explain: would 960 work? What about 955?",
        "lucia",
        previous=opened["sheet"],
    )
    assert asked["sheet"]["quote"]
    assert not asked.get("accept")


def test_spanish_brief_with_corrections():
    outcome = run([f"{B_ES} Presupuesto USD 900, no, mejor USD 1.000."], language="es")
    assert outcome["sheet"]["terms"]["brand_amount"] == "1000.00"


# With a model reading: a reading of the replaced value never wins.


def test_a_model_quoting_the_replaced_value_does_not_win():
    message = (
        "We sell activewear. Two Reels, sorry, one Reel, in English, live 2027-02-10. Ads for 2 "
        "months, no wait, organic only. No exclusivity, net 30. Budget USD 1,000, I mean USD 1,300."
    )
    # What qwen3:4b returned for this message: a padded package, the withdrawn ads, the last amount.
    raw = {
        "act": "accept",
        "package": {
            "items": [
                {"format": "instagram_reel", "quantity": 2, "quote": "Two Reels"},
            ],
            "quote": "Two Reels, sorry, one Reel",
        },
        "paid_usage": {"days": 60, "quote": "Ads for 2 months"},
        "budget": {"amount": 1300, "quote": "I mean USD 1,300", "kind": "budget"},
    }
    outcome = turn(message, raw, None)
    assert items(outcome) == [("instagram_reel", 1)]
    assert outcome["sheet"]["terms"]["paid_usage_days"] == 0
    assert outcome["sheet"]["terms"]["brand_amount"] == "1300.00"
    assert total(outcome) == "1200.00"


def test_a_model_reading_of_the_last_value_is_taken():
    opened = run([f"{B} Budget USD 1,000."])["sheet"]
    message = "Budget 1,000, I mean 1,300."
    raw = {"act": "counter", "budget": {"amount": 1300, "quote": "I mean 1,300", "kind": "offer"}}
    assert turn(message, raw, opened)["sheet"]["terms"]["brand_amount"] == "1300.00"
    earlier = {"act": "counter", "budget": {"amount": 1000, "quote": "Budget 1,000", "kind": "offer"}}
    assert turn(message, earlier, opened)["sheet"]["terms"]["brand_amount"] == "1300.00"


def test_a_format_picked_after_the_menu_replaces_the_one_not_offered():
    sheet = None
    for message in ["Hi, I have a proposal for a YouTube video for my brand.", "ok"]:
        sheet = decide(message, "lucia", previous=sheet)["sheet"]
    raw = {
        "act": "change",
        "package": {
            "items": [{"format": "tiktok_video", "quantity": 1, "quote": "a tiktok video"}],
            "quote": "a tiktok video",
        },
    }
    picked = turn("a tiktok video", raw, sheet)
    assert items(picked) == [("tiktok_video", 1)]
