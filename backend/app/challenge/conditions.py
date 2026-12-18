"""Outstanding brand-side approvals are independent of creator permissions and questions."""

import re
from datetime import datetime
from decimal import Decimal
from typing import Literal

from .deal_sheet import BrandCondition
from .grammar.intent import is_short_assent
from .grammar.money import injected_spans
from .terms import Terms

PARTIES: dict[Literal["legal", "finance", "client", "compliance", "management"], str] = {
    "legal": r"\b(?:legal(?:es)?|abogados?|jur[ií]dic[oa]s?)\b",
    "finance": r"\b(?:finance|finanzas|cfo)\b",
    "client": r"\b(?:client|cliente)\b",
    "compliance": r"\b(?:compliance|cumplimiento|regulatory)\b",
    "management": r"\b(?:boss|manager|management|jef[ea]|gerencia)\b",
}
REVIEW = r"\b(?:sign(?:s|ed|ing)?[ -]?off|approv\w*|clearance|green light|reviews?|reviewing|aprob\w*|aprueb\w*|visto bueno|pendiente|pending)\b"
CLEARED = (
    r"(?:has |have |is |are |['’]s |ya |ya lo |lo )?"
    r"(?:approved|signed off|fine|cleared|gave the green light|aprob[oó]|dio el visto bueno)"
    r"(?: (?:it|this|the (?:current )?(?:offer|proposal|deal)|la (?:oferta|propuesta)))?"
    r"(?: (?:on our (?:end|side)|de nuestro lado))?"
)
DEPENDENT = r"\b(?:if|once|unless|until|subject to|pending|provided that|as long as|a condici[oó]n de que|si|cuando|hasta que|sujet[oa] a)\b"
WAITING = r"\b(?:waiting for|need|needs|required|still|pending|has yet to|will|won[’']t|esperamos|falta|pendiente)\b"
NEGATIVE = r"\b(?:not|no|never|pending|still|hasn['’]t|if|once|when|unless|until|si|cuando|falta|sin|todav[ií]a)\b"


def update_conditions(previous, message, source_id, offer_id, *, trusted=True):
    pending = {item.kind: item for item in previous}
    cleared = []
    # A restriction can qualify the preceding clearance, even after a full stop.
    # Keep it attached so the unqualified fullmatch below cannot clear the hold.
    text = re.sub(
        r"[.,;!]?\s+(?:(?:but|pero)\s+)?(?=(?:only|just for|not for|except|solo|sólo|no para)\b)",
        " ",
        message.casefold(),
    )
    for clause in re.split(
        r"(?<=[.!?])\s+|[;\n]|\b(?:but|pero)\b|,\s*(?=(?:legal|finance|finanzas|compliance) (?:is |has |approved|sigue |aprob))",
        text,
    ):
        text = clause.strip(" .,!")
        text = re.sub(r"^(?:thanks|thank you|gracias)[, ]+", "", text)
        # A trailing request for acknowledgement does not cancel a stated dependency.
        text = re.sub(r",\s*(?:ok(?:ay)?|right|vale|de acuerdo)\?$", "", text)
        if "?" in text or "¿" in text:
            continue
        if not any(re.search(pattern, text) for pattern in PARTIES.values()):
            if trusted and re.fullmatch(
                r"(?:we (?:have|got) approval|approval (?:is in|came through))", text
            ):
                if item := pending.pop("external", None):
                    cleared.append({"kind": "external", "opened": item.source_id, "resolved": source_id})
            elif (re.search(DEPENDENT, text) and re.search(REVIEW, text)) or re.search(
                r"\b(?:we need|we require|waiting for|necesitamos) (?:internal |la )?(?:approval|sign[ -]?off|aprobaci[oó]n)\b",
                text,
            ):
                pending.setdefault(
                    "external", BrandCondition(kind="external", source_id=source_id, offer_id=offer_id)
                )
            continue
        for kind, pattern in PARTIES.items():
            if not re.search(pattern, text):
                continue
            resolved = re.fullmatch(
                rf"(?:(?:our|my|the|el|mi|nuestro|el equipo)\s+)?{pattern}\s*{CLEARED}"
                rf"|(?:we have |we got ){pattern} (?:approval|sign[ -]?off)"
                rf"|(?:we )?no longer need {pattern} (?:approval|sign[ -]?off)"
                rf"|ya no necesitamos (?:la )?aprobaci[oó]n de {pattern}",
                text,
            )
            if resolved and trusted:
                if item := pending.pop(kind, None):
                    cleared.append({"kind": kind, "opened": item.source_id, "resolved": source_id})
            elif (
                re.search(DEPENDENT, text)
                or re.search(
                    rf"\b(?:waiting (?:on|for)|esperando a) (?:our |the |el equipo )?{pattern}", text
                )
                or re.search(rf"{pattern} (?:is reviewing|está revisando)\b", text)
                or (re.search(REVIEW, text) and re.search(rf"{WAITING}|{NEGATIVE}", text))
            ):
                pending.setdefault(
                    kind, BrandCondition(kind=kind, source_id=source_id, offer_id=offer_id)
                )
    return list(pending.values()), cleared


