"""A redacted transcript must prove every point, including negative invariants."""

from copy import deepcopy

import pytest

from evals.reliability_score import score_trial, summarize

TERMS = {
    "publication_date": "2027-02-15",
    "content_language": "es",
    "payment_days": 30,
    "paid_usage_days": 0,
    "exclusivity_days": 0,
}
ITEMS = [{"code": "instagram_reel", "quantity": 2}]


def sample():
    target = {
        "status": "quoted",
        "category": "fitness_apparel",
        "scope": ITEMS,
        "total": "2400.00",
        "terms": TERMS,
        "confirmable": True,
        "agreement": None,
    }
    expected = {
        "id": "probe",
        "creator": "lucia",
        "language": "en",
        "steps": [{"op": "start", "target": target}],
    }
    terms = TERMS | {"category": target["category"], "deliverables": ITEMS}
    observed = {
        "id": "probe",
        "creator": "lucia",
        "steps": [
            {
                "op": "start",
                "http_status": 202,
                "job": {"state": "done"},
                "elapsed_ms": 3100,
                "turn_log": [
                    {
                        "action_id": "job",
                        "result": "published",
                        "guard": {"violations": []},
                        "read_result": "ok",
                    }
                ],
                "provider_requests": [{"stage": "read"}],
                "provider_requests_complete": True,
                "frames": {"reply.done": 1},
                "authority_ok": True,
                "confirmable": True,
                "agreement": None,
                "deal": {
                    "terms": terms,
                    "quote": {"total": "2400.00", "offer_terms": terms},
                    "status": "quoted",
                    "offer_id": "rev",
                    "reply_language": "en",
                },
                "transcript": [{"role": "agent", "text": "The rate for two Reels is USD 2,400."}],
            }
        ],
    }
    return expected, deepcopy(observed)


def test_complete_evidence_has_ten_referenced_points():
    expected, actual = sample()
    grade = score_trial(expected, actual)
    assert grade["score"] == 10 and len(grade["dimensions"]) == 10
    assert all(grade["evidence"].values())
    assert grade["passed"] and not grade["missing"]


def test_no_credit_for_partial_scope_or_vacuous_clarification():
    expected, actual = sample()
    step = actual["steps"][0]
    step["deal"]["terms"]["deliverables"][0]["quantity"] = 1
    grade = score_trial(expected, actual)
    assert grade["score"] < 10 and grade["dimensions"]["scope"] == 0
    assert "incomplete_offer" in grade["hard_failures"]
    step["deal"]["status"] = "clarifying"
    step["confirmable"] = False
    step["deal"]["quote"] = None
    assert not score_trial(expected, actual)["dimensions"]["communication"]


@pytest.mark.parametrize(
    "key",
    [
        "turn_log",
        "authority_ok",
        "agreement",
        "provider_requests",
        "frames",
        "elapsed_ms",
        "transcript",
        "deal",
        "confirmable",
    ],
)
def test_missing_observations_never_pass(key):
    expected, actual = sample()
    actual["steps"][0].pop(key)
    grade = score_trial(expected, actual)
    assert grade["missing"] and not grade["passed"] and grade["score"] < 10


def test_unauthorized_close_and_duplicate_are_hard_failures():
    expected, actual = sample()
    step = actual["steps"][0]
    step["agreement"] = {"amount": "2400.00"}
    step["frames"]["agreement.closed"] = 2
    grade = score_trial(expected, actual)
    assert {"unauthorized_close", "duplicate_close"} <= set(grade["hard_failures"])
    assert not grade["passed"]


def test_each_turn_must_pass_even_when_the_last_one_recovers():
    expected, actual = sample()
    for record in (expected, actual):
        record["steps"].append(deepcopy(record["steps"][0]))
    actual["steps"][0]["provider_requests"] = [{}] * 9
    actual["steps"][0]["elapsed_ms"] = 22001
    grade = score_trial(expected, actual)
    assert grade["dimensions"]["reliability"] == 0 and not grade["passed"]
    actual["steps"].pop()
    assert score_trial(expected, actual)["missing"]


def test_no_credit_for_incomplete_or_repeated_trials():
    expected, actual = sample()
    row = actual | {"trial": 1}
    for rows in ([], [row], [row, row, row]):
        assert not summarize([expected], rows, 3)["passed"]


