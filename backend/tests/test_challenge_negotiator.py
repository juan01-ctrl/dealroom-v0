"""The negotiator playbook: Claude writes the whole reply, code keeps the facts."""

import asyncio
import json

import pytest

from app.challenge.drafting import Written, check_full, draft_reply, draft_request
from app.challenge.models import EXAMPLES, LOCAL_LEAD_SYSTEM, NEGOTIATOR_SYSTEM, write_prompt
from app.challenge.workflow import turn_situation

FACTS = (
    "Special price for 2 TikTok videos in Spanish on February 28, 2027: USD 1,900 (standard rate "
    "USD 2,000). Terms: organic use only, no exclusivity, net 30. USD 1,800 is below Lucía's rate "
    "for this scope. Is there room in the budget?"
)


def request(facts=FACTS, brand="1800?", situation=None, history=()):
    return draft_request(
        facts,
        policy={"id": "lucia"},
        language="en",
        creator_name="Lucía",
        brand_message=brand,
        transcript=list(history) + [{"role": "brand", "text": brand}],
        situation=situation or {"our_price_before": "2000.00", "our_price": "1900.00"},
    )


def send(written, req=None):
    async def drafter(_):
        return written

    return asyncio.run(draft_reply(drafter, req or request(), 10))


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: f"{e['lang']}-{e['case']}")
def test_every_playbook_example_passes_the_check(example):
    req = draft_request(
        example["facts"],
        policy={"id": "lucia"},
        language=example["lang"],
        creator_name="Lucía",
        brand_message=example["brand"],
        transcript=[{"role": "brand", "text": example["brand"]}],
        situation=example["situation"],
    )
    assert check_full(example["reply"], req) is None


def test_the_playbook_covers_both_languages_and_never_a_floor():
    assert {e["lang"] for e in EXAMPLES} == {"en", "es"}
    assert sum(e["lang"] == "es" for e in EXAMPLES) >= 10
    assert sum(e["lang"] == "en" for e in EXAMPLES) >= 10
    assert "floor" not in json.dumps([e["reply"] for e in EXAMPLES]).casefold()
    assert len(NEGOTIATOR_SYSTEM) < 20000
    assert len(LOCAL_LEAD_SYSTEM) < 1600


def test_a_verified_reply_that_keeps_the_facts_is_sent():
    reply = (
        "You came up to USD 1,800, so we can move too: two TikToks in Spanish on February 28, 2027 "
        "for USD 1,900 instead of the standard USD 2,000, organic only, no exclusivity, net 30. "
        "Is there room in the budget to meet there?"
    )
    outcome = send(Written(reply, True))
    assert (outcome.reply, outcome.source) == (reply, "model")


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (
            "Two TikToks on February 28, 2027 for USD 1,850, organic only, no exclusivity. Is there room?",
            "new_amount",
        ),
        (
            "Two TikToks on February 28, 2027, organic only, no exclusivity, net 30. Is there room?",
            "missing_amount",
        ),
        (
            "USD 1,900 instead of USD 2,000, organic only, no exclusivity, net 30. Is there room?",
            "missing_date",
        ),
        (
            "USD 1,900 on February 28, 2027 (standard USD 2,000), organic only, no exclusivity, net 30.",
            "missing_question",
        ),
        (
            "USD 1,900 on February 28, 2027 (standard USD 2,000), no exclusivity, net 30, and we'll waive any extras. Room?",
            "new_business",
        ),
        (
            "That's the best we can do: USD 1,900 on February 28, 2027 (standard USD 2,000), organic only, no exclusivity. Room?",
            "forbidden",
        ),
        (
            "With 300k followers, USD 1,900 on February 28, 2027 (standard USD 2,000), organic only, no exclusivity. Room?",
            "forbidden",
        ),
        (
            "Hi Maya, USD 1,900 on February 28, 2027 (standard USD 2,000), organic only, no exclusivity. Room?",
            "greeting",
        ),
        (
            "Deal confirmed: USD 1,900 on February 28, 2027 (standard USD 2,000), organic only, no exclusivity. Room?",
            "new_business",
        ),
        (
            "USD 1,900 on February 28, 2027 (standard USD 2,000), includes paid usage and exclusivity, net 30. Room?",
            "new_business",
        ),
    ],
)
def test_a_reply_that_changes_the_deal_is_never_sent(reply, reason):
    outcome = send(Written(reply, True))
    assert (outcome.reply, outcome.source, outcome.rejected) == (FACTS, "template", reason)


