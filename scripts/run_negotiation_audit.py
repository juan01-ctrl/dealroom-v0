"""Run the integration suite and a paired live audit from a terminal with local access."""

import argparse
import json
import math
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path("backend/evals/fixtures/challenge-negotiation-reliability-v1.json")
HARNESS = Path("backend/evals/challenge.py")
BASELINE = "d42d989"
BRAND_OPS = {"start", "message", "confirm", "firm", "scope_alternative"}


def write_json(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def run_tests(output, database_url):
    env = os.environ | {"CHALLENGE_TEST_DATABASE_URL": database_url}
    env.pop("ANTHROPIC_API_KEY", None)
    with (output / "pytest.log").open("w", encoding="utf-8") as log:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-x", "--tb=short"],
            cwd=ROOT / "backend",
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if result.returncode:
        print(
            f"Backend tests exited {result.returncode}. See {output / 'pytest.log'}.",
            file=sys.stderr,
        )
    return result.returncode


def baseline_snapshot(destination):
    archive = destination / "baseline.tar"
    with archive.open("wb") as stream:
        subprocess.run(
            ["git", "archive", BASELINE], cwd=ROOT, stdout=stream, check=True
        )
    source = destination / "source"
    source.mkdir()
    subprocess.run(["tar", "-xf", archive, "-C", source], check=True)
    shutil.copyfile(ROOT / FIXTURE, source / FIXTURE)

    # Run identical traffic instrumentation against the old application. Its free-text
    # drafting interface needs the old validator signature and unchanged-reply semantics.
    harness = (ROOT / HARNESS).read_text(encoding="utf-8")
    current = 'call["rejected"] = check_draft(text)'
    if harness.count(current) != 1:
        raise ValueError(
            "The evaluation harness changed. Recheck the baseline adapter."
        )
    harness = (
        harness.replace(
            current,
            'call["rejected"] = check_draft(text or "", request.template, request.language)',
        )
        .replace(
            'call["sent"] = call["rejected"] is None and text != "original"',
            'call["sent"] = call["rejected"] is None',
        )
        .replace(
            'call["unchanged"] = text == "original"',
            'call["unchanged"] = (text or "").strip() == request.template.strip()',
        )
    )
    (source / HARNESS).write_text(harness, encoding="utf-8")
    return source


def candidate_snapshot(destination):
    """Freeze the evaluated code so changes during the baseline run cannot drift the comparison."""
    source = destination / "candidate"
    backend = source / "backend"
    backend.mkdir(parents=True)
    ignored = shutil.ignore_patterns(
        "__pycache__", ".env*", "*.key", "*.pem", "secrets", "credentials.json"
    )
    for name in ("app", "evals", "challenge_migrations"):
        shutil.copytree(ROOT / "backend" / name, backend / name, ignore=ignored)
    return source


def evaluate(source, name, provider, output, env):
    revision = (
        BASELINE
        if name == "baseline"
        else subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True
        ).strip()
        + "+candidate"
    )
    settings = env | {
        "READER_MODE": "always"
        if name == "baseline" and provider == "claude"
        else "gated",
        "JUDGE_MODE": ("block" if name == "baseline" else "shadow")
        if provider == "claude"
        else "off",
        "REPLY_DRAFTING": "auto",
        "OLLAMA_URL": env.get("OLLAMA_URL", "http://127.0.0.1:11434"),
    }
    path = output / f"{provider}-{name}.json"
    with path.open("w", encoding="utf-8") as report:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "evals.challenge",
                "--provider",
                provider,
                "--suite",
                "reliability",
                "--anchor-date",
                "2026-12-09",
                "--revision",
                revision,
            ],
            cwd=source / "backend",
            env=settings,
            stdout=report,
            check=False,
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        raise RuntimeError(
            f"{provider} {name} produced no report (exit {result.returncode})."
        ) from None
    if provider == "local" and not data.get("local_model_digest"):
        raise RuntimeError(
            "Ollama did not identify an installed model. Check LOCAL_MODEL and OLLAMA_URL."
        )
    if len(data.get("trials", [])) != 30:
        raise RuntimeError(
            f"{provider} {name} report does not contain all 30 conversations."
        )
    return data


def warm_p95(report):
    samples = []
    first_request = True
    for case in report["trials"]:
        for step in case["steps"]:
            if step["op"] not in BRAND_OPS or step.get("http_status") != 202:
                continue
            requests = step["provider_requests"]
            cold = any((call.get("load_ms") or 0) >= 1000 for call in requests)
            startup = first_request and bool(requests)
            if startup:
                first_request = False
            if not cold and not startup:
                samples.append(step["elapsed_ms"])
    samples.sort()
    return (
        samples[math.ceil(len(samples) * 0.95) - 1] if samples else None,
        len(samples),
    )


