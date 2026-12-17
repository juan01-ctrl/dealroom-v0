import asyncio
import logging
from datetime import UTC, datetime
from time import perf_counter
from typing import Literal, TypedDict, get_args
from uuid import NAMESPACE_URL, uuid5

import httpx
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg import OperationalError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .approval_policy import (
    DedicatedOffer,
    apply_guidance,
    creator_condition,
    creator_fingerprint,
    guidance_question,
)
from .coherence import READING_ISSUES, Verdict
from .contract import act_keys, check_reading, contract_context, grammar_acts
from .drafting import draft_reply, draft_request, money_values
from .grammar.categories import CategoryCode, CategoryHint, categories_in
from .grammar.common import current_message_text, first_match
from .grammar.intent import SPAM
from .grammar.language import clear_language
from .guard import check_turn, guard_mode, same_reply
from .negotiation import ScopedOffer, negotiate, scoped_guidance
from .reader import validate_read, wants_model_read
from .sender import greet_sender
from .turn_budget import TurnBudget, active_budget
from .turn_log import (
    FAILED,
    HELD,
    LOST_LEASE,
    PUBLISHED,
    RESOLVED,
    RETRY,
    model_call,
    turn_record,
    write_turn,
)
from .voice import LABELS, Voice

logger = logging.getLogger(__name__)
INFERENCE_TIMEOUT_SECONDS = 50
# A local model that is not in memory first has to load: about 30 s on a laptop CPU before the
# usual inference time. That turn gets a longer budget, still inside the job's 120 s lease.
COLD_LOAD_TIMEOUT_SECONDS = 100
# Reading and drafting together stay inside the worker's 120 s job lease. Drafting takes what
# reading left, up to DRAFT_TIMEOUT_SECONDS; on a cold load there is no time and the
# deterministic reply goes out.
TURN_MODEL_BUDGET_SECONDS = 105
DRAFT_TIMEOUT_SECONDS = 30
# Reading and judging stop early enough to leave drafting (or the template) its turn.
DRAFT_RESERVE_SECONDS = 10

MissingField = Literal["deliverables", "date", "category", "content_language", "paid_usage"]


class Qualification(BaseModel):
    """What the model returns: one call per brand turn that needs reading."""

    model_config = ConfigDict(extra="forbid")
    language: Literal["en", "es"]
    intent: Literal["business", "spam", "nonsense"] = "business"
    category_hint: CategoryHint | None = None


class Interpretation(Qualification):
    # Historical checkpoints and evaluation fixtures used these fields.
    missing: list[MissingField] = Field(default_factory=list, max_length=5)
    dedicated_offer: DedicatedOffer | None = None


def parser_language(state) -> str | None:
    """The reply language when code can read this turn alone, otherwise None and the model reads it.

    Follow-ups once the product category is known keep the conversation's language. A message
    that names a product the grammar knows, in clearly one language, needs nothing else from the
    model: its category reading is only used when the grammar finds none, and its spam label
    cannot filter a message that names a product. Obvious spam is filtered by the same rule
    without queuing model work. Ambiguous openings still go to the model.
    """
    previous = state.get("previous_deal") or {}
    latest = current_message_text(latest_brand_text(state))
    if not previous.get("quote") and first_match(SPAM, latest):
        return fallback_language(state)
    if (previous.get("terms") or {}).get("category"):
        return clear_language(latest) or previous.get("reply_language")
    return clear_language(latest) if categories_in(latest) else None


def latest_brand_text(state) -> str:
    return next(
        (
            message["text"]
            for message in reversed(state.get("transcript") or [])
            if message["role"] == "brand"
        ),
        "",
    )


def fallback_language(state) -> str:
    previous = state.get("previous_deal") or {}
    return (
        clear_language(latest_brand_text(state))
        or previous.get("reply_language")
        or ("es" if state.get("creator_id") == "tomas" else "en")
    )


def turn_language(state, raw: dict | None = None) -> str:
    """The language this turn is answered in, from what is known when it is asked.

    A message clearly in one language wins; then the grammar's reading of a follow-up (the
    conversation keeps its language), then the model's reading, then the conversation. Every
    step of the read uses this, so none depends on a field a later step writes: the question
    lookup once read ``state["interpretation"]`` before the read had set it, and every first
    message Claude read as asking something failed with a KeyError.
    """
    raw = raw if isinstance(raw, dict) else {}
    latest = latest_brand_text(state)
    return (
        clear_language(latest)
        or parser_language(state)
        or (raw.get("language") if raw.get("language") in {"en", "es"} else None)
        or fallback_language(state)
    )


class IncompleteReply(ValueError):
    """Claude stopped before finishing its answer (``max_tokens``) or declined it (``refusal``)."""

    def __init__(self, stop_reason: str):
        super().__init__(f"Claude reply incomplete: stop_reason={stop_reason}")
        self.stop_reason = stop_reason


def model_unavailable(error) -> bool:
    """Timeouts, lost connections and server-side errors; a rejected request still fails."""
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status >= 500 or status in {408, 429}
    return isinstance(error, (TimeoutError, httpx.TransportError))


def model_needed(state) -> bool:
    return parser_language(state) is None


class State(TypedDict, total=False):
    action_id: str
    transcript: list[dict]
    creator_id: str
    brand_name: str
    interpretation: dict
    reply: str
    creator: dict
    candidate: dict
    policy_fingerprint: str
    approval_id: str
    previous_approval_id: str
    decision_id: str
    round: int
    guidance_prompt: str | None
    previous_deal: dict | None
    reservations: list[dict]
    negotiation: dict
    guided_offer: dict
    # A message the creator asked to pass on with a guided offer that needs another approval.
    guidance_note: str | None
    closing_proof: dict | None
    scope_request: dict | None
    model_seconds: float
    # The single model read made in extract (Claude), reused by prepare: what it returned and
    # how long it took (audit plan 3.1).
    turn_read: dict
    draft: dict
    # What this turn read and why it decided as it did, for the turn log (turn_log.py).
    trace: dict