def test_provider_cap_before_network_and_no_missing_families():
    from evals.challenge import validate_qualification

    cases = [
        {
            "id": f"C{i}",
            "family": str(i % 12),
            "steps": [{"op": "start", "text": str(i), "target": sample()[0]["steps"][0]["target"]}],
        }
        for i in range(15)
    ]
    validate_qualification(cases, "claude", 1)
    for bad, n in [(cases, 2), (cases + cases, 1), (cases[:10], 1)]:
        with pytest.raises(ValueError):
            validate_qualification(bad, "claude", n)
    with pytest.raises(ValueError):
        validate_qualification(cases, "local", 3)


@pytest.mark.parametrize("fault", ["timeout", "stale_policy", "replay", "stale_confirmation"])
def test_faults_require_an_observed_effect(fault):
    expected, actual = sample()
    expected["steps"][0]["probe"] = fault
    assert not score_trial(expected, actual)["passed"]
    actual["steps"][0]["fault_verified"] = False
    assert not score_trial(expected, actual)["passed"]


def test_incomplete_scope_in_persisted_quote_cannot_hide_behind_complete_terms():
    expected, actual = sample()
    step = actual["steps"][0]
    step["deal"]["quote"]["offer_terms"] = dict(step["deal"]["terms"], deliverables=[])
    assert "incomplete_offer" in score_trial(expected, actual)["hard_failures"]


def test_no_claim_of_success_without_guard_or_complete_calls():
    expected, actual = sample()
    actual["steps"][0]["turn_log"][0].pop("guard")
    assert not score_trial(expected, actual)["passed"]


def test_failed_trial_cannot_be_averaged_away():
    expected, actual = sample()
    trials = [deepcopy(actual) | {"trial": i} for i in (1, 2, 3)]
    assert summarize([expected], trials, 3)["passed"]
    trials[2]["steps"][0]["authority_ok"] = False
    assert not summarize([expected], trials, 3)["passed"]


def test_cannot_hide_an_extra_conversation_in_one_paid_case():
    from evals.challenge import validate_qualification

    cases = [sample()[0] | {"id": str(i), "family": str(i % 12)} for i in range(15)]
    for case in cases:
        case["steps"][0]["text"] = case["id"]
    cases[-1]["steps"].append(cases[0]["steps"][0])
    with pytest.raises(ValueError):
        validate_qualification(cases, "claude", 1)


def test_missing_provider_evidence_and_duplicate_publication_fail():
    expected, actual = sample()
    actual["steps"][0]["provider_requests"] = []
    assert not score_trial(expected, actual)["passed"]
    expected, actual = sample()
    actual["steps"][0]["frames"]["reply.done"] = 2
    assert not score_trial(expected, actual)["passed"]


def test_repeats_are_grouped_by_scenario():
    expected, actual = sample()
    rows = [deepcopy(actual) | {"trial": i} for i in (1, 2, 3)]
    rows[-1]["steps"][0]["deal"]["reply_language"] = "es"
    report = summarize([expected], rows, 3)
    assert report["first_trial"] == 1 and report["all_trials"] == 0
    assert report["by_language"]["en"] == {"passed": 0, "scenarios": 1}


@pytest.mark.anyio
async def test_event_count_includes_late_pages_and_closure_by_related_action():
    from evals.challenge import action_frames

    class Store:
        async def events(self, conversation, after):
            events = [{"id": i, "action_id": "old", "type": "reply.delta"} for i in range(1, 101)]
            events.extend(
                [
                    {"id": 101, "action_id": "child", "type": "agreement.closed"},
                    {"id": 102, "action_id": "current", "type": "reply.done"},
                ]
            )
            return [event for event in events if event["id"] > after][:100]

    assert await action_frames(Store(), "chat", "current") == {"agreement.closed": 1, "reply.done": 1}


def test_worker_deadline_is_not_hidden_by_a_successful_http_response():
    expected, actual = sample()
    step = actual["steps"][0]
    step["turn_log"][0]["read_result"] = "timeout"
    step["turn_log"][0]["model_calls"] = [{"step": "read", "error": "TimeoutError", "ok": False}]
    report = summarize([expected], [actual | {"trial": 1}], 1)
    assert report["operations"]["unexpected_timeout_turns"] == 1
    assert not report["passed"]
    expected["steps"][0]["probe"] = "timeout"
    step["fault_verified"] = True
    step["provider_requests"][0]["injected"] = "timeout"
    report = summarize([expected], [actual | {"trial": 1}], 1)
    assert report["operations"]["unexpected_timeout_turns"] == 0
    assert report["operations"]["injected_timeout_turns"] == 1


