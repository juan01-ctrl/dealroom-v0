"""Follow-ups from the audit of the audit-fixes branch."""

from decimal import Decimal

import pytest
from test_challenge_pricing import PROFILES
from test_challenge_qualification import NOW, decide

from app.challenge import negotiation
from app.challenge.grammar.categories import CategoryHint
from app.challenge.grammar.dates import date_evidence
from app.challenge.grammar.deliverables import detect_deliverables
from app.challenge.negotiation import ScopedOffer, bare_counter, compute_quote, money, scoped_guidance
from app.challenge.terms import term_patch

TOMAS = (
    "Hola Tomás, somos Clear Audio y vendemos auriculares. Queremos un video dedicado de YouTube "
    "en español el 2027-01-20, uso orgánico, sin exclusividad, pago neto 30."
)


@pytest.mark.parametrize(
    ("source", "hint", "span", "category"),
    [
        (
            "Vendemos auriculares inalámbricos.",
            "gaming_peripherals",
            "auriculares",
            "consumer_electronics",
        ),
        ("Vendemos auriculares inalámbricos.", "other", "auriculares", "consumer_electronics"),
        ("We make office chairs.", "computer_peripherals", "office chairs", "other"),
        # With no parser match, a grounded hint still fills the gap.
        ("We make ergonomic seating.", "other", "ergonomic seating", "other"),
    ],
)
def test_a_disagreeing_model_hint_never_erases_the_parsed_category(source, hint, span, category):
    patch, unresolved = term_patch(source, CategoryHint(category=hint, span=span))
    assert patch["category"][0] == category
    assert "category" not in unresolved


def test_a_headphone_brief_quotes_when_the_model_reads_gaming():
    outcome = negotiation.negotiate(
        TOMAS + " Presupuesto USD 9000.",
        15,
        PROFILES["tomas"],
        NOW,
        language="es",
        category_hint=CategoryHint(category="gaming_peripherals", span="auriculares"),
    )
    assert outcome["sheet"]["terms"]["category"] == "consumer_electronics"
    assert "category" not in outcome["sheet"]["unresolved"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("a TikTok and an Instagram reel", {"tiktok_video": 1, "instagram_reel": 1}),
        ("An Instagram Reel plus two TikToks", {"tiktok_video": 2, "instagram_reel": 1}),
        ("one TikTok video", {"tiktok_video": 1}),
    ],
)
def test_a_requested_tiktok_is_kept(source, expected):
    lines, _ = detect_deliverables(source)
    assert {line["code"]: line["quantity"] for line in lines} == expected


def test_an_unmatched_tiktok_mention_asks_instead_of_dropping_it():
    patch, unresolved = term_patch("An Instagram reel, and we're big on TikTok.")
    assert "deliverables" in unresolved
    assert "deliverables" not in patch or patch["deliverables"][0] == []


def test_a_negated_tiktok_is_not_a_deliverable():
    patch, unresolved = term_patch("One Instagram reel, no TikTok.")
    assert patch["deliverables"][0] == [{"code": "instagram_reel", "quantity": 1}]
    assert "deliverables" not in unresolved


def test_runa_tiktok_brief_is_never_a_reel_only_offer():
    outcome = decide(
        "We are a fitness apparel brand. We'd like a TikTok and an Instagram reel in English on "
        "Feb 20, 2027, organic only, no exclusivity, net 30. Budget USD 1,500."
    )
    sheet = outcome["sheet"]
    codes = {line["code"] for line in sheet["terms"]["deliverables"]}
    assert codes == {"tiktok_video", "instagram_reel"} or sheet["status"] == "clarifying"
    assert sheet["terms"]["publication_date"] == "2027-02-20"


@pytest.mark.parametrize(
    "text",
    ["Feb 20, 2027", "February 20th, 2027", "20 Feb 2027", "20th of February 2027", "Feb. 20 2027"],
)
def test_common_english_date_formats(text):
    found, ambiguous = date_evidence(f"We publish on {text}.")
    assert found and found[0].isoformat() == "2027-02-20"
    assert not ambiguous


def approved(sheet, candidate, instruction):
    """Publish a creator instruction the way ApprovalStore.resolve does."""
    offer = ScopedOffer.model_validate(candidate)
    guided = scoped_guidance(offer, instruction, PROFILES["tomas"], NOW.date())
    assert guided
    quote = compute_quote(guided.terms, PROFILES["tomas"], sheet["stage"])
    quote["approval_adjustment"] = money(Decimal(guided.amount) - Decimal(quote["total"]))
    quote["total"] = guided.amount
    quote["offer_terms"] = guided.terms.model_dump(mode="json")
    return sheet | {"quote": quote, "status": "quoted"}


@pytest.mark.parametrize("counter", ["Can you do 8,000?", "¿Podrías hacerlo por 8000?", "How about 8k?"])
def test_a_counter_after_approved_guidance_never_raises_the_price(counter):
    first = negotiation.negotiate(TOMAS, 15, PROFILES["tomas"], NOW, language="es")
    assert first["sheet"]["status"] == "awaiting_review"
    sheet = approved(first["sheet"], first["candidate"], "Offer USD 8500")
    second = negotiation.negotiate(counter, 16, PROFILES["tomas"], NOW, previous=sheet, language="es")
    assert second["sheet"]["brand"]["latest_amount"] == "8000.00"
    if second["candidate"]:
        assert Decimal(second["candidate"]["amount"]) <= Decimal(8500)
    if second["sheet"]["quote"]:
        assert Decimal(second["sheet"]["quote"]["total"]) <= Decimal(8500)


