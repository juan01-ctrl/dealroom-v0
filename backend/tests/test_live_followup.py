"""Offline contract checks with scripted readings, independent of the live chats."""

import pytest
from test_model_authority import (
    MOONLEAF,
    MOONLEAF_READ,
    PROFILES,
    REEL,
    converse,
    rejected_moonleaf,
)

from app.challenge.turn_replies import dropped_repeats
from app.challenge.voice import Voice


@pytest.mark.parametrize(
    "product", ["vitamin E serum", "collagen serum", "vitamin D supplements and serum"]
)
def test_product_context(product):
    message, raw = REEL
    [result] = converse(
        "lucia",
        (
            message.replace("a skincare brand", "makers of " + product),
            raw | {"category": {"code": "beauty", "quote": product, "product": "suero"}},
        ),
    )
    if "supplements" in product:
        assert result["sheet"]["status"] == "awaiting_review"
    else:
        assert result["sheet"]["terms"]["category"] == "beauty"
        assert result["sheet"]["status"] == "quoted"


def test_restricted_review_preserves_classification():
    [result] = converse("lucia", (MOONLEAF, MOONLEAF_READ))
    assert result["sheet"]["status"] == "awaiting_review"
    assert result["sheet"]["terms"]["category"] == "restricted"


def test_new_product_grounded_by_reader_after_rejection():
    message = "Could we go with our herbal tea for the same TikTok?"
    raw = {
        "act": "change",
        "intent": "business",
        "language": "en",
        "category": {"code": "beverages", "quote": "herbal tea"},
    }
    from test_model_authority import run_turn

    async def reader(context):
        assert context["current_terms"]["rejected_product"] == "hemp-derived CBD sleep gummies"
        return raw

    result = run_turn(
        "lucia", [{"id": 3, "role": "brand", "text": message}], reader, rejected_moonleaf()
    )["negotiation"]
    assert result["sheet"]["status"] == "quoted", result["reply"]


@pytest.mark.parametrize(
    "end,close", [("we accept!", True), ("we accept pending approval", False), ("no deal", False)]
)
def test_exclusion_restatement(end, close):
    _, result = converse(
        "lucia",
        REEL,
        (
            "Organic, no exclusivity and net 30 all work for us, " + end,
            {"act": "accept", "accept_target": "current_offer"},
        ),
    )
    assert bool(result.get("accept")) == close, result["reply"]


def test_budget_change_does_not_discount_smaller_offer():
    _, first, second = converse(
        "lucia",
        (
            "We make skincare. Two Instagram Reels and a set of Instagram Stories in English, live March 15, 2027. Budget USD 2,300.",
            {},
        ),
        (
            "Our new budget is USD 2,350.",
            {"act": "counter", "budget": {"amount": 2350, "kind": "budget", "quote": "USD 2,350"}},
        ),
        (
            "We can stretch to USD 2,400 for the full package.",
            {"act": "counter", "budget": {"amount": 2400, "kind": "budget", "quote": "USD 2,400"}},
        ),
    )
    a, b = [r["sheet"]["scope_alternative"] for r in (first, second)]
    assert a["offer_terms"]["deliverables"] == b["offer_terms"]["deliverables"]
    assert a["total"] == b["total"]


def test_repeated_price_survives_terms_reply():
    price = "The package comes to USD 2,400."
    reply = dropped_repeats(
        price + " Net 30 works.",
        price,
        "Organic only, net 30.",
        {"total": "2400.00"},
        Voice(PROFILES["lucia"], "en"),
        terms_discussed=True,
    )
    assert "2,400" in reply


def test_only_brand_can_confirm():
    from app.challenge.drafting import DraftRequest, check_full

    request = DraftRequest(
        "You can confirm by replying yes.",
        "en",
        "Tomás",
        {},
        "Sounds good.",
        "",
        situation=(("confirm_offer", True),),
    )
    assert check_full("Tomás can confirm the terms by replying yes.", request) == "wrong_direction"
    assert check_full("You can confirm Tomás's offer by replying yes.", request) is None


def test_judge_sees_unresolved_fields():
    import asyncio

    from app.challenge.workflow import TurnGraph

    seen = {}

    async def judge(context):
        seen.update(context)
        return {"coherent": True, "issue": "none"}

    graph = TurnGraph(None, judge=judge)
    asyncio.run(
        graph.model_verdict(
            {"transcript": []},
            {
                "sheet": {
                    "last_asked": ["date"],
                    "field_issues": {"publication_date": {"reason": "invalid"}},
                },
                "reply": "Which date?",
            },
        )
    )
    assert seen["last_asked"] == ["date"]
    assert seen["field_issues"] == ["publication_date"]


