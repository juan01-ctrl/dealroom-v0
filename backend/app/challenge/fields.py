"""Why a term the brand wrote could not be used, so the next question can say so.

The grammar and the model read values; code validates them. When a value is read but fails
validation (a date that does not exist, a product outside the category list, two readings that
disagree), the field stays open and carries a ``FieldIssue``. The clarifying question then names
the problem instead of asking for the field again as if the brand had never answered.
"""

import calendar
import re
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# unconfirmed_reading: the model read a value the brand's words could not confirm; the next
# question shows it ("60 days of paid usage, right?") and only a yes puts it on the sheet.
IssueReason = Literal[
    "open_quantity",
    "nonexistent_date",
    "conflicting_dates",
    "unsupported_language",
    "unconfirmed_reading",
]


class FieldIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: IssueReason
    text: str = Field(max_length=120)
    suggestions: list[date] = Field(default_factory=list, max_length=2)
    # What was read but can't be used, such as the language code "pt".
    value: str | None = Field(default=None, max_length=16)


_MONTHS = {name.lower(): number for number, name in enumerate(calendar.month_name) if name}
_MONTHS |= {name.lower(): number for number, name in enumerate(calendar.month_abbr) if name}
_MONTHS |= {"sept": 9}
_MONTHS |= dict(
    zip(
        (
            "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
            "septiembre", "octubre", "noviembre", "diciembre",
        ),
        range(1, 13),
        strict=True,
    )
)  # fmt: skip
_MONTHS |= {"ene": 1, "abr": 4, "ago": 8, "dic": 12}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_YEAR = r"(?:,?\s+(?:of\s+|de\s+|del\s+)?(?P<year>20[0-9]{2}))?"
_DATE_SHAPES = (
    rf"\b(?P<month>{_MONTH})\.?\s+(?P<day>[0-9]{{1,2}})(?:st|nd|rd|th)?\b{_YEAR}",
    rf"\b(?P<day>[0-9]{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+|de\s+)?(?P<month>{_MONTH})\b{_YEAR}",
    r"\b(?P<year>20[0-9]{2})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})\b",
)


def month_number(value: str) -> int:
    return int(value) if value.isdigit() else _MONTHS[value.lower().rstrip(".")]


def date_exists(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def nearest_real_dates(year: int, month: int, day: int) -> list[date]:
    """For "February 30": the last day of that month and the first day of the next."""
    if not 1 <= month <= 12:
        return []
    last = date(year, month, calendar.monthrange(year, month)[1])
    if day <= last.day:
        return []
    return [last, last + timedelta(days=1)]


def nonexistent_date(source: str, today: date) -> FieldIssue | None:
    """A day the calendar does not have ("feb 30", "31 de abril", "2027-02-29")."""
    for shape in _DATE_SHAPES:
        for match in re.finditer(shape, source, re.IGNORECASE):
            month, day = month_number(match["month"]), int(match["day"])
            if not 1 <= month <= 12:
                continue
            year = int(match["year"]) if match["year"] else today.year
            if date_exists(year, month, day):
                continue
            if not match["year"] and day <= 31:
                # No year: the next February 29 may exist even if this year's does not.
                upcoming = next((y for y in range(year, year + 4) if date_exists(y, month, day)), None)
                if upcoming is not None and date(upcoming, month, day) >= today:
                    continue
            if not match["year"] and date(year, month, 1) < today.replace(day=1):
                year += 1
            return FieldIssue(
                reason="nonexistent_date",
                text=match.group(0).strip(),
                suggestions=nearest_real_dates(year, month, day),
            )
    return None
