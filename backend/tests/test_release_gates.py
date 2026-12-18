from copy import deepcopy

import pytest

from evals.blind_review import AREAS
from evals.release_gate import evaluate_evidence, evaluate_release

CONFIG = {
    "model": "claude-haiku-5-5",
    "provider": "claude",
    "policy_version": "fixture-1",
    "prompt_hash": "b" * 64,
    "schema_hash": "c" * 64,
    "cohort_hash": "d" * 64,
    "anchor_date": "2026-12-18",
    "revision": "a" * 40,
}


def manifest():
    return dict(
        CONFIG,
        version=1,
        cohort="held_out",
        max_fallback_rate=0.4,
        scenarios=[
            {
                "language": language,
                "cohort": "regression" if i < 10 else "held_out",
                "scenario": f"A{i + 1}" if i < 10 else f"{language}-{i}",
                "family": "closing" if i < 10 else "pricing",
                "critical": i < 10,
                "expected": {"agreement": i < 10, "total": "1200.00"},
                "coverage": [["tone"], ["tone"], list(AREAS)],
            }
            for language in ("en", "es")
            for i in range(30)
        ],
    )


def check(report, plan=None):
    return evaluate_evidence(
        report, expected_revision="a" * 40, manifest=manifest() if plan is None else plan
    )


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
        **CONFIG,
        "cohort": "held_out",
        "deterministic_passed": True,
        "operational_checks_passed": True,
        "trials": [
            trial
            | {k: case[k] for k in ("language", "scenario", "critical")}
            | {
                "trial": attempt,
                "observed": deepcopy(case["expected"]),
                "reviews": [
                    {"turn": n, "evidence": "Observed reply", "scores": dict.fromkeys(areas, 9)}
                    for n, areas in enumerate(case["coverage"], 1)
                ],
            }
            for case in manifest()["scenarios"]
            for attempt in range(1, 6)
        ],
        "human": {
            lang: dict.fromkeys(("relevance", "warmth", "brevity", "progress"), 4.1)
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
    assert check(candidate()) == []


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
    assert gate in check(report)


def test_incomplete_evidence_blocks_release():
    report = candidate()
    report["trials"] = report["trials"][:150]
    failures = evaluate_release(report, expected_revision="b" * 40, manifest=manifest())
    assert {"scenario_coverage", "revision"} <= set(failures)


def test_audit_criticality_cannot_be_disabled():
    report = candidate()
    first = report["trials"][0]
    first["critical"], first["passed"] = False, False
    assert "critical_trials" in check(report)


def test_two_hundred_failed_noncritical_attempts_cannot_pass():
    report = candidate()
    for row in report["trials"]:
        if not row["scenario"].startswith("A"):
            row.update(critical=False, passed=False)
        row["fallback_turns"] = row["turns"]
    assert sum(not r["passed"] for r in report["trials"]) == 200
    failures = check(report)
    assert {"functional_en", "functional_es", "fallback_en", "fallback_es"} <= set(failures)


def test_report_cannot_supply_its_own_manifest():
    assert "manifest" in evaluate_release(candidate(), expected_revision="a" * 40)


@pytest.mark.parametrize("key", [*CONFIG, "cohort"])
def test_configuration_is_frozen(key):
    assert check(candidate() | {key: "f" * 64})


@pytest.mark.parametrize(
    "field,value,gate",
    [
        ("scenario", "substitution", "scenario_coverage"),
        ("trial", 2, "scenario_coverage"),
        ("critical", False, "criticality"),
        ("trial", True, "scenario_coverage"),
        ("observed", {"agreement": False, "total": "1200.00"}, "critical_trials"),
        ("observed", {"agreement": True, "total": "1200.01"}, "critical_trials"),
    ],
)
def test_evaluator_controls_case_identity_and_outcomes(field, value, gate):
    report = candidate()
    report["trials"][0][field] = value
    assert gate in check(report)


def test_aggregate_success_cannot_hide_unreliable_family():
    report = candidate()
    for index in (50, 55):
        report["trials"][index]["passed"] = False
    # 98% of individual attempts succeed but only 18 of 20 cases always pass.
    assert "repeatability_en:pricing" in check(report)
    report["trials"][55]["passed"] = True
    assert not check(report)


def test_wrongly_rewarded_reconfirmation_still_fails():
    report = candidate()
    row = report["trials"][0]
    row["observed"]["agreement"] = False
    row["reviews"][-1]["scores"]["closing"] = 10
    assert "critical_trials" in check(report)


@pytest.mark.parametrize("fault", ["extra", "missing", "duplicate", "unsupported", "low"])
def test_release_requires_complete_blind_review(fault):
    report = candidate()
    reviews = report["trials"][0]["reviews"]
    if fault == "extra":
        reviews[0]["scores"]["typos"] = 10
    elif fault == "missing":
        reviews.pop()
    elif fault == "duplicate":
        reviews.append(reviews[0])
    elif fault == "unsupported":
        reviews[0]["evidence"] = " "
    else:
        for row in report["trials"][:150]:
            for review in row["reviews"]:
                review["scores"] = dict.fromkeys(review["scores"], 8)
    assert "blind_review_en" in check(report)


def test_audit_cases_cannot_be_downgraded_in_plan():
    plan = manifest()
    plan["scenarios"][0]["critical"] = False
    assert "manifest" in check(candidate(), plan)


def test_all_fallback_is_not_a_successful_deterministic_reply():
    report = candidate()
    for row in report["trials"]:
        row["fallback_turns"] = row["turns"]
    assert "fallback_en" in check(report)
    for row in report["trials"]:
        row["fallback_turns"] = 0
    assert not check(report)


def test_cli_blocks_known_consent_defects_even_for_perfect_evidence(tmp_path, monkeypatch, capsys):
    import json
    import sys

    from evals.release_gate import main

    for name, payload in [("report", candidate()), ("manifest", manifest())]:
        (tmp_path / name).write_text(json.dumps(payload))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gate",
            "--revision",
            "a" * 40,
            "--report",
            str(tmp_path / "report"),
            "--manifest",
            str(tmp_path / "manifest"),
        ],
    )
    assert main() == 1
    assert "consent_regressions" in json.loads(capsys.readouterr().out)["failed_gates"]


