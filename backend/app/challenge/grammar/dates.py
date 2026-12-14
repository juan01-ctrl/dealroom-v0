"""Publication dates in brand messages: ISO and written absolute dates, and the supported range."""

import re
from calendar import month_name, monthrange
from datetime import date, timedelta

from .clauses import confirmation_spans
from .coverage import adjacent_gap, adjacent_unconsumed_year, unconsumed

MAX_PUBLICATION_LEAD_DAYS = 730


def publication_date_supported(publication: date, today: date) -> bool:
    return 0 <= (publication - today).days <= MAX_PUBLICATION_LEAD_DAYS and publication < date.max


def date_evidence(source, today: date | None = None, *, day_first: bool = False):
    """The one publication date a message states, and whether it stated an invalid or second one.

    With today's date, a day and month without a year ("move it to Feb 11", "al 20 de
    febrero") is the next such day from today. Without it, such a date is not read.

    ``day_first``: the message is in Spanish, where "9/2" and "9/2/2027" are always 9 February.
    """
    dates = {}
    months = {name.lower(): number for number, name in enumerate(month_name) if name}
    months |= dict(
        zip(
            (
                "enero",
                "febrero",
                "marzo",
                "abril",
                "mayo",
                "junio",
                "julio",
                "agosto",
                "septiembre",
                "octubre",
                "noviembre",
                "diciembre",
            ),
            range(1, 13),
            strict=True,
        )
    )
    abbreviations = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
        "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
        "ene": 1, "abr": 4, "ago": 8, "dic": 12,
    }  # fmt: skip
    months |= {name: number for name, number in abbreviations.items() if name not in months}
    labels = "|".join(sorted(months, key=len, reverse=True))
    month = rf"(?P<month>{labels})\.?"
    day = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
    patterns = [
        (r"\b(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\b", False),
        # "Feb 20, 2027", "February 20th 2027"
        (rf"\b{month}\s+{day},?\s+(?:(?:of|in)\s+)?(?P<year>\d{{4}})\b", True),
        # "20 Feb 2027", "20th of February, 2027"
        (rf"\b{day}(?:\s+of)?\s+{month},?\s+(?:(?:of|in)\s+)?(?P<year>\d{{4}})\b", True),
        (rf"\b(?P<day>\d{{1,2}}) de (?P<month>{labels}) (?:de |del )?(?P<year>\d{{4}})\b", True),
    ]
    spans = []
    for pattern, named in patterns:
        for match in re.finditer(pattern, source, re.IGNORECASE):
            month = months[match["month"].lower()] if named else int(match["month"])
            try:
                value = date(int(match["year"]), month, int(match["day"]))
            except ValueError:
                return None, True
            dates[value] = match.group(0)
            spans.append(match.span())
    if today is not None:
        # "May" is also a verb, so a yearless May date must be capitalised.
        yearless_month = rf"(?P<month>{labels})\.?(?![a-z])"
        yearless = (
            rf"\b{yearless_month}\s+{day}\b(?!\s*[,/.-]?\s*\d)(?!\s*(?:days?|d[ií]as|%)\b)",
            rf"\b{day}(?:\s+of)?\s+{yearless_month}\b(?!,?\s+(?:de\s+|del\s+)?\d{{4}})",
            rf"\b(?P<day>\d{{1,2}}) de (?P<month>{labels})\b(?!\s+(?:de\s+|del\s+)?\d{{4}})",
        )
        for pattern in yearless:
            for match in re.finditer(pattern, source, re.IGNORECASE):
                if any(start <= match.start() < end for start, end in spans):
                    continue
                if match["month"].lower() == "may" and match["month"] != "May":
                    continue
                if adjacent_unconsumed_year(source, match.span(), spans):
                    return None, True
                month = months[match["month"].lower()]
                try:
                    value = date(today.year, month, int(match["day"]))
                    if value < today:
                        value = date(today.year + 1, month, int(match["day"]))
                except ValueError:
                    return None, True
                dates[value] = match.group(0)
                spans.append(match.span())
    if today is not None and not dates and day_first:
        # "para el 9/2": a yearless numeric date needs the article before it ("24/7" is no date).
        yearless = r"\b(?:el|al|del|para el)\s+(?P<day>[0-9]{1,2})/(?P<month>[0-9]{1,2})\b(?![/\d])"
        for match in re.finditer(yearless, source, re.IGNORECASE):
            try:
                value = date(today.year, int(match["month"]), int(match["day"]))
                if value < today:
                    value = date(today.year + 1, int(match["month"]), int(match["day"]))
            except ValueError:
                return None, True
            dates[value] = match.group(0)
    if today is not None and not dates:
        numeric = [
            r"\b(?P<day>[0-9]{1,2})/(?P<month>[0-9]{1,2})/(?P<year>[0-9]{4})\b",
            r"\b(?P<month>[0-9]{1,2})/(?P<day>[0-9]{1,2})/(?P<year>[0-9]{4})\b",
        ]
        for pattern in numeric[:1] if day_first else numeric:
            # "20/03/2027" or "03/20/2027" can only be read one way; "03/04/2027" is asked.
            for match in re.finditer(pattern, source):
                try:
                    value = date(int(match["year"]), int(match["month"]), int(match["day"]))
                except ValueError:
                    continue
                dates[value] = match.group(0)
        if len(dates) > 1:
            return None, True
    if today is not None and not dates:
        relative = relative_date(source, today)
        if relative:
            dates[relative[0]] = relative[1]
    # An otherwise complete date can still be followed by an unread alternative month.
    named_months = re.compile(rf"\b(?:{labels})\b", re.IGNORECASE)
    for token in unconsumed(source, spans, named_months) if spans else ():
        if any(
            gap is not None and re.fullmatch(r"[\s,]*(?:or|o|to|a|[-–—/])[\s,]*", gap, re.IGNORECASE)
            for gap in (adjacent_gap(source, span, token) for span in spans)
        ):
            return None, True
    return (next(iter(dates.items())) if len(dates) == 1 else None), len(dates) > 1


WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "lunes": 0, "martes": 1, "miercoles": 2, "miércoles": 2, "jueves": 3, "viernes": 4,
    "sabado": 5, "sábado": 5, "domingo": 6,
}  # fmt: skip
NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
}  # fmt: skip


# A relative date is the posting date only when its sentence says so ("post it next Friday",
# "1 Reel in 3 weeks") or the sentence is nothing but the date, as an answer is ("Next Friday.",
# "Tomorrow works"). "Our meeting is tomorrow" and "I'll email you tomorrow" date something else.
ABOUT_POSTING = re.compile(
    r"\b(?:post(?:s|ed|ing)?|publish\w*|publication|go(?:es|ing)? live|live|launch\w*|air(?:s|ing)?"
    r"|drop(?:s|ping)?|deliver\w*|content|reels?|tiktoks?|stor(?:y|ies)|videos?|carousels?|shorts?"
    r"|campaign|date|deadline|(?:move|push|shift|reschedule)\s+(?:it|that|this)"
    r"|publi\w*|salga\w*|salir|lanz\w+|entreg\w+|contenido|campa[ñn]a|fecha|historias?|sub(?:ir|an?))\b",
    re.IGNORECASE,
)
DATE_ONLY_FILLER = re.compile(
    r"(?:[\s,.!?¡¿:;-]|\b(?:how about|what about|(?:can|could) we do|let['’]?s (?:do|say|go with)|maybe"
    r"|ok(?:ay)?|sure|yes|yeah|s[ií]|then|it|that|works?(?: for (?:us|me))?|is fine|sounds good"
    r"|would work|please|thanks|por favor|gracias|para|el|on|by|for|instead|funciona|est[aá] bien"
    r"|dale|mejor|que sea|puede ser|good|great|perfect|perfecto|genial)\b)*",
    re.IGNORECASE,
)


def _sentence(text: str, start: int, end: int) -> tuple[int, int]:
    head = max(text.rfind(mark, 0, start) for mark in ".!?\n")
    tails = [i for i in (text.find(mark, end) for mark in ".!?\n") if i != -1]
    return head + 1, min(tails, default=len(text))


def about_posting(text: str, start: int, end: int) -> bool:
    """The date at text[start:end] is the posting date (see ABOUT_POSTING)."""
    a, b = _sentence(text, start, end)
    sentence = text[a:b]
    if ABOUT_POSTING.search(sentence):
        return True
    rest = text[a:start] + " " + text[end:b]
    return DATE_ONLY_FILLER.fullmatch(rest) is not None