def assent_after_clearance(prior, message):
    """Split verified clearance from a separate brand assent to the same revision.

    Never infer consent from a release. A live offer, a complete resolution and a
    standalone final assent are necessary. Normal negotiation still checks edits.
    """
    if not prior.offer_id or not prior.pending_conditions or injected_spans(message):
        return None
    if any(c.offer_id != prior.offer_id for c in prior.pending_conditions):
        return None
    parts = re.split(r"(?<=[.!;])\s+", message.strip())
    if len(parts) < 2 or not is_short_assent(parts[-1]):
        return None
    remaining, cleared = update_conditions(prior.pending_conditions, message, 0, prior.offer_id)
    if remaining or len(cleared) != len(prior.pending_conditions):
        return None
    conditions = prior.pending_conditions
    for index, clause in enumerate(parts[:-1]):
        conditions, resolved = update_conditions(conditions, clause, 0, prior.offer_id)
        if not resolved:
            return None
        if not conditions:
            return " ".join(parts[index + 1 :])
    return None


def close_blocker(sheet, *, revision_id=None, now=None):
    """Check unresolved obligations on the effective sheet, including preserved-turn flags."""
    if sheet.get("pending_term_changes"):
        return "terms"
    if sheet.get("scope_gap"):
        return "scope"
    if sheet.get("paused"):
        return "paused"
    if sheet.get("pending_conditions"):
        return "approval"
    if sheet.get("pending_requirements"):
        return "requirements"
    if (sheet.get("pending_question") or {}).get("kind") in {"choose_usage", "confirm_package"}:
        return "choice"
    if revision_id is not None and sheet.get("offer_id") != str(revision_id):
        return "revision"
    if (
        now is not None
        and sheet.get("valid_until")
        and datetime.fromisoformat(sheet["valid_until"]) <= now
    ):
        return "expired"
    return None


def usage_option(sheet):
    """The paid-usage option the last reply priced in full, as a quote, or None.

    It is published: the reply named its usage and its total. A quote equal to it is not a
    revision the brand has not seen, so naming it can close it in one turn.
    """
    question = (sheet or {}).get("pending_question") or {}
    quote = (sheet or {}).get("quote") or {}
    if question.get("kind") != "choose_usage" or not question.get("amount") or not quote:
        return None
    if question.get("offer") != (sheet.get("offer_id") or f"total:{quote.get('total')}"):
        return None
    usage = {
        key: question[key]
        for key in ("usage_channel", "usage_territory", "usage_deliverables")
        if question.get(key) is not None
    }
    terms = quote["offer_terms"] | {"paid_usage_days": question.get("usage_days")} | usage
    return {"total": question["amount"], "currency": quote.get("currency", "USD"), "offer_terms": terms}


def same_offer(left, right):
    if not left or not right or not left.get("offer_terms") or not right.get("offer_terms"):
        return False

    def signature(quote):
        terms = Terms.model_validate(quote["offer_terms"]).model_dump(exclude={"brand_amount"})
        terms["deliverables"].sort(key=lambda item: item["code"])
        if terms["usage_deliverables"]:
            terms["usage_deliverables"].sort()
        return Decimal(quote["total"]), quote.get("currency", "USD"), terms

    return signature(left) == signature(right)