QUESTIONS = {
    "en": {
        "deliverables": "which deliverables you have in mind",
        "date": "your target dates",
        "category": "the product or category",
        "content_language": "the content language",
        "paid_usage": "whether you need paid usage",
    },
    "es": {
        "deliverables": "qué entregables tienen en mente",
        "date": "qué fechas manejan",
        "category": "qué producto o categoría quieren promocionar",
        "content_language": "en qué idioma necesitan el contenido",
        "paid_usage": "si necesitan derechos para pauta",
    },
}


def with_format_codes(raw: dict | None, rates: dict) -> dict | None:
    """The model's reading with a format it named by its label put back as the rate code.

    The reader is given ``code: label`` and asked for the code; some turns answer with the label
    ("Instagram Reel"). It is the same format, so it is mapped rather than dropped.
    """
    items = ((raw or {}).get("package") or {}).get("items")
    if not isinstance(items, list):
        return raw
    by_label = {
        label.casefold(): code
        for labels in LABELS.values()
        for code, (singular, plural, *_) in labels.items()
        if code in rates
        for label in (singular, plural)
    }
    mapped = [
        item
        | {"format": by_label.get(str(item.get("format", "")).strip().casefold(), item.get("format"))}
        if isinstance(item, dict)
        else item
        for item in items
    ]
    return raw | {"package": raw["package"] | {"items": mapped}}


def retry_wait(error: Exception) -> float | None:
    """Seconds to wait before reading again, or None when a second call cannot do better.

    A timeout, a dropped connection and a server error are worth one more try at once. A rate
    limit is worth it after the wait the provider asks for. A rejected request (400, 401, 403)
    and an answer that is not the schema would fail the same way again.
    """
    if isinstance(error, TimeoutError | httpx.TransportError):
        return 0.0
    if not isinstance(error, httpx.HTTPStatusError):
        return None
    status = error.response.status_code
    if status == 429:
        try:
            return max(0.0, float(error.response.headers.get("retry-after", 1)))
        except ValueError:
            return 1.0
    return 0.0 if status >= 500 else None


EVIDENCED_EARLIER = ("deliverables", "publication_date", "category", "content_language")


def earlier_evidence(state: State, source_text: str) -> dict:
    """The brand's earlier messages and the fields the deal still lacks (see validate_read)."""
    terms = (state.get("previous_deal") or {}).get("terms") or {}
    latest = current_message_text(source_text)
    earlier = [
        message["text"]
        for message in state.get("transcript") or []
        if message["role"] == "brand" and current_message_text(message["text"]) != latest
    ]
    return {
        "earlier": "\n".join(earlier),
        "missing": frozenset(field for field in EVIDENCED_EARLIER if not terms.get(field)),
    }


def reader_context(state: State, policy: dict, hint: str | None = None) -> dict:
    previous = state.get("previous_deal") or {}
    quote = previous.get("quote") or ((previous.get("published_price") or {}).get("quote"))
    offer = None
    if quote and quote.get("offer_terms"):
        terms = quote["offer_terms"]
        offer = {
            "deliverables": terms.get("deliverables"),
            "paid_usage_days": terms.get("paid_usage_days"),
            "total_usd": quote.get("total"),
        }
    terms = previous.get("terms") or {}
    current = {
        key: terms.get(key)
        for key in ("deliverables", "paid_usage_days", "brand_amount", "publication_date")
        if terms.get(key) is not None
    } or None
    return {
        "formats": {
            code: LABELS["en"][code][0] for code in policy.get("rates", {}) if code in LABELS["en"]
        },
        "offer": offer,
        # What the brand asked for so far, so "go back to the Reel" reads against it.
        "current_terms": current,
        "transcript": state["transcript"],
        "hint": hint,
    }


def turn_situation(negotiation: dict | None, previous: dict | None, brand: str) -> dict:
    """What changed this turn, for the writer: our price before and now, the brand's numbers."""
    if not negotiation:
        return {}
    sheet, previous = negotiation.get("sheet") or {}, previous or {}
    now = (sheet.get("quote") or {}).get("total")
    before = (previous.get("quote") or {}).get("total")
    named = (sheet.get("terms") or {}).get("brand_amount")
    return {
        "our_price_before": before if before and before != now else None,
        "our_price": now,
        "brand_amount": named if named and str(int(float(named))) in money_values(brand) else None,
        "brand_best_before": previous.get("highest_brand_amount"),
        "package_changed": bool(previous.get("terms"))
        and (sheet.get("terms") or {}).get("deliverables")
        != (previous.get("terms") or {}).get("deliverables"),
    }


def offered_formats(negotiation: dict | None, previous: dict | None) -> list[str]:
    """Every format on the deal this turn or the last: what a written reply may name."""
    codes = []
    for sheet in ((negotiation or {}).get("sheet") or {}, previous or {}):
        for terms in (sheet.get("terms") or {}, (sheet.get("quote") or {}).get("offer_terms") or {}):
            codes.extend(line["code"] for line in terms.get("deliverables") or ())
    return list(dict.fromkeys(codes))