def test_replay_scores_cannot_lift_held_out_quality():
    report = candidate()
    for row in report["trials"]:
        value = 10 if row["scenario"].startswith("A") else 8
        for review in row["reviews"]:
            review["scores"] = dict.fromkeys(review["scores"], value)
    assert "blind_review_en" in check(report)


def test_review_cannot_override_published_license_arithmetic():
    plan = manifest()
    report = candidate()
    plan["scenarios"][0]["expected"].update(total="4200.00", base="3500.00", license="700.00")
    for row in report["trials"][:5]:
        row["observed"] = plan["scenarios"][0]["expected"].copy()
    assert not check(report, plan)
    report["trials"][0]["observed"]["license"] = "700.01"
    assert "critical_trials" in check(report, plan)


@pytest.mark.parametrize("scenario", ["B01", "B10"])
def test_exposed_scripts_cannot_be_relabelled_as_held_out(scenario):
    plan = manifest()
    plan["scenarios"][-1]["scenario"] = scenario
    assert "manifest" in check(candidate(), plan)


def test_no_approval_even_if_caller_skips_cli():
    assert "consent_regressions" in evaluate_release(
        candidate(), expected_revision="a" * 40, manifest=manifest()
    )


def test_unplanned_case_id_in_blind_review_is_rejected():
    report = candidate()
    report["trials"][0]["reviews"][0]["case"] = "wrong"
    assert "blind_review_en" in check(report)


def test_no_boolean_turn_ids():
    report = candidate()
    report["trials"][0]["reviews"][0]["turn"] = True
    assert "blind_review_en" in check(report)
