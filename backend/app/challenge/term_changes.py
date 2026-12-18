"""Evidence and reply obligations for the latest brand turn."""

import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from .grammar.numbers import in_days

if TYPE_CHECKING:
    from .reader import ModelReading

PERIODS = ("payment_days", "exclusivity_days", "paid_usage_days")
LENGTH = re.compile(r"\bnet[\s-]*(\d{1,4})\b|\b(\d{1,4})[-\s]*(?:days?|d[ií]as?)\b", re.IGNORECASE)


TermValue = str | int | list[str] | list[dict] | None


class TermChange(BaseModel):
    field: str
    source_id: int
    span: str
    previous: TermValue = None
    proposed: TermValue = None
    kind: Literal["new", "changed", "repeated", "historical", "hypothetical", "withdrawn", "unresolved"]
    disposition: Literal["applied", "review", "counter", "clarify", "ignored", "declined"] = "ignored"


def repair_targets(latest, changes, reading):
    """Message offsets stay relative to the original, unnormalized brand text."""
    targets = {}
    for change in changes:
        if change.kind != "unresolved" or reading.unverified_periods[change.field].days is None:
            continue
        start = latest.find(change.span)
        if start >= 0:
            targets[change.field] = (
                f"{change.source_id}:{start}:{start + len(change.span)}",
                change.span,
            )
    return targets


def durations(text):
    return {int(a or b) for a, b in LENGTH.findall(in_days(text))}


def compatible(field, text):
    """Veto conflicting units or subjects. The reader supplies the actual meaning."""
    from .reader import ADS

    if re.search(
        ADS + r"|\b(?:delivery|deliver|entrega|publicaci[oó]n|license|licencia)\b", text, re.IGNORECASE
    ):
        return False
    if field == "payment_days":
        return not re.search(r"\bexclusiv\w*", text, re.IGNORECASE)
    return not re.search(r"\b(?:net|pay(?:ment)?|invoice\w*|pag\w*|factura\w*)\b", text, re.IGNORECASE)


def current_span(latest, field, previous, period, act):
    from .grammar.clauses import hypothetical_spans, inside
    from .grammar.common import first_match
    from .grammar.intent import CONDITIONAL
    from .reader import affirmative_evidence

    if (
        act == "change"
        and period.days is None
        and affirmative_evidence(period.quote, latest)
        and compatible(field, period.quote)
    ):
        return period.quote, "hypothetical" if first_match(CONDITIONAL, period.quote) else "unresolved"
    imagined = hypothetical_spans(latest)
    for clause in re.split(r"[,;.!?\n]|\b(?:and|y)\b", latest, flags=re.IGNORECASE):
        if (
            (
                durations(clause) - {previous}
                if act == "change"
                else period.days in durations(clause) - {previous}
            )
            and compatible(field, clause)
            and affirmative_evidence(clause.strip(), latest)
        ):
            hypothetical = first_match(CONDITIONAL, clause) or inside(
                latest.find(clause) + len(clause) - 1, imagined
            )
            return clause.strip(), "hypothetical" if hypothetical else "unresolved"
    return "", "historical"


def classify_changes(
    latest: str, prior: dict, reading: "ModelReading | None", *, source_id=0, sheet=None
) -> list[TermChange]:
    """Only proven current values can replace earlier evidence or resolve a question."""
    from .grammar.common import current_message_text

    latest = current_message_text(latest)
    before = prior.get("terms") or {}
    sheet = sheet or {}
    values = sheet.get("terms") or {}
    changes = {}
    for field, proof in (sheet.get("evidence") or {}).items():
        if proof.get("message_id") == source_id and field in values:
            changes[field] = (proof["text"], values[field])
    if reading and reading.intent not in ("spam", "nonsense"):
        for field in PERIODS:
            if getattr(reading, field, None) is not None and field not in changes:
                changes[field] = (
                    reading.paid_usage_quote
                    if field == "paid_usage_days"
                    else getattr(reading, field + "_quote"),
                    getattr(reading, field),
                )
    result = []
    for field, (span, value) in changes.items():
        old = before.get(field)
        if old == value:
            kind = "repeated"
        elif old is None:
            kind = "new"
        elif value in (None, 0, []):
            kind = "withdrawn"
        else:
            kind = "changed"
        result.append(
            TermChange(
                field=field, source_id=source_id, span=span, previous=old, proposed=value, kind=kind
            )
        )
    if reading and reading.intent not in ("spam", "nonsense"):
        for field, period in reading.unverified_periods.items():
            if field in changes:
                continue
            old = before.get(field)
            span, kind = current_span(latest, field, old, period, reading.act)
            result.append(
                TermChange(field=field, source_id=source_id, span=span, previous=old, kind=kind)
            )
    return result


def covers_terms(reply, obligations):
    subjects = {
        "payment_days": r"\b(?:net|pay\w*|pag\w*|factur\w*|invoice\w*|settle\w*|cobr\w*)\b",
        "exclusivity_days": r"\bexclusiv\w*",
        "paid_usage_days": r"\b(?:usage|whitelisting|ads?|pauta|publicidad|uso|anuncios?|organic|org[aá]nic\w*)\b",
    }
    allowed = {
        item.get(key)
        for item in obligations
        for key in ("proposed", "standard")
        if isinstance(item.get(key), int)
    }
    for item in obligations:
        if item["field"] == "publication_date":
            year, _, day = item["proposed"].split("-")
            if year not in reply or not re.search(rf"\b0?{int(day)}\b", reply):
                return False
            continue
        if item["field"] not in PERIODS:
            continue  # Semantic coverage is checked by the independent verifier.
        if not re.search(subjects[item["field"]], reply, re.IGNORECASE):
            return False
        if item["disposition"] == "clarify":
            if reply.count("?") != 1 or durations(reply) - allowed:
                return False
        else:
            for days in (item["proposed"], item.get("standard")):
                if days and not re.search(rf"\b{days}\b", in_days(reply)):
                    return False
    return True