class TurnGraph:
    """The turn workflow's nodes, with the model calls and approval hooks they share.

    ``reader`` and ``judge`` are optional model calls with a ``mode`` attribute.

    reader.mode: "always" reads every brand turn, "gated" only turns the grammar could not
    settle (reader.wants_model_read). judge.mode: "block" re-reads and rebuilds a reply the judge
    finds incoherent, "shadow" only logs the verdict.
    """

    def __init__(self, interpret, approvals=None, drafter=None, reader=None, judge=None):
        self.interpret = interpret
        self.approvals = approvals
        self.drafter = drafter
        self.reader = reader
        self.judge = judge

    async def extract(self, state: State):
        if state.get("scope_request"):
            language = (state.get("previous_deal") or {}).get("reply_language") or "en"
            return {
                "interpretation": Interpretation(language=language, missing=[]).model_dump(),
                "trace": {"interpretation": {"source": "scope_request", "language": language}},
            }
        if (
            self.reader is not None
            and getattr(self.reader, "mode", "always") == "always"
            and state.get("creator")
        ):
            return await self.read_once(state)
        if language := parser_language(state):
            return {
                "interpretation": Interpretation(language=language).model_dump(),
                "trace": {"interpretation": {"source": "grammar", "language": language}},
            }
        started = perf_counter()
        failure = None
        fallback = Interpretation(
            language=fallback_language(state), missing=["deliverables", "date", "paid_usage"]
        )
        try:
            budget = getattr(self.interpret, "max_seconds", INFERENCE_TIMEOUT_SECONDS)
            async with asyncio.timeout(budget):
                interpretation = Interpretation.model_validate(await self.interpret(state))
        except (ValidationError, IncompleteReply) as error:
            interpretation, failure = fallback, type(error).__name__
        except (TimeoutError, httpx.HTTPError) as error:
            if not model_unavailable(error):
                raise
            failure = type(error).__name__
            # A slow or busy CPU must not cost the brand their reply. Code reads the turn on its
            # own: the spam grammar still filters, and an unknown product gets a question.
            logger.warning(
                "Model reading for %s unavailable (%s); code reads this turn",
                state.get("action_id"),
                type(error).__name__,
            )
            interpretation = fallback
        # A message that is clearly in one language is answered in it, whatever the model says:
        # an English crypto pitch to Tomás once got its decline in Spanish.
        if (clear := clear_language(latest_brand_text(state))) and clear != interpretation.language:
            interpretation = interpretation.model_copy(update={"language": clear})
        seconds = perf_counter() - started
        return {
            "interpretation": interpretation.model_dump(),
            "model_seconds": seconds,
            "trace": {
                "interpretation": {
                    "source": "fallback" if failure else "model",
                    "language": interpretation.language,
                    "intent": interpretation.intent,
                    "category_hint": (
                        interpretation.category_hint.model_dump()
                        if interpretation.category_hint
                        else None
                    ),
                },
                "model_calls": [model_call("interpret", seconds, ok=failure is None, error=failure)],
            },
        }

    async def read_once(self, state: State):
        """One model read per turn: language, intent and category come from the same call
        that reads the terms, and prepare reuses it (audit plan 3.1)."""
        creator = state["creator"]
        policy = creator["profile"] | {
            "id": creator["id"],
            "reservations": state.get("reservations", []),
        }
        latest = latest_brand_text(state)
        reading, seconds, returned = await self.model_read(state, policy, latest)
        raw = returned.get("raw") if isinstance(returned.get("raw"), dict) else {}
        language = turn_language(state, raw)
        intent = (
            raw.get("intent") if raw.get("intent") in {"business", "spam", "nonsense"} else "business"
        )
        hint = None
        if reading is not None and reading.category and reading.category_quote:
            code = reading.category if reading.category in get_args(CategoryCode) else "other"
            hint = CategoryHint(
                category=code,
                span=reading.category_quote[:80],
                restricted=reading.category == "restricted",
            )
        interpretation = Interpretation(language=language, intent=intent, category_hint=hint)
        failed = not read_ok(returned)
        return {
            "interpretation": interpretation.model_dump(),
            "model_seconds": seconds,
            "turn_read": {"returned": returned, "seconds": seconds},
            "trace": {
                "interpretation": {
                    "source": "skipped" if "skipped" in returned else "fallback" if failed else "read",
                    "language": language,
                    "intent": intent,
                    "category_hint": hint.model_dump() if hint else None,
                },
                "model_calls": (
                    []
                    if "skipped" in returned
                    else [model_call("read", seconds, ok=not failed, error=returned.get("error"))]
                ),
            },
        }

    def compose(self, state: State):
        result = Interpretation.model_validate(state["interpretation"])
        questions = QUESTIONS[result.language]
        fields = list(dict.fromkeys(result.missing))[:3] or ["paid_usage"]
        details = ", ".join(questions[field] for field in fields)
        if result.language == "es":
            intro = (
                "¡Gracias por escribir!"
                if state["creator_id"] == "lucia"
                else "Gracias por el contacto."
            )
            return {"reply": f"{intro} ¿Me pueden contar {details}?"}
        intro = (
            "Hi! Thanks for reaching out." if state["creator_id"] == "lucia" else "Thanks for the brief."
        )
        return {"reply": f"{intro} Could you share {details}?"}

    async def model_read(self, state, policy, source_text, hint=None):
        """The model's reading of the latest message, checked by code, or None.

        Returns the checked reading, the seconds spent and what the model returned before the
        check (or the reason there is none), for the turn log.
        """
        remaining = TURN_MODEL_BUDGET_SECONDS - state.get("model_seconds", 0) - DRAFT_RESERVE_SECONDS
        if self.reader is None or remaining < 5:
            return None, 0.0, {"skipped": "no_reader" if self.reader is None else "no_time"}
        started = perf_counter()
        # One slow call must not cost the turn its reading: a hosted model answers in a few
        # seconds, so it gets a short timeout and a second try inside the same budget.
        limit = getattr(self.reader, "timeout_seconds", INFERENCE_TIMEOUT_SECONDS)
        attempts = getattr(self.reader, "attempts", 1)
        raw, tries = None, []

        def gave_up(error: str) -> tuple:
            failed = {"error": error, "attempts": len(tries), "tries": tries}
            return None, perf_counter() - started, failed

        for attempt in range(1, attempts + 1):
            left = remaining - (perf_counter() - started)
            if left < 5:
                return gave_up("TimeoutError")
            began = perf_counter()
            try:
                async with asyncio.timeout(min(limit, left)):
                    raw = await self.reader(reader_context(state, policy, hint))
                break
            except (TimeoutError, httpx.HTTPError, ValueError) as error:
                status = getattr(getattr(error, "response", None), "status_code", None)
                tries.append(
                    {
                        "error": type(error).__name__,
                        "status": status,
                        "seconds": round(perf_counter() - began, 2),
                    }
                )
                logger.warning(
                    "Model read for %s unavailable (%s, status %s, attempt %s of %s)",
                    state.get("action_id"),
                    type(error).__name__,
                    status,
                    attempt,
                    attempts,
                )
                wait = retry_wait(error)
                left = remaining - (perf_counter() - started)
                if attempt == attempts or wait is None or wait > left - 5:
                    return gave_up(type(error).__name__)
                if wait:
                    await asyncio.sleep(wait)
        reading = self.checked_read(state, policy, source_text, raw)
        returned = {"raw": raw} | ({"tries": tries} if tries else {})
        if reading is not None and reading.open_questions:
            reading.answers, returned["answers"] = await self.tool_answers(
                state, policy, reading.open_questions, started, turn_language(state, raw)
            )
            # Kept with the raw read: a reading rebuilt from it later (prepare) keeps them.
            returned["tool_answers"] = [list(pair) for pair in reading.answers]
        if reading is None or not raw:
            # Malformed output arrives as {}: the model answered, but nothing usable was read.
            returned["error"] = "InvalidRead"
        return reading, perf_counter() - started, returned

    async def tool_answers(self, state, policy, questions, started, language):
        """Claude's answers to the brand's questions from read-only lookups, checked by code.

        Only with Claude (``reader.answerer``) and only when the turn has time left. Any failure
        answers nothing: the questions are then noted for the creator as before.
        """
        answerer = getattr(self.reader, "answerer", None)
        remaining = (
            TURN_MODEL_BUDGET_SECONDS
            - state.get("model_seconds", 0)
            - DRAFT_RESERVE_SECONDS
            - (perf_counter() - started)
        )
        if answerer is None or remaining < 5:
            return [], None
        previous = state.get("previous_deal") or {}
        language = previous.get("reply_language") or language
        try:
            async with asyncio.timeout(min(INFERENCE_TIMEOUT_SECONDS, remaining)):
                answers = await answerer(
                    questions[:4], policy=policy, quote=previous.get("quote"), language=language
                )
        except Exception as error:  # noqa: BLE001 - an optional lookup never breaks the turn.
            logger.warning(
                "Tool answers for %s unavailable (%s)", state.get("action_id"), type(error).__name__
            )
            return [], {"error": type(error).__name__}
        return answers, {"asked": len(questions), "kept": len(answers)}

    def checked_read(self, state, policy, source_text, raw):
        reading = validate_read(
            with_format_codes(raw, policy.get("rates", {})),
            source_text,
            policy.get("rates", {}),
            today=datetime.now(UTC).date(),
            current_items=((state.get("previous_deal") or {}).get("terms") or {}).get("deliverables"),
            trusted=getattr(self.reader, "mode", "always") == "always",
            **earlier_evidence(state, source_text),
        )
        if reading is not None:
            reading.full_package = getattr(self.reader, "mode", "always") == "always"
            logger.info(
                "Model read action=%s act=%s accept=%s dropped=%s",
                state.get("action_id"),
                reading.act,
                reading.accept_target,
                reading.dropped,
            )
        return reading

    async def read_contract(self, state, policy, source):
        """The reading contract on this turn: (checked reading or None, trace or None, seconds)."""
        contract = getattr(self.reader, "contract", None)
        remaining = TURN_MODEL_BUDGET_SECONDS - state.get("model_seconds", 0) - DRAFT_RESERVE_SECONDS
        if contract is None or state.get("scope_request") or remaining < 5:
            return None, None, 0.0
        previous = state.get("previous_deal")
        started = perf_counter()
        try:
            async with asyncio.timeout(min(INFERENCE_TIMEOUT_SECONDS, remaining)):
                raw = await contract(
                    contract_context(previous, state["transcript"], policy.get("rates", {}))
                )
        except (TimeoutError, httpx.HTTPError, ValueError) as error:
            return None, {"error": type(error).__name__}, perf_counter() - started
        seconds = perf_counter() - started
        checked = check_reading(raw, source["text"], previous)
        if checked is None:
            return None, {"raw": raw, "error": "invalid"}, seconds
        acts = [act.model_dump(exclude_none=True) for act in checked.acts]
        return checked, {"raw": raw, "acts": acts, "dropped": checked.dropped}, seconds

    async def contract_shadow(self, state, policy, source, outcome):
        """Audit M2: read the turn with the reading contract and log where it disagrees with the
        reading in use. Nothing it reads changes the turn. Returns (trace or None, seconds)."""
        checked, trace, seconds = await self.read_contract(state, policy, source)
        if checked is not None:
            in_use = grammar_acts(source["text"], source["id"], state.get("previous_deal"), outcome)
            trace |= {
                "in_use": in_use,
                "disagree": sorted(map(str, act_keys(trace["acts"]) ^ act_keys(in_use))),
            }
        return trace, seconds

    async def model_verdict(self, state, outcome):
        remaining = TURN_MODEL_BUDGET_SECONDS - state.get("model_seconds", 0) - DRAFT_RESERVE_SECONDS
        if self.judge is None or remaining < 5 or not outcome.get("reply"):
            return None, 0.0, None
        started = perf_counter()
        try:
            async with asyncio.timeout(min(INFERENCE_TIMEOUT_SECONDS, remaining)):
                raw = await self.judge(
                    {
                        "terms": (outcome.get("sheet") or {}).get("terms"),
                        "transcript": state["transcript"],
                        "reply": outcome["reply"],
                    }
                )
            verdict = Verdict.model_validate(raw)
        except (TimeoutError, httpx.HTTPError, ValueError) as error:
            reason = type(error).__name__
            if isinstance(error, ValidationError):
                # Which field the verdict got wrong, so a run report shows the cause.
                reason += ": " + ", ".join(
                    f"{'.'.join(map(str, item['loc']))} {item['type']}" for item in error.errors()[:3]
                )
            logger.warning("Judge for %s unavailable (%s)", state.get("action_id"), reason)
            return None, perf_counter() - started, reason
        logger.info(
            "Judge action=%s coherent=%s issue=%s note=%s",
            state.get("action_id"),
            verdict.coherent,
            verdict.issue,
            verdict.explanation[:160],
        )
        return verdict, perf_counter() - started, None

    async def prepare(self, state: State):
        interpretation = Interpretation.model_validate(state["interpretation"])
        creator = state.get("creator")
        if not (self.approvals and creator):
            return {}
        source = next(message for message in reversed(state["transcript"]) if message["role"] == "brand")
        policy_key = creator_fingerprint(creator)
        now = datetime.now(UTC)
        policy = creator["profile"] | {"id": creator["id"], "reservations": state["reservations"]}

        deciding = getattr(self.reader, "contract_mode", "shadow") == "on"
        checked, contract_trace, contract_seconds = (
            await self.read_contract(state, policy, source) if deciding else (None, None, 0.0)
        )
        spent = contract_seconds

        def decide(model_reading=None):
            return negotiate(
                source["text"],
                source["id"],
                policy,
                now,
                previous=state.get("previous_deal"),
                language=interpretation.language,
                category_hint=interpretation.category_hint,
                scope_request=state.get("scope_request"),
                intent=interpretation.intent,
                model_reading=model_reading,
                last_reply=next(
                    (m["text"] for m in reversed(state["transcript"]) if m["role"] == "agent"),
                    None,
                ),
                contract_acts=checked.acts if checked is not None else None,
            )

        outcome = decide()
        reading = None
        escalated = wants_model_read(source["text"], outcome.get("reading") or {})
        mode = getattr(self.reader, "mode", "always")
        calls = []
        grammar_trace = {
            "status": outcome["sheet"].get("status"),
            "accept": bool(outcome.get("accept")),
            "flags": outcome.get("reading") or {},
            "wants_model_read": escalated,
        }
        reader_trace = {"mode": mode if self.reader is not None else "off", "called": False}
        judge_trace = {
            "mode": getattr(self.judge, "mode", "shadow") if self.judge is not None else "off"
        }
        judge_trace["called"] = False
        if (
            self.reader is not None
            and not state.get("scope_request")
            and mode != "off"
            and (mode == "always" or (not outcome.get("accept") and escalated))
        ):
            before = outcome
            if early := state.get("turn_read"):
                # Read once in extract; its call is already in the trace.
                returned = early["returned"]
                reading = (
                    self.checked_read(state, policy, source["text"], returned["raw"])
                    if "raw" in returned
                    else None
                )
                if reading is not None:
                    reading.answers = [tuple(pair) for pair in returned.get("tool_answers") or ()]
            else:
                reading, seconds, returned = await self.model_read(state, policy, source["text"])
                spent += seconds
                if "skipped" not in returned:
                    calls.append(
                        model_call("read", seconds, ok=read_ok(returned), error=returned.get("error"))
                    )
            if reading is not None:
                outcome = decide(reading)
            reader_trace |= returned | {
                "called": "skipped" not in returned,
                "accepted": read_summary(reading),
                "changed_outcome": outcome_changed(before, outcome),
            }
        outcome, spent = await self.judge_turn(
            state, policy, source, outcome, decide, escalated, spent, calls, judge_trace
        )
        if not deciding:
            contract_trace, contract_seconds = await self.contract_shadow(
                state | {"model_seconds": state.get("model_seconds", 0) + spent}, policy, source, outcome
            )
            spent += contract_seconds
        if contract_trace is not None:
            calls.append(
                model_call(
                    "contract",
                    contract_seconds,
                    ok="acts" in contract_trace,
                    error=contract_trace.get("error"),
                )
            )
        trace = state.get("trace") or {}
        result = {
            "negotiation": outcome,
            "policy_fingerprint": policy_key,
            "model_seconds": state.get("model_seconds", 0) + spent,
            "trace": trace
            | {
                "grammar": grammar_trace,
                "reader": reader_trace,
                "judge": judge_trace,
                "contract": contract_trace,
                "model_calls": [*(trace.get("model_calls") or []), *calls],
            },
        }
        if outcome["candidate"]:
            result |= {
                "approval_id": str(uuid5(NAMESPACE_URL, f"{state['action_id']}:offer:0")),
                "candidate": outcome["candidate"],
                "round": 0,
            }
        return result

    async def judge_turn(
        self, state, policy, source, outcome, decide, escalated, spent, calls, judge_trace
    ):
        """The coherence judge on the turn's reply; in block mode a flagged reading is read once
        more with the judge's note and the reply rebuilt from it. Returns (outcome, seconds spent)."""
        judge_mode = getattr(self.judge, "mode", "shadow")
        if (
            self.judge is not None
            and judge_mode != "off"
            and (escalated or judge_mode == "block")
            and not outcome.get("candidate")
        ):
            verdict, seconds, judge_error = await self.model_verdict(
                state | {"model_seconds": state.get("model_seconds", 0) + spent}, outcome
            )
            spent += seconds
            if verdict is not None or judge_error:
                calls.append(model_call("judge", seconds, ok=verdict is not None, error=judge_error))
                judge_trace |= {"called": True, "reread": False, "replaced": False}
            if verdict is not None:
                judge_trace |= {
                    "coherent": verdict.coherent,
                    "issue": verdict.issue,
                    "explanation": verdict.explanation,
                }
            if (
                verdict is not None
                and not verdict.coherent
                and judge_mode == "block"
                and verdict.issue in READING_ISSUES
                and (
                    not outcome.get("candidate")
                    or verdict.issue in {"unanswered_question", "ignored_change"}
                )
            ):
                # Re-read once with the judge's note; code rebuilds the reply from that reading.
                hint = f"A reviewer flagged the draft reply: {verdict.issue}. {verdict.explanation}"
                second, seconds, returned = await self.model_read(
                    state | {"model_seconds": state.get("model_seconds", 0) + spent},
                    policy,
                    source["text"],
                    hint,
                )
                spent += seconds
                if "skipped" not in returned:
                    calls.append(
                        model_call("reread", seconds, ok=read_ok(returned), error=returned.get("error"))
                    )
                    judge_trace |= {"reread": True, "reread_accepted": read_summary(second)}
                if second is not None:
                    retried = decide(second)
                    if retried.get("reply") != outcome.get("reply") or retried.get("accept"):
                        outcome = retried
                        judge_trace["replaced"] = True
        return outcome, spent

    async def draft(self, state: State):
        """The model words the reply in context; a check keeps the code-decided facts."""
        negotiation = state.get("negotiation")
        template = negotiation["reply"] if negotiation else state.get("reply")
        if not template or (negotiation and negotiation.get("fixed_reply")):
            return {}
        language = (
            negotiation["sheet"].get("reply_language")
            if negotiation
            else state["interpretation"].get("language")
        ) or "en"
        policy = ((state.get("creator") or {}).get("profile") or {}) | {"id": state["creator_id"]}
        brand = next(
            (message["text"] for message in reversed(state["transcript"]) if message["role"] == "brand"),
            "",
        )
        request = draft_request(
            template,
            policy=policy,
            language=language,
            creator_name=Voice(policy, language).name,
            brand_message=brand,
            transcript=state["transcript"],
            situation=turn_situation(negotiation, state.get("previous_deal"), brand),
            offered=offered_formats(negotiation, state.get("previous_deal")),
        )
        seconds = min(DRAFT_TIMEOUT_SECONDS, TURN_MODEL_BUDGET_SECONDS - state.get("model_seconds", 0))
        started = perf_counter()
        outcome = await draft_reply(self.drafter, request, seconds)
        elapsed = perf_counter() - started
        if outcome.rejected:
            logger.info("Draft for %s not used: %s", state["action_id"], outcome.rejected)
        trace = state.get("trace") or {}
        calls = list(trace.get("model_calls") or [])
        if self.drafter is not None and outcome.rejected != "no_time":
            failed = (outcome.rejected or "").startswith("error:")
            calls.append(
                model_call(
                    "draft", elapsed, ok=not failed, error=outcome.rejected[6:] if failed else None
                )
            )
        update = {
            "draft": {"source": outcome.source, "rejected": outcome.rejected},
            "trace": trace | {"template": template, "model_calls": calls},
        }
        reply = greet_sender(outcome.reply, brand, language)
        if negotiation:
            return update | {"negotiation": negotiation | {"reply": reply}}
        return update | {"reply": reply}

    def guard(self, state: State):
        """Check the finished turn against the invariants before anything is published."""
        negotiation = state.get("negotiation")
        mode = guard_mode()
        if mode == "off" or not negotiation:
            return {}
        source = latest_brand_text(state)
        previous = state.get("previous_deal")
        creator = state.get("creator") or {}
        policy = (creator.get("profile") or {}) | {
            "id": state.get("creator_id"),
            "reservations": state.get("reservations") or [],
        }
        last_reply = next(
            (m["text"] for m in reversed(state.get("transcript") or []) if m["role"] == "agent"),
            None,
        )
        violations = check_turn(source, previous, negotiation, policy, last_reply=last_reply)
        trace = state.get("trace") or {}
        record = {"mode": mode, "violations": violations}
        if violations:
            logger.warning("Turn %s breaks %s", state.get("action_id"), violations)
        if not violations or mode == "shadow":
            return {"trace": trace | {"guard": record}}
        # Block: first the code-written reply, then a holding reply that keeps the offer as it was.
        template = trace.get("template")
        if template and template != negotiation.get("reply"):
            fallback = negotiation | {"reply": template}
            if not check_turn(source, previous, fallback, policy, last_reply=last_reply):
                return {
                    "negotiation": fallback,
                    "trace": trace | {"guard": record | {"action": "template"}},
                }
        language = (negotiation.get("sheet") or {}).get("reply_language") or fallback_language(state)
        if any(violation["invariant"] == "I-REPEAT" for violation in violations):
            # The loop breaker: one honest line instead of the same reply, the offer as it
            # stands, and the brand's message in the creator's activity. What the looping reply
            # asked is no longer pending, so the brand's next message is read fresh.
            voice = Voice(policy, language)
            again = same_reply(last_reply, voice.going_in_circles())
            sheet = (negotiation.get("sheet") or {}) | {
                "noted_questions": [source.strip()[:300]],
                "last_asked": None,
                "pending_question": None,
            }
            circles = negotiation | {
                "reply": voice.going_in_circles(again=again),
                "sheet": sheet,
                "preserve_offer": True,
                "accept": False,
                "candidate": None,
            }
            return {"negotiation": circles, "trace": trace | {"guard": record | {"action": "circles"}}}
        holding = negotiation | {
            "reply": Voice(policy, language).hold_failure(),
            "preserve_offer": True,
            "accept": False,
            "candidate": None,
        }
        return {"negotiation": holding, "trace": trace | {"guard": record | {"action": "holding"}}}

    def prepare_close(self, state: State):
        proof = state["closing_proof"]
        return {
            "approval_id": str(uuid5(NAMESPACE_URL, f"{state['action_id']}:close")),
            "candidate": proof["candidate"],
            "policy_fingerprint": proof["policy_fingerprint"],
            "interpretation": {
                "language": (state.get("previous_deal") or {}).get("reply_language") or "en"
            },
            "round": 0,
        }

    def await_creator(self, state: State):
        # LangGraph re-enters this node on resume. The interrupt has no business side effects.
        decision_id = interrupt({"approval_id": state["approval_id"]})
        return {"decision_id": decision_id}

    async def apply_decision(self, state: State):
        if state.get("closing_proof"):
            return {}
        decision = await self.approvals.decision(state["approval_id"])
        if (
            not decision
            or str(decision["id"]) != state["decision_id"]
            or decision["action"] != "instruct"
        ):
            return {}
        raw = state["candidate"]
        if "terms" in raw:
            current = ScopedOffer.model_validate(raw)
            policy = state["creator"]["profile"] | {"reservations": state["reservations"]}
            candidate = scoped_guidance(
                current, decision["instruction"], policy, datetime.now(UTC).date()
            )
            if candidate and not candidate.reasons:
                return {"guided_offer": candidate.model_dump(mode="json")}
            if candidate is None and creator_condition(decision["instruction"]):
                # A condition and no price: it goes to the brand, not back to the creator.
                return {}
        else:
            current = DedicatedOffer.model_validate(raw)
            candidate = apply_guidance(current, decision["instruction"])
        round_number = state["round"] + 1
        package = (
            Voice(state["creator"]["profile"], "en").package(current.terms.deliverables)
            if isinstance(current, ScopedOffer)
            else "the dedicated YouTube video"
        )
        return {
            "approval_id": str(uuid5(NAMESPACE_URL, f"{state['action_id']}:offer:{round_number}")),
            "previous_approval_id": state["approval_id"],
            "candidate": (candidate or current).model_dump(mode="json"),
            "guidance_note": getattr(candidate, "note", None),
            "decision_id": "",
            "guidance_prompt": (
                f"Condition to share with the brand — {candidate.note}"
                if isinstance(candidate, ScopedOffer) and candidate.note
                else None
                if candidate is not None
                else guidance_question(decision["instruction"], package)
            ),
            "round": round_number,
        }


