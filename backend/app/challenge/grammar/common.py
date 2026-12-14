"""Shared helpers for the grammar modules: matching and negation context."""

import re

NEGATION_BEFORE = r"\b(?:not|no|non|never|without|nor|ni|sin|nada de|no es|no somos|no vendemos|isn['’]t|aren['’]t)\s+(?:\w+\s+){0,2}$"
NEGATION_AFTER = r"^[- ]?(?:free|libre)\b"


def first_match(pattern, text):
    return re.search(pattern, text, re.IGNORECASE)


def assign_match(patch, field, pattern, text, value):
    match = first_match(pattern, text)
    if match:
        patch[field] = (value(match) if callable(value) else value, match.group(0))


_TRAILING_QUOTE = re.compile(r"(?m)^[ \t]*>[^\r\n]*(?:\r?\n[ \t]*(?:>[^\r\n]*)?)*\s*\Z")


def current_message_text(source: str) -> str:
    """Keep the live message verbatim and exclude a trailing quoted email thread."""
    quote = _TRAILING_QUOTE.search(source)
    return source[: quote.start()].rstrip() if quote else source
