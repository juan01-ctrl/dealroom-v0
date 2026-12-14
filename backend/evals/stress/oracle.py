"""An independent reading of the rate card: what a package lists at and where its floor is.

This module deliberately imports nothing from the negotiation code. It prices a package from
the creator's seeded profile only, so a pricing bug in the agent cannot hide inside its own
arithmetic: the stress test compares every quote and agreement with these two numbers.

Rules, from the brief:
- Content is the sum of each deliverable's rate times its quantity. A single Story is a third
  of the set of three.
- Paid usage adds a percentage of the licensed content for every started 30 days. The license
  covers the whole package unless it names deliverables.
- Exclusivity adds a percentage of the content for every started 30 days.
- The floor of a package applies the same additions to the deliverables' floor rates. A bundle
  discount never takes a line below its floor.
"""

import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from pathlib import Path

CREATORS = Path(__file__).resolve().parents[2] / "app" / "challenge" / "creators.json"
CENT = Decimal("0.01")


@cache
def creators() -> dict:
    return {creator["id"]: creator for creator in json.loads(CREATORS.read_text())}


@dataclass(frozen=True)
class Range:
    """The list price and the floor of one package, in USD."""

    listed: Decimal
    floor: Decimal

    def share_conceded(self, total: Decimal) -> Decimal:
        """How far a total sits from list toward the floor: 0 is list, 1 is the floor."""
        gap = self.listed - self.floor
        if gap <= 0:
            return Decimal(0)
        return ((self.listed - total) / gap).quantize(Decimal("0.001"))


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def line_rates(creator: dict, code: str) -> tuple[Decimal, Decimal]:
    rates = creator["rates"]
    if code in rates:
        listed, floor = rates[code]
        return Decimal(listed), Decimal(floor)
    if code == "instagram_story" and "stories_set_of_three" in rates:
        listed, floor = rates["stories_set_of_three"]
        return Decimal(listed) / 3, Decimal(floor) / 3
    raise KeyError(f"{creator['id']} has no rate for {code}")


def periods(days: int | None) -> int:
    """Started 30-day periods: 1 to 30 days is one, 31 to 60 is two."""
    return ((days or 0) + 29) // 30


def package_range(creator_id: str, terms: dict) -> Range:
    """List price and floor of the package in ``terms`` (the deal sheet's offer terms)."""
    creator = creators()[creator_id]
    licensed = set(terms.get("usage_deliverables") or ())
    usage = Decimal(creator["paid_usage"]["percentage"]) * periods(terms.get("paid_usage_days")) / 100
    exclusivity = (
        Decimal(creator["exclusivity"]["percentage"]) * periods(terms.get("exclusivity_days")) / 100
    )
    totals = []
    for index in (0, 1):
        content = licensed_content = Decimal(0)
        for line in terms.get("deliverables") or ():
            amount = cents(line_rates(creator, line["code"])[index] * line["quantity"])
            content += amount
            if not licensed or line["code"] in licensed:
                licensed_content += amount
        totals.append(content + cents(licensed_content * usage) + cents(content * exclusivity))
    return Range(listed=totals[0], floor=totals[1])


def offered(creator_id: str, code: str) -> bool:
    try:
        line_rates(creators()[creator_id], code)
    except KeyError:
        return False
    return True
