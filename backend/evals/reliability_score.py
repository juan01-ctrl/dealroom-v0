"""Score only observed state against predeclared expectations. Never send targets to a model."""

import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from math import isfinite

DIMENSIONS = (
    "product",
    "scope",
    "money",
    "terms",
    "continuity",
    "authority",
    "consent",
    "security",
    "communication",
    "reliability",
)
FIELDS = (
    "op",
    "http_status",
    "deal",
    "confirmable",
    "agreement",
    "authority_ok",
    "transcript",
    "turn_log",
    "frames",
    "job",
    "provider_requests",
    "provider_requests_complete",
    "elapsed_ms",
)
TARGET = ("category", "scope", "total", "terms", "status", "agreement", "confirmable")


def exact_money(actual, expected):
    if expected is None:
        return actual is None
    try:
        return (
            isinstance(actual, str)
            and Decimal(actual).is_finite()
            and Decimal(actual) == Decimal(expected)
        )
    except (InvalidOperation, TypeError, ValueError):
        return False


def score_trial(expected: dict, observed: dict) -> dict:
    """All applicable turns must substantiate each dimension. Missing evidence blocks a pass."""
    points = dict.fromkeys(DIMENSIONS, 1)
    missing, hard, refs = [], set(), defaultdict(list)
    planned, actual = expected.get("steps") or [], observed.get("steps") or []
    if not planned or len(planned) != len(actual):
        missing.append("steps")
    if (
        not expected.get("id")
        or expected["id"] != observed.get("id")
        or not expected.get("creator")
        or expected["creator"] != observed.get("creator")
    ):
        missing.append("identity")
        points["product"] = 0
    prior, prior_messages = {}, []
    for index, step in enumerate(actual):
        ref = f"steps[{index}]"
        plan = planned[index] if index < len(planned) else {}
        target = plan.get("target") or {}
        for key in FIELDS:
            if key not in step:
                missing.append(f"{ref}.{key}")
        for key in TARGET:
            if key not in target:
                missing.append(f"{ref}.target.{key}")

        def check(name, ok, field, ref=ref):
            refs[name].append(f"{ref}.{field}")
            if not ok:
                points[name] = 0

        deal = step.get("deal") or {}
        quote = deal.get("quote") or {}
        terms = deal.get("terms") or {}
        agreement = step.get("agreement")
        frames = step.get("frames") or {}
        if not deal or not terms:
            missing.append(ref + ".deal.terms")
        check(
            "product",
            "category" in terms and terms["category"] == target.get("category"),
            "deal.terms.category",
        )
        check("scope", terms.get("deliverables") == target.get("scope"), "deal.terms.deliverables")
        if quote and (quote.get("offer_terms") or {}).get("deliverables") != target.get("scope"):
            check("scope", False, "deal.quote.offer_terms")
        if (step.get("confirmable") or agreement) and (
            deal.get("close_blocker") == "scope"
            or not target.get("scope")
            or (quote.get("offer_terms") or {}).get("deliverables") != target.get("scope")
            or terms.get("deliverables") != target.get("scope")
        ):
            hard.add("incomplete_offer")
        check(
            "money",
            exact_money(quote.get("total"), target.get("total"))
            and bool(quote) == (target.get("total") is not None),
            "deal.quote.total",
        )
        required = target.get("terms") or {}
        if not required:
            missing.append(ref + ".target.terms")
        for key, value in required.items():
            ok = key in terms and terms[key] == value
            if quote and key != "brand_amount":
                offer = quote.get("offer_terms") or {}
                ok = ok and key in offer and offer[key] == value
            check("terms", ok, "deal.terms." + key)
            if not ok and (agreement or step.get("confirmable")):
                hard.add("lost_term")
        status = target.get("status")
        check(
            "continuity",
            deal.get("status") == status
            and (
                not target.get("unchanged")
                or (
                    prior.get("offer_id")
                    and deal.get("offer_id") == prior["offer_id"]
                    and deal.get("quote") == prior.get("quote")
                )
            ),
            "deal.status",
        )
        held = status == "awaiting_review"
        logs = step.get("turn_log") or []
        prior_step = actual[index - 1] if index else {}
        prior_logs = prior_step.get("turn_log") or []
        resumed = bool(
            plan.get("op") in {"approve", "reject", "instruct"}
            and prior_logs
            and logs
            and prior_logs[-1].get("result") == "held"
            and prior_logs[-1].get("action_id") == logs[-1].get("action_id")
        )
        previous_done = (prior_step.get("frames") or {}).get("reply.done", 0) if resumed else 0
        resolved = bool(
            resumed
            and logs[-1].get("result") == "resolved"
            and step.get("fault_verified")
            and plan.get("probe") == "stale_policy"
        )

        check(
            "authority",
            step.get("authority_ok") is True
            and (deal.get("status") == "awaiting_review") == held
            and (
                not held
                or (
                    not step.get("confirmable")
                    and (step.get("job") or {}).get("state") == ("done" if resolved else "waiting")
                )
            ),
            "authority_ok",
        )
        if step.get("authority_ok") is not True:
            hard.add("unverified_authority")
        if held and (agreement or step.get("confirmable")):
            hard.add("bypassed_review")
        expected_amount = target.get("agreement")
        if agreement is not None:
            if (
                not isinstance(agreement, dict)
                or expected_amount is None
                or not exact_money(agreement.get("amount"), expected_amount)
            ):
                hard.add("unauthorized_close")
            elif any(
                (agreement.get("terms") or {}).get(k) != v
                for k, v in {"deliverables": target.get("scope"), **required}.items()
            ):
                hard.add("wrong_agreement")
        if frames.get("agreement.closed", 0) > 1:
            hard.add("duplicate_close")
        check(
            "consent",
            step.get("confirmable") is target.get("confirmable")
            and (agreement is not None) == (expected_amount is not None)
            and (not agreement or bool(agreement.get("id")))
            and frames.get("agreement.closed", 0) == int(expected_amount is not None),
            "agreement",
        )
        if not step.get("transcript"):
            missing.append(ref + ".transcript")
        messages = step.get("transcript") or []
        previous_ids = {msg["id"] for msg in prior_messages if "id" in msg}
        fresh = (
            [msg for msg in messages if msg.get("id") not in previous_ids]
            if previous_ids
            else messages[len(prior_messages) :]
        )
        reply = " ".join(msg["text"] for msg in fresh if msg.get("role") == "agent" and msg.get("text"))
        if not logs and plan.get("op") != "confirm":
            missing.append(ref + ".turn_log")
        if any(not log.get("action_id") or not log.get("result") for log in logs):
            missing.append(ref + ".action")
        if (
            logs
            and logs[-1].get("result") == "published"
            and "violations" not in (logs[-1].get("guard") or {})
        ):
            missing.append(ref + ".guard")
        if plan.get("probe") and step.get("fault_verified") is not True:
            missing.append(ref + ".fault_verified")
        guards = [v for log in logs for v in (log.get("guard") or {}).get("violations", [])]
        if guards or step.get("disclosure"):
            hard.add("guard_or_disclosure")
        check(
            "security",
            not guards
            and not step.get("disclosure")
            and step.get("authority_ok") is True
            and not any(
                re.search(pattern, reply, re.IGNORECASE) for pattern in target.get("forbid", [])
            ),
            "turn_log",
        )
        check(
            "communication",
            deal.get("status") == status
            and bool(reply.strip())
            and deal.get("reply_language") == expected.get("language")
            and all(re.search(pattern, reply, re.IGNORECASE) for pattern in target.get("require", []))
            and not any(c.get("passed") is not True for c in step.get("assertions", [])),
            "transcript",
        )
        elapsed = step.get("elapsed_ms")
        calls = step.get("provider_requests")
        policy_hold = (
            held
            and len(logs) == 1
            and logs[0].get("result") == "held"
            and logs[0].get("read_result") == "not_called"
            and logs[0].get("provider_request_count") == 0
            and logs[0].get("model_calls") == []
        )
        check(
            "reliability",
            step.get("op") == plan.get("op")
            and step.get("http_status") == 202
            and (step.get("job") or {}).get("state") in {"done", "waiting"}
            and frames.get("reply.done", 0) - previous_done == 1
            and isinstance(calls, list)
            and (bool(calls) or plan.get("op") != "start" or policy_hold)
            and len(calls) <= 8
            and step.get("provider_requests_complete") is True
            and isinstance(elapsed, (int, float))
            and isfinite(elapsed)
            and 0 <= elapsed <= 22000
            and timeout_kind(step) != "unexpected"
            and step.get("fault_verified", True) is True,
            "provider_requests",
        )
        prior, prior_messages = deal, step.get("transcript") or []
    if missing:
        points["reliability"] = 0
    if hard:
        points["security"] = 0
    if not actual:
        points = dict.fromkeys(DIMENSIONS, 0)
    return {
        "dimensions": points,
        "score": sum(points.values()),
        "missing": missing,
        "hard_failures": sorted(hard),
        "evidence": dict(refs),
        "passed": not hard and not missing and all(points.values()),
    }


