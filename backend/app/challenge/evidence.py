"""Validate the source occurrence of a proposed budget before it reaches pricing."""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .grammar.clauses import hypothetical_spans, inside, reported
from .grammar.money import CASH, NON_USD, NUMBER, POSTFIX_CASH, cash_value, injected_spans
from .grammar.numbers import spoken_amounts

AmountKind = Literal[
    "current_offer", "budget", "comparison", "metric", "historical", "conditional", "ambiguous"
]

_AMOUNT = re.compile(
    rf"(?:(?<![\w+−-])|(?<=USD))({NUMBER})(?:[ \t]?(k)\b)?(?:(?!\w|[.,]\d)|(?=USD\b))", re.IGNORECASE
)
_BOUNDARY = re.compile(r"[;!?\n]|(?<!\d)\.|\.(?!\d)|\b(?:but|pero|sino)\b", re.IGNORECASE)
_COMPARISON = re.compile(
    r"\b(?:quoted|charges?|cobra(?:n|ba)?|cotiz[oó]|cotizaron|pidieron)\b"
    r"[^;!?]{0,32}$",
    re.IGNORECASE,
)
_HISTORY = re.compile(
    r"\b(?:last (?:year|month|time)|previously|we paid|we said|our budget was|"
    r"el a[nñ]o pasado|la vez pasada|ya pagamos|presupuesto era)\b",
    re.IGNORECASE,
)
_METRIC = re.compile(
    r"^\s*(?:%|views?|followers?|impressions?|likes?|clicks?|subscribers?|"
    r"vistas?|seguidores?|impresiones?|clics?|suscriptores?)\b",
    re.IGNORECASE,
)
_BUDGET = re.compile(r"\b(?:budget|presupuesto|ceiling|tope|max(?:imum)?|m[aá]ximo)\b", re.IGNORECASE)
_MONEY_MARKER = re.compile(rf"(?:{CASH}|{POSTFIX_CASH})", re.IGNORECASE)


@dataclass(frozen=True)
class AmountEvidence:
    start: int
    end: int
    amount: Decimal
    currency: str | None
    unit: str
    speaker: str
    clause: str
    affirmative: bool
    kind: AmountKind


def classify_amount(message: str, start: int, end: int) -> AmountEvidence:
    match = _AMOUNT.fullmatch(message, start, end)
    if match is None:
        raise ValueError("Expected the span of one numeric occurrence")
    left = max((m.end() for m in _BOUNDARY.finditer(message, 0, start)), default=0)
    boundary = _BOUNDARY.search(message, end)
    right = boundary.start() if boundary else len(message)
    prefix, suffix = message[left:start], message[end:right]
    clause = message[left:right]
    other = reported(message, start) or bool(_COMPARISON.search(prefix))
    conditional = inside(start, hypothetical_spans(message)) or inside(start, injected_spans(message))
    currency = None
    if re.search(NON_USD, clause, re.IGNORECASE):
        currency = "other"
    elif any(m.start() + left <= start < m.end() + left for m in _MONEY_MARKER.finditer(clause)):
        currency = "USD"
    unit = "metric" if _METRIC.search(suffix) else "money"
    kind: AmountKind
    if conditional:
        kind = "conditional"
    elif unit == "metric":
        kind = "metric"
    elif _HISTORY.search(prefix):
        kind = "historical"
    elif other:
        kind = "comparison"
    elif _BUDGET.search(clause):
        kind = "budget"
    else:
        kind = "current_offer"
    return AmountEvidence(
        start,
        end,
        cash_value(match),
        currency,
        unit,
        "third_party" if other else "brand",
        clause,
        kind in {"current_offer", "budget"},
        kind,
    )


def supports_amount(message: str, value: str, quote: str) -> bool:
    """Check all occurrences so identical numbers in different clauses keep their provenance."""
    message, quote = spoken_amounts(message), spoken_amounts(quote)
    target = Decimal(value)
    quote_spans = (
        [m.span() for m in re.finditer(re.escape(quote), message, re.IGNORECASE)] if quote else []
    )
    return any(
        evidence.affirmative and evidence.currency != "other"
        for occurrence in _AMOUNT.finditer(message)
        if cash_value(occurrence) == target and any(a <= occurrence.start() < b for a, b in quote_spans)
        for evidence in [classify_amount(message, *occurrence.span())]
    )


def comparison_amount(message: str) -> Decimal | None:
    """Return a single comparison amount when the sentence calls for clarification."""
    source = spoken_amounts(message)
    values = {
        evidence.amount
        for match in _AMOUNT.finditer(source)
        if (evidence := classify_amount(source, *match.span())).kind == "comparison"
        and evidence.currency == "USD"
    }
    return next(iter(values)) if len(values) == 1 else None
