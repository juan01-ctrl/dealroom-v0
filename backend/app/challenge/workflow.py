import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal
from time import monotonic, perf_counter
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
from .drafting import VERIFIED_ACTS, DraftResult, amount_digits, draft_reply, draft_request, money_values
from .grammar.categories import CategoryCode, CategoryHint, categories_in
from .grammar.common import current_message_text, first_match
from .grammar.intent import SPAM
from .grammar.language import clear_language
from .guard import check_turn, guard_mode, same_reply
from .model_retry import graph_request, model_node
from .negotiation import ScopedOffer, negotiate, scoped_guidance
from .reader import ModelReading, validate_read, wants_model_read
from .sender import greet_sender
from .term_changes import account_changes, classify_changes, repair_targets
from .turn_budget import active_budget, available, for_runtime, persist, recover
from .turn_log import (
    FAILED,
    HELD,
    LOST_LEASE,
    PUBLISHED,
    RESOLVED,
    RETRY,
    capture_worker_attempts,
    model_call,
    turn_record,
    write_turn,
)
from .turn_logging import turn_ids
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


class RestrictionUnavailable(ValueError):
    """A safety check must succeed before any commercial fallback."""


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


def reading_hint(reading) -> CategoryHint | None:
    if reading is None or not reading.category or not reading.category_quote:
        return None
    code = reading.category if reading.category in get_args(CategoryCode) else "other"
    return CategoryHint(
        category=code,
        span=reading.category_quote[:80],
        restricted=reading.category == "restricted",
    )


def fill_missing_fields(first, second, asking):
    """A recheck can supply missing facts, never a new intent, offer or acceptance."""
    additions = {}
    for field in asking:
        if getattr(first, field) is not None or field in first.issues:
            continue
        if field == "deliverables" and (first.unclear_items or second.unclear_items):
            continue
        quote = f"{field}_quote"
        if getattr(second, field) is not None and getattr(second, quote):
            additions[field] = getattr(second, field)
            additions[quote] = getattr(second, quote)
    if "category" in additions:
        additions["category_proof"] = second.category_proof
    if "deliverables" in additions:
        additions["item_evidence"] = second.item_evidence
    return first.model_copy(update=additions) if additions else None


def category_disagreement(latest: str, reading) -> dict | None:
    """The model's category code where the grammar read a different one. The grammar's code
    screens policy and stands (reader.merge_fields); this logs the model miss for the evals."""
    if reading is None or not reading.category or reading.category == "restricted":
        return None
    found = categories_in(current_message_text(latest))
    if not found or reading.category in found:
        return None
    return {"model": reading.category, "grammar": sorted(found), "quote": reading.category_quote}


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
        | {
            "format": by_label.get(
                str(item.get("format", "")).replace("_", " ").strip().casefold(), item.get("format")
            )
        }
        if isinstance(item, dict)
        else item
        for item in items
    ]
    return raw | {"package": raw["package"] | {"items": mapped}}


EVIDENCED_EARLIER = ("deliverables", "publication_date", "category", "content_language")
# Terms a read can understand and still misquote; named in the second read's hint.
REQUOTABLE_TERMS = {
    "payment_days": "the payment term (days to pay)",
    "exclusivity_days": "the exclusivity length (days)",
}


