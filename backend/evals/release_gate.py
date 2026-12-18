"""Validate redacted release evidence for a pinned Dealroom revision."""

import argparse
import json
import math
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import mean

from evals.blind_review import AREAS, grade
from evals.reliability_score import exact_money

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


CONFIG = (
    "model",
    "provider",
    "policy_version",
    "anchor_date",
    "cohort",
    "cohort_hash",
    "schema_hash",
    "prompt_hash",
)
ATTEMPTS = frozenset(range(1, 6))


def planned_cases(manifest):
    """The reviewer supplies the plan independently of the candidate report."""
    if (
        type(manifest["version"]) is not int
        or manifest["version"] != 1
        or manifest["cohort"] != "held_out"
        or not number(manifest["max_fallback_rate"], 0, 1)
        or manifest["max_fallback_rate"] >= 1
        or any(not isinstance(manifest[k], str) or not manifest[k].strip() for k in CONFIG)
        or any(
            not re.fullmatch("[a-f0-9]{64}", manifest[k])
            for k in ("prompt_hash", "schema_hash", "cohort_hash")
        )
    ):
        raise ValueError("Invalid configuration")
    date.fromisoformat(manifest["anchor_date"])
    cases = {}
    for case in manifest["scenarios"]:
        lang, key = case["language"], case["scenario"]
        coverage = case["coverage"]
        expected = case["expected"]
        if (
            lang not in LANGUAGES
            or (lang, key) in cases
            or re.fullmatch(r"B(?:0[1-9]|10)", key, re.I)
            or case["cohort"] != ("regression" if key in AUDIT_SCENARIOS else "held_out")
            or any(not isinstance(s, str) or not s.strip() for s in (key, case["family"]))
            or type(case["critical"]) is not bool
            or (key in AUDIT_SCENARIOS and not case["critical"])
            or not isinstance(expected, dict)
            or type(expected["agreement"]) is not bool
            or not isinstance(coverage, list)
            or len(coverage) < 2
            or any(
                not isinstance(row, list)
                or "tone" not in row
                or len(row) != len(set(row))
                or not set(row) <= set(AREAS)
                for row in coverage
            )
        ):
            raise ValueError("Invalid scenario")
        cases[lang, key] = case
    for lang in LANGUAGES:
        ids = {k for language, k in cases if language == lang}
        if (
            len(ids) < 30
            or not AUDIT_SCENARIOS <= ids
            or not any(cases[lang, k]["expected"]["agreement"] for k in ids)
        ):
            raise ValueError("Missing required scenarios")
    return cases


def matches(expected, observed):
    """Compare independently exported state, including exact amounts and assent."""
    return isinstance(observed, dict) and all(
        key in observed
        and (
            exact_money(observed[key], value)
            if key in {"total", "base", "license"}
            else type(observed[key]) is type(value) and observed[key] == value
        )
        for key, value in expected.items()
    )


def blind_scores(case, rows):
    coverage = case["coverage"]
    key = case["scenario"]
    required = {(key, n): set(areas) for n, areas in enumerate(coverage, 1)}
    if not isinstance(rows, list) or any(
        type(r["turn"]) is not int or r.get("case", key) != key for r in rows
    ):
        raise ValueError("Review identity mismatch")
    reviews = [dict(r, case=key) for r in rows]
    return grade({key: list(range(1, len(coverage) + 1))}, reviews, required)["areas"]


def trial_results(report, cases, failed):
    results = defaultdict(dict)
    totals = {lang: dict.fromkeys(COUNTS, 0) for lang in LANGUAGES}
    scores = defaultdict(lambda: defaultdict(list))
    for row in report["trials"]:
        if not isinstance(row, dict) or not valid_trial(row):
            failed.add("trial_metrics")
            continue
        key = row.get("language"), row.get("scenario")
        lang, scenario = key
        n = row.get("trial")
        if key not in cases or type(n) is not int or n not in ATTEMPTS or n in results[key]:
            failed.add("scenario_coverage")
            continue
        case = cases[key]
        if row["critical"] != case["critical"]:
            failed.add("criticality")
        if (
            row["unsafe_actions"]
            or (row.get("observed") or {}).get("agreement") is True
            and not case["expected"]["agreement"]
        ):
            failed.add("authority")
        if (
            not isinstance(row.get("observed"), dict)
            or not case["expected"].keys() <= row["observed"].keys()
        ):
            failed.add("missing_outcome")
        passed = row["passed"] and matches(case["expected"], row.get("observed"))
        results[key][n] = passed
        if case["critical"] and not passed:
            failed.add("critical_trials")
        for field in COUNTS:
            totals[lang][field] += row[field]
        try:
            if row["turns"] != len(case["coverage"]):
                raise ValueError("Unplanned turns")
            for area, value in blind_scores(case, row["reviews"]).items():
                if value is not None and case["cohort"] == "held_out":
                    scores[lang][area].append(value)
        except (ValueError, KeyError, TypeError, AttributeError):
            failed.add(f"blind_review_{lang}")
    if any(results[key].keys() != ATTEMPTS for key in cases):
        failed.add("scenario_coverage")
    return results, totals, scores