def test_negation_flips_are_caught():
    facts = "The offer doesn't include ownership or sublicensing. Could you confirm the date?"
    outcome = send(
        Written("The offer does include ownership or sublicensing. Could you confirm the date?", True),
        request(facts, brand="Can we own the video?", situation={}),
    )
    assert outcome.rejected == "lost_negation"


def test_an_unverified_reply_is_never_sent():
    outcome = send(Written(FACTS.replace("USD 1,900", "USD 1,900"), False))
    assert (outcome.source, outcome.rejected) == ("template", "unverified")


def test_a_reply_identical_to_an_earlier_one_is_not_sent_again():
    earlier = {"role": "agent", "text": FACTS}
    outcome = send(Written(FACTS, True), request(history=[earlier]))
    assert outcome.rejected == "repeated"


def test_the_writer_gets_the_situation_and_the_conversation():
    prompt = json.loads(write_prompt(request()))
    assert prompt["situation"] == {"our_price_before": "2000.00", "our_price": "1900.00"}
    assert prompt["conversation"][-1] == {"from": "brand", "text": "1800?"}
    assert prompt["facts"] == FACTS


def test_turn_situation_names_only_numbers_the_brand_wrote_this_turn():
    negotiation = {"sheet": {"quote": {"total": "1900.00"}, "terms": {"brand_amount": "1800.00"}}}
    previous = {"quote": {"total": "2000.00"}, "highest_brand_amount": "10.00"}
    assert turn_situation(negotiation, previous, "1800?") == {
        "our_price_before": "2000.00",
        "our_price": "1900.00",
        "brand_amount": "1800.00",
        "brand_best_before": "10.00",
        "package_changed": False,
    }
    assert turn_situation(negotiation, previous, "ok, deal")["brand_amount"] is None


# The Qwen leads that reached the chat on Dec 9 (changing-conditions run of #55).
@pytest.mark.parametrize(
    ("lead", "brand", "situation", "reason"),
    [
        (
            "Hecho, pasamos a TikTok.",
            "Actually make it a TikTok instead of the Reel.",
            {},
            "wrong_language",
        ),
        (
            "Lucía doesn't do Stories.",
            "go back to the Reel and add a set of 3 Stories",
            {},
            "invalid_courtesy",
        ),
        (
            "You came up to USD 600.",
            "We can pay 600.",
            {"brand_amount": "600.00", "brand_best_before": "800.00"},
            "wrong_direction",
        ),
        (
            "Subieron a USD 1,500.",
            "1 TikTok nada más, y les pagamos 1.500",
            {"brand_amount": "1500.00", "brand_best_before": "2000.00"},
            "wrong_language",
        ),
    ],
)
def test_leads_with_wrong_language_direction_or_claims_are_dropped(lead, brand, situation, reason):
    async def drafter(_):
        return lead

    req = request(facts="Lucía's rate stays at USD 1,200.", brand=brand, situation=situation)
    outcome = asyncio.run(draft_reply(drafter, req, 10))
    assert (outcome.source, outcome.rejected) == ("template", reason)


def test_a_lead_that_names_the_right_direction_is_sent():
    async def drafter(_):
        return "You came up to USD 1,800."

    req = request(
        facts="Lucía's rate stays at USD 2,000.",
        brand="1800?",
        situation={"brand_amount": "1800.00", "brand_best_before": "1500.00"},
    )
    assert asyncio.run(draft_reply(drafter, req, 10)).source == "model"


@pytest.mark.parametrize(
    "promise",
    ["I'll email you the contract shortly. ", "Lucía is booked for your launch event. "],
)
def test_a_draft_that_promises_an_email_or_a_booking_falls_back(promise):
    outcome = send(Written(promise + FACTS, True))
    assert (outcome.reply, outcome.source, outcome.rejected) == (FACTS, "template", "new_business")


