"""The turn log: one record per worker pass over a brand turn.

A record says what the turn read (grammar, model reader, judge), what it decided, how the
reply was written, which model calls it made and how long each took. It answers "why did the
agent say that" after the fact, and it is what the evaluations grade besides the reply.

The record is written after the turn's own transaction and never read by the negotiation, so
a failed write costs a log line, not a reply. It holds internal values (price stage, model
readings): it is stored for the operator and never returned by a brand-facing route.
"""

import asyncio
import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from time import perf_counter

import httpx

from .turn_budget import active_budget

logger = logging.getLogger(__name__)

# What a worker pass ended in.
PUBLISHED = "published"
HELD = "held"
RESOLVED = "resolved"
RETRY = "retry"
FAILED = "failed"
# Another worker took the job over before this one could write: nothing was published.
LOST_LEASE = "lost_lease"

EXPLANATION_LIMIT = 300
REPLY_LIMIT = 4000


def runtime_info(provider, model, *, reader=None, judge=None, drafter=None, prompt_hash=None):
    """Which models and modes a worker runs with, stamped on every record it writes."""
    return {
        "provider": provider,
        "model": model,
        "reader_mode": getattr(reader, "mode", "off") if reader else "off",
        "judge_mode": getattr(judge, "mode", "off") if judge else "off",
        "drafting": drafter is not None,
        "prompt_hash": prompt_hash,
        "revision": os.getenv("SOURCE_REVISION") or os.getenv("RENDER_GIT_COMMIT"),
    }


def model_call(step: str, seconds: float, *, ok: bool, error: str | None = None) -> dict:
    call = {"step": step, "ms": round(seconds * 1000, 1), "ok": ok}
    if error:
        call["error"] = error
    return call


def decision_summary(negotiation: dict | None) -> dict | None:
    """The part of a negotiation outcome that explains the reply, without the reply itself."""
    if not negotiation:
        return None
    sheet = negotiation.get("sheet") or {}
    quote = sheet.get("quote") or {}
    candidate = negotiation.get("candidate") or {}
    return {
        "status": sheet.get("status"),
        "actions": negotiation.get("actions") or [],
        "accept": bool(negotiation.get("accept")),
        "preserve_offer": bool(negotiation.get("preserve_offer")),
        "answered_topic": negotiation.get("answered_topic"),
        "total": quote.get("total"),
        "stage": sheet.get("stage"),
        "tier": sheet.get("tier"),
        "unresolved": sheet.get("unresolved") or [],
        "last_asked": sheet.get("last_asked"),
        "reply_language": sheet.get("reply_language"),
        "approval_reasons": candidate.get("reasons"),
        "term_changes": negotiation.get("term_changes", []),
        "terms": sheet.get("terms"),
    }


def public_decision(decision):
    """Audit actions without logging raw text or commercial values in production."""
    if not decision:
        return None
    summary = {"status": decision["status"]}
    if changes := decision.get("term_changes"):
        summary["term_changes"] = [
            {key: c[key] for key in ("field", "kind", "source_id", "disposition")} for c in changes
        ]
    return summary


# No provider exception text, free-form verifier feedback or brand copy in production.
DRAFT_REASONS = frozenset(
    [
        "hold",
        "direct_answer",
        "assent",
        "disabled",
        "no_body",
        "no_time",
        "original",
        "error",
        "unverified",
        "markup",
        "endorsement",
        "invalid_shape",
        "ungrounded",
        "invalid_length",
        "greeting",
        "protected_data",
        "question",
        "creator_voice",
        "commitment",
        "budget_shorthand",
        "date",
        "new_amount",
        "new_number",
        "new_format",
        "new_term",
        "unstated_stance",
        "claims_clear",
        "wrong_language",
        "negation",
        "wrong_direction",
        "repeated",
        "restatement",
        "double_thanks",
        "length",
        "language",
        "third_person",
        "forbidden",
        "missing_amount",
        "missing_date",
        "missing_question",
        "new_question",
        "new_business",
        "unsupported_action",
        "missing_condition",
        "lost_negation",
        "false_denial",
    ]
)


