"""What the clause around a match commits to.

A pattern match is evidence of a meaning only when its clause asserts it. These checks only veto:
a negated "final offer" is not firmness, a figure inside a hypothetical question is not an
offer, a figure the brand attributes to someone else gives way to its own, and a date the brand
will confirm later is not a publication date. None of them recognizes a meaning on its own.
"""

import re
from itertools import pairwise

# Commas, semicolons, colons, dashes and contrast words end a clause: "No, 1,000 is our final
# offer" asserts the offer after the comma.
CLAUSE_BREAK = re.compile(r"[,;:—–]|\b(?:but|pero|sino|although|aunque)\b", re.IGNORECASE)
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")

# "not our final", "isn't our final number", "no es nuestra oferta final": a negation up to
# three words before the match, in the same clause.
NEGATION_BEFORE = re.compile(
    r"(?:\b(?:not|never|no|nunca|tampoco)|n['’]t)\b(?:\s+[^\s,;:]+){0,3}\s*$", re.IGNORECASE
)

# "If we said $900 was final, would she accept?", "Si fueran 900, ¿lo aceptaría?": a figure
# imagined to ask how the creator would react. Read only in a question; "Si fueran 900 lo
# cerramos hoy" commits to the figure.
HYPOTHETICAL = re.compile(
    r"\b(?:hypothetically|hipot[eé]ticamente|supongamos|suppose (?:we|i|it)"
    r"|if (?:we|i) (?:said|offered|went with|were to (?:say|offer|go with)"
    r"|(?:could|can|did|would|might) (?:offer|do|go|pay|say|stretch))|if we (?:paid|settled)|if it (?:were|was)"
    r"|what would (?:she|he|they) say if"
    r"|si (?:pag[aá]ramos|pag[aá]semos|fueran|fuera|ofreci[eé]ramos|ofreciera|dij[eé]ramos|dijera|pusi[eé]ramos"
    r"|pudi[eé]ramos|pudiera|podemos|puedo))\b",
    re.IGNORECASE,
)

# "My boss suggested $900", "Sarah from procurement said 900", "mi jefe sugirió 900": a figure
# the brand reports from someone else. Any third party counts, by its shape rather than a list of
# job titles: a possessive or article and a noun, a third-person pronoun, or a capitalized name.
# "We" and "I" are the brand itself.
REPORTED = re.compile(
    r"(?:\b(?i:(?:my|our|the|their|his|her|your|mi|mis|nuestro|nuestra|nuestros|el|la|los|las|su|sus|tu)"
    r"\s+\w+(?:\s+\w+)?|he|she|they|ella|ellos|[eé]l)"
    r"|\b(?!(?:We|I)\b)[A-Z][a-z]+(?:\s+(?i:from|at|de|en)\s+\w+)?)"
    r"\s+(?i:suggested|said|proposed|wanted|mentioned|thought|recommended|offered|quoted"
    r"|sugiri[oó]|dijo|propuso|quer[ií]a|mencion[oó]|pens[oó]|recomend[oó]|ofreci[oó])\b[^.!?,;]{0,20}$"
)

# "Tomorrow I'll confirm whether…", "we'll let you know tomorrow if…", "mañana te confirmo":
# the brand dates its own answer, not the publication.
CONFIRM_LATER = re.compile(
    r"\b(?:i|we)(?:['’]ll| will| can| should)?\s+(?:confirm|let you know|get back to you|reply"
    r"|respond|check|decide|tell you|update you|circle back|follow up)\b"
    r"|\b(?:te|les|le) (?:confirmo|confirmamos|aviso|avisamos|respondo|respondemos|digo|decimos)\b",
    re.IGNORECASE,
)


def _clauses(source: str) -> list[tuple[int, int]]:
    breaks = [m.end() for m in SENTENCE_BREAK.finditer(source)]
    breaks += [edge for m in CLAUSE_BREAK.finditer(source) for edge in m.span()]
    cuts = sorted({0, len(source), *breaks})
    return list(pairwise(cuts))


def clause_before(source: str, start: int) -> str:
    """The text of the match's clause that comes before it."""
    head = source[:start]
    cut = max(
        [m.end() for m in SENTENCE_BREAK.finditer(head)]
        + [m.end() for m in CLAUSE_BREAK.finditer(head)],
        default=0,
    )
    return head[cut:]


def negated(source: str, start: int) -> bool:
    return bool(NEGATION_BEFORE.search(clause_before(source, start)))


def reported(source: str, start: int) -> bool:
    return bool(REPORTED.search(clause_before(source, start)))


def hypothetical_spans(source: str) -> list[tuple[int, int]]:
    """From each hypothetical marker to the end of its sentence, in questions only."""
    spans, offset = [], 0
    for sentence in SENTENCE_BREAK.split(source):
        start = source.find(sentence, offset)
        offset = start + len(sentence)
        if "?" not in sentence and "¿" not in sentence:
            continue
        marker = HYPOTHETICAL.search(sentence)
        if marker:
            spans.append((start + marker.start(), offset))
    return spans


def confirmation_spans(source: str) -> list[tuple[int, int]]:
    """Clauses in which the brand says when it will answer."""
    return [(a, b) for a, b in _clauses(source) if CONFIRM_LATER.search(source[a:b])]


def inside(position: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= position < b for a, b in spans)