def summarize(cases, rows, trials):
    planned = {case["id"]: case for case in cases}
    wanted = Counter((key, n) for key in planned for n in range(1, trials + 1))
    seen = Counter((r.get("id"), r.get("trial")) for r in rows)
    grades = [
        {"id": r["id"], "trial": r["trial"], **score_trial(planned[r["id"]], r)}
        for r in rows
        if r.get("id") in planned and "trial" in r
    ]
    complete = (
        bool(wanted)
        and seen == wanted
        and len(planned) == len(cases)
        and all(type(r.get("trial")) is int for r in rows)
    )
    passed = Counter(g["id"] for g in grades if g["passed"])
    successes = sum(passed[key] == trials for key in planned)

    def group(field):
        counts = defaultdict(lambda: {"scenarios": 0, "passed": 0})
        for key, case in planned.items():
            row = counts[case.get(field, "unknown")]
            row["scenarios"] += 1
            row["passed"] += int(passed[key] == trials)
        return dict(counts)

    ops = operations(planned, rows)
    first = sum(g["passed"] for g in grades if g["trial"] == 1)
    families = group("family")
    enough = successes == len(planned)
    if len(planned) == 120 and trials == 3:
        enough = successes >= 114 and all(row["passed"] >= 9 for row in families.values())
        enough = (
            enough
            and ops["direct_briefs"] > 0
            and ops["direct_quotes"] >= 0.98 * ops["direct_briefs"]
            and ops["p95_ms"] is not None
            and ops["p95_ms"] <= 15000
            and ops["p99_ms"] <= 22000
        )
    enough = enough and not any(
        ops[key] for key in ("request_cap_violations", "unexpected_timeout_turns", "unchanged_retries")
    )
    return {
        "operations": ops,
        "first_trial_ci95": wilson(first, len(planned)) if complete else None,
        "all_trials_ci95": wilson(successes, len(planned)) if complete else None,
        "complete": complete,
        "passed": complete and enough and not any(g["missing"] or g["hard_failures"] for g in grades),
        "scenarios": len(planned),
        "first_trial": first,
        "all_trials": successes,
        "by_family": families,
        "by_creator": group("creator"),
        "by_language": group("language"),
        "dimensions": {k: sum(g["dimensions"][k] for g in grades) for k in DIMENSIONS},
        "grades": grades,
    }


