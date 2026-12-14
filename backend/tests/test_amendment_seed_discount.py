"""An amendment of a deal closed below list price must not crash the worker (Dec 8 live run)."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_challenge_pricing import PROFILES

from app.challenge.agreements import Agreements


def test_amendment_seed_of_a_discounted_agreement():
    terms = {
        "deliverables": [
            {"code": "instagram_reel", "quantity": 1},
            {"code": "stories_set_of_three", "quantity": 1},
        ],
        "publication_date": "2027-02-20",
        "category": "fitness_apparel",
        "content_language": "es",
        "paid_usage_days": 30,
        "usage_territory": "worldwide",
        "usage_channel": "direct",
        "exclusivity_days": 0,
        "payment_days": 30,
    }
    agreements = Agreements.__new__(Agreements)

    async def context(_connection, _conversation_id):
        return {"parent_agreement_id": "parent"}

    async def get(_connection, agreement_id):
        # Closed at USD 2,000 against a USD 2,145 list price: the difference is negative.
        return {
            "conversation_id": "original",
            "terms": terms,
            "amount": Decimal("2000.00"),
            "first_offer": None,
        }

    agreements.context, agreements.get = context, get
    agreements.chats = SimpleNamespace(latest_sheet=AsyncMock(return_value={"reply_language": "en"}))
    seed = asyncio.run(agreements.amendment_seed(None, "child", {"profile": PROFILES["lucia"]}))
    assert seed["quote"]["brand_offer_adjustment"] == "0.00"
    # The seed keeps the agreed amount instead of re-quoting the rate card.
    assert seed["quote"]["total"] == "2000.00"
    assert seed["quote"]["negotiated_discount"] == "145.00"
    assert seed["reply_language"] == "en"


def test_a_lower_number_after_an_agreement_keeps_the_agreed_price():
    from test_challenge_replay_reader import decide

    terms = {
        "deliverables": [{"code": "instagram_reel", "quantity": 1}],
        "publication_date": "2027-02-10",
        "category": "fitness_apparel",
        "content_language": "en",
        "paid_usage_days": 0,
        "exclusivity_days": 0,
        "payment_days": 30,
    }
    agreements = Agreements.__new__(Agreements)

    async def context(_connection, _conversation_id):
        return {"parent_agreement_id": "parent"}

    async def get(_connection, agreement_id):
        return {
            "conversation_id": "original",
            "terms": terms,
            "amount": Decimal("1200.00"),
            "first_offer": None,
        }

    agreements.context, agreements.get = context, get
    agreements.chats = SimpleNamespace(latest_sheet=AsyncMock(return_value={"reply_language": "en"}))
    seed = asyncio.run(agreements.amendment_seed(None, "child", {"profile": PROFILES["lucia"]}))
    outcome = decide(
        "Finance just cut our budget. Can we do the same Reel for USD 900 instead?",
        "lucia",
        previous=seed,
    )
    assert outcome["sheet"]["quote"]["total"] == "1200.00"