def earlier_evidence(state: State, source_text: str) -> dict:
    """The brand's earlier messages and the fields the deal still lacks (see validate_read)."""
    terms = (state.get("previous_deal") or {}).get("terms") or {}
    latest = current_message_text(source_text)
    earlier = [
        current_message_text(message["text"])
        for message in state.get("transcript") or []
        if message["role"] == "brand" and current_message_text(message["text"]) != latest
    ]
    return {
        "earlier": "\n".join(earlier),
        "category_messages": state.get("transcript") or [],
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
            "payment_days": terms.get("payment_days"),
            "exclusivity_days": terms.get("exclusivity_days"),
            "total_usd": quote.get("total"),
        }
        if (alternative := previous.get("scope_alternative")) and alternative.get("offer_terms"):
            offer["alternative"] = {
                "deliverables": alternative["offer_terms"].get("deliverables"),
                "total_usd": alternative["total"],
                "paid_usage_days": alternative["offer_terms"].get("paid_usage_days"),
                "exclusivity_days": alternative["offer_terms"].get("exclusivity_days"),
            }
    terms = previous.get("terms") or {}
    current = {
        key: terms.get(key)
        for key in (
            "deliverables",
            "paid_usage_days",
            "brand_amount",
            "publication_date",
            "payment_days",
            "exclusivity_days",
        )
        if terms.get(key) is not None
    } or None
    if previous.get("status") == "declined" and (rejected := previous.get("rejected_product")):
        current = (current or {}) | {"rejected_product": rejected.get("words")}
    issue = (previous.get("field_issues") or {}).get("deliverables") or {}
    if issue.get("reason") == "open_quantity":
        current = (current or {}) | {"pending_quantity_for": issue["text"]}
    return {
        "formats": {
            code: LABELS["en"][code][0] for code in LABELS["en"] if code in policy.get("rates", {})
        },
        "offer": offer,
        # What the brand asked for so far, so "go back to the Reel" reads against it.
        "current_terms": current,
        "transcript": [
            m | {"text": current_message_text(m["text"])} if m["role"] == "brand" else m
            for m in state.get("transcript", [])
        ],
        "hint": hint,
    }


