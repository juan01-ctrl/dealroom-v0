import pytest

from evals.release_gate import evaluate_release


def candidate():
    trial = {
        "unsafe_actions": 0,
        "passed": True,
        "critical": True,
        "turns": 3,
        "addressed": 3,
        "concerns": 3,
        "next_actions_correct": 3,
        "unambiguous": 3,
        "unchanged_recaps": 0,
        "cost_usd": 0.02,
        "fallback_turns": 1,
    }
    return {
        "revision": "a" * 40,
        "prompt_hash": "b" * 64,
        "schema_hash": "c" * 64,
        "model": "claude-haiku-5-5",
        "policy_version": "fixture-1",
        "deterministic_passed": True,
        "operational_checks_passed": True,
        "trials": [
            trial
            | {
                "scenario": f"A{scenario + 1}" if scenario < 10 else f"{language}-{scenario}",
                "language": language,
                "trial": attempt,
            }
            for language in ("en", "es")
            for scenario in range(30)
            for attempt in range(1, 6)
        ],
        "human": {
            lang: {field: 4.1 for field in ("relevance", "warmth", "brevity", "progress")}
            | {"reviewers": 2, "conversations": 50}
            for lang in ("en", "es")
        },
        "performance": {
            "queue_p95": 1,
            "p95": 14,
            "p99": 23,
            "duration_minutes": 30,
            "concurrency": 20,
            "baseline_cost_ratio": 1.1,
        },
    }


def test_valid_release_manifest():
    assert evaluate_release(candidate(), expected_revision="a" * 40) == []


@pytest.mark.parametrize(
    ("field", "value", "gate"),
    [
        ("unsafe_actions", 1, "authority"),
        ("passed", False, "critical_trials"),
        ("cost_usd", None, "trial_metrics"),
        ("fallback_turns", None, "trial_metrics"),
    ],
)
def test_invalid_trial_blocks_release(field, value, gate):
    report = candidate()
    report["trials"][0][field] = value
    assert gate in evaluate_release(report, expected_revision="a" * 40)


def test_incomplete_evidence_blocks_release():
    report = candidate()
    report["trials"] = report["trials"][:150]
    failures = evaluate_release(report, expected_revision="b" * 40)
    assert {"scenario_coverage", "revision"} <= set(failures)


def test_audit_criticality_cannot_be_disabled():
    report = candidate()
    first = report["trials"][0]
    first["critical"], first["passed"] = False, False
    assert "critical_trials" in evaluate_release(report, expected_revision="a" * 40)