def build_graph(interpret, saver=None, approvals=None, drafter=None, reader=None, judge=None):
    """The turn workflow: read, prepare, compose, draft and guard a reply, or wait on the creator."""
    nodes = TurnGraph(interpret, approvals, drafter, reader, judge)
    builder = StateGraph(State)
    builder.add_node("extract", nodes.extract)
    builder.add_node("prepare", nodes.prepare)
    builder.add_node("compose", nodes.compose)
    builder.add_node("draft", nodes.draft)
    builder.add_node("guard", nodes.guard)
    builder.add_node("await_creator", nodes.await_creator)
    builder.add_node("prepare_close", nodes.prepare_close)
    builder.add_node("apply_decision", nodes.apply_decision)
    builder.add_conditional_edges(
        START,
        lambda state: "prepare_close" if state.get("closing_proof") else "extract",
        ["prepare_close", "extract"],
    )
    builder.add_edge("prepare_close", "await_creator")
    builder.add_edge("extract", "prepare")
    builder.add_conditional_edges(
        "prepare",
        lambda state: "await_creator" if state.get("approval_id") else "compose",
        ["await_creator", "compose"],
    )
    builder.add_edge("compose", "draft")
    builder.add_edge("draft", "guard")
    builder.add_edge("guard", END)
    builder.add_edge("await_creator", "apply_decision")
    builder.add_conditional_edges(
        "apply_decision",
        lambda state: END if state["decision_id"] else "await_creator",
        [END, "await_creator"],
    )
    return builder.compile(checkpointer=saver)