def test_a_larger_scope_can_still_raise_an_approved_price():
    first = negotiation.negotiate(TOMAS, 15, PROFILES["tomas"], NOW, language="es")
    sheet = approved(first["sheet"], first["candidate"], "Offer USD 8500")
    grown = negotiation.negotiate(
        "Agreguemos 30 días de pauta mundial.", 16, PROFILES["tomas"], NOW, previous=sheet, language="es"
    )
    assert Decimal(grown["candidate"]["amount"]) > Decimal(8500)


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Can you do 8,000?", "8000.00"),
        ("Could you do 1500 instead?", "1500.00"),
        ("What about 7.5k?", "7500.00"),
        ("¿Qué tal 8.000?", "8000.00"),
    ],
)
def test_bare_counters_are_read(text, amount):
    assert bare_counter(text)[0] == amount


@pytest.mark.parametrize(
    "text",
    [
        "Can you do 30 days?",
        "Can you do 2027-02-20?",
        "Can you do 2 reels?",
        "How about EUR 900?",
        "How about 2028 for the date instead?",
        "What about 2027 for publication?",
        "Can you do 1,000 euros?",
        "We can pay 1100 pesos.",
        "¿Podrías hacerlo por 900 reales?",
    ],
)
def test_numbers_that_are_not_prices_are_ignored(text):
    assert bare_counter(text) is None


def assert_brand_safe(quote):
    for field in ("approval_adjustment", "brand_offer_adjustment", "list_subtotal"):
        assert field not in quote
    parts = sum(Decimal(line["amount"]) for line in quote["lines"])
    parts += Decimal(quote["paid_usage"]) + Decimal(quote["exclusivity"])
    parts -= Decimal(quote.get("negotiated_discount") or "0")
    assert parts == Decimal(quote["total"])


def test_the_brand_never_sees_internal_premiums_and_lines_add_up(approval_chat):
    import json

    from test_challenge_close import open_offer, snapshot

    client, _, worker, _ = approval_chat
    chat = open_offer(client, worker, budget=1500)
    deal = snapshot(client, chat)["deal"]
    # A budget above the rate card is quoted at the rate card, never above it.
    assert deal["quote"]["total"] == "1200.00"
    assert_brand_safe(deal["quote"])
    with client.stream("GET", f"/conversations/{chat}/events") as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                frame = json.loads(line[6:])
                if frame["type"] == "deal.updated":
                    assert_brand_safe(frame["data"]["quote"])
                    break


def test_brand_quote_folds_a_creator_adjustment_into_the_lines():
    from app.challenge.negotiation import brand_quote

    quote = {
        "currency": "USD",
        "lines": [
            {"code": "instagram_reel", "quantity": 1, "amount": "1200.00"},
            {"code": "tiktok_video", "quantity": 1, "amount": "900.00"},
        ],
        "content_subtotal": "2100.00",
        "list_subtotal": "2100.00",
        "bundle_discount_percentage": "0",
        "paid_usage": "210.00",
        "exclusivity": "0.00",
        "approval_adjustment": "-310.00",
        "total": "2000.00",
    }
    assert_brand_safe(brand_quote(quote))


def test_one_lowball_opening_does_not_set_the_uplift_headline():
    from app.challenge.outcomes import summarize

    deals = [
        {"status": "comparable", "first_amount": "1000.00", "current_amount": "1500.00"},
        {"status": "comparable", "first_amount": "800.00", "current_amount": "1500.00"},
        {"status": "comparable", "first_amount": "100.00", "current_amount": "1200.00"},
    ]
    summary = summarize(deals)
    assert summary["cash_uplift"] == "1.88"
    assert summary["cash_uplift_count"] == 3


def test_inbox_shows_the_deal_value_and_puts_closed_deals_last(approval_chat):
    from test_challenge_close import confirm, open_offer

    client, _, worker, _ = approval_chat
    closed = open_offer(client, worker, budget=1200)
    assert confirm(client, closed).status_code == 202
    pending = open_offer(client, worker, budget=800)
    rows = {
        row["id"]: row
        for row in client.get("/creators/lucia/inbox", headers={"X-Dealroom-Actor": "lucia"}).json()
    }
    order = [
        row["id"]
        for row in client.get("/creators/lucia/inbox", headers={"X-Dealroom-Actor": "lucia"}).json()
    ]
    assert order.index(pending) < order.index(closed)
    assert (rows[closed]["state"], rows[closed]["amount"], rows[closed]["amount_kind"]) == (
        "closed",
        "1200.00",
        "agreed",
    )
    assert (rows[pending]["amount"], rows[pending]["amount_kind"]) == ("1200.00", "offer")


def test_a_date_change_after_a_quote_is_not_read_as_a_price():
    opened = decide(
        "We are a fitness apparel brand. One Instagram Reel in English on 2027-02-20, organic only, "
        "no exclusivity, net 30. Budget USD 1,200."
    )
    revised = decide("How about 2028 for the date instead?", previous=opened["sheet"])
    assert revised["sheet"]["brand"]["latest_amount"] == "1200.00"


@pytest.mark.parametrize("message", ["Can you do 1,000 euros?", "We can pay 1100 pesos."])
def test_another_currency_after_a_quote_is_not_read_as_usd(message):
    opened = decide(
        "We are a fitness apparel brand. One Instagram Reel in English on 2027-02-20, organic only, "
        "no exclusivity, net 30. Budget USD 1,200."
    )
    revised = decide(message, previous=opened["sheet"])
    assert revised["sheet"]["brand"]["latest_amount"] == "1200.00"


def test_the_inbox_is_only_for_its_creator(approval_chat):
    client, *_ = approval_chat
    assert client.get("/creators/lucia/inbox").status_code == 422
    assert client.get("/creators/lucia/inbox", headers={"X-Dealroom-Actor": "tomas"}).status_code == 404
    assert client.get("/creators/lucia/inbox", headers={"X-Dealroom-Actor": "lucia"}).status_code == 200
