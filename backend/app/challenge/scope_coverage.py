"""Reconcile a request with its proposed terms before offering a price.

The full package quote is not evidence for each item. A coordinated description
needs its own validated span, even when a neighbouring format parsed correctly.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from .grammar.clauses import hypothetical_spans, inside, negated
from .grammar.deliverables import QUANTITY_PATTERN, detect_deliverables
from .terms import detect_rights, parse_scope_edit

if TYPE_CHECKING:
    from .reader import ModelReading


class ScopeCoverage(BaseModel):
    source_id: int
    units: dict[str, int] = Field(default_factory=dict)
    status: Literal["complete", "uncertain", "unchanged"]
    covered: list[str] = Field(default_factory=list)
    uncovered: list[str] = Field(default_factory=list)
    excluded: list[str] = Field(default_factory=list)


# Preserve offsets when enumerating list members. A comma in a budget is not a separator.
SEPARATOR = re.compile(r"(?<!\d),|,(?!\d)|[;.!?\n+&]|\b(?:and|plus|y|m[aá]s)\b", re.IGNORECASE)
ADD = re.compile(
    r"\b(?:add|include|also(?: need)?|tambi[eé]n|sumar|sumemos|agregar|agreguen|incluyan|incluir)\b",
    re.IGNORECASE,
)
EXCLUDED = re.compile(
    r"^(?:no|sin|without|not|optional|optionally|opcional|skip|remove|drop|quitar|sacar)\b"
    r"|\b(?:optional|opcional|if possible|si es posible)$",
    re.IGNORECASE,
)
CONTENT = re.compile(
    r"\b(?:spots?|segments?|segments? of|mentions?|shout[ -]?outs?|placements?|appearances?|"
    r"intros?|outros?|clips?|episodes?|interviews?|streams?|broadcasts?|insertions?|"
    r"segmentos?|menci[oó]n(?:es)?|aparici[oó]n(?:es)?|entrevistas?|transmisiones?|"
    r"episodios?|inserci[oó]n(?:es)?|saludos?|directos?)\b",
    re.IGNORECASE,
)
COUNT = re.compile(rf"(?<![\d.,$])\b(?:{QUANTITY_PATTERN})\s+[^\W\d_]", re.IGNORECASE)
RIGHTS = re.compile(
    r"\b(?:paid (?:usage|ads?|media)|ad rights|pauta|uso pago|publicidad paga)\b", re.IGNORECASE
)
WITHDRAW = re.compile(
    r"\b(?:drop|remove|skip|forget|withdraw|quitamos|saquemos|descartamos|olviden) "
    r"(?:(?:the|that|el|la|ese|esa) )?(?:extra|addition|segment|item|spot|mention|segmento|menci[oó]n)\b",
    re.IGNORECASE,
)


NON_ITEM = re.compile(
    r"\b(?:days?|d[ií]as?|weeks?|semanas?|months?|mes(?:es)?|minutes?|minutos?|hours?|horas?"
    r"|things?|questions?|cosas?|preguntas?|budget|presupuesto|fee|price|cost|rate|usd|dollars?|d[oó]lares|payment|pago|net"
    r"|rights?|usage|pauta|ads?|paid|licen[sc]e|exclusivity|exclusividad|organic|org[aá]nico"
    r"|followers|views|people|seguidores|revisions?|rounds?"
    r"|january|february|march|april|may|june|july|august|september|october|november|december)\b",
    re.IGNORECASE,
)


def parts(source: str):
    start = 0
    for sep in SEPARATOR.finditer(source):
        yield start, source[start : sep.start()].strip()
        start = sep.end()
    yield start, source[start:].strip()


def item_request(text: str) -> str | None:
    """A described content unit, excluding prose about price, dates and rights."""
    # A counted, otherwise unexplained member of an explicit list is unresolved
    # even when it contains no known format word.
    start = COUNT.search(text)
    if start and (
        not start.start()
        or re.search(
            r"\b(?:need|want|like|request|add|include|also|tambi[eé]n|queremos|necesitamos|pedimos|sumar|agregar)\s*$",
            text[: start.start()],
            re.IGNORECASE,
        )
    ):
        request = text[start.start() :]
        if not re.match(r"(?:\d{4}\b|\d+\s+[A-Z]{3,4}\b)", request) and not NON_ITEM.search(
            " ".join(request.split()[:3])
        ):
            return request
    noun = CONTENT.search(text)
    if not noun:
        return None
    start = COUNT.search(text[: noun.end()])
    if (
        start
        or ADD.search(text)
        or noun.start() == 0
        and not re.match(r"mention (?:the|our|that)\b", text, re.IGNORECASE)
    ):
        return text[start.start() if start else 0 :].strip()
    return None


def scope_descriptions(source: str) -> list[str]:
    """Expose unaccounted list members for classification without choosing their formats."""
    if not LIST_JOIN.search(source) or not CONTENT.search(source):
        return []
    hypotheses = hypothetical_spans(source)
    return [
        request
        for offset, text in parts(source)
        if CONTENT.search(text)
        and not EXCLUDED.search(text)
        and not re.search(r"\b(?:optional|opcional)\b", text, re.IGNORECASE)
        and not inside(offset + len(source[offset:]) - len(source[offset:].lstrip()), hypotheses)
        and not detect_deliverables(text, shorthand=True)[1]
        and (request := item_request(text))
        and CONTENT.search(request)
    ][:7]


def coordinated_fragments(source: str) -> list[str]:
    """Give the reader adjacent list members even if their formats are unknown."""
    members = list(parts(source))
    candidates = []
    for (start, left), (end, right) in zip(members, members[1:], strict=False):
        if JOIN.search(source[start + len(left) : end]):
            for fragment in (left, right):
                if fragment and fragment not in candidates:
                    candidates.append(fragment)
    return candidates[:7]


def describes_existing_item(text: str, span: str) -> bool:
    """A definite subject describes an item already counted, even across sentences."""
    before, _, after = text.partition(span)
    return bool(
        before.strip().casefold() in {"the", "this", "that", "el", "la", "este", "esta", "ese", "esa"}
        and re.match(
            r"\s+(?:is|will be|would be|should be|must be|es|ser[aá]|ser[ií]a|debe ser)\b",
            after,
            re.IGNORECASE,
        )
    )


def assess_scope(
    source: str, reading: ModelReading | None, sheet: dict, read_status: str
) -> ScopeCoverage:
    terms = sheet.get("terms") or {}
    quantities = {item["code"]: item["quantity"] for item in terms.get("deliverables") or []}
    result = ScopeCoverage(status="unchanged", source_id=sheet["source_id"])
    evidence = reading.item_evidence if reading and read_status == "validated" else {}
    hypotheses = hypothetical_spans(source)
    members = [(offset, text) for offset, text in parts(source) if text]
    for index, (offset, text) in enumerate(members):
        if EXCLUDED.search(text) or inside(
            offset + len(source[offset:]) - len(source[offset:].lstrip()), hypotheses
        ):
            result.excluded.append(text)
            continue
        lines, span = detect_deliverables(text)
        if lines:
            for line in lines:
                code = line["code"]
                if code in result.units and len(lines) == 1 and describes_existing_item(text, span):
                    # Skip only the repeated unit. Rights below still need independent evidence.
                    continue
                result.units[code] = result.units.get(code, 0) + line["quantity"]
                if quantities.get(code, 0) < result.units[code]:
                    result.uncovered.append(span)
                else:
                    result.covered.append(span)
        elif request := item_request(text):
            if not CONTENT.search(request) and not ADD.search(text):
                left = members[index - 1] if index else None
                right = members[index + 1] if index + 1 < len(members) else None
                if not any(
                    neighbor
                    and LIST_JOIN.search(source[min(offset, neighbor[0]) : max(offset, neighbor[0])])
                    and detect_deliverables(neighbor[1])[0]
                    for neighbor in (left, right)
                ):
                    continue
            proven = any(
                words
                and words.casefold() in text.casefold()
                and (CONTENT.search(words) or request.casefold() in words.casefold())
                and quantities.get(code, 0) >= quantity
                for code, (words, quantity) in evidence.items()
            )
            (result.covered if proven else result.uncovered).append(request)
        if RIGHTS.search(text):
            rights = {}
            detect_rights(text, rights, set())
            days = rights.get("paid_usage_days", (None,))[0]
            if days == 0:
                result.excluded.append(text)
            elif not terms.get("paid_usage_days") or (days and terms["paid_usage_days"] != days):
                result.uncovered.append(text)
    if result.uncovered:
        result.status = "uncertain"
    elif result.covered:
        result.status = "complete"
    return result


JOIN = re.compile(r"(?:[+&]|\b(?:and|plus|y|m[aá]s)\b)", re.IGNORECASE)


LIST_JOIN = re.compile(JOIN.pattern + r"|,(?!\d)|[;\n]", re.IGNORECASE)


def needs_check(source: str, existing: bool) -> bool:
    """Leave ordinary changes to the edit parser. Inspect unexplained list members."""
    if existing:
        # Standalone named changes and quantity corrections use the edit parser.
        # Check additional unrecognized members independently of that parser.
        return bool(ADD.search(source) or LIST_JOIN.search(source)) and any(
            item_request(part)
            and not detect_deliverables(part, shorthand=True)[1]
            and not parse_scope_edit(part)
            for _, part in parts(source)
        )
    if JOIN.search(source) and (CONTENT.search(source) or RIGHTS.search(source)):
        return True
    if not LIST_JOIN.search(source):
        return False
    if JOIN.search(source) and len(COUNT.findall(source)) > 1:
        return True
    # A list separated by punctuation only still needs reconciliation.
    return any(
        item_request(part) and not detect_deliverables(part, shorthand=True)[1]
        for _, part in parts(source)
        if COUNT.search(part)
    ) and bool(detect_deliverables(source)[0])


def extend_scope(previous: ScopeCoverage, latest: ScopeCoverage) -> ScopeCoverage:
    """An unresolved follow-up cannot silently replace earlier obligations."""
    for code, count in previous.units.items():
        latest.units[code] = max(count, latest.units.get(code, 0))
    for field in ("covered", "uncovered", "excluded"):
        setattr(latest, field, list(dict.fromkeys(getattr(previous, field) + getattr(latest, field))))
    return latest


def resolves_scope(
    source: str, prior: ScopeCoverage, current: ScopeCoverage, *, replacement: bool = False
) -> bool:
    """A reduction must actually qualify the package, not a side term like 'organic only'."""
    if current.uncovered or "?" in source or "¿" in source:
        return False
    if (
        len(prior.uncovered) == 1
        and (match := WITHDRAW.search(source))
        and (
            match[0].split()[-1].casefold() in {"extra", "addition", "item"}
            or match[0].split()[-1].casefold() in prior.uncovered[0].casefold().split()
        )
        and not negated(source, match.start())
        and not inside(match.start(), hypothetical_spans(source))
    ):
        return True
    if not current.units:
        return False
    for _, part in parts(source):
        lines, span = detect_deliverables(part)
        if lines and span:
            # The limiting word must qualify the named package itself.
            restriction = part.casefold().replace(span.casefold(), "ITEM", 1)
            if re.fullmatch(
                r"(?:(?:just|only|s[oó]lo|solamente) ITEM|ITEM (?:only|solamente))", restriction
            ):
                return True
            if re.search(
                r"\b(?:for|para) (?:the )?(?:(?:just|only|s[oó]lo|solamente) ITEM|ITEM (?:only|solamente))$",
                restriction,
            ):
                return False
            if (
                replacement
                and re.search(r"\b(?:just|only|s[oó]lo|solamente) ITEM$", restriction)
                and not negated(part, part.casefold().find(span.casefold()))
                and not hypothetical_spans(part)
            ):
                return True
    return all(current.units.get(code, 0) >= count for code, count in prior.units.items()) and (
        len(current.units) >= len(prior.units) + len(prior.uncovered)
    )