def clarify(outcome, prior, pending, voice):
    sheet = outcome["sheet"]
    field = next(iter(pending))
    # Preserve the immutable quote only when no other verified edit needs saving.
    keep = (
        prior.get("status") == "quoted"
        and bool(prior.get("quote"))
        and sheet.get("terms") == prior.get("terms")
    )
    if keep:
        sheet = prior.copy() | {"reply_language": sheet.get("reply_language")}
    else:
        sheet = sheet.copy()
        sheet.update(quote=None, offer_id=None, valid_until=None)
        sheet.pop("review_reasons", None)
        sheet["status"] = "clarifying"
    sheet["pending_term_changes"] = pending
    sheet["last_asked"] = [field]
    outcome.pop("accept", None)
    outcome.pop("source_offer", None)
    outcome.update(
        sheet=sheet,
        candidate=None,
        preserve_offer=keep,
        reply=voice.term_question(field, bool(prior.get("pending_term_changes"))),
        reply_obligations=[{"field": field, "disposition": "clarify"}],
    )


def obligation(change, sheet, policy):
    field, value = change.field, change.proposed
    if value is None:
        return None
    if field not in PERIODS:
        if change.kind == "changed" and field in (
            "deliverables",
            "publication_date",
            "content_language",
            "usage_channel",
            "usage_territory",
            "usage_deliverables",
            "category",
            "brand_amount",
        ):
            return {"field": field, "proposed": value, "disposition": change.disposition}
        return None
    if change.kind == "new" and (
        not value
        or (
            field == "payment_days"
            and value <= policy["maximum_net_days"]
            and sheet.get("status") != "clarifying"
        )
    ):
        return None
    standard = None
    if field == "payment_days" and value > policy["maximum_net_days"]:
        standard = policy["maximum_net_days"]
        offered = (sheet.get("quote") or {}).get("offer_terms") or {}
        if offered.get(field) == standard and change.disposition == "applied":
            change.disposition = "counter"
    return {"field": field, "proposed": value, "standard": standard, "disposition": change.disposition}


def with_obligations(reply, obligations, voice, sheet):
    """Build a factual fallback from the same obligations supplied to the writer."""
    for item in obligations:
        field, value = item["field"], item["proposed"]
        if field in PERIODS:
            if not value or not covers_terms(reply, [item]):
                reply += " " + voice.term_request(field, value, item["standard"])
        elif field in ("publication_date", "deliverables", "content_language"):
            label = {
                "publication_date": voice.when,
                "deliverables": voice.package,
                "content_language": voice.content_language,
            }[field](value)
            if label.casefold() not in reply.casefold():
                if field == "deliverables":
                    reply += " " + voice.pick(
                        f"The updated request is for {label}.", f"El pedido actualizado incluye {label}."
                    )
                else:
                    reply += " " + voice.pick(
                        f"You requested publication {label}.", f"Pidieron publicar {label}."
                    )
        elif field.startswith("usage_") and sheet["terms"].get("paid_usage_days"):
            from .terms import Terms

            rights = voice.rights(Terms.model_validate(sheet["terms"]), with_fees=False, known_only=True)
            if rights not in reply:
                reply += " " + voice.pick(
                    f"Requested terms include {rights}.", f"El pedido incluye {rights}."
                )
    return reply


def account_changes(source, prior, reading, outcome, policy):
    from .voice import Voice

    sheet = outcome["sheet"]
    changes = classify_changes(source["text"], prior, reading, source_id=source["id"], sheet=sheet)
    pending = dict(prior.get("pending_term_changes") or {})
    voice = Voice(policy, sheet.get("reply_language") or "en")
    ended = sheet.get("status") in ("filtered", "declined", "withdrawn")
    obligations = []
    for change in changes:
        field = change.field
        if ended:
            change.disposition = "declined"
            continue
        if change.kind == "unresolved":
            change.disposition = "clarify"
            pending[field] = change.model_dump(mode="json")
            continue
        if change.kind in ("historical", "hypothetical"):
            continue
        if sheet["terms"].get(field) == change.proposed:
            pending.pop(field, None)
        if change.kind == "repeated":
            continue
        change.disposition = "review" if outcome.get("candidate") else "applied"
        if item := obligation(change, sheet, policy):
            obligations.append(item)
    if pending and not ended:
        clarify(outcome, prior, pending, voice)
        # Other verified edits are saved, but no review or counter was issued.
        for change in changes:
            if change.disposition in ("review", "counter"):
                change.disposition = "applied"
        for item in obligations:
            item["disposition"] = "applied"
    elif prior.get("pending_term_changes"):
        sheet.pop("pending_term_changes", None)
        if outcome.pop("accept", None):
            outcome["reply"] = voice.pick(
                "Can you confirm the offer with those terms?",
                "¿Confirman la propuesta con esas condiciones?",
            )
    if changes:
        outcome["term_changes"] = [c.model_dump(mode="json") for c in changes]
    if obligations:
        outcome["reply"] = with_obligations(outcome["reply"], obligations, voice, sheet)
        outcome.setdefault("reply_obligations", []).extend(obligations)