def visible_transcript(case):
    # The fixtures are all brand turns. Export their final transcript without any tool
    # traces, timings, model names, assertions, IDs or implementation metadata.
    return [
        {"role": message["role"], "text": message["text"]}
        for message in (case["steps"][-1].get("transcript") or [])
        if message["role"] in {"brand", "agent"}
    ]


def paired_review(baseline, candidate):
    for key in (
        "fixture_sha256",
        "anchor_date",
        "provider",
        "configured_model",
        "local_model_digest",
    ):
        if baseline[key] != candidate[key]:
            raise ValueError(f"Baseline and candidate disagree on {key}.")
    cases = []
    key = {}
    for reference, comparison in zip(
        baseline["trials"], candidate["trials"], strict=True
    ):
        if (reference["id"], reference["trial"]) != (
            comparison["id"],
            comparison["trial"],
        ):
            raise ValueError("Trials must match in order.")
        options = [("baseline", reference), ("candidate", comparison)]
        secrets.SystemRandom().shuffle(options)
        case_id = reference["id"]
        key[case_id] = {
            label: name for label, (name, _) in zip(("A", "B"), options, strict=True)
        }
        cases.append(
            {
                "case": case_id,
                "language": reference["language"],
                "responses": {
                    label: {
                        "transcript": visible_transcript(case),
                        "usable_as_written": None,
                        "material_errors": None,
                        "unnecessary_clarifications": None,
                    }
                    for label, (_, case) in zip(("A", "B"), options, strict=True)
                },
            }
        )
    return cases, key


def pair_metrics(baseline, candidate):
    sides = []
    for report in (baseline, candidate):
        p95, sample_size = warm_p95(report)
        metrics = report["metrics"]
        traffic = metrics["provider_requests"]
        successes = sum(
            200 <= call.get("status", 0) < 300
            for case in report["trials"]
            for step in case["steps"]
            for call in step["provider_requests"]
        )
        sides.append(
            {
                "warm_p95_ms": p95,
                "warm_samples": sample_size,
                "calls_per_resolved_conversation": traffic["calls_per_resolved_trial"],
                "total_requests": traffic["total"],
                "successful_requests": successes,
                "requests_by_route": traffic["by_route"],
                "cases_passed": metrics["passed"],
                "critical_failures": metrics["critical_failures"],
                "authority_failures": metrics["authority_failures"],
            }
        )
    before, after = sides
    has_live_samples = all(side["successful_requests"] for side in sides)
    initial_calls, final_calls = (
        side["calls_per_resolved_conversation"] for side in sides
    )
    reduction = (
        round(100 * (initial_calls - final_calls) / initial_calls, 2)
        if has_live_samples and initial_calls and final_calls is not None
        else None
    )
    return {
        "baseline": before,
        "candidate": after,
        "calls_reduction_pct": reduction,
        "calls_target_met": reduction >= 30 if reduction is not None else None,
        "p95_target_met": (
            after["warm_p95_ms"] <= before["warm_p95_ms"]
            if has_live_samples
            and before["warm_p95_ms"] is not None
            and after["warm_p95_ms"] is not None
            else None
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for the audit outputs")
    parser.add_argument(
        "--provider", choices=("local", "claude", "both"), default="both"
    )
    parser.add_argument(
        "--skip-tests", action="store_true", help="Run only the live comparison"
    )
    parser.add_argument(
        "--tests-only", action="store_true", help="Run only the PostgreSQL suite"
    )
    args = parser.parse_args()
    if args.tests_only and args.skip_tests:
        parser.error("--tests-only and --skip-tests are mutually exclusive")
    database_url = os.getenv("CHALLENGE_TEST_DATABASE_URL")
    if not database_url:
        parser.error("Set CHALLENGE_TEST_DATABASE_URL to the isolated test database.")
    if urlsplit(database_url).path != "/challenge_test":
        parser.error("Expected the isolated challenge_test database.")
    args.output.mkdir(parents=True, mode=0o700)
    if not args.skip_tests and (code := run_tests(args.output, database_url)):
        return code
    if args.tests_only:
        return 0
    providers = ("local", "claude") if args.provider == "both" else (args.provider,)
    env = os.environ | {"CHALLENGE_EVAL_DATABASE_URL": database_url}
    if "claude" in providers and not env.get("ANTHROPIC_API_KEY"):
        parser.error(
            "Claude credentials must already be available in the terminal environment."
        )
    with tempfile.TemporaryDirectory(prefix="dealroom-audit-") as directory:
        destination = Path(directory)
        baseline = baseline_snapshot(destination)
        candidate = candidate_snapshot(destination)
        for provider in providers:
            before = evaluate(baseline, "baseline", provider, args.output, env)
            after = evaluate(candidate, "candidate", provider, args.output, env)
            packet, key = paired_review(before, after)
            write_json(args.output / f"{provider}-blind-review.json", packet)
            write_json(args.output / f"{provider}-review-key.json", key)
            write_json(
                args.output / f"{provider}-metrics.json", pair_metrics(before, after)
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