def draft_reason(draft):
    if not draft:
        return None
    if draft.get("source") == "body":
        return "empty_lead"
    reason = draft.get("skipped") or draft.get("rejected")
    if not reason:
        return None
    code = str(reason).partition(":")[0]
    return code if code in DRAFT_REASONS else "other"


def turn_record(action, state, *, result, processing_ms, runtime=None, error=None) -> dict:
    """The record of one worker pass, from the graph state it ended with."""
    state = state or {}
    trace = state.get("trace") or {}
    observed = observation(action, state, result)
    record = {
        **observed,
        "result": result,
        "attempt": action.get("attempts"),
        "queue_ms": float(action["queue_ms"]) if action.get("queue_ms") is not None else None,
        "processing_ms": round(processing_ms, 1),
        "runtime": runtime or {},
        "interpretation": trace.get("interpretation"),
        "grammar": trace.get("grammar"),
        "reader": trace.get("reader"),
        "judge": trace.get("judge"),
        "contract": trace.get("contract"),
        "guard": trace.get("guard"),
        "resolved_conditions": (state.get("negotiation") or {}).get("resolved_conditions", []),
        "decision": decision_summary(state.get("negotiation")),
        "template": (trace.get("template") or "")[:REPLY_LIMIT] or None,
        "draft": state.get("draft"),
        "model_calls": trace.get("model_calls") or [],
        "approval_id": state.get("approval_id"),
    }
    if runtime and runtime.get("production"):
        return {
            "result": result,
            **observed,
            "attempt": record["attempt"],
            "queue_ms": record["queue_ms"],
            "processing_ms": record["processing_ms"],
            "runtime": runtime,
            "decision": public_decision(record["decision"]),
            "model_calls": [
                {key: call[key] for key in ("step", "ms", "ok") if key in call}
                for call in record["model_calls"]
            ],
            "error": {key: error[key] for key in ("type", "status", "terminal") if key in error}
            if error
            else None,
        }
    if error is not None:
        record["error"] = error
    return record


async def write_turn(store, action, record) -> None:
    """Store the record. Logging is best effort: it must never fail or delay a turn's reply."""
    try:
        await store.record_turn(action, record)
    except Exception as failure:  # noqa: BLE001 - a lost log row must not fail the turn.
        logger.warning("Turn log for %s not written (%s)", action.get("id"), type(failure).__name__)


# A worker can run concurrent conversations. The list belongs to one worker pass,
# including provider calls in child graph tasks, and never enters a checkpoint.
_attempts: ContextVar[list[dict] | None] = ContextVar("turn_attempts", default=None)


@asynccontextmanager
async def capture_worker_attempts():
    with capture_attempts():
        yield


@contextmanager
def capture_attempts():
    rows = []
    token = _attempts.set(rows)
    try:
        yield rows
    finally:
        _attempts.reset(token)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


@contextmanager
def provider_attempt(provider, stage, system, schema, retry_reason=None):
    rows = _attempts.get()
    started = perf_counter()
    budget = active_budget.get()
    event = {
        "started_ms": round((started - budget.started) * 1000, 1) if budget else None,
        "provider": provider,
        "stage": stage,
        "first_token_ms": None,
        "last_progress_ms": None,
    }
    if rows is not None:
        previous = [r for r in rows if r["stage"] == stage]
        event.update(
            attempt=len(previous) + 1,
            schema_hash=fingerprint(schema),
            prompt_hash=fingerprint(system),
            retry_reason=retry_reason
            or (
                previous[-1].get("termination")
                if previous
                and previous[-1].get("termination")
                in {"timeout", "error", "cancelled", "length", "stalled"}
                else None
            ),
        )
        rows.append(event)
    try:
        yield event
    except BaseException as exc:
        event["termination"] = getattr(exc, "stop_reason", None) or (
            "timeout"
            if isinstance(exc, (TimeoutError, httpx.TimeoutException))
            else "cancelled"
            if isinstance(exc, asyncio.CancelledError)
            else "error"
        )
        raise
    finally:
        event.setdefault("termination", "stop")
        event["elapsed_ms"] = round((perf_counter() - started) * 1000, 1)
        budget = active_budget.get()
        if (
            budget
            and provider == "local"
            and event["termination"] == "stop"
            and not event.get("validation")
        ):
            budget.observe("local:" + stage, perf_counter() - started)
        event["remaining_ms"] = round(budget.remaining() * 1000) if budget else None