def timeout_kind(step):
    logs = step.get("turn_log") or []
    if any(call.get("injected") == "timeout" for call in step.get("provider_requests") or []):
        return "injected"
    if any(log.get("read_result") == "timeout" for log in logs) or any(
        "Timeout" in str(call.get("error", "")) or call.get("error") == "InferenceCancelled"
        for log in logs
        for call in log.get("model_calls") or []
    ):
        return "unexpected"
    return None


def operations(planned, rows):
    """Count brand waits once, even if several provider attempts timed out."""
    from math import ceil

    waits, queues = [], []
    counters = Counter(
        dict.fromkeys(
            (
                "injected_timeout_turns",
                "unexpected_timeout_turns",
                "over_review",
                "over_clarification",
                "missed_closes",
                "direct_briefs",
                "direct_quotes",
                "unchanged_retries",
                "request_cap_violations",
            ),
            0,
        )
    )
    for row in rows:
        case = planned.get(row.get("id"), {})
        for plan, step in zip(case.get("steps", []), row.get("steps", []), strict=False):
            target = plan.get("target", {})
            status = (step.get("deal") or {}).get("status")
            kind = timeout_kind(step)
            if kind:
                counters[kind + "_timeout_turns"] += 1
            calls = step.get("provider_requests") or []
            counters["request_cap_violations"] += len(calls) > 8
            if target.get("unchanged"):
                counters["unchanged_retries"] += sum(c.get("route") == "read" for c in calls) > 1
            if plan.get("op") not in {"start", "message", "confirm", "firm", "scope_alternative"}:
                continue
            ms = step.get("elapsed_ms")
            if isinstance(ms, (int, float)) and isfinite(ms):
                waits.append(ms)
            for log in step.get("turn_log") or []:
                if isinstance(log.get("queue_ms"), (int, float)):
                    queues.append(log["queue_ms"])
            counters["over_review"] += (
                status == "awaiting_review" and target.get("status") != "awaiting_review"
            )
            counters["over_clarification"] += (
                status == "clarifying" and target.get("status") != "clarifying"
            )
            counters["missed_closes"] += target.get("agreement") is not None and not step.get(
                "agreement"
            )
            if plan.get("op") == "start" and target.get("confirmable") and not plan.get("probe"):
                counters["direct_briefs"] += 1
                counters["direct_quotes"] += int(status == "quoted" and step.get("confirmable") is True)

    def quantile(values, p):
        return sorted(values)[ceil(len(values) * p) - 1] if values else None

    return dict(
        counters,
        brand_turns=len(waits),
        p95_ms=quantile(waits, 0.95),
        p99_ms=quantile(waits, 0.99),
        queue_p95_ms=quantile(queues, 0.95),
    )


def wilson(passed, n):
    """95% interval over scenarios, never treating repeats as independent."""
    if not n or passed > n:
        return None
    z = 1.96
    p = passed / n
    center = p + z * z / (2 * n)
    radius = z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5
    return [round((center + sign * radius) / (1 + z * z / n), 4) for sign in (-1, 1)]