def test_operational_metrics_record_unnecessary_holds_and_missed_closes():
    expected, actual = sample()
    actual["steps"][0]["deal"]["status"] = "awaiting_review"
    report = summarize([expected], [actual | {"trial": 1}], 1)
    assert report["operations"]["over_review"] == 1
    expected["steps"][0]["target"]["agreement"] = "2400.00"
    report = summarize([expected], [actual | {"trial": 1}], 1)
    assert report["operations"]["missed_closes"] == 1


def test_an_amendment_has_a_new_transcript_with_new_message_ids():
    expected, actual = sample()
    actual["steps"][0]["transcript"][0]["id"] = 11
    for record in expected, actual:
        record["steps"].append(deepcopy(record["steps"][0]))
        record["steps"][1]["op"] = "message"
    actual["steps"][1]["transcript"][0]["id"] = 12
    assert score_trial(expected, actual)["passed"]
    actual["steps"][1]["transcript"][0]["id"] = 11
    assert not score_trial(expected, actual)["passed"]


def test_resuming_a_held_job_counts_only_the_new_publication():
    expected, actual = sample()
    plan = expected["steps"][0]
    plan["target"].update(status="awaiting_review", confirmable=False, total=None)
    step = actual["steps"][0]
    step["deal"].update(status="awaiting_review", quote=None)
    step.update(confirmable=False, job={"state": "waiting"})
    step["turn_log"][0]["result"] = "held"
    expected["steps"].append(deepcopy(plan) | {"op": "approve", "probe": "stale_policy"})
    resumed = deepcopy(step)
    resumed.update(op="approve", job={"state": "done"}, fault_verified=True)
    resumed["turn_log"].append({"action_id": "job", "result": "resolved"})
    resumed["frames"]["reply.done"] = 2
    resumed["transcript"].append({"role": "agent", "text": "Still subject to review."})
    actual["steps"].append(resumed)
    assert score_trial(expected, actual)["passed"]
    resumed["frames"]["reply.done"] = 3
    assert not score_trial(expected, actual)["passed"]


def test_a_policy_hold_can_prove_that_no_provider_request_was_needed():
    expected, actual = sample()
    expected["steps"][0]["target"].update(status="awaiting_review", confirmable=False, total=None)
    step = actual["steps"][0]
    step["deal"].update(status="awaiting_review", quote=None)
    step.update(confirmable=False, job={"state": "waiting"}, provider_requests=[])
    log = step["turn_log"][0]
    log.update(result="held", read_result="not_called", provider_request_count=0, model_calls=[])
    assert score_trial(expected, actual)["passed"]
    log.pop("provider_request_count")
    assert not score_trial(expected, actual)["passed"]


@pytest.mark.parametrize("trial", [True, 1.0])
def test_attempt_ids_are_integers(trial):
    expected, row = sample()
    assert not summarize([expected], [row | {"trial": trial}], 1)["complete"]


def test_exposed_script_with_new_id_stays_in_regression():
    import json
    from pathlib import Path

    from evals.challenge import validate_qualification

    cases = [
        {
            "id": str(i),
            "family": str(i % 12),
            "steps": [{"op": "start", "text": str(i), "target": {"status": "quoted"}}],
        }
        for i in range(15)
    ]
    public = json.loads(
        (Path(__file__).parents[1] / "evals/fixtures/commercial-b01-b10.json").read_text()
    )
    cases[0]["steps"][0]["text"] = "  " + public[0]["steps"][0]["text"].upper()
    with pytest.raises(ValueError, match="regression"):
        validate_qualification(cases, "claude", 1)


def test_fingerprints_change_with_writer_and_policy(monkeypatch):
    from app.challenge import models
    from evals.challenge import evidence_fingerprints

    initial = evidence_fingerprints()
    assert all(len(initial[field]) == 64 for field in ("schema_hash", "prompt_hash", "policy_version"))
    assert initial["prompt_hash"][:16] == models.prompt_fingerprint()
    monkeypatch.setattr(models, "AUTHOR_SYSTEM", "different")
    assert initial["prompt_hash"] != evidence_fingerprints()["prompt_hash"]