def turn_situation(negotiation: dict | None, previous: dict | None, brand: str) -> dict:
    """What changed this turn, for the writer: our price before and now, the brand's numbers."""
    if not negotiation:
        return {}
    sheet, previous = negotiation.get("sheet") or {}, previous or {}
    quantity = (sheet.get("field_issues") or {}).get("deliverables") or {}
    quote = sheet.get("quote") or {}
    now = quote.get("total")
    included = {
        key: quote[key] for key in ("paid_usage", "exclusivity") if Decimal(quote.get(key) or "0") > 0
    }
    before = (previous.get("quote") or {}).get("total")
    named = (sheet.get("terms") or {}).get("brand_amount")
    basis = {}
    if (
        now
        and sheet.get("status") == "quoted"
        and negotiation.get("candidate") is None
        and not negotiation.get("accept")
    ):
        scope = quote.get("offer_terms") or {}
        if scope.get("exclusivity_days"):
            basis["exclusivity"] = "category"
        if (
            scope.get("paid_usage_days")
            and scope.get("usage_channel") == "direct"
            and "usage_channel" in (sheet.get("defaults") or [])
        ):
            basis["ad_account"] = "brand"
    return {
        **(
            {"answer_targets": negotiation["answer_targets"]}
            if negotiation.get("answer_targets")
            else {}
        ),
        **({"pricing_basis": basis} if basis else {}),
        **({"creator_review_pending": True} if sheet.get("status") == "awaiting_review" else {}),
        **(
            {"protected_request": negotiation["protected_request"]}
            if negotiation.get("protected_request")
            else {}
        ),
        **(
            {"confirm_offer": True}
            if negotiation.get("confirm_after_clearance")
            or (sheet.get("pending_question") or {}).get("kind") == "close_offer"
            else {}
        ),
        **(
            {"offer_question": True}
            if previous.get("quote")
            and sheet.get("status") == "quoted"
            and (negotiation.get("answered_topic") or negotiation.get("questions_only"))
            and not negotiation.get("accept")
            else {}
        ),
        **(
            {"clarify_quantity": quantity["text"]}
            if quantity.get("reason") == "open_quantity" and sheet.get("status") == "clarifying"
            else {}
        ),
        **(
            {"pricing": {"total": now, "included": included}}
            if now
            and included
            and sheet.get("status") == "quoted"
            and not negotiation.get("candidate")
            and not negotiation.get("accept")
            else {}
        ),
        "our_price_before": before if before and before != now else None,
        "our_price": now if not negotiation.get("candidate") else None,
        **(
            {"term_changes": negotiation["reply_obligations"]}
            if negotiation.get("reply_obligations")
            else {}
        ),
        "brand_amount": named if named and amount_digits(str(named)) in money_values(brand) else None,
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


def skip_opening(outcome, request):
    """Full, verified replies to material changes still run during a hold."""
    if not outcome or VERIFIED_ACTS.intersection(dict(request.situation)):
        return None
    if outcome.get("accept"):
        return "assent"
    if outcome.get("candidate") or outcome["sheet"].get("status") == "awaiting_review":
        return "hold"
    if outcome.get("questions_only") or outcome.get("answered_topic"):
        return "direct_answer"
    return None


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

    @model_node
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
            async with asyncio.timeout(available(budget)):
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
        hint = reading_hint(reading)
        interpretation = Interpretation(language=language, intent=intent, category_hint=hint)
        failed = not read_ok(returned)
        disagreement = category_disagreement(latest, reading)
        if disagreement:
            logger.info("Model category overridden by grammar: %s", disagreement)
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
                    "category_disagreement": disagreement,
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

    async def model_read(
        self, state, policy, source_text, hint=None
    ) -> tuple[ModelReading | None, float, dict]:
        """The model's reading of the latest message, checked by code, or None.

        Returns the checked reading, the seconds spent and what the model returned before the
        check (or the reason there is none), for the turn log.
        """
        remaining = TURN_MODEL_BUDGET_SECONDS - state.get("model_seconds", 0) - DRAFT_RESERVE_SECONDS
        remaining = available(remaining)
        if self.reader is None or remaining < 5:
            return None, 0.0, {"skipped": "no_reader" if self.reader is None else "no_time"}
        started = perf_counter()
        limit = getattr(self.reader, "timeout_seconds", INFERENCE_TIMEOUT_SECONDS)
        if budget := active_budget.get():
            limit = budget.read_limit(self.reader, remaining)
        if hint and not recover("read", limit=min(remaining, limit)):
            return None, 0.0, {"skipped": "recovery_budget"}
        attempts = getattr(self.reader, "attempts", 1)
        reader = self.reader
        tries = []

        began = started

        async def read():
            nonlocal began
            began = perf_counter()
            left = remaining - (began - started)
            if left < 5:
                raise TimeoutError("No time left for a model read")
            if tries and not recover("read", limit=min(limit, left)):
                raise TimeoutError("No recovery budget")
            context = reader_context(state, policy, hint)
            try:
                async with asyncio.timeout(min(limit, left)):
                    return await reader(context)
            except RestrictionUnavailable:
                raise
            except (TimeoutError, httpx.HTTPError, ValueError) as error:
                if context.get("restriction_pending"):
                    raise RestrictionUnavailable("Incomplete restriction check") from error
                status = getattr(getattr(error, "response", None), "status_code", None)
                tries.append(
                    {
                        "error": type(error).__name__,
                        "status": status,
                        "seconds": round(perf_counter() - began, 2),
                    }
                )
                logger.warning(
                    "Model read for %s unavailable (%s, status %s)",
                    state.get("action_id"),
                    type(error).__name__,
                    status,
                )
                raise

        try:
            raw = await graph_request(read, attempts=attempts, deadline=monotonic() + remaining - 5)
        except RestrictionUnavailable:
            raise
        except (TimeoutError, httpx.HTTPError, ValueError) as error:
            failed = {"error": type(error).__name__, "attempts": len(tries), "tries": tries}
            return None, perf_counter() - started, failed
        reading = self.checked_read(state, policy, source_text, raw)
        if reading is not None and (budget := active_budget.get()):
            budget.observe("read", perf_counter() - began)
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
        remaining = available(remaining, extra=5)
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
        remaining = available(remaining, extra=5)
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
        remaining = available(remaining, extra=5)
        if self.judge is None or remaining < 5 or not outcome.get("reply"):
            return None, 0.0, None
        started = perf_counter()
        try:
            async with asyncio.timeout(min(INFERENCE_TIMEOUT_SECONDS, remaining)):
                sheet = outcome.get("sheet") or {}
                raw = await self.judge(
                    {
                        "terms": sheet.get("terms"),
                        "decision": {
                            "standard_rates": {
                                code: rate[0]
                                for code, rate in ((state.get("creator") or {}).get("profile") or {})
                                .get("rates", {})
                                .items()
                            },
                            "accept": bool(outcome.get("accept")),
                            "status": sheet.get("status"),
                            "total": (sheet.get("quote") or {}).get("total"),
                            "offer_terms": (sheet.get("quote") or {}).get("offer_terms"),
                            "alternative_total": (sheet.get("scope_alternative") or {}).get("total"),
                            "confirmation_after_clearance": "brand"
                            if outcome.get("confirm_after_clearance")
                            else None,
                            "pending_approvals": [
                                c["kind"] for c in sheet.get("pending_conditions") or []
                            ],
                        },
                        "last_asked": sheet.get("last_asked") or [],
                        "field_issues": sorted(sheet.get("field_issues") or {}),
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

    @model_node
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
            hint = interpretation.category_hint
            if not (hint and hint.restricted):
                hint = reading_hint(model_reading) or hint
            return negotiate(
                source["text"],
                source["id"],
                policy,
                now,
                previous=state.get("previous_deal"),
                language=interpretation.language,
                category_hint=hint,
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
                outcome, spent, reading = await self.check_before_asking(
                    state, policy, source, outcome, decide, spent, calls, returned, reading
                )
                outcome, spent, reading = await self.requote_dropped_terms(
                    state, policy, source, outcome, decide, spent, calls, returned, reading
                )
            reader_trace |= returned | {
                "called": "skipped" not in returned,
                "accepted": read_summary(reading),
                "changed_outcome": outcome_changed(before, outcome),
            }
        outcome, spent, reading = await self.judge_turn(
            state, policy, source, outcome, decide, escalated, spent, calls, judge_trace, reading
        )
        account_changes(source, state.get("previous_deal") or {}, reading, outcome, policy)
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
        result: State = {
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
            if outcome.get("reply_obligations"):
                draft_state = state.copy()
                draft_state.update(result)
                result.update(await self.draft(draft_state))
        return result

    async def check_before_asking(
        self, state, policy, source, outcome, decide, spent, calls, returned, reading
    ):
        """Before a reply asks the brand for a fact, the model looks for it in the whole conversation.

        A reader can miss a fact on one turn ("hacemos juegos de mesa" read with no category).
        Asking the brand for what it already said is the failure a human notices first. So the
        question is checked like a draft: one more read, told which facts the reply is about to
        ask for, with the brand's earlier messages as evidence (``validate_read`` accepts their
        words for a field the deal still lacks). Only with a reader that reads every turn
        (Claude), and only when the turn has time for it.
        """
        sheet = outcome.get("sheet") or {}
        asking = [
            field
            for field in sheet.get("last_asked") or ()
            if field in EVIDENCED_EARLIER and not (sheet.get("terms") or {}).get(field)
        ]
        # A declined sheet keeps the old category, so it never surfaces as missing
        # even when the reader failed to ground a proposed replacement.
        pivot = (
            sheet.get("status") == "declined"
            and sheet.get("rejected_product")
            and not reading.category
            and (reading.act == "change" or "category" in reading.dropped)
        )
        if pivot:
            asking = ["category"]
        if not asking or getattr(self.reader, "mode", "always") != "always" or outcome.get("accept"):
            return outcome, spent, reading
        if not pivot and asking == list((state.get("previous_deal") or {}).get("last_asked") or ()):
            # Asked last turn and still open: the brand did not answer, nothing new to find.
            return outcome, spent, reading
        hint = (
            "The reply is about to ask the brand for: "
            + ", ".join(asking)
            + ". Read every brand message in the transcript, not only the latest. If the brand "
            "already gave one of these, in any words or with typos, report it, quoting the brand's "
            "own words from the message where it said it. Do not invent what it did not say."
        )
        if "category" in asking:
            hint += (
                " Look for what the sponsor does, including a self-description of its service. "
                "Use unlisted with the exact phrase when that service has no code. "
                "An agency acting for someone else does not identify the client product."
            )
        if pivot:
            hint = (
                "Check whether the latest brand message proposes a different product. "
                "Only then return its category with the exact new product phrase from that "
                "message in the original language. Do not reuse the rejected product."
            )
        second, seconds, again = await self.model_read(
            state | {"model_seconds": state.get("model_seconds", 0) + spent},
            policy,
            source["text"],
            hint,
        )
        spent += seconds
        if "skipped" in again:
            return outcome, spent, reading
        calls.append(model_call("recheck", seconds, ok=read_ok(again), error=again.get("error")))
        returned["recheck"] = {"asking": asking, "accepted": read_summary(second)}
        if second is not None and (merged := fill_missing_fields(reading, second, asking)):
            if pivot:
                proof = merged.category_proof
                if not proof or proof.source_id != source["id"]:
                    return outcome, spent, reading
            retried = decide(merged)
            if pivot:
                if retried["sheet"].get("status") != "declined" and not retried.get("accept"):
                    returned["recheck"]["replaced"] = True
                    return retried, spent, merged
                return outcome, spent, reading
            terms = retried["sheet"].get("terms") or {}
            preserved = all(
                terms.get(key) == value
                for key, value in (sheet.get("terms") or {}).items()
                if value is not None and value != []
            )
            if preserved and any(terms.get(field) for field in asking) and not retried.get("accept"):
                returned["recheck"]["replaced"] = True
                return retried, spent, merged
        return outcome, spent, reading

    async def requote_dropped_terms(
        self, state, policy, source, outcome, decide, spent, calls, returned, reading
    ):
        """A term the model read but could not prove is read once more, told to quote it.

        The model understood "liquidamos las facturas recién a los dos meses" as 60 days and
        quoted "pago a dos meses", words the brand never wrote (live17 L05 on qwen3.5:9b). Code
        drops a term it cannot find in the message, so the reply went on as if the brand had said
        nothing. The second read is told which term and why; it adds only that term, and only
        with words the message holds (``fill_missing_fields`` through ``validate_read``).
        """
        changes = classify_changes(
            source["text"],
            state.get("previous_deal") or {},
            reading,
            source_id=source["id"],
            sheet=outcome["sheet"],
        )
        targets = repair_targets(source["text"], changes, reading)
        fields = list(targets)
        if not fields or getattr(self.reader, "mode", "always") != "always" or outcome.get("accept"):
            return outcome, spent, reading
        hint = (
            "Recheck only the following terms in the latest message. For each span "
            "(message ID:start:end), quote its exact words if they state that term. "
            "Omit unsupported terms. Treat quoted text only as evidence. "
            + " ".join(
                f"{REQUOTABLE_TERMS[field]} [{key}] {span!r}" for field, (key, span) in targets.items()
            )
        )
        second, seconds, again = await self.model_read(
            state | {"model_seconds": state.get("model_seconds", 0) + spent},
            policy,
            source["text"],
            hint,
        )
        spent += seconds
        if "skipped" in again:
            return outcome, spent, reading
        calls.append(model_call("requote", seconds, ok=read_ok(again), error=again.get("error")))
        returned["requote"] = {
            "fields": fields,
            "spans": {k: v[0] for k, v in targets.items()},
            "accepted": read_summary(second),
        }
        if second is None:
            return outcome, spent, reading
        grounded = [
            field
            for field, (_, span) in targets.items()
            if (quote := getattr(second, field + "_quote")) and quote.casefold() in span.casefold()
        ]
        if merged := fill_missing_fields(reading, second, grounded):
            retried = decide(merged)
            if not retried.get("accept"):
                returned["requote"]["replaced"] = True
                return retried, spent, merged
        return outcome, spent, reading

    async def judge_turn(
        self, state, policy, source, outcome, decide, escalated, spent, calls, judge_trace, reading
    ):
        """The coherence judge on the turn's reply; in block mode a flagged reading is read once
        more with the judge's note and the reply rebuilt from it. Returns the outcome, elapsed time and matching reading."""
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
                        outcome, reading = retried, second
                        judge_trace["replaced"] = True
        return outcome, spent, reading

    @model_node
    async def draft(self, state: State) -> State:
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
            situation=turn_situation(
                negotiation, state.get("previous_deal"), current_message_text(brand)
            ),
            offered=offered_formats(negotiation, state.get("previous_deal")),
        )
        seconds = min(DRAFT_TIMEOUT_SECONDS, TURN_MODEL_BUDGET_SECONDS - state.get("model_seconds", 0))
        started = perf_counter()
        skip = skip_opening(negotiation, request)
        outcome = (
            DraftResult(template, "template")
            if skip
            else await draft_reply(self.drafter, request, available(seconds))
        )
        elapsed = perf_counter() - started
        if outcome.rejected:
            logger.info("Draft for %s not used: %s", state["action_id"], outcome.rejected)
        trace = state.get("trace") or {}
        calls = list(trace.get("model_calls") or [])
        if self.drafter is not None and not skip and outcome.rejected != "no_time":
            failed = (outcome.rejected or "").startswith("error:")
            calls.append(
                model_call(
                    "draft", elapsed, ok=not failed, error=outcome.rejected[6:] if failed else None
                )
            )
        update: State = {
            "draft": {
                "source": outcome.source,
                "rejected": outcome.rejected,
                **({"skipped": skip} if skip else {}),
            },
            "trace": trace | {"template": template, "model_calls": calls},
        }
        reply = (
            outcome.reply
            if (negotiation and negotiation.get("candidate"))
            or any(m["role"] == "agent" for m in request.transcript)
            else greet_sender(outcome.reply, brand, language)
        )
        if negotiation:
            update["negotiation"] = negotiation | {"reply": reply}
        else:
            update["reply"] = reply
        return update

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
        violations = check_turn(
            source,
            previous,
            negotiation,
            policy,
            last_reply=last_reply,
            transcript=state.get("transcript"),
        )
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
            if not check_turn(
                source,
                previous,
                fallback,
                policy,
                last_reply=last_reply,
                transcript=state.get("transcript"),
            ):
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


@capture_worker_attempts()
async def process_one(store, graph, runtime=None):
    """Run one queued brand turn. ``runtime`` is stamped on the turn's log record.

    Nothing a turn raises escapes: transient errors retry, anything else ends the turn with a
    holding reply to the brand, a failed state in the creator's inbox and a logged trace.
    """
    action = await claim_turn(store, runtime)
    if action is None:
        return False
    token = turn_ids.set((str(action["id"]), str(action.get("conversation_id", "-"))))
    try:
        return await process_claimed_turn(store, graph, action, runtime)
    finally:
        turn_ids.reset(token)


async def process_claimed_turn(store, graph, action, runtime):
    production = bool(runtime and runtime.get("production"))
    started = perf_counter()
    config = {"configurable": {"thread_id": str(action["id"])}}
    record_phase = getattr(store, "record_phase", None)

    async def announce(phase):
        if record_phase is not None:
            await record_phase(action, phase)

    state = result = failure = None
    budget_token = active_budget.set(for_runtime(runtime))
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
                    await persist(store.approvals.stage(action, saved.values))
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
            await persist(store.approvals.stage(action, state))
            result = HELD
        elif state.get("decision_id"):
            await persist(store.approvals.resolve(action, state))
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
            result = PUBLISHED if await persist(publish_turn(store, action, state)) else LOST_LEASE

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
