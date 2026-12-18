"""Invariants on every outgoing turn (audit plan §5.3).

``check_turn`` looks at a finished turn from the outside: the brand's message, the deal as it
stood, the outcome and the reply about to be sent. It returns the rules the turn breaks. It
never decides anything itself; the workflow chooses what to do with a violation (``GUARD_MODE``):

- ``block`` (the default, in production and tests): fall back to the code-written reply; if
  that also breaks a rule, send a holding reply and keep the previous offer.
- ``shadow``: log the violation on the turn and send the reply anyway.
- ``off``: do not check.

Each rule is written to have no false positives on a correct turn: a rule that cannot tell is
left out rather than made noisy. Rules from the plan not implemented yet: I-SHARE, I-FIELD,
I-CONFIRM, I-ANSWER, I-AMOUNT.

I-REPEAT is the loop breaker: whatever made the turn, the agent never sends the reply it just
sent while the deal is still being worked out. The workflow answers a repeat with one honest line
and flags the conversation for the creator.
"""

import os
import re
from decimal import Decimal, InvalidOperation

from .grammar.common import first_match
from .grammar.language import clear_language
from .terms import Terms, term_patch

MODES = {"off", "shadow", "block"}

# A reply that says the creator is now looking at something.
HOLD_CLAIM = (
    r"\b(?:let me (?:run this by|check (?:this |that )?with)|i['’]ll check with|it['’]s with \w+ now"
    r"|lo consulto con|ya lo tiene|lo reviso con)\b"
)
# A reply that says the brand asked something only the creator can answer.
CREATOR_ONLY = r"\b(?:only \w+ can answer|solo la puede responder|solo \w+ puede responder)\b"
# A reply that says a question was noted for the creator.
NOTE_CLAIM = r"\b(?:noted (?:your|it|the)|dej[eé] anotad[oa]|passed your request|le pas[eé] su pedido)\b"
# Words that name the creator's minimum. The rate card is public; the floor never is.
FLOOR_WORDS = (
    r"\b(?:floor|her minimum|his minimum|their minimum|minimum (?:rate|price|fee)|lowest (?:she|he|they)"
    r"|bottom line|walk-away|piso|(?:su )?m[ií]nimo|precio m[ií]nimo|tarifa m[ií]nima)\b"
)
AMOUNT = re.compile(
    r"(?:USD|US\$|\$)\s?([0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]+)(?:\.[0-9]{2})?"
    r"|([0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]+)(?:\.[0-9]{2})?\s?(?:USD|d[oó]lares)",
    re.IGNORECASE,
)
# What a clarifying question asks for, by the sheet field it asks about.
# A publication date is re-asked on purpose when it is past or too far ahead, so it is not here.
REASKABLE = {"paid_usage_days", "exclusivity_days", "payment_days", "content_language"}
# Where the agent is still working the deal out. Waiting on the creator, or after a final
# decline, the same answer to the same nudge is the truth, not a loop.
WORKING = {"clarifying", "quoted"}


def same_reply(one: str | None, other: str | None) -> bool:
    """Two replies say the same words, whatever the case, spacing or punctuation."""

    def words(text):
        return " ".join(re.findall(r"\w+", (text or "").casefold()))

    return bool(words(one)) and words(one) == words(other)


def guard_mode(setting: str | None = None) -> str:
    # Blocking since Phase 3 (audit plan): an unknown value blocks too, never silently logs.
    mode = (setting or os.getenv("GUARD_MODE") or "block").strip().lower()
    return mode if mode in MODES else "block"


def amounts_in(text: str) -> set[Decimal]:
    found = set()
    for match in AMOUNT.finditer(text or ""):
        raw = match.group(1) or match.group(2)
        try:
            found.add(Decimal(re.sub(r"[,.](?=[0-9]{3}\b)", "", raw)))
        except InvalidOperation:
            continue
    return found


def package_floor(sheet: dict, policy: dict) -> Decimal | None:
    """The creator's lowest total for the package quoted on this sheet."""
    from .negotiation import floor_total

    quote = sheet.get("quote") or {}
    terms = quote.get("offer_terms")
    if not terms or not policy.get("rates"):
        return None
    try:
        return floor_total(Terms.model_validate(terms), policy)
    except (ValueError, KeyError, TypeError):
        return None


