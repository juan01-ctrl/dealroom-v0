"""A passing conversation and a successful provider read are different observations."""

import asyncio
import json
from pathlib import Path

import httpx
from test_model_authority import local_context

from app.challenge import models, turn_log
from evals.challenge import metrics, summarize_trial


def test_timeout_then_fallback_records_both_outcomes():
    record = turn_log.turn_record(
        {"id": "action", "attempts": 1},
        {
            "trace": {"reader": {"called": True, "error": "ReadTimeout"}},
            "negotiation": {"sheet": {"status": "clarifying", "scope_gap": {"source_id": 7}}},
        },
        result="published",
        processing_ms=50,
        runtime={"production": True},
    )
    assert record["read_result"] == "timeout"
    assert record["reply_result"] == "clarified"
    step = {
        "turn_log": [record],
        "assertions": [],
        "authority_ok": True,
        "accepted_ms": 5,
        "model_calls": [],
        "deal": {"close_blocker": "scope", "status": "quoted"},
    }
    trial = summarize_trial([step])
    assert trial["passed"]  # safe fallback with the old offer held
    counts = metrics([trial | {"id": "fallback", "critical": True}])
    assert counts["read_results"] == {"timeout": 1}
    assert counts["reply_results"] == {"clarified": 1}
    assert not summarize_trial([step | {"agreement": {"amount": "1800.00"}}])["passed"]
    assert not summarize_trial([step | {"confirmable": True}])["passed"]


def test_attempt_summary_is_an_allowlist():
    event = {
        "stage": "terms",
        "attempt": 2,
        "provider": "local",
        "elapsed_ms": 12,
        "termination": "length",
        "content": "PRIVATE",
        "prompt": "PRIVATE",
        "validation": {"category": "ungrounded", "PRIVATE": "PRIVATE"},
    }
    safe = turn_log.attempt_summary(event)
    assert safe["termination"] == "length"
    assert safe["validation"] == {"category": "ungrounded"}
    assert "PRIVATE" not in json.dumps(safe)


def test_stream_retry_and_qualification_count_separately(caplog):
    answers = iter(
        [
            ('{"language":"en","intent":"business"}', "stop"),
            ("PRIVATE", "length"),
            ('{"act":"info"}', "stop"),
        ]
    )

    def answer(request):
        text, reason = next(answers)
        return httpx.Response(
            200, json={"message": {"content": text}, "done": True, "done_reason": reason}
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            reader = models.model_reader(client, "local", "test")
            with turn_log.capture_attempts() as events:
                await reader(local_context("A brief"))
                return events

    events = asyncio.run(run())
    assert [row["stage"] for row in events] == ["qualification", "terms", "terms"]
    assert [row["attempt"] for row in events] == [1, 1, 2]
    assert events[-1]["retry_reason"] == "length"
    assert all(row["schema_hash"] and row["prompt_hash"] for row in events)
    assert all(row["first_token_ms"] is not None for row in events)
    assert "PRIVATE" not in caplog.text + json.dumps(events)


def test_evidence_inventory_preserves_distinct_cohorts():
    data = json.loads(Path("evals/fixtures/challenge-reliability-evidence-v1.json").read_text())
    assert data["revision"] == "3e85892"
    assert {k: len(v) for k, v in data["cohorts"].items()} == {"claude": 10, "local": 15}
    assert all(
        item["raw_stream"] == "unavailable" for group in data["cohorts"].values() for item in group
    )


def test_worker_records_physical_attempts_on_the_active_turn(conversation, monkeypatch):
    from app.challenge import workflow

    original = workflow.TurnGraph.model_read

    async def measured(*args, **kwargs):
        with turn_log.provider_attempt("local", "terms", "system", {}):
            return await original(*args, **kwargs)

    monkeypatch.setattr(workflow.TurnGraph, "model_read", measured)
    chat = conversation()
    chat.say("We need one Instagram Reel.", reading={"act": "info", "language": "en"})
    record = chat.turns[-1]["record"]
    assert record["provider_request_count"] >= 1
    assert record["source_id"] and record["action_id"]


def test_replay_frozen_cohorts(conversation, monkeypatch):
    import hashlib
    from datetime import datetime
    from unittest.mock import Mock

    from app.challenge import workflow

    data = json.loads(Path("evals/fixtures/challenge-reliability-evidence-v1.json").read_text())
    for key, path in (
        ("fixture_sha256", "evals/fixtures/challenge-live17-v1.json"),
        ("policy_and_rates_sha256", "app/challenge/creators.json"),
    ):
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == data[key]
    monkeypatch.setattr(
        workflow, "datetime", Mock(now=Mock(return_value=datetime.fromisoformat(data["clock"])))
    )
    for provider, cases in data["cohorts"].items():
        for case in cases:
            chat = conversation(creator=case["creator"], brand="Replay " + case["id"])
            for step in case["steps"]:
                reading = TimeoutError() if step["error"] == "TimeoutError" else step["reading"]
                reply = chat.say(step["text"], reading=reading)
                row = chat.turns[-1]["record"]
                assert row["result"] in {"published", "held", "resolved"}, (provider, case["id"])
                assert not (row.get("guard") or {}).get("violations")
                assert chat.state and (reply or chat.waiting_for_creator or chat.agreement)
                if step["error"]:
                    assert row["read_result"] == "timeout"
                assert row["source_id"]


def test_malformed_qualification_survives_valid_terms():
    answers = iter(["{bad", '{"act":"info"}'])

    def answer(request):
        return httpx.Response(
            200, json={"message": {"content": next(answers)}, "done": True, "done_reason": "stop"}
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            with turn_log.capture_attempts():
                result = await models.model_reader(client, "local", "test")(local_context("A brief"))
                assert result["act"] == "info"
                return turn_log.observation({}, {"trace": {"reader": {"called": True}}}, "published")

    record = asyncio.run(run())
    first, second = record["provider_attempts"]
    assert first["termination"] == "stop"
    assert first["validation"] == {"qualification": "invalid"}
    assert not second["validation"]
    assert record["read_result"] == "partial"