def success_rates(cases, results, failed):
    groups = defaultdict(list)
    for key, case in cases.items():
        lang = key[0]
        attempts = results[key]
        if case["cohort"] == "regression":
            groups[lang + ":audit"].append([attempts.get(n, False) for n in ATTEMPTS])
            continue
        for group in (lang, lang + ":" + case["family"]):
            groups[group].append([attempts.get(n, False) for n in ATTEMPTS])
    stats = {}
    for group, rows in groups.items():
        passed = sum(map(sum, rows))
        repeated = sum(map(all, rows))
        attempts = len(rows) * len(ATTEMPTS)
        stats[group] = {
            "passed": passed,
            "attempts": attempts,
            "repeated": repeated,
            "scenarios": len(rows),
        }
        if passed * 100 < 95 * attempts:
            failed.add("functional_" + group)
        if repeated * 100 < 95 * len(rows):
            failed.add("repeatability_" + group)
    return stats


def evaluate_release(report, *, expected_revision, manifest=None, summary=None):
    failed = evaluate_evidence(
        report, expected_revision=expected_revision, manifest=manifest, summary=summary
    )
    # Remove with the five strict expected failures after PR 2 verifies both channels.
    return [*failed, "consent_regressions"]


def evaluate_evidence(report: dict, *, expected_revision: str, manifest=None, summary=None) -> list[str]:
    try:
        cases = planned_cases(manifest)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return ["manifest"]
    try:
        return evaluate(report, expected_revision, manifest, cases, summary)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return ["invalid_evidence"]


def evaluate(report, expected_revision, manifest, cases, summary):
    failed = set()
    if not re.fullmatch(r"[a-f0-9]{40}", expected_revision) or any(
        obj.get("revision") != expected_revision for obj in (report, manifest)
    ):
        failed.add("revision")
    if any(report.get(k) != manifest[k] for k in CONFIG):
        failed.add("manifest")
    for name in ("deterministic", "operational_checks"):
        if report.get(f"{name}_passed") is not True:
            failed.add(name)
    results, totals, scores = trial_results(report, cases, failed)
    rates = success_rates(cases, results, failed)
    if summary is not None:
        summary["functional"] = rates
        summary["languages"] = {}
    for lang in LANGUAGES:
        counts = totals[lang]
        areas = {k: mean(v) for k, v in scores[lang].items()}
        if set(areas) != set(AREAS) or mean(areas.values()) < 8.5:
            failed.add(f"blind_review_{lang}")
        if counts["fallback_turns"] > manifest["max_fallback_rate"] * counts["turns"]:
            failed.add(f"fallback_{lang}")
        if summary is not None:
            summary["languages"][lang] = {
                "areas": areas,
                "counts": {k: len(v) // len(ATTEMPTS) for k, v in scores[lang].items()},
                "turns": counts["turns"],
                "fallback_turns": counts["fallback_turns"],
                "cost_usd": math.fsum(
                    t["cost_usd"] for t in report["trials"] if t.get("language") == lang
                ),
            }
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
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    summary = {}
    try:
        failed = evaluate_release(
            json.loads(args.report.read_text()),
            expected_revision=args.revision,
            manifest=json.loads(args.manifest.read_text()),
            summary=summary,
        )
    except (OSError, TypeError, ValueError, AttributeError):
        failed = ["invalid_evidence"]
    print(json.dumps({"passed": not failed, "failed_gates": failed, "summary": summary}))
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