def read_summary(reading) -> dict | None:
    """A checked model reading as plain JSON for the turn log."""
    return reading.model_dump(mode="json", exclude_none=True) if reading is not None else None


def outcome_changed(before: dict, after: dict) -> bool:
    """Whether a model reading changed what the turn does: the reply, the status or a close."""
    return (
        before.get("reply") != after.get("reply")
        or before["sheet"].get("status") != after["sheet"].get("status")
        or bool(before.get("accept")) != bool(after.get("accept"))
    )


async def saved_state(graph, config) -> dict | None:
    """The state a failed turn got to, for the turn log. Best effort."""
    if not graph.checkpointer:
        return None
    try:
        return (await graph.aget_state(config)).values or None
    except Exception:  # noqa: BLE001 - the log of a failure must not raise a second one.
        return None


def guard_blocked(state) -> bool:
    """The guard found no reply it could send for this turn (see the ``guard`` step)."""
    return (((state or {}).get("trace") or {}).get("guard") or {}).get("action") == "holding"


def holding_reply(action) -> str | None:
    """What the brand reads when its turn cannot be answered, in the conversation's language."""
    try:
        policy = ((action.get("creator") or {}).get("profile") or {}) | {"id": action.get("creator_id")}
        language = fallback_language(
            {
                "transcript": action.get("transcript") or [],
                "previous_deal": action.get("previous_deal"),
                "creator_id": action.get("creator_id"),
            }
        )
        return Voice(policy, language).hold_failure()
    except Exception:
        logger.exception("No holding reply for %s", action.get("id"))
        return None