@pytest.mark.parametrize(
    "product,code", [("CBD skincare serum", "restricted"), ("collagen serum", "beauty")]
)
def test_persist_entire_product_evidence(product, code):
    message, raw = REEL
    [result] = converse(
        "lucia",
        (
            message.replace("a skincare brand", product),
            raw | {"category": {"code": code, "quote": product}},
        ),
    )
    assert result["sheet"]["evidence"]["category"]["text"] == product


@pytest.mark.parametrize("close", [True, False])
def test_approved_quote_requires_unchanged_rights(conversation, close):
    from test_conversation_closing import approved_under_the_floor, guard_violations

    chat = approved_under_the_floor(conversation)
    rights = "no exclusivity" if close else "30 days of exclusivity"
    chat.say(
        f"Organic and {rights}, all good for us. We accept!",
        reading={
            "act": "accept",
            "accept_target": "current_offer",
            "paid_usage": {"days": 0, "quote": "Organic"},
            "periods": [{"kind": "exclusivity", "days": 0 if close else 30, "quote": rights}],
        },
    )
    assert bool(chat.agreement) == close, chat.reply
    assert not guard_violations(chat)


def test_product_change_after_inbox_decision(conversation):
    chat = conversation()
    chat.say(MOONLEAF, reading=MOONLEAF_READ)
    assert chat.waiting_for_creator
    chat.reject()
    chat.say(
        "Could we go with our new yoga mats for that TikTok?",
        reading={
            "act": "change",
            "intent": "business",
            "language": "en",
            "category": {"code": "fitness_equipment", "quote": "new yoga mats"},
        },
    )
    assert chat.snapshot["confirmable"], chat.reply
    assert not chat.state.get("rejected_product")


@pytest.mark.parametrize("quote,expected", [("sparkling water", "quoted"), ("soda water", "declined")])
def test_recheck_after_a_rejected_product_only_uses_current_evidence(quote, expected):
    from test_model_authority import run_turn

    message = "How about our sparkling water for this post?"
    calls = []

    async def reader(context):
        calls.append(context)
        return {
            "act": "change",
            "intent": "business",
            "language": "en",
            "category": {"code": "beverages", "quote": "agua con gas" if len(calls) == 1 else quote},
        }

    turn = run_turn("lucia", [{"id": 3, "role": "brand", "text": message}], reader, rejected_moonleaf())
    assert len(calls) == 2
    assert turn["negotiation"]["sheet"]["status"] == expected


@pytest.mark.parametrize(
    "condition",
    [
        "provided we can run ads",
        "assuming we can run ads",
        "if ads are allowed",
        "as long as we can run ads",
        "on condition we can run ads",
        "con tal de que podamos pautar",
    ],
)
def test_conditional_assent_cannot_close_even_with_misread_accept(condition):
    _, result = converse(
        "lucia",
        REEL,
        (
            "Organic, no exclusivity, net 30. We accept, " + condition,
            {"act": "accept", "accept_target": "current_offer"},
        ),
    )
    assert not result.get("accept")


@pytest.mark.parametrize(
    "product,code,review",
    [
        ("serum with vitamin B12", "beauty", False),
        ("collagen infused granola", "food_snacks", False),
        ("sparkling water fortified with vitamin D", "beverages", False),
        ("vitamin B12 capsules and serum", "beauty", True),
        ("collagen + granola", "food_snacks", True),
        ("whey protein powder with granola", "food_snacks", True),
        ("serum with vitamin E and vitamin supplements", "beauty", True),
    ],
)
def test_distinguish_ingredients_from_products_across_categories(product, code, review):
    message, raw = REEL
    [result] = converse(
        "lucia",
        (
            message.replace("a skincare brand", "makers of " + product),
            raw | {"category": {"code": code, "quote": product}},
        ),
    )
    sheet = result["sheet"]
    assert sheet["status"] == ("awaiting_review" if review else "quoted"), result["reply"]
    if not review:
        assert sheet["terms"]["category"] == code


@pytest.mark.parametrize(
    "words,code", [("linen curtains", "home_decor"), ("handmade paper lanterns", "unlisted")]
)
def test_new_unrecognized_product_goes_to_review_after_rejection(words, code):
    from test_model_authority import run_turn

    async def reader(context):
        return {
            "act": "change",
            "intent": "business",
            "language": "en",
            "category": {"code": code, "quote": words},
        }

    result = run_turn(
        "lucia",
        [{"id": 3, "role": "brand", "text": f"Could we promote our {words} in that TikTok?"}],
        reader,
        rejected_moonleaf(),
    )["negotiation"]
    assert result["sheet"]["status"] == "awaiting_review", result["reply"]
    assert "category_review" in result["candidate"]["reasons"]
    assert result["sheet"]["evidence"]["category"]["text"] == words