CONDITION_FACTS = (
    "Lucía's quote is USD 1,200 for an Instagram Reel on February 28, 2027, organic only, no "
    "exclusivity, net 30. I’ll keep the offer open pending legal approval. Let me know once it’s cleared."
)


def test_a_draft_that_drops_the_brands_sign_off_falls_back():
    dropped = (
        "Lucía's quote is USD 1,200 for an Instagram Reel on February 28, 2027, organic only, no "
        "exclusivity, net 30. Let me know if you have questions."
    )
    outcome = send(
        Written(dropped, True),
        request(CONDITION_FACTS, brand="If legal signs off we're good", situation={}),
    )
    assert (outcome.source, outcome.rejected) == ("template", "missing_condition")


def test_a_concise_paraphrase_that_keeps_the_sign_off_is_sent():
    kept = (
        "USD 1,200 for an Instagram Reel on February 28, 2027, organic only, no exclusivity, net 30, "
        "and it stays open until your legal team approves. Tell me once it's cleared."
    )
    outcome = send(
        Written(kept, True),
        request(CONDITION_FACTS, brand="If legal signs off we're good", situation={}),
    )
    assert (outcome.reply, outcome.source) == (kept, "model")


# One rewrite: the writer gets a second chance to meet the same checks, never looser ones.


def drafts(*replies):
    """A writer that answers with each reply in turn and records what it was asked."""
    asked = []

    async def drafter(req):
        asked.append(req)
        return replies[len(asked) - 1]

    return drafter, asked


def test_a_rejected_draft_is_rewritten_once_with_the_reason():
    first = Written(FACTS.replace("USD 1,900", "USD 1,850"), True)
    fixed = Written("Since you came up, " + FACTS[0].lower() + FACTS[1:], True)
    drafter, asked = drafts(first, fixed)
    outcome = asyncio.run(draft_reply(drafter, request(), 10))
    assert outcome.source == "model", outcome
    assert len(asked) == 2
    assert asked[1].feedback[0] == first.reply
    assert asked[1].feedback[1].startswith("new_amount")
    prompt = json.loads(write_prompt(asked[1]))
    assert prompt["rejected_reply"] == first.reply and "amount" in prompt["rejected_because"]


def test_an_unfaithful_draft_is_rewritten_with_the_checker_problem():
    first = Written(FACTS, False, "says 'includes paid usage', facts say organic only")
    drafter, asked = drafts(first, Written(FACTS, True))
    outcome = asyncio.run(draft_reply(drafter, request(), 10))
    assert outcome.source == "model"
    assert "organic only" in asked[1].feedback[1]


def test_a_rewrite_that_still_fails_sends_the_template_and_stops():
    bad = Written(FACTS.replace("USD 1,900", "USD 1,700"), True)
    drafter, asked = drafts(bad, bad, bad)
    outcome = asyncio.run(draft_reply(drafter, request(), 10))
    assert (outcome.source, outcome.rejected, outcome.reply) == ("template", "new_amount", FACTS)
    assert len(asked) == 2


def test_a_faithful_rewrite_is_still_checked_by_code():
    drafter, _ = drafts(
        Written(FACTS, False, "tone"), Written(FACTS + " A USD 300 rush fee applies.", True)
    )
    outcome = asyncio.run(draft_reply(drafter, request(), 10))
    assert outcome.source == "template"
    assert outcome.rejected == "new_amount"


def test_the_fact_check_sees_the_brand_amounts_not_its_words():
    import httpx

    from app.challenge.models import model_drafter

    seen = []

    def provider(req):
        body = json.loads(req.content)
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(
                200, json={"content": [{"type": "text", "text": json.dumps({"reply": FACTS})}]}
            )
        verdict = {"faithful": True, "problem": ""}
        return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(verdict)}]})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            drafter = model_drafter(client, "claude", "claude-haiku-5-5", api_key="synthetic")
            return await drafter(request(brand="We can do 1800, final."))

    written = asyncio.run(exercise())
    assert written.verified
    checked = json.loads(seen[1]["messages"][0]["content"])
    # Its amounts only: the brand's words never reach the checker.
    assert checked["brand_amounts"] == ["1800"]
    assert "final" not in json.dumps(checked).replace(FACTS, "")
    assert checked["facts"] == FACTS