def attempt_summary(event: dict) -> dict:
    """Export only operational fields. Never serialize prompts, model output or arbitrary errors."""
    safe = {
        k: event[k]
        for k in (
            "provider",
            "stage",
            "attempt",
            "schema_hash",
            "prompt_hash",
            "elapsed_ms",
            "started_ms",
            "load_state",
            "first_byte_ms",
            "max_gap_ms",
            "first_token_ms",
            "last_progress_ms",
            "remaining_ms",
            "retry_reason",
            "termination",
            "output_tokens",
            "output_chars",
        )
        if k in event
    }
    for key in ("termination", "retry_reason"):
        if safe.get(key) is not None and (
            not isinstance(safe[key], str)
            or safe[key]
            not in {
                None,
                "stop",
                "end_turn",
                "length",
                "stalled",
                "timeout",
                "cancelled",
                "error",
                "invalid",
                "max_tokens",
                "refusal",
                "eof",
            }
        ):
            safe[key] = "unknown"
    for key in ("output_tokens", "output_chars"):
        if key in safe and type(safe[key]) is not int:
            safe[key] = None
    fields = {
        "qualification",
        "restriction",
        "terms",
        "judge",
        "verify",
        "draft",
        "category",
        "publication_date",
        "content_language",
        "deliverables",
        "package",
        "budget",
        "payment_days",
        "exclusivity_days",
        "paid_usage_days",
        "paid_usage",
        "authority_claim",
    }
    safe["validation"] = {
        key: value
        for key, value in event.get("validation", {}).items()
        if key in fields and value in {"ungrounded", "dropped", "conflict", "invalid"}
    }
    return safe


def observation(action, state, result):
    trace = state.get("trace") or {}
    reader = trace.get("reader") or {}
    error = reader.get("error") or ""
    accepted = reader.get("accepted") or {}
    read = "ok" if reader.get("called") else "not_called"
    if error:
        read = "timeout" if "Timeout" in error else "invalid" if error == "InvalidRead" else "error"
    elif accepted.get("dropped"):
        read = "partial"
    outcome = state.get("negotiation") or {}
    sheet = outcome.get("sheet") or {}
    status = sheet.get("status")
    branch = (trace.get("guard") or {}).get("action") or (
        "fixed" if outcome.get("fixed_reply") else (state.get("draft") or {}).get("source", "template")
    )
    reply = result
    if result == PUBLISHED:
        reply = "clarified" if sheet.get("scope_gap") or status == "clarifying" else status or result
    transcript = state.get("transcript") or action.get("transcript") or []
    source = next((m.get("id") for m in reversed(transcript) if m.get("role") == "brand"), None)
    attempts = [attempt_summary(row) for row in _attempts.get() or ()]
    if read == "ok" and any(
        row["validation"] and row["stage"] in {"qualification", "restriction", "terms"}
        for row in attempts
    ):
        read = "partial"
    validation = dict.fromkeys(accepted.get("dropped", []), "dropped")
    validation.update(dict.fromkeys(accepted.get("issues", {}), "invalid"))
    validation = attempt_summary({"validation": validation})["validation"]
    return {
        "action_id": str(action.get("id") or ""),
        "source_id": source,
        "read_result": read,
        "reply_result": reply,
        "reply_branch": branch,
        "draft_reason": draft_reason(state.get("draft")),
        "provider_attempts": attempts,
        "provider_request_count": len(attempts),
        "validation": validation,
    }