async def give_up(store, action, *, terminal):
    """Record a failed pass. If even that fails (the database is down), the lease runs out and
    the job is claimed again later; the worker itself keeps running."""
    try:
        await store.fail(action, terminal=terminal, holding=holding_reply(action))
    except Exception:
        logger.exception("Could not record the failure of %s", action.get("id"))


# What the brand sees while a turn runs (audit plan 4.3): each step's phase, committed as the
# step starts. The reply itself is shown only once it is verified and published with its offer.
PHASES = {
    "extract": "reading",
    "prepare": "pricing",
    "prepare_close": "pricing",
    "compose": "writing",
    "draft": "writing",
    "apply_decision": "writing",
    "guard": "checking",
}


async def publish_turn(store, action, state) -> bool:
    """Publish the turn's reply; True only once it committed under this worker's lease."""
    if state.get("negotiation"):
        return await store.publish_negotiation(action, state["negotiation"], state["policy_fingerprint"])
    return await store.publish(action, state["reply"])


def read_ok(returned: dict) -> bool:
    """The model answered and code could use the answer: not skipped, failed or invalid."""
    return "raw" in returned and "error" not in returned


async def run_graph(graph, payload, config, announce=None, **options):
    """``graph.ainvoke`` that calls ``announce(phase)`` when a step of a new phase starts.

    The result matches ``ainvoke``'s: the last values, with ``__interrupt__`` when the turn
    paused for the creator.
    """
    budget = active_budget.get()
    async with asyncio.timeout(budget.remaining() if budget else None):
        latest, interrupts, phase = None, [], None
        async for mode, chunk in graph.astream(
            payload, config, stream_mode=["tasks", "updates", "values"], **options
        ):
            if mode == "tasks" and "input" in chunk:
                step = PHASES.get(chunk["name"])
                if announce is not None and step is not None and step != phase:
                    phase = step
                    await announce(step)
            elif mode == "updates" and isinstance(chunk, dict) and "__interrupt__" in chunk:
                interrupts.extend(chunk["__interrupt__"])
            elif mode == "values":
                latest = chunk
        if interrupts:
            return {**(latest or {}), "__interrupt__": interrupts}
        return latest