@pytest.mark.parametrize(
    "words", ["CBD infused candles", "sleep gummies", "hemp shampoo", "nighttime chews"]
)
def test_rejected_product_cannot_return_as_a_change(words):
    from test_model_authority import run_turn

    async def reader(context):
        return {
            "act": "change",
            "intent": "business",
            "language": "en",
            "category": {"code": "unlisted", "quote": words},
        }

    result = run_turn(
        "lucia",
        [{"id": 3, "role": "brand", "text": f"Could we promote our {words} in that TikTok?"}],
        reader,
        rejected_moonleaf(),
    )["negotiation"]
    assert result["sheet"]["status"] == "declined"


@pytest.mark.parametrize(
    "message,closed",
    [
        ("Sin exclusividad. Aceptamos, a cambio de dos piezas adicionales.", False),
        ("Organic, no exclusivity, net 30. We accept, without a deadline.", False),
        ("Organic only, no paid usage, net 30. Let's do it.", True),
        ("No exclusivity, net 30. We accept, thank you!", True),
        ("Organic only, no paid usage, no deal. We accept!", False),
    ],
)
def test_exclusions_do_not_hide_new_clauses(message, closed):
    _, result = converse("lucia", REEL, (message, {"act": "accept", "accept_target": "current_offer"}))
    assert bool(result.get("accept")) == closed, result["reply"]


@pytest.mark.parametrize(
    "message",
    [
        "Camila will need to reply yes to confirm.",
        "The creator can confirm with a yes.",
        "La creadora debe responder sí.",
    ],
)
def test_creator_cannot_take_the_brands_place(message):
    import json

    from app.challenge.drafting import DraftRequest, check_full
    from app.challenge.models import authoring_prompt, verification_prompt

    req = DraftRequest(
        "You can confirm by replying yes.",
        "en",
        "Camila",
        {},
        "Ready",
        "",
        situation=(("confirm_offer", True),),
    )
    assert check_full(message, req) == "wrong_direction"
    for prompt in (authoring_prompt(req), verification_prompt(req, message)):
        data = json.loads(prompt)
        assert data["creator"] == "Camila"
        assert data["confirmation_by"] == "brand"


@pytest.mark.parametrize(
    "creator,fmt,budget", [("lucia", "tiktok_video", 950), ("tomas", "youtube_integration", 3350)]
)
def test_published_alternative_is_bound_to_package_not_budget(creator, fmt, budget):
    from decimal import Decimal

    from app.challenge.terms import Terms
    from app.challenge.turn_pricing import scope_alternative

    terms = Terms.model_validate(
        {
            "deliverables": [{"code": fmt, "quantity": 2}],
            "content_language": "en",
            "category": "beauty",
            "publication_date": "2027-05-14",
            "paid_usage_days": 0,
            "exclusivity_days": 0,
            "payment_days": 30,
        }
    )
    policy = PROFILES[creator]
    prior = scope_alternative(terms, policy, 1, Decimal(budget))
    raised = Decimal(policy["rates"][fmt][0])
    fresh = scope_alternative(terms, policy, 2, raised)
    assert prior["total"] != fresh["total"]
    assert scope_alternative(terms, policy, 2, raised, previous=prior) == prior
    revised = terms.model_copy(update={"content_language": "es"})
    assert scope_alternative(revised, policy, 2, raised, previous=prior) == scope_alternative(
        revised, policy, 2, raised
    )
    assert scope_alternative(terms, policy, 2, Decimal(prior["total"]) - 1, previous=prior) is None


@pytest.mark.parametrize("product", ["prescription eye drops", "nicotine lozenges"])
def test_restricted_review_is_not_specific_to_one_substance(product):
    msg, raw = REEL
    [result] = converse(
        "lucia",
        (
            msg.replace("a skincare brand", "makers of " + product),
            raw | {"category": {"code": "restricted", "quote": product}},
        ),
    )
    assert result["sheet"]["status"] == "awaiting_review"
    assert result["candidate"]["terms"]["category"] == "restricted"


@pytest.mark.parametrize(
    "language,price,tail",
    [
        ("en", "The agreed package price is USD 1,750.", "Payment is net 15."),
        ("es", "La tarifa propuesta es USD 1.750.", "El pago es a 15 días."),
    ],
)
def test_price_survives_term_update_across_languages(language, price, tail):
    reply = dropped_repeats(
        price + " " + tail,
        price,
        tail,
        {"total": "1750.00"},
        Voice(PROFILES["tomas"], language),
        terms_discussed=True,
    )
    assert price in reply and tail in reply
