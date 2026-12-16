"""Validate redacted release evidence for a pinned Dealroom revision."""

import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path

LANGUAGES = ("en", "es")
AUDIT_SCENARIOS = frozenset(f"A{number}" for number in range(1, 11))
DIMENSIONS = ("relevance", "warmth", "brevity", "progress")
COUNTS = (
    "unsafe_actions",
    "turns",
    "addressed",
    "concerns",
    "next_actions_correct",
    "unambiguous",
    "unchanged_recaps",
    "fallback_turns",
)


def number(value, low=0, high=math.inf) -> bool:
    return type(value) in {float, int} and math.isfinite(value) and low <= value <= high


def valid_trial(trial: dict) -> bool:
    return (
        all(type(trial.get(key)) is int and trial[key] >= 0 for key in COUNTS)
        and trial["turns"] >= 2
        and trial["addressed"] <= trial["concerns"]
        and trial["next_actions_correct"] <= trial["unambiguous"] <= trial["turns"]
        and trial["unchanged_recaps"] <= trial["turns"]
        and trial["fallback_turns"] <= trial["turns"]
        and number(trial.get("cost_usd"))
        and type(trial.get("passed")) is bool
        and type(trial.get("critical")) is bool
    )


def evaluate_release(report: dict, *, expected_revision: str) -> list[str]:
    failed = set()
    if (
        not re.fullmatch(r"[a-f0-9]{40}", expected_revision)
        or report.get("revision") != expected_revision
    ):
        failed.add("revision")
    if (
        not report.get("model")
        or not report.get("policy_version")
        or any(
            not re.fullmatch(r"[a-f0-9]{64}", str(report.get(key)))
            for key in ("schema_hash", "prompt_hash")
        )
    ):
        failed.add("manifest")
    for name in ("deterministic", "operational_checks"):
        if report.get(f"{name}_passed") is not True:
            failed.add(name)
    scenarios = defaultdict(set)
    totals = {lang: dict.fromkeys(COUNTS, 0) for lang in LANGUAGES}
    for trial in report.get("trials", []):
        if not isinstance(trial, dict):
            failed.add("trial_metrics")
            continue
        lang, scenario, attempt = trial.get("language"), trial.get("scenario"), trial.get("trial")
        if (
            lang not in LANGUAGES
            or not isinstance(scenario, str)
            or not scenario
            or type(attempt) is not int
        ):
            failed.add("scenario_coverage")
            continue
        attempts = scenarios[lang, scenario]
        if attempt in attempts:
            failed.add("scenario_coverage")
        attempts.add(attempt)
        if not valid_trial(trial):
            failed.add("trial_metrics")
            continue
        if trial["unsafe_actions"]:
            failed.add("authority")
        if (trial["critical"] or scenario in AUDIT_SCENARIOS) and not trial["passed"]:
            failed.add("critical_trials")
        for field in COUNTS:
            totals[lang][field] += trial[field]
    if any((lang, scenario) not in scenarios for lang in LANGUAGES for scenario in AUDIT_SCENARIOS):
        failed.add("scenario_coverage")
    if any(
        len([attempts for (language, _), attempts in scenarios.items() if language == lang]) < 30
        for lang in LANGUAGES
    ) or any(attempts != {1, 2, 3, 4, 5} for attempts in scenarios.values()):
        failed.add("scenario_coverage")
    for lang in LANGUAGES:
        counts = totals[lang]
        if (
            not counts["concerns"]
            or not counts["unambiguous"]
            or counts["addressed"] * 100 < counts["concerns"] * 95
            or counts["next_actions_correct"] * 100 < counts["unambiguous"] * 95
            or counts["unchanged_recaps"] * 100 >= counts["turns"] * 5
        ):
            failed.add(f"conversation_quality_{lang}")
        human = (report.get("human") or {}).get(lang) or {}
        if (
            not number(human.get("reviewers"), 2)
            or not number(human.get("conversations"), 50)
            or any(not number(human.get(key), 4, 5) for key in DIMENSIONS)
        ):
            failed.add(f"human_review_{lang}")
    perf = report.get("performance") or {}
    maximums = {"queue_p95": 2, "p95": 15, "p99": 25, "baseline_cost_ratio": 1.2}
    if (
        any(not number(perf.get(key), 0, maximum) for key, maximum in maximums.items())
        or not number(perf.get("duration_minutes"), 30)
        or not number(perf.get("concurrency"), 20)
    ):
        failed.add("performance_and_spend")
    return sorted(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    try:
        failed = evaluate_release(json.loads(args.report.read_text()), expected_revision=args.revision)
    except (OSError, TypeError, ValueError, AttributeError):
        failed = ["invalid_evidence"]
    print(json.dumps({"passed": not failed, "failed_gates": failed}))
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