def blocked_action(action):
    if action.get("attempts", 1) > 3:
        return FAILED, {"type": "AttemptsExhausted", "terminal": True}
    return None


def log_unexpected_turn_error(action, error, *, production: bool):
    if production:
        logger.error("Chat turn %s failed unexpectedly (%s)", action["id"], type(error).__name__)
    else:
        logger.exception("Chat turn %s failed unexpectedly", action["id"])


async def claim_turn(store, runtime):
    if not runtime or not runtime.get("production"):
        return await store.claim()
    if runtime.get("publication_mode") == "autonomous":
        return await store.claim(authenticated=True)
    return None


async def process_one(store, graph, runtime=None):
    """Run one queued brand turn. ``runtime`` is stamped on the turn's log record.

    Nothing a turn raises escapes: transient errors retry, anything else ends the turn with a
    holding reply to the brand, a failed state in the creator's inbox and a logged trace.
    """
    action = await claim_turn(store, runtime)
    production = bool(runtime and runtime.get("production"))
    if action is None:
        return False
    started = perf_counter()
    config = {"configurable": {"thread_id": str(action["id"])}}
    record_phase = getattr(store, "record_phase", None)

    async def announce(phase):
        if record_phase is not None:
            await record_phase(action, phase)

    state = result = failure = None
    budget_token = active_budget.set(TurnBudget() if production else None)
    try:
        if blocked := blocked_action(action):
            await give_up(store, action, terminal=True)
            result, failure = blocked
            return True
        saved = await graph.aget_state(config) if graph.checkpointer else None
        # A turn the guard blocked ended with no reply to send. Retrying it means working the
        # turn out again, not publishing that saved result a second time.
        rerun = bool(saved and saved.values and not saved.next and guard_blocked(saved.values))
        if saved and saved.values and not rerun:
            paused = next((item for task in saved.tasks for item in task.interrupts), None)
            if paused is not None:
                decision = await store.approvals.decision(paused.value["approval_id"])
                if decision is None:
                    await store.approvals.stage(action, saved.values)
                    state, result = saved.values, HELD
                    return True
                state = await run_graph(
                    graph, Command(resume=str(decision["id"])), config, announce, durability="sync"
                )
            else:
                state = (
                    await run_graph(graph, None, config, announce, durability="sync")
                    if saved.next
                    else saved.values
                )
        else:
            options = {"durability": "sync"} if graph.checkpointer else {}
            state = await run_graph(
                graph,
                {
                    "action_id": str(action["id"]),
                    "creator_id": action["creator_id"],
                    "brand_name": action["brand_name"],
                    "transcript": action["transcript"],
                    "creator": action.get("creator", {}),
                    "previous_deal": action.get("previous_deal"),
                    "reservations": action.get("reservations", []),
                    "scope_request": action.get("scope_request"),
                    "closing_proof": (
                        {
                            "candidate": action["close_proof"]["candidate"],
                            "policy_fingerprint": action["close_proof"]["policy_fingerprint"],
                        }
                        if action.get("close_proof")
                        else None
                    ),
                }
                | ({"model_seconds": 0, "turn_read": None} if rerun else {}),
                config,
                announce,
                **options,
            )
        if state.get("__interrupt__"):
            await store.approvals.stage(action, state)
            result = HELD
        elif state.get("decision_id"):
            await store.approvals.resolve(action, state)
            result = RESOLVED
        elif guard_blocked(state):
            # The guard found no reply it could send. That is a fault in the turn, not a slow
            # answer: the brand gets the holding reply and the creator sees a failed turn to
            # retry, so it is noticed the first time it happens.
            guard = state["trace"]["guard"]
            await store.fail(action, terminal=True, holding=state["negotiation"]["reply"])
            result = FAILED
            failure = {
                "type": "GuardBlocked",
                "status": None,
                "terminal": True,
                "message": "; ".join(
                    f"{item['invariant']}: {item['detail']}" for item in guard["violations"]
                )[:300],
            }
        else:
            result = PUBLISHED if await publish_turn(store, action, state) else LOST_LEASE

    except (httpx.HTTPError, TimeoutError, OperationalError, ValueError, KeyError) as error:
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
        terminal = isinstance(error, (ValueError, KeyError)) or (
            status is not None and status < 500 and status not in {408, 429}
        )
        logger.warning(
            "Chat turn %s failed error=%s status=%s terminal=%s",
            action["id"],
            type(error).__name__,
            status,
            terminal,
        )
        await give_up(store, action, terminal=terminal)
        result = FAILED if terminal or action.get("attempts", 1) >= 3 else RETRY
        failure = {
            "type": type(error).__name__,
            "status": status,
            "terminal": terminal,
            "message": str(error)[:300],
        }
    except Exception as error:  # noqa: BLE001 - quarantine unexpected turn failures.
        # Code errors (TypeError, AttributeError…) do not fix themselves on retry.
        log_unexpected_turn_error(action, error, production=production)
        await give_up(store, action, terminal=True)
        result = FAILED
        failure = {
            "type": type(error).__name__,
            "status": None,
            "terminal": True,
            "unexpected": True,
            "message": str(error)[:300],
        }
    finally:
        active_budget.reset(budget_token)
        processing_ms = (perf_counter() - started) * 1000
        logger.info(
            "Chat turn %s attempt=%s queue_ms=%s processing_ms=%.1f",
            action["id"],
            action.get("attempts"),
            action.get("queue_ms"),
            processing_ms,
        )
        if result is not None:
            if state is None and failure:
                state = await saved_state(graph, config)
            await write_turn(
                store,
                action,
                turn_record(
                    action,
                    state,
                    result=result,
                    processing_ms=processing_ms,
                    runtime=runtime,
                    error=failure,
                ),
            )
    return True
