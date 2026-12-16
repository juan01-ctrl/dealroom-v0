import json

from app.challenge.turn_log import turn_record


def test_redacted_telemetry():
    secret = "RAW_PRIVATE_MARKER"
    action = {"attempts": 1}
    state = {
        "trace": {
            "reader": {"raw": secret},
            "template": secret,
            "model_calls": [{"step": "reader", "ms": 10, "ok": True}],
        },
        "negotiation": {"sheet": {"status": "quoted", "stage": 2, "terms": {"private": secret}}},
    }
    report = turn_record(
        action,
        state,
        result="published",
        processing_ms=50,
        runtime={"production": True},
        error={"type": "ValueError", "message": secret},
    )
    assert secret not in json.dumps(report)
    assert report["decision"] == {"status": "quoted"}
    assert report["model_calls"][0]["ms"] == 10


def test_budget_exhaustion(monkeypatch):
    import pytest

    from app.challenge import turn_budget

    now = 200.0
    monkeypatch.setattr(turn_budget, "perf_counter", lambda: now)
    budget = turn_budget.TurnBudget()
    assert budget.remaining(3) == 19
    for _ in range(8):
        budget.take_call()
    with pytest.raises(TimeoutError):
        budget.take_call()

    budget = turn_budget.TurnBudget()
    now = 222.0
    assert budget.remaining() == 0
    with pytest.raises(TimeoutError):
        budget.take_call()


def test_review_only_does_not_claim_or_publish():
    import asyncio

    from app.challenge.workflow import process_one

    class Store:
        async def claim(self):
            raise AssertionError("Review-only workers must leave the job queued")

    result = asyncio.run(
        process_one(Store(), None, {"production": True, "publication_mode": "review_only"})
    )
    assert not result
