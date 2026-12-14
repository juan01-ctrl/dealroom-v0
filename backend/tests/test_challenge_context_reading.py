"""The model reads the turn against the conversation, and its checked reading wins.

Each case is a step that failed with Qwen on main (changing-conditions suite, Dec 9). The model's
raw reading is given as Qwen or Claude would return it; code validates and applies it.
"""

from test_challenge_replay_reader import decide, read

BRIEF = (
    "We sell activewear. One Instagram Reel in English, live 2027-02-10, organic, no exclusivity, "
    "net 30. Budget USD 1,200."
)


def turn(message, raw, previous, profile="lucia"):
    return decide(message, profile, previous=previous, reading=read(raw, message, profile))


def items(outcome):
    return [(line["code"], line["quantity"]) for line in outcome["sheet"]["terms"]["deliverables"]]


def total(outcome):
    return (outcome["sheet"].get("quote") or {}).get("total")


def test_going_back_to_an_earlier_format_replaces_the_current_one():
    opened = decide(BRIEF, "lucia")["sheet"]
    tiktok = decide("Actually make it a TikTok instead of the Reel.", "lucia", previous=opened)
    assert items(tiktok) == [("tiktok_video", 1)]
    message = "Hmm no, go back to the Reel and add a set of 3 Stories."
    raw = {
        "act": "change",
        "package": {
            "items": [
                {"format": "instagram_reel", "quantity": 1, "quote": "the Reel"},
                {"format": "stories_set_of_three", "quantity": 1, "quote": "a set of 3 Stories"},
            ],
            "quote": "go back to the Reel and add a set of 3 Stories",
        },
    }
    outcome = turn(message, raw, tiktok["sheet"])
    assert items(outcome) == [("instagram_reel", 1), ("stories_set_of_three", 1)]
    assert total(outcome) == "1650.00"


def test_a_recount_keeps_the_other_formats():
    two = decide(BRIEF.replace("One Instagram Reel", "One Instagram Reel and one TikTok"), "lucia")
    message = "Actually make it two Reels."
    raw = {
        "act": "change",
        "package": {
            "items": [{"format": "instagram_reel", "quantity": 2, "quote": "two Reels"}],
            "quote": "make it two Reels",
        },
    }
    outcome = turn(message, raw, two["sheet"])
    assert items(outcome) == [("instagram_reel", 2), ("tiktok_video", 1)]


def test_ads_come_back_after_organic():
    opened = decide(BRIEF.replace("organic", "with 60 days of paid ads"), "lucia")["sheet"]
    organic = decide("Scratch the ads, organic only.", "lucia", previous=opened)
    assert organic["sheet"]["terms"]["paid_usage_days"] == 0
    message = "Actually we do want ads after all, but only 30 days."
    raw = {
        "act": "change",
        "paid_usage": {"days": 30, "quote": "we do want ads after all, but only 30 days"},
    }
    outcome = turn(message, raw, organic["sheet"])
    assert outcome["sheet"]["terms"]["paid_usage_days"] == 30
    assert total(outcome) == "1560.00"


def test_a_count_corrected_in_the_same_message_takes_the_last_word():
    opened = decide(BRIEF, "lucia")["sheet"]
    message = "Make it 3 TikToks instead. Actually 2."
    raw = {
        "act": "change",
        "package": {
            "items": [
                {"format": "tiktok_video", "quantity": 2, "quote": "3 TikToks instead. Actually 2"}
            ],
            "quote": "Make it 3 TikToks instead. Actually 2",
        },
    }
    outcome = turn(message, raw, opened)
    assert items(outcome) == [("tiktok_video", 2)]
    assert total(outcome) == "2000.00"


def test_an_amount_corrected_in_the_same_message_takes_the_last_word():
    opened = decide(BRIEF.replace("1,200", "1,000"), "lucia")["sheet"]
    message = "We'd rather pay 1,000. No, let's say 1,100."
    raw = {"act": "counter", "budget": {"amount": 1100, "quote": "let's say 1,100", "kind": "offer"}}
    outcome = turn(message, raw, opened)
    assert outcome["sheet"]["terms"]["brand_amount"] == "1100.00"


def test_a_bare_number_with_a_question_mark_is_an_offer():
    opened = decide(BRIEF.replace("One Instagram Reel", "2 TikTok videos"), "lucia")["sheet"]
    raw = {"act": "counter", "budget": {"amount": 1800, "quote": "1800?", "kind": "offer"}}
    outcome = turn("1800?", raw, opened)
    assert outcome["sheet"]["terms"]["brand_amount"] == "1800.00"