def relative_date(source: str, today: date) -> tuple[date, str] | None:
    """ "next friday", "the 18th", "in 3 weeks", "end of Q2", "el viernes que viene".

    Read only when the message states no absolute date. The quote repeats the date in full,
    so the brand sees exactly what was understood.
    """
    text = source.casefold()
    # "Tomorrow I'll confirm whether we can publish": the brand dates its answer, not the post.
    for a, b in confirmation_spans(text):
        text = text[:a] + " " * (b - a) + text[b:]
    weekdays = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
    found = []
    for match in re.finditer(
        rf"\b(?P<which>this|next|coming|this coming|el pr[oó]ximo|este|el)?\s*(?P<day>{weekdays})\b"
        r"(?P<after>\s+(?:que viene|de la semana que viene|de la pr[oó]xima semana|next week))?",
        text,
    ):
        if not (match["which"] or match["after"]):
            continue
        ahead = (WEEKDAYS[match["day"]] - today.weekday()) % 7 or 7
        value = today + timedelta(days=ahead)
        next_week = match["which"] == "next" or (match["after"] or "").strip() in {
            "de la semana que viene",
            "de la próxima semana",
            "de la proxima semana",
            "next week",
        }
        if next_week and value.isocalendar()[1] == today.isocalendar()[1]:
            value += timedelta(days=7)
        if about_posting(text, *match.span()):
            found.append((value, source[match.start() : match.end()].strip()))
    for match in re.finditer(r"\b(?:on )?the ([0-9]{1,2})(?:st|nd|rd|th)\b(?! of)", text):
        day = int(match[1])
        year, month = today.year, today.month
        for _ in range(3):
            if not about_posting(text, *match.span()):
                break
            if day <= monthrange(year, month)[1] and date(year, month, day) > today:
                found.append((date(year, month, day), source[match.start() : match.end()].strip()))
                break
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    numbers = "|".join(NUMBERS)
    for match in re.finditer(
        rf"\b(?:in|en|dentro de)\s+(?P<n>[0-9]{{1,2}}|{numbers})\s+(?P<unit>days?|weeks?|months?|d[ií]as|semanas?|mes(?:es)?)\b",
        text,
    ):
        n = int(match["n"]) if match["n"].isdigit() else NUMBERS[match["n"]]
        unit = match["unit"]
        if unit.startswith(("day", "d")):
            value = today + timedelta(days=n)
        elif unit.startswith(("week", "sem")):
            value = today + timedelta(weeks=n)
        else:
            month = today.month - 1 + n
            year, month = today.year + month // 12, month % 12 + 1
            value = date(year, month, min(today.day, monthrange(year, month)[1]))
        if about_posting(text, *match.span()):
            found.append((value, source[match.start() : match.end()]))
    tomorrow = re.search(r"\b(?:tomorrow)\b", text)
    if tomorrow and about_posting(text, *tomorrow.span()):
        found.append((today + timedelta(days=1), "tomorrow"))
    quarter = re.search(
        r"\b(?:end of|fin(?:al)? de(?:l)?)\s+(?:the\s+|el\s+)?(?:q([1-4])|([1-4])(?:er|do|ro|to)? trimestre)\b",
        text,
    )
    if quarter and about_posting(text, *quarter.span()):
        number = int(quarter[1] or quarter[2])
        month = number * 3
        value = date(today.year, month, monthrange(today.year, month)[1])
        if value <= today:
            value = date(today.year + 1, month, monthrange(today.year + 1, month)[1])
        found.append((value, source[quarter.start() : quarter.end()]))
    distinct = {value for value, _ in found}
    if len(distinct) != 1:
        return None
    return found[0]


# "next week", "soon", "la semana que viene": the brand answered when, without a day to quote.
VAGUE_TIMING = re.compile(
    r"\b(?:next|this|coming) (?:week|month)\b|\b(?:asap|soon|tomorrow)\b"
    r"|\b(?:la|esta|el) (?:semana|mes)(?: que viene| pr[oó]xim[oa])?\b|\bpronto\b",
    re.IGNORECASE,
)


def vague_timing(source: str) -> str | None:
    """The loose timing the brand gave instead of a date, as written."""
    match = VAGUE_TIMING.search(source)
    return match[0] if match else None
