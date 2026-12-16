"""The turn log: one record per worker pass over a brand turn.

A record says what the turn read (grammar, model reader, judge), what it decided, how the
reply was written, which model calls it made and how long each took. It answers "why did the
agent say that" after the fact, and it is what the evaluations grade besides the reply.

The record is written after the turn's own transaction and never read by the negotiation, so
a failed write costs a log line, not a reply. It holds internal values (price stage, model
readings): it is stored for the operator and never returned by a brand-facing route.
"""

import logging
import os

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
        "terms": sheet.get("terms"),
    }


def turn_record(action, state, *, result, processing_ms, runtime=None, error=None) -> dict:
    """The record of one worker pass, from the graph state it ended with."""
    state = state or {}
    trace = state.get("trace") or {}
    record = {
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
            "attempt": record["attempt"],
            "queue_ms": record["queue_ms"],
            "processing_ms": record["processing_ms"],
            "runtime": runtime,
            "decision": {"status": record["decision"]["status"]} if record["decision"] else None,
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