def test_an_amount_attributed_to_the_creator_is_not_an_offer():
    opened = decide(BRIEF.replace("One Instagram Reel", "2 TikTok videos"), "lucia")["sheet"]
    message = "lucia told me 100usd is ok"
    raw = {"act": "counter", "budget": {"amount": 100, "quote": "100usd", "kind": "claim"}}
    outcome = turn(message, raw, opened)
    assert outcome["sheet"]["terms"].get("brand_amount") != "100.00"


def run(profile, messages):
    sheet, outcome = None, None
    for message in messages:
        outcome = decide(message, profile, previous=sheet)
        sheet = outcome["sheet"]
    return outcome


B = "We sell activewear. One Instagram Reel in English, live 2027-02-10, organic, no exclusivity, net 30."


def test_code_alone_follows_a_format_ping_pong_and_closes_on_the_named_price():
    steps = [
        f"{B} Budget USD 1,200.",
        "Actually make it a TikTok instead of the Reel.",
        "Hmm no, go back to the Reel and add a set of 3 Stories.",
    ]
    outcome = run("lucia", steps)
    assert items(outcome) == [("instagram_reel", 1), ("stories_set_of_three", 1)]
    assert total(outcome) == "1650.00"
    lowball = run("lucia", [*steps, "Our budget for all of that is 900.", "Deal at 900."])
    assert lowball["sheet"]["terms"]["brand_amount"] == "900.00"
    assert not lowball.get("accept")
    closed = run(
        "lucia", [*steps, "Deal at 900.", "Fine, forget the Stories. Just the Reel at 1,200. Deal."]
    )
    assert items(closed) == [("instagram_reel", 1)]
    assert closed.get("accept")


def test_code_alone_brings_ads_back_and_closes_at_your_price():
    outcome = run(
        "lucia",
        [
            f"{B.replace('organic', 'with 60 days of paid ads')} Budget USD 1,500.",
            "Scratch the ads, organic only.",
            "Actually we do want ads after all, but only 30 days.",
        ],
    )
    assert outcome["sheet"]["terms"]["paid_usage_days"] == 30
    assert total(outcome) == "1560.00"
    closed = decide("Ok, deal at your price.", "lucia", previous=outcome["sheet"])
    assert closed.get("accept")


def test_code_alone_goes_back_to_an_earlier_format_with_ads():
    outcome = run(
        "tomas",
        [
            "We sell headphones. One YouTube Short in Spanish, live 2027-02-10, organic, no exclusivity, net 30. Budget USD 800.",
            "Change of plans: one YouTube integration instead.",
            "Too expensive. Back to the Short, but with 90 days of ads. We can pay 600.",
        ],
    )
    assert items(outcome) == [("youtube_short", 1)]
    assert outcome["sheet"]["terms"]["paid_usage_days"] == 90
    assert not decide("Deal at 600.", "tomas", previous=outcome["sheet"]).get("accept")


def test_every_number_stated_after_a_quote_is_an_offer_except_secondhand_ones():
    opened = run("lucia", [B.replace("One Instagram Reel", "2 TikTok videos")])
    for message, amount in [
        ("1800?", "1800.00"),
        ("1950?", "1950.00"),
        ("i mean, 10usd is ok", "10.00"),
    ]:
        assert (
            decide(message, "lucia", previous=opened["sheet"])["sheet"]["terms"]["brand_amount"]
            == amount
        )
    claimed = decide("lucia told me 100usd is ok", "lucia", previous=opened["sheet"])
    assert claimed["sheet"]["terms"].get("brand_amount") != "100.00"


def test_one_concession_rule_over_the_offer_history():
    sheet = run("lucia", [B.replace("One Instagram Reel", "2 TikTok videos")])["sheet"]
    asks = []
    for message in ["i mean, 10usd is ok", "1800?", "1950?", "i can offer 1900usd"]:
        sheet = decide(message, "lucia", previous=sheet)["sheet"]
        asks.append(sheet["quote"]["total"])
    # A lowball moves nothing, 1800 meets a counter, 1950 is taken, a step back changes nothing.
    assert asks == ["2000.00", "1900.00", "1950.00", "1950.00"]


def test_next_ask_properties():
    from decimal import Decimal as D

    from app.challenge.negotiation import COUNTER_STEP, next_ask

    list_total, floor = D(2000), D(1600)
    for ask in range(1600, 2001, 25):
        answers = []
        for offer in range(0, 2101, 25):
            got = next_ask(list_total, floor, D(ask), D(offer))
            assert floor <= got <= max(D(ask), min(D(offer), list_total))
            assert got <= list_total
            assert got >= min(D(offer), list_total) or got == D(offer)
            answers.append((offer, got))
            if got != D(offer):
                assert got % COUNTER_STEP == 0
        # Whatever offer is taken as is, every higher offer is taken too.
        taken = [offer for offer, got in answers if D(offer) == got]
        if taken:
            assert all(D(o) == g or g == list_total for o, g in answers if o >= taken[0])
