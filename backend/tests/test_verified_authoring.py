"""Regression coverage for context leakage, incomplete authorship and cold-start repair."""

import asyncio
import json

import pytest
from pydantic import ValidationError

from app.challenge import models, turn_budget, worker
from app.challenge.drafting import Written, draft_reply, draft_request


def request(situation=None):
    return draft_request(
        "The total is USD 1,200.",
        policy={"id": "lucia"},
        language="en",
        creator_name="Lucía",
        brand_message="Same as before, with net 90?",
        transcript=[{"role": "agent", "text": "USD 800 on July 19 with net 30."}],
        situation={"our_price_before": "800", **(situation or {})},
    )


@pytest.mark.parametrize("act", [{}, {"offer_question": True}, {"confirm_offer": True}])
def test_claude_authors_complete_reply_from_current_decision_only(monkeypatch, act):
    prompts = []

    async def send(*args, **kwargs):
        prompts.append(json.loads(kwargs["messages"][0]["content"]))
        if len(prompts) == 1:
            return json.dumps({"reply": "That comes to USD 1,200."})
        return json.dumps({"faithful": True})

    monkeypatch.setattr(models, "claude_messages", send)
    writer = worker.model_reply_writer(None, "claude", "stub")
    result = asyncio.run(writer(request(act)))
    assert result == Written("That comes to USD 1,200.", True, "")
    author, verifier = prompts
    assert author["facts"] == verifier["facts"] == request().template
    assert author["situation"] == act
    assert verifier["reply"] == result.reply
    for stale in ("800", "July", "net 30", "net 90"):
        assert stale not in str(author)


@pytest.mark.parametrize("calls,expected", [(2, "model"), (7, "template")])
def test_cold_repair_reserves_both_calls_and_checks_the_replacement(calls, expected):
    seen = []

    async def draft(req):
        seen.append(req)
        if req.feedback:
            return Written("The price is USD 1,200.", True)
        return Written("That comes to USD 1,200.</tag>", True)

    budget = turn_budget.TurnBudget(calls=calls)
    token = turn_budget.active_budget.set(budget)
    try:
        outcome = asyncio.run(draft_reply(draft, request(), 10))
    finally:
        turn_budget.active_budget.reset(token)
    assert outcome.source == expected
    assert len(seen) == 1 + budget.recoveries
    assert "</tag>" not in outcome.reply


def test_verifier_must_return_boolean():
    with pytest.raises(ValidationError):
        models.Faithful.model_validate({"faithful": "true"})


def test_repair_does_not_reintroduce_untrusted_claims():
    from dataclasses import replace

    retry = replace(request(), feedback=("Net 90 approved.", "unverified: Net 90 invented"))
    prompt = json.loads(models.authoring_prompt(retry))
    assert prompt["correction"] == "unverified"
    assert "90" not in str(prompt)


def test_repair_respects_latency_history_stage_limit_and_publication_reserve():
    from time import perf_counter

    budget = turn_budget.TurnBudget(deadline=perf_counter() + 5)
    assert not budget.claim_rewrite(0, 10)
    assert not budget.claim_rewrite(2, 10)
    assert not budget.claim_rewrite(1, 1.5)
    for _ in range(20):
        budget.observe("rewrite", 4)
    assert not budget.claim_rewrite(0.1, 10)
    assert budget.recoveries == 0


@pytest.mark.parametrize("field", ["deliverables", "payment_days", "paid_usage_days"])
def test_internal_sheet_update_is_never_presented_as_brand_approval(field):
    changes = [
        {"field": field, "disposition": "applied", "proposed": 30},
        {"field": "exclusivity_days", "disposition": "review", "proposed": 60},
    ]
    req = request({"term_changes": changes})
    public = [changes[0] | {"disposition": "requested"}, changes[1]]
    assert json.loads(models.authoring_prompt(req))["situation"]["term_changes"] == public
    assert json.loads(models.verification_prompt(req, "reply"))["term_changes"] == public
    assert json.loads(models.write_prompt(req))["situation"]["term_changes"] == public
    assert changes[0]["disposition"] == "applied"
