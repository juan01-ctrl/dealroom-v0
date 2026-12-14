"""Find explicit qualifiers a grammar match may have left unread."""

import re

from .money import CASH, POSTFIX_CASH

YEAR = re.compile(r"\b20[0-9]{2}\b")
MONEY = re.compile(rf"(?:{CASH})|(?:{POSTFIX_CASH})", re.IGNORECASE)
DURATION = re.compile(r"\b[0-9]{1,4}\s*[- ]?\s*(?:days?|d[ií]as|months?|mes(?:es)?)\b", re.IGNORECASE)


def unconsumed(source, consumed_spans, tokens):
    spans = [*consumed_spans, *(match.span() for match in MONEY.finditer(source))]
    return [
        token
        for token in tokens.finditer(source)
        if not any(start <= token.start() and token.end() <= end for start, end in spans)
    ]


def adjacent_gap(source, span, token):
    start, end = span
    gap = source[end : token.start()] if token.start() >= end else source[token.end() : start]
    if not re.search(r"[.!?;]", gap) and len(re.findall(r"\b\w+\b", gap)) <= 3:
        return gap
    return None


def adjacent_unconsumed_year(source, span, consumed):
    return any(
        adjacent_gap(source, span, token) is not None for token in unconsumed(source, consumed, YEAR)
    )