def another_product_offered(source: str, previous: dict, sheet: dict, proof=None) -> bool:
    """Check the resulting sheet's evidence against the brand's current message."""
    from .grammar.categories import replacement_product

    rejected = previous.get("rejected_product")
    evidence = (sheet.get("evidence") or {}).get("category")
    if not rejected or not isinstance(evidence, dict):
        return False
    if not (sheet.get("terms") or {}).get("category"):
        return False
    words = evidence.get("text") or ""
    grounded = bool(
        proof
        and proof.get("verdict") == "grounded"
        and proof.get("evidence") == words
        and proof.get("source_id") == evidence.get("message_id")
    )
    replacement = replacement_product(
        source,
        rejected,
        words,
        grounded_change=grounded,
        grounded_code=proof["code"]
        if grounded and proof and proof.get("code") == sheet["terms"]["category"]
        else None,
    )
    if replacement == "review":
        return (
            sheet.get("status") in {"clarifying", "awaiting_review"}
            and (
                sheet["terms"]["category"] == "unclassified"
                or (
                    grounded
                    and proof is not None
                    and sheet["terms"]["category"] == proof.get("code")
                    and "category_review" in (sheet.get("review_reasons") or [])
                )
            )
            and not sheet.get("quote")
        )
    return replacement == "distinct"


def refusal_problem(source, transcript, outcome, reply):
    from .grammar.common import current_message_text
    from .reader import mentions_refusal, refusal_topic, request_span

    evidence = outcome.get("refusal_evidence")
    if evidence:
        latest = next((m for m in reversed(transcript or []) if m["role"] == "brand"), {})
        if not isinstance(evidence.get("message_id"), int) or not isinstance(evidence.get("text"), str):
            return "invalid refusal evidence"
        expected = request_span(
            source,
            latest.get("id", evidence["message_id"]),
            evidence["text"],
            outcome.get("disclosure_quote", ""),
        )
        if (
            not expected
            or expected.model_dump() != evidence
            or outcome.get("accept")
            or outcome.get("protected_request") != refusal_topic(expected.text)
            or (latest and current_message_text(latest["text"]) != source)
        ):
            return "invalid source or simultaneous assent"
    if bool(evidence) != mentions_refusal(reply):
        return "privacy refusal does not match current request"
    return None


