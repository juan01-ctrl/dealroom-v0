"""Extra obligations are tracked one by one, and amounts with a decimal comma read exactly."""

import pytest
from test_challenge_replay_reader import decide, read

from app.challenge.deal_sheet import DealSheet
from app.challenge.grammar.money import detect_cash

BRIEF = (
    "We sell activewear. One Instagram Reel, English, live 2027-01-28, organic, no exclusivity, "
    "net 30. Budget USD 1,200. Lucía also needs to attend our launch event and we cover travel to Madrid."
)
TWO_EXTRAS = {
    "act": "info",
    "requirements": [
        {"kind": "other", "quote": "attend our launch event"},
        {"kind": "other", "quote": "we cover travel to Madrid"},
    ],
}


def opened():
    return decide(BRIEF, "lucia", reading=read(TWO_EXTRAS, BRIEF, "lucia"))


def texts(outcome):
    return [item["evidence"]["text"] for item in outcome["sheet"].get("pending_requirements", [])]


def test_two_extras_of_the_same_kind_stay_two_and_block_the_quote():
    outcome = opened()
    assert outcome["sheet"]["status"] == "clarifying"
    assert texts(outcome) == ["attend our launch event", "we cover travel to Madrid"]
    # The reply names what it can and refers to the rest; the brand's words are never quoted.
    assert "without in-person appearances and the other request you mentioned?" in outcome["reply"]
    assert "“" not in outcome["reply"]


@pytest.mark.parametrize("message", ["Deal.", "Ok, I accept that", "Can you do 1,500 total?"])
def test_nothing_closes_while_extras_are_open(message):
    outcome = decide(message, "lucia", previous=opened()["sheet"])
    assert not outcome.get("accept")
    # After the one question, the package is quoted and the quote says what it leaves out.
    assert outcome["sheet"]["status"] == "quoted"
    assert (
        "doesn't include in-person appearances and the other request you mentioned" in outcome["reply"]
    )
    assert texts(outcome) == []


def test_withdrawing_one_extra_keeps_the_other():
    message = "We don't need the travel anymore."
    raw = {
        "act": "change",
        "requirements": [{"kind": "other", "quote": "the travel", "withdrawn": True}],
    }
    outcome = decide(message, "lucia", previous=opened()["sheet"], reading=read(raw, message, "lucia"))
    # The travel is gone; the event was still open, so the quote leaves that one out in words.
    assert "doesn't include in-person appearances." in outcome["reply"]
    assert outcome["sheet"]["status"] == "quoted"


def test_extras_are_only_set_aside_by_a_quote_that_says_so():
    outcome = decide("What's Lucía's audience?", "lucia", previous=opened()["sheet"])
    assert outcome["sheet"]["status"] == "quoted"
    assert (
        "doesn't include in-person appearances and the other request you mentioned" in outcome["reply"]
    )
    assert texts(outcome) == []


def test_dropping_all_extras_clears_them_and_prices_the_reel():
    outcome = decide("Forget all the extras, just the Reel.", "lucia", previous=opened()["sheet"])
    assert texts(outcome) == []
    assert outcome["sheet"]["status"] == "quoted"


@pytest.mark.parametrize(
    "message", ["Can you do 1,500 total?", "¿Y si sumamos un Short?", "Also, what's the best price?"]
)
def test_price_talk_never_invents_raw_assets(message):
    first = decide(
        "We sell snacks. 1 YouTube Short in Spanish, live 2027-01-10, organic, no exclusivity, net 30."
    )
    outcome = decide(message, previous=first["sheet"])
    assert not outcome["sheet"].get("pending_requirements")


def test_sheets_saved_before_ids_get_one_from_their_evidence():
    legacy = {
        "pending_requirements": [
            {"kind": "other", "evidence": {"message_id": 3, "text": "attend our launch event"}},
            {"kind": "other", "evidence": {"message_id": 3, "text": "we cover travel to Madrid"}},
        ]
    }
    items = DealSheet.model_validate(legacy).pending_requirements
    assert len({item.id for item in items}) == 2


@pytest.mark.parametrize(
    ("message", "amount"),
    [
        ("Budget USD 1200,50", "1200.50"),
        ("Budget USD 1.200,50", "1200.50"),
        ("Budget USD 1,200.50", "1200.50"),
        ("Presupuesto 950,00 dólares", "950.00"),
        ("Budget USD 1,250", "1250.00"),
    ],
)
def test_decimal_comma_and_grouping_read_the_same_amount(message, amount):
    patch, unresolved = {}, set()
    detect_cash(message, patch, unresolved)
    assert patch["brand_amount"][0] == amount
    assert not unresolved


@pytest.mark.parametrize("message", ["Budget USD 1,5", "Budget USD 1200,500"])
def test_ambiguous_separators_are_asked(message):
    patch, unresolved = {}, set()
    detect_cash(message, patch, unresolved)
    assert "brand_amount" not in patch
    assert "brand_amount" in unresolved


@pytest.mark.parametrize(
    ("message", "kind", "quote"),
    [
        ("Two Instagram Reels in Spanish now. Deal.", "raw_assets", "Deal"),
        ("I accept your earlier offer.", "raw_assets", "I accept your earlier offer"),
        ("Aceptamos la oferta anterior.", "raw_assets", "Aceptamos la oferta anterior"),
        ("Please publish on 2027-02-07 instead.", "newsletter", "Please publish on 2027-02-07"),
        ("1 Short, live 2027-01-10.", "performance", "1 Short"),
    ],
)
def test_a_model_requirement_whose_quote_does_not_say_its_kind_is_dropped(message, kind, quote):
    raw = {"act": "info", "requirements": [{"kind": kind, "quote": quote}]}
    assert read(raw, message, "lucia").requirements == []


@pytest.mark.parametrize(
    ("message", "kind", "quote"),
    [
        ("We also need the raw footage.", "raw_assets", "raw footage"),
        ("Please send a newsletter mention too.", "newsletter", "a newsletter mention"),
        ("We need you to guarantee 200 sales.", "performance", "guarantee 200 sales"),
    ],
)
def test_a_model_requirement_the_brand_asks_for_is_kept(message, kind, quote):
    raw = {"act": "info", "requirements": [{"kind": kind, "quote": quote}]}
    assert len(read(raw, message, "lucia").requirements) == 1


def test_a_question_is_never_an_obligation():
    message = "Ok. And do the videos get deleted when the 2 months end?"
    raw = {
        "act": "question",
        "requirements": [{"kind": "other", "quote": "deleting the videos after those 2 months"}],
    }
    assert read(raw, message, "lucia").requirements == []