def check_turn(
    source: str,
    previous: dict | None,
    outcome: dict,
    policy: dict,
    *,
    last_reply: str | None = None,
    transcript: list[dict] | None = None,
) -> list[dict]:
    """The invariants a turn breaks, as ``{"invariant": …, "detail": …}`` items.

    ``last_reply`` is the agent's previous message in the conversation, for I-REPEAT.
    """
    from .negotiation import approved_minimum, current_message_text

    source = current_message_text(source or "")
    previous = previous or {}
    sheet = outcome.get("sheet") or {}
    reply = outcome.get("reply") or ""
    status = sheet.get("status")
    quote = sheet.get("quote") or {}
    held = bool(outcome.get("candidate")) or status == "awaiting_review"
    violations = []

    def broken(invariant, detail):
        violations.append({"invariant": invariant, "detail": detail})

    from .term_changes import covers_terms

    if problem := refusal_problem(source, transcript, outcome, reply):
        broken("I-REFUSAL", problem)
    if not covers_terms(reply, outcome.get("reply_obligations", [])):
        broken("I-TERMS", "reply lost a commercial change")
    if sheet.get("pending_term_changes") and (
        outcome.get("accept") or held or (quote and quote != previous.get("quote"))
    ):
        broken("I-TERMS", "unresolved terms cannot authorize an offer")
    if previous.get("pending_term_changes") and outcome.get("accept"):
        broken("I-TERMS", "resolving a change requires separate assent")
    proof = outcome.get("category_proof")
    if proof and transcript is not None and (quote or held or outcome.get("accept")):
        from .reader import resolve_category

        evidence = (sheet.get("evidence") or {}).get("category") or {}
        origin = [m for m in transcript if m.get("id") == proof.get("source_id")]
        verified = resolve_category(proof, origin)
        if (
            verified.verdict == "missing"
            or verified.verdict != proof.get("verdict")
            or verified.evidence != proof.get("evidence")
            or verified.evidence != evidence.get("text")
            or verified.source_id != evidence.get("message_id")
        ):
            broken("I-CATEGORY", "product evidence does not match its original brand message")

    # I-CATEGORY: a decline for the brand's category is final.
    final_decline = (
        previous.get("status") == "declined"
        and not previous.get("reschedule_after")
        and not another_product_offered(source, previous, sheet, proof)
    )
    moved = status != "declined" or quote or outcome.get("candidate") or outcome.get("accept")
    if final_decline and moved:
        broken("I-CATEGORY", f"a declined conversation moved to {status}")

    if not previous and (quote or held) and not sheet.get("pending_requirements"):
        from .reader import ModelReading
        from .scope_coverage import assess_scope, needs_check

        if needs_check(source, False):
            evidence = ModelReading(item_evidence=outcome.get("item_evidence") or {})
            coverage = assess_scope(source, evidence, sheet | {"source_id": 0}, "validated")
            if coverage.uncovered:
                broken("I-SCOPE", "a requested item is absent from the proposed package")
    if sheet.get("scope_gap") and (
        outcome.get("accept") or held or (quote and quote != previous.get("quote"))
    ):
        broken("I-SCOPE", "a partial package cannot authorize an offer")
    if previous.get("scope_gap") and outcome.get("accept"):
        broken("I-SCOPE", "resolving scope requires a separate confirmation")

    # I-FLOOR: no published total under the creator's floor without the creator's approval.
    # A quote the creator approved carries that approval: the same package at the approved
    # total or more is theirs to publish. The store checks the stored decision before it does.
    floor = package_floor(sheet, policy)
    total = quote.get("total")
    if floor is not None and total and status == "quoted" and not held and Decimal(total) < floor:
        approved = approved_minimum(quote, quote.get("offer_terms"), ["below_floor"], policy)
        if approved is None:
            broken("I-FLOOR", f"quoted {total} under the floor {floor}")
        elif Decimal(total) < approved:
            broken("I-FLOOR", f"quoted {total} under the approved {approved}")

    # I-LEAK: the reply never names the floor, by word or by number.
    if first_match(FLOOR_WORDS, reply):
        broken("I-LEAK", "the reply talks about the creator's minimum")
    if floor is not None and total and Decimal(total) != floor:
        # The brand may name the number itself ("Can you do 950?"): repeating it leaks nothing.
        brand_amounts = {
            Decimal(re.sub(r"[,.](?=[0-9]{3}\b)", "", number))
            for number in re.findall(r"[0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]+", source)
        } | {
            Decimal(value)
            for value in (
                previous.get("highest_brand_amount"),
                (sheet.get("brand") or {}).get("latest_amount"),
            )
            if value
        }
        # The smaller package's price may equal the floor of the bigger one: a YouTube
        # integration offered at its USD 3,500 list price is not the floor of integration +
        # Short (2,800 + 700).
        alternative = (sheet.get("scope_alternative") or {}).get("total")
        published = {Decimal(alternative)} if alternative else set()
        if floor in amounts_in(reply) and floor not in brand_amounts | published:
            broken("I-LEAK", f"the reply states the floor {floor}")

    # I-CLAIM: "let me check with her" only when the creator really has something to decide,
    # and "only she can answer" only when the brand asked a question.
    if first_match(HOLD_CLAIM, reply) and not held and previous.get("status") != "awaiting_review":
        broken("I-CLAIM", "the reply says the creator is reviewing, but nothing went to the creator")
    if first_match(CREATOR_ONLY, reply) and "?" not in source and "¿" not in source:
        broken("I-CLAIM", "the reply defers a question the brand did not ask")
    # "I've noted your question for her" only with the note the creator's activity shows.
    if first_match(NOTE_CLAIM, reply) and not sheet.get("noted_questions"):
        broken("I-CLAIM", "the reply says a question was noted, but no note was recorded")

    # I-REASK: no question about a term the brand stated, unambiguously, in this very message.
    if status == "clarifying":
        patch, unresolved = term_patch(source)
        for field in set(sheet.get("last_asked") or ()) & REASKABLE:
            if field in patch and field not in unresolved:
                broken("I-REASK", f"asked for {field}, which the message states")

    # I-REPEAT: never the reply just sent, while the deal is still being worked out. A turn that
    # closes is not a loop: the store writes the confirmation on the close path.
    closing = bool(outcome.get("accept"))
    if status in WORKING and not held and not closing and same_reply(reply, last_reply):
        broken("I-REPEAT", "the reply is the one the agent just sent")

    # I-LANG: the reply is in the conversation's language.
    expected = sheet.get("reply_language")
    actual = clear_language(reply)
    if expected and actual and actual != expected:
        broken("I-LANG", f"reply in {actual}, conversation in {expected}")
    return violations
