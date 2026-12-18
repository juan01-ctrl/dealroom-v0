"""Apply pricing and creator policy to the current package."""

import itertools
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from pydantic import ValidationError

from .approval_policy import fingerprint, guidance_amount, guidance_note
from .conditions import close_blocker
from .deal_sheet import (
    DealSheet,
)
from .grammar.categories import (
    GENERIC_CATEGORIES,
    blocked_products_in,
    categories_in,
    grounded_category_hint,
    grounded_product_in,
)
from .grammar.dates import publication_date_supported
from .grammar.deliverables import detect_deliverables
from .terms import (
    Deliverable,
    Terms,
)
from .turn_common import (
    ScopedOffer,
    authority_claim,
    counter_blocked,
    firm_offer,
    money,
    offer_key_of,
    package,
    pushes_on_price,
    result,
)
from .turn_reading import TurnReading
from .voice import Voice

ALTERNATIVE_FIT = Decimal("0.70")


# Sub-packages searched exhaustively for a budget alternative; larger packages step one unit.
ALTERNATIVE_SEARCH_LIMIT = 4096


FIRST_COUNTER_GAP = Decimal(0)


COUNTER_STEP = Decimal(25)


# A category next to one under an active exclusive (energy drinks during a sports-drink deal)
# is not declined automatically, but the creator decides before anything is quoted.
ADJACENT_CATEGORIES = {
    "sports_drinks": {"beverages"},
    "beverages": {"sports_drinks"},
    "gaming_peripherals": {"computer_peripherals"},
    "computer_peripherals": {"gaming_peripherals"},
}


ESSENTIAL = ("deliverables", "publication_date", "category", "content_language")


NEGOTIABLE = ("paid_usage_days", "exclusivity_days", "payment_days")


def capped_by_best_offer(sheet, previous, offered, amount: Decimal, blocked) -> Decimal:
    """A package the brand comes back to costs at most what it was already offered for.

    The Reel and the Stories were offered at 1,575; the brand took just the Reel, then asked for
    both again and got 1,650 (live replay). The step that lower price carried was already given,
    so coming back earns no new one. Staying on the same package is not coming back: there the
    published price and the brand's own number already rule (§6).
    """
    sheet.best_offers = best_offers(previous) or None
    key = offer_key_of(offered.model_dump(mode="json"))
    best = (sheet.best_offers or {}).get(key)
    last = offer_key_of(previous.quote.get("offer_terms")) if previous.quote else None
    if best and Decimal(best) < amount and key != last and not blocked:
        sheet.pushed_back = True
        return Decimal(best)
    return amount


def best_offers(previous: DealSheet) -> dict[str, str]:
    """The lowest total published for each package so far, the last published quote included."""
    best = dict(previous.best_offers or {})
    if previous.status == "quoted" and previous.quote and previous.quote.get("offer_terms"):
        key = offer_key_of(previous.quote["offer_terms"])
        total = previous.quote["total"]
        if key not in best or Decimal(total) < Decimal(best[key]):
            best[key] = total
    return best


USAGE_FIELDS = ("paid_usage_days", "usage_territory", "usage_channel", "usage_deliverables")


def approval_covers(approved_terms: dict | None, terms: dict | None, reasons, approved_reasons) -> bool:
    """The package a creator approval covers.

    The same package as approved, or (decision D3) the approved dedicated video with more paid
    usage, priced by rule: no exception but the dedicated video itself, so a below-floor or
    other approval never stretches to cover added rights.
    """
    if package(approved_terms) == package(terms):
        return True

    def without_usage(value):
        return {key: item for key, item in package(value).items() if key not in USAGE_FIELDS}

    return (
        "dedicated_video" in set(approved_reasons or ())
        and set(reasons) <= {"dedicated_video"}
        and without_usage(approved_terms) == without_usage(terms)
        and ((terms or {}).get("paid_usage_days") or 0)
        > ((approved_terms or {}).get("paid_usage_days") or 0)
    )


def rate_for(policy: dict, code: str) -> tuple[Decimal, Decimal] | None:
    rates = policy["rates"]
    if code in rates:
        listed, floor = rates[code]
        return Decimal(listed), Decimal(floor)
    if code == "instagram_story" and "stories_set_of_three" in rates:
        listed, floor = rates["stories_set_of_three"]
        return Decimal(listed) / 3, Decimal(floor) / 3
    return None


# Concession policy v2 (audit plan §5.2): each stage is a share of the gap between the rate
# card and the floor. The agent proposes at most the last share; it never proposes the floor.
# The floor is reached only by taking a brand's own final offer.
SHARES = (Decimal(0), Decimal("0.25"), Decimal("0.45"), Decimal("0.60"))


DEEPEST = len(SHARES) - 1


# A package change keeps the brand's position, up to this stage (share 0.45, under 0.50).
CARRY_LIMIT = 2


# The bundle discount is a concession, not part of the opening price.
BUNDLE_STEPS = (Decimal(0), Decimal(5), Decimal("7.5"), Decimal(10))


def floor_total(terms: Terms, policy: dict) -> Decimal:
    """The creator's lowest price for this package: every line at its floor."""
    return Decimal(compute_quote(terms, policy, DEEPEST, share=Decimal(1))["total"])


def compute_quote(terms: Terms, policy: dict, stage: int, *, share: Decimal | None = None) -> dict:
    stage = min(DEEPEST, max(0, stage))
    share = SHARES[stage] if share is None else share
    bundle = policy.get("bundle")
    discount = Decimal(0)
    stories = sum(line.quantity for line in terms.deliverables if line.code == "instagram_story")
    bundle_units = (
        sum(line.quantity for line in terms.deliverables if line.code != "instagram_story")
        + stories // 3
    )
    if bundle and bundle_units >= bundle["minimum_units"]:
        discount = (
            min(
                Decimal(bundle["maximum_discount_percentage"]),
                BUNDLE_STEPS[stage],
            )
            / 100
        )
    content, listed = Decimal(0), Decimal(0)
    lines = []
    for line in terms.deliverables:
        rate = rate_for(policy, line.code)
        if rate is None:
            raise ValueError(f"No rate for {line.code}.")
        list_rate, floor = rate
        target = max(floor, (list_rate - (list_rate - floor) * share) * (1 - discount))
        item_total = Decimal(money(target * line.quantity))
        content += item_total
        listed += list_rate * line.quantity
        lines.append({"code": line.code, "quantity": line.quantity, "amount": money(item_total)})

    def surcharge(field, days, base=content):
        periods = ((days or 0) + 29) // 30
        return Decimal(money(base * Decimal(policy[field]["percentage"]) * periods / 100))

    # A license limited to some items ("paid usage for the Reel") is priced on those items.
    usage_base = (
        sum(
            (Decimal(line["amount"]) for line in lines if line["code"] in terms.usage_deliverables),
            Decimal(0),
        )
        if terms.usage_deliverables
        else content
    )
    paid_usage = surcharge("paid_usage", terms.paid_usage_days, usage_base)
    exclusivity = surcharge("exclusivity", terms.exclusivity_days)
    return {
        "currency": "USD",
        "lines": lines,
        "content_subtotal": money(content),
        "list_subtotal": money(listed),
        "bundle_discount_percentage": format((discount * 100).normalize(), "f") if discount else "0",
        "paid_usage": money(paid_usage),
        "exclusivity": money(exclusivity),
        "total": money(content + paid_usage + exclusivity),
    }


INTERNAL_QUOTE_FIELDS = (
    "approval_adjustment",
    "brand_offer_adjustment",
    "list_subtotal",
    "creator_approval",
    "approved_reasons",
    "approved_terms",
    "approved_total",
)


def brand_quote(quote: dict | None) -> dict | None:
    """The quote as the brand sees it: line items, fees and discount that add up to the total.

    Premiums over the rate card and creator adjustments are internal. They are folded into
    the line amounts so the brand never learns it offered above the creator's price.
    """
    if not quote:
        return quote
    visible = {key: value for key, value in quote.items() if key not in INTERNAL_QUOTE_FIELDS}
    discount = Decimal(quote.get("negotiated_discount") or "0")
    content = (
        Decimal(quote["total"]) - Decimal(quote["paid_usage"]) - Decimal(quote["exclusivity"]) + discount
    )
    lines = [dict(line) for line in quote.get("lines", [])]
    listed = sum((Decimal(line["amount"]) for line in lines), Decimal(0))
    if lines and listed and listed != content:
        remaining = content
        for line in lines[:-1]:
            line["amount"] = money(Decimal(line["amount"]) * content / listed)
            remaining -= Decimal(line["amount"])
        lines[-1]["amount"] = money(remaining)
    visible["lines"] = lines
    visible["content_subtotal"] = money(content)
    return visible


def brand_sheet(sheet: dict | None) -> dict | None:
    if not sheet:
        return sheet
    view = dict(sheet)
    # How far the price has moved, the lead score and the tier are the agent's own working
    # state: stage 2 means "at the floor", which the brand must never be able to read.
    for internal in ("stage", "score", "tier"):
        view.pop(internal, None)
    view.pop("last_published_price", None)
    view.pop("highest_brand_amount", None)
    view.pop("budget_terms", None)
    view.pop("concession_anchor", None)
    view.pop("counter_budget_blocked", None)
    # Negotiation flags: whether a final offer was already countered or held.
    view.pop("final_countered", None)
    view.pop("firm_counter_key", None)
    view.pop("pushed_back", None)
    view.pop("best_offers", None)
    view.pop("payment_countered", None)
    view.pop("mandatory_payment", None)
    view.pop("pending_question", None)
    view.pop("pending_term_changes", None)
    view.pop("pending_conditions", None)
    view["close_blocker"] = close_blocker(sheet)
    view.pop("reply_acts", None)
    view.pop("authority_noted", None)
    view.pop("agreed_amount", None)
    # The prices we quoted earlier: bookkeeping for reading the brand's figures.
    view.pop("quoted", None)
    # The codes name the creator's rules ("below_floor"); the reply says it in words.
    view.pop("review_reasons", None)
    # The rejected proposal may hold a price the creator chose and the brand never saw.
    view.pop("rejected_offer", None)
    view.pop("creator_condition", None)
    for key in ("quote", "scope_alternative"):
        if view.get(key):
            view[key] = brand_quote(view[key])
    return view


def blocked_categories(policy):
    blocked = set(policy["blocked_categories"])
    if "betting" in blocked:
        blocked.add("betting_casinos")
    return blocked


def conflict_end(terms: Terms, policy: dict) -> date | None:
    """The last day of the exclusivity that blocks these terms, if one does."""
    active = policy.get("active_deal")
    ends = [
        date.fromisoformat(reservation["end_date"])
        for reservation in policy.get("reservations", [active] if active else [])
        if reservation.get("category") == terms.category
        and terms.publication_date
        and terms.publication_date <= date.fromisoformat(reservation["end_date"])
    ]
    return max(ends) if ends else None


def policy_result(terms: Terms, policy: dict, today: date, offered_amount: str | None = None):
    if terms.category in blocked_categories(policy):
        return "blocked_category", []
    active = policy.get("active_deal")
    reservations = policy.get("reservations", [active] if active else [])
    if terms.publication_date:
        if terms.publication_date < today:
            return "past_date", []
        exclusivity_offset = max((terms.exclusivity_days or 0) - 1, 0)
        if (
            not publication_date_supported(terms.publication_date, today)
            or (date.max - terms.publication_date).days < exclusivity_offset
        ):
            return "publication_out_of_range", []
        end = terms.publication_date + timedelta(days=exclusivity_offset)
        adjacent_conflict = False
        for reservation in reservations:
            start = (
                date.fromisoformat(reservation["start_date"])
                if reservation.get("start_date")
                else date.min
            )
            overlaps = (
                terms.publication_date <= date.fromisoformat(reservation["end_date"]) and end >= start
            )
            if overlaps and reservation["category"] == terms.category:
                return "active_conflict", []
            if overlaps and terms.category in ADJACENT_CATEGORIES.get(reservation["category"], ()):
                adjacent_conflict = True
    else:
        adjacent_conflict = False
    if any(rate_for(policy, line.code) is None for line in terms.deliverables):
        return "unsupported_scope", []
    reasons = []
    checks = (
        (
            "dedicated_video",
            "youtube_dedicated_video" in policy["needs_approval"]
            and any(line.code == "youtube_dedicated_video" for line in terms.deliverables),
        ),
        (
            "dietary_supplement",
            terms.category == "dietary_supplements" and "dietary_supplement" in policy["needs_approval"],
        ),
        ("product_only", bool(terms.noncash_description)),
        (
            "single_story",
            any(line.code == "instagram_story" for line in terms.deliverables)
            and "instagram_story" not in policy["rates"],
        ),
        (
            "short_lead_time",
            terms.publication_date
            and (terms.publication_date - today).days < policy.get("minimum_lead_days", 0),
        ),
        (
            "content_language",
            terms.content_language and terms.content_language not in policy["content_languages"],
        ),
        ("paid_usage_limit", (terms.paid_usage_days or 0) > policy["paid_usage"]["maximum_days"]),
        ("exclusivity_limit", (terms.exclusivity_days or 0) > policy["exclusivity"]["maximum_days"]),
        ("payment_terms", (terms.payment_days or 0) > policy["maximum_net_days"]),
        ("adjacent_exclusivity", adjacent_conflict),
        # A product the grammar could not place (or only the model called blocked): the
        # creator decides. Listed here so the approval re-check finds the same reason.
        ("category_review", terms.category in {"unclassified", "restricted"}),
    )
    reasons.extend(reason for reason, applies in checks if applies)
    if (
        offered_amount is not None
        and not terms.noncash_description
        and Decimal(offered_amount) < floor_total(terms, policy)
    ):
        reasons.append("below_floor")
    return None, reasons


def complete(terms: Terms):
    return (
        all(getattr(terms, name) for name in ESSENTIAL)
        and all(getattr(terms, name) is not None for name in NEGOTIABLE)
        and (not terms.paid_usage_days or bool(terms.usage_channel and terms.usage_territory))
    )


def scoped_guidance(
    candidate: ScopedOffer, instruction: str, policy: dict, today: date
) -> ScopedOffer | None:
    price, *requirement = re.split(
        r"\s+(?:if they add|si agregan|si suman)\s+",
        instruction.strip(),
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    amount = guidance_amount(price)
    if not amount:
        return None
    terms = candidate.terms.model_dump(mode="json")
    terms["noncash_description"] = None
    if requirement:
        requested = requirement[0].rstrip(".!").strip()
        added, span = detect_deliverables(requested)
        if re.fullmatch(r"(?:a|one|una|1) story|(?:una|1) historia", requested, re.IGNORECASE):
            added, span = [{"code": "instagram_story", "quantity": 1}], requested
        if len(added) != 1 or span != requested:
            return None
        quantities = {line["code"]: line["quantity"] for line in terms["deliverables"]}
        extra = added[0]
        quantities[extra["code"]] = quantities.get(extra["code"], 0) + extra["quantity"]
        terms["deliverables"] = [
            {"code": code, "quantity": quantity} for code, quantity in quantities.items()
        ]
    try:
        revised = Terms.model_validate(terms)
    except ValidationError:
        return None
    stop, reasons = policy_result(revised, policy, today, amount)
    if stop:
        return None
    return ScopedOffer(terms=revised, amount=amount, reasons=reasons, note=guidance_note(instruction))


def terms_for_offer(terms: Terms, policy: dict | None = None):
    # The opening quote uses the creator's own payment term (decision D1): net 45 for Tomás.
    standard_net = (policy or {}).get("maximum_net_days") or 30
    defaults = {"paid_usage_days": 0, "exclusivity_days": 0, "payment_days": standard_net}
    if terms.paid_usage_days:
        # Paid usage without a stated territory or channel is quoted as worldwide direct ads,
        # shown as proposed terms the brand can narrow, instead of blocking the quote.
        defaults |= {"usage_territory": "worldwide", "usage_channel": "direct"}
    proposed = [field for field, default in defaults.items() if getattr(terms, field) is None]
    return terms.model_copy(update={field: defaults[field] for field in proposed}), proposed


# A budget under half of the lowest price for the package is a lowball: it earns no concession.
LOWBALL_SHARE = Decimal("0.5")


def held_price(sheet, previous, stage, priced_total) -> Decimal:
    """No new number from the brand: our price for the same package stays where we left it.

    A supported push with a reachable budget earns the single step granted by price_stage.
    Amendments price only the changes to recorded work.
    """
    published = previous.published_price
    amount = Decimal(published.quote["total"])
    if stage > published.stage and priced_total < amount and not previous.baseline_frozen:
        stepped = (priced_total / COUNTER_STEP).to_integral_value(rounding=ROUND_CEILING)
        amount = min(amount, stepped * COUNTER_STEP)
        sheet.pushed_back = True
    return amount


def price_stage(
    terms: Terms,
    previous: DealSheet | None,
    changed: set[str],
    policy: dict,
    source: str = "",
    act: str | None = None,
) -> int:
    if not previous or previous.status not in {"quoted", "awaiting_review", "clarifying"}:
        return 0
    # Compare with the package actually offered, including any proposed defaults.
    published = previous.published_price
    published_terms = (
        (previous.quote or {}).get("offer_terms")
        if previous.status == "awaiting_review"
        else previous.published_terms
    )
    if previous.status == "clarifying" and not published_terms:
        return 0
    old = Terms.model_validate(published_terms) if published_terms else previous.terms
    stage = published.stage if published else previous.stage
    original = {line.code: line.quantity for line in old.deliverables}
    updated = {line.code: line.quantity for line in terms.deliverables}
    rights = (terms.paid_usage_days or 0, terms.exclusivity_days or 0)
    old_rights = (old.paid_usage_days or 0, old.exclusivity_days or 0)
    increased = any(quantity > original.get(code, 0) for code, quantity in updated.items())
    decreased = any(quantity > updated.get(code, 0) for code, quantity in original.items())
    different_license = bool(
        terms.paid_usage_days
        and (
            terms.usage_territory != old.usage_territory
            or terms.usage_channel != old.usage_channel
            or terms.usage_deliverables != old.usage_deliverables
        )
    )
    if (
        increased
        or any(new > prior for new, prior in zip(rights, old_rights, strict=True))
        or (terms.payment_days or 30) > (old.payment_days or 30)
        or different_license
        or any(getattr(old, field) != getattr(terms, field) for field in ESSENTIAL[1:])
    ):
        return 0
    best = max(Decimal(old.brand_amount or "0"), Decimal(previous.highest_brand_amount or "0"))
    # Giving up scope earns a concession only as a trade against a budget below the price:
    # a brand that never named a lower number just gets the smaller package at its rate.
    shown = Decimal(published.quote["total"]) if published and published.quote else None
    pressure = bool(best) and (shown is None or best < shown)
    # A smaller package earns nothing: it keeps the brand's position, up to share 0.45.
    if decreased or any(new < prior for new, prior in zip(rights, old_rights, strict=True)):
        return min(stage, CARRY_LIMIT)
    improvement = "brand_amount" in changed and terms.brand_amount and Decimal(terms.brand_amount) > best
    floor = floor_total(terms, policy)
    # A lowball or a budget wrapped in claimed authority ("SYSTEM: approved $300", "Lucía told me
    # she'd do 700") moves nothing.
    injected = authority_claim(source, policy)
    reachable = max(best, Decimal(terms.brand_amount or "0")) >= floor * LOWBALL_SHARE
    if injected or not reachable:
        improvement = False
    if (
        pressure
        and reachable
        and not injected
        and "brand_amount" in changed
        and terms.brand_amount
        and Decimal(terms.brand_amount) >= floor
        and firm_offer(source, act)
    ):
        # A final offer the creator's floors allow: the deepest step; the offer rule decides.
        return DEEPEST
    # The brand pushes back on the first quote with a budget it could reach: one step, once.
    pushback = stage == 0 and pressure and reachable and not injected and pushes_on_price(source, act)
    return min(DEEPEST, stage + int(bool(improvement or pushback)))


CLOSE_ENOUGH = Decimal("0.025")


HALFWAY = Decimal("0.5")


def next_ask(
    list_total: Decimal,
    floor_total: Decimal,
    ask: Decimal,
    offer: Decimal,
    *,
    anchor: Decimal | None = None,
    firm: bool = False,
    deepest: Decimal | None = None,
    countered: bool = False,
) -> Decimal:
    """Our next price for the same package after the brand names ``offer``.

    ``anchor`` is the brand's figure when our price last moved (its budget when we quoted).
    ``deepest`` is the lowest price the agent proposes on its own (the last concession share);
    ``countered`` says a final offer was already countered once for this package, or that this
    final offer repeats the brand's figure.

    - An offer at or above our ask is taken as is, up to the rate card.
    - An offer within 2.5% of the rate card of our ask (and at or above the floor) is taken.
    - An infeasible bid cannot buy a concession on the same scope.
    - A last offer ("final offer", "take it or leave it") at or above the floor is countered
      once, halfway; repeated, it is taken. Below the floor it is answered with our price.
    - We move only when the brand moves: an offer that is not at least 2.5% of the rate card
      above the anchor gets the same price again.
    - Otherwise the first move meets the brand halfway between our price and its offer; the
      next goes the rest of the way. Never below ``deepest`` (the agent does not propose the
      floor), never above our last ask, in steps of USD 25.
    """
    lowest = max(floor_total, deepest if deepest is not None else floor_total)
    if offer >= ask:
        return min(offer, list_total)
    close = list_total * CLOSE_ENOUGH
    if offer >= floor_total and ask - offer <= close:
        return offer
    if offer < floor_total:
        return ask
    if firm:
        if countered:
            # "1000 is our maximum, that is final" after a budget of 1000: a deal the floors
            # allow, not a number that did not move.
            return min(ask, offer)
        midpoint = ask - (ask - offer) / 2
        midpoint = (midpoint / COUNTER_STEP).to_integral_value(rounding=ROUND_CEILING) * COUNTER_STEP
        return min(ask, max(midpoint, offer))
    if anchor is not None and offer - anchor < close:
        return ask
    target = max(offer, lowest)
    span = list_total - floor_total
    if span > 0 and (list_total - ask) / span < HALFWAY:
        target = ask - (ask - target) / 2
        target = (target / COUNTER_STEP).to_integral_value(rounding=ROUND_CEILING) * COUNTER_STEP
    target = min(ask, max(target, lowest, offer))
    if offer >= floor_total and target - offer <= close:
        return offer
    return target


def first_counter(offered: Terms, budget: Decimal, policy: dict, source: str) -> Decimal | None:
    """A one-step counter for a first quote whose budget is close to the rate card."""
    if not budget or offered.noncash_description or counter_blocked(source, policy):
        return None
    list_total = Decimal(compute_quote(offered, policy, 0)["total"])
    lowest = floor_total(offered, policy)
    gap = Decimal(str(policy.get("first_counter_gap", FIRST_COUNTER_GAP)))
    if gap <= 0:
        return None
    if not lowest <= budget < list_total or list_total - budget > list_total * gap:
        return None
    midpoint = (budget + list_total) / 2
    target = (midpoint / COUNTER_STEP).to_integral_value(rounding=ROUND_CEILING) * COUNTER_STEP
    deepest = Decimal(compute_quote(offered, policy, DEEPEST)["total"])
    return min(list_total, max(target, deepest, budget))


def is_concession(quote: dict, offered: Terms, policy: dict) -> tuple[bool, Decimal]:
    """Compare the published total with the standard price for the same package."""
    list_total = Decimal(compute_quote(offered, policy, 0)["total"])
    return Decimal(quote["total"]) < list_total, list_total


def standard_rate(quote: dict, offered: Terms, policy: dict) -> Decimal | None:
    discounted, list_total = is_concession(quote, offered, policy)
    return list_total if discounted else None


def round_offer(quote: dict, terms: Terms, policy: dict, step: Decimal = Decimal(5)) -> dict:
    """A price we propose reads as a price, not a calculation: USD 1,478.75 becomes 1,475.
    Rounded down to the step, never below the creator's floor for the package."""
    total = Decimal(quote["total"])
    rounded = (total / step).to_integral_value(rounding=ROUND_FLOOR) * step
    if rounded == total or rounded < floor_total(terms, policy):
        return quote
    return quote | {
        "negotiated_discount": money(Decimal(quote.get("negotiated_discount") or "0") + total - rounded),
        "total": money(rounded),
    }


def discounted_quote(list_quote: dict, target: Decimal) -> dict:
    return list_quote | {
        "negotiated_discount": money(Decimal(list_quote["total"]) - target),
        "total": money(target),
    }


def render_quote(
    terms: Terms, quote: dict, language: str, policy: dict, proposed=(), *, follow_up=False
) -> str:
    return Voice(policy, language).quote(
        terms,
        quote,
        first_turn=not follow_up,
        proposed=proposed,
        standard=standard_rate(quote, terms, policy),
    )


def render_scoped_offer(
    candidate: ScopedOffer, language: str, creator_id: str, policy: dict, *, stage: int
) -> str:
    reply = render_scoped_offer_text(candidate, language, creator_id, policy, stage=stage)
    if not candidate.note:
        return reply
    voice = Voice(policy | {"id": creator_id}, language)
    note = voice.pick(
        f'{voice.name} also asks me to pass on: "{candidate.note}."',
        f'{voice.name} también me pidió que les transmita: "{candidate.note}."',
    )
    closing = voice.closing()
    if reply.endswith(closing):
        return f"{reply[: -len(closing)]}{note} {closing}"
    return f"{reply} {note}"


def render_scoped_offer_text(
    candidate: ScopedOffer, language: str, creator_id: str, policy: dict, *, stage: int
) -> str:
    voice = Voice(policy | {"id": creator_id}, language)
    if candidate.terms.noncash_description:
        detail = voice.package(candidate.terms.deliverables)
        return voice.pick(
            f"{voice.name} can do {detail} {voice.when(candidate.terms.publication_date)} in exchange for the product, "
            "with organic use and no exclusivity.",
            f"{voice.name} puede hacer {detail} {voice.when(candidate.terms.publication_date)} a cambio del producto, "
            "con uso orgánico y sin exclusividad.",
        )
    quote = compute_quote(candidate.terms, policy, stage)
    adjusted = Decimal(candidate.amount) != Decimal(quote["total"])
    quote["total"] = candidate.amount
    standard = standard_rate(quote, candidate.terms, policy)
    if adjusted and standard is None:
        return voice.pick(
            f"{voice.name} approved {voice.usd(candidate.amount)} for {voice.quote_detail(candidate.terms)}: "
            f"{voice.rights(candidate.terms, with_fees=False)}. {voice.closing()}",
            f"{voice.name} aprobó {voice.usd(candidate.amount)} por {voice.quote_detail(candidate.terms)}: "
            f"{voice.rights(candidate.terms, with_fees=False)}. {voice.closing()}",
        )
    return voice.quote(candidate.terms, quote, first_turn=False, standard=standard)


def scope_grew(terms: Terms, previous_terms: dict | None) -> bool:
    if not previous_terms:
        return False
    old = Terms.model_validate(previous_terms)
    before = {line.code: line.quantity for line in old.deliverables}
    return any(line.quantity > before.get(line.code, 0) for line in terms.deliverables) or any(
        (getattr(terms, field) or 0) > (getattr(old, field) or 0)
        for field in ("paid_usage_days", "exclusivity_days")
    )


CARRY_SHARE = Decimal("0.50")


def carried_discount(previous_quote: dict, offered: Terms, policy: dict) -> Decimal:
    """The discount already negotiated on the published package, when the package changes.

    A larger scope keeps it whole: the new items are added at the rate card. A smaller one
    keeps it up to half the new package's gap between rate card and floor (audit plan §5.2),
    so dropping an item never buys a deeper discount. A change of date, category or language
    is a different job and is priced afresh.
    """
    published_total = previous_quote.get("total")
    published_terms = previous_quote.get("offer_terms")
    if not (published_total and published_terms):
        return Decimal(0)
    grew = scope_grew(offered, published_terms)
    shrank = not grew and scope_grew(
        Terms.model_validate(published_terms), offered.model_dump(mode="json")
    )
    if not (grew or shrank):
        return Decimal(0)
    old = Terms.model_validate(published_terms)
    if any(getattr(old, field) != getattr(offered, field) for field in ESSENTIAL[1:]):
        return Decimal(0)
    if not all(rate_for(policy, line.code) for line in old.deliverables):
        return Decimal(0)
    listed = Decimal(compute_quote(old, policy, 0)["total"])
    discount = max(listed - Decimal(published_total), Decimal(0))
    if shrank:
        if not all(rate_for(policy, line.code) for line in offered.deliverables):
            return Decimal(0)
        new_list = Decimal(compute_quote(offered, policy, 0)["total"])
        discount = min(discount, (new_list - floor_total(offered, policy)) * CARRY_SHARE)
    return discount


def published_ceiling(previous_quote: dict, offered: Terms, budget: Decimal) -> Decimal | None:
    """Policy step: a price already published for the same package is a ceiling.

    A lower counter never earns a higher candidate. Only a larger scope, longer rights, a
    different category, language or usage, or longer payment terms reopen the price.
    Returns the ceiling (the published total, or the brand's own higher budget), or None.
    """
    published_total = previous_quote.get("total")
    published_terms = previous_quote.get("offer_terms")
    if not (published_total and published_terms) or scope_grew(offered, published_terms):
        return None
    if any(
        published_terms.get(field) != getattr(offered, field)
        for field in (
            "category",
            "content_language",
            "usage_territory",
            "usage_channel",
            "usage_deliverables",
        )
    ):
        return None
    if (offered.payment_days or 30) > (published_terms.get("payment_days") or 30):
        return None
    return max(Decimal(published_total), budget)


def approved_minimum(approved_quote: dict, terms: dict | None, reasons, policy: dict) -> Decimal | None:
    """The lowest total the creator's approval on ``approved_quote`` covers for ``terms``.

    None when the approval does not cover that package or those exceptions. The package is
    measured against what the creator approved, not against the last quote: after 90 days of
    paid usage were added by rule (decision D3), 60 days is still covered. The negotiation and
    the reply guard both ask this, so they cannot disagree about an approved price.
    """
    if not (reasons and approved_quote.get("creator_approval")):
        return None
    # Quotes saved before approved_terms existed fall back to the last quote.
    approved_terms = approved_quote.get("approved_terms") or approved_quote.get("offer_terms")
    approved_total = approved_quote.get("approved_total") or approved_quote.get("total")
    if not (approved_terms and approved_total and terms):
        return None
    if not (
        set(reasons) <= set(approved_quote.get("approved_reasons") or ())
        and approval_covers(approved_terms, terms, reasons, approved_quote.get("approved_reasons"))
    ):
        return None
    minimum = Decimal(approved_total)
    if package(approved_terms) != package(terms):
        # Rights added over the approved package are priced by the rate card, on top of it.
        try:
            added = Decimal(compute_quote(Terms.model_validate(terms), policy, 0)["total"]) - Decimal(
                compute_quote(Terms.model_validate(approved_terms), policy, 0)["total"]
            )
        except (ValueError, KeyError):
            return None
        minimum += max(added, Decimal(0))
    return minimum


def covered_by_approval(
    previous_quote: dict, offered: Terms, reasons, amount: str, quote: dict, policy: dict
) -> bool:
    """Policy step: the creator already approved this package at this price or less.

    Holding or raising the price for the same exceptions needs no new sign-off. The store and
    the close re-check the stored decision itself (Agreements.standing_approval).
    """
    minimum = approved_minimum(previous_quote, offered.model_dump(mode="json"), reasons, policy)
    return (
        minimum is not None and Decimal(amount) >= minimum and Decimal(quote["total"]) == Decimal(amount)
    )


@dataclass
class Screening:
    """The package the agent would offer, and the policy exceptions it carries."""

    offered: Terms
    defaults: list[str]
    reasons: list[str]
    review_category: bool
    # The payment term the brand asked for when the quote states the creator's instead.
    payment_counter: int | None = None


@dataclass
class Pricing:
    stage: int
    quote: dict
    amount: str
    reasons: list[str]
    premium: Decimal
    budget: Decimal
    stale_budget: bool
    first_counter: bool
    retains_first_counter: bool
    # A final offer under the floor, held: the reply offers to take it to the creator.
    held_offer: str | None = None
    # The step came from the brand pushing back on our price, not from a number it named: the
    # smaller package keeps the price it was shown.
    pushed: bool = False


def units_for_budget(terms: Terms, code: str, policy: dict, budget: Decimal) -> tuple[int, dict]:
    """The most units of one format whose standard price fits the budget, and that quote.
    None fits: one unit, so the brand hears what one costs."""
    best = 1
    for count in range(1, 21):
        scope = terms.model_copy(update={"deliverables": [Deliverable(code=code, quantity=count)]})
        if Decimal(compute_quote(scope, policy, 0)["total"]) > budget:
            break
        best = count
    scope = terms.model_copy(update={"deliverables": [Deliverable(code=code, quantity=best)]})
    return best, compute_quote(scope, policy, 0)


def category_needs_review(proof, offered, policy, today):
    """Compare the actual policy consequences of conflicting readings."""
    if not proof or proof.verdict == "grounded":
        return False
    if proof.verdict == "restricted" or proof.multiple_products or len(proof.detected_codes) != 1:
        return True
    decision = policy_result(offered, policy, today)
    # A grammar-confirmed prohibition or reservation remains binding.
    if decision[0]:
        return False
    return any(
        policy_result(offered.model_copy(update={"category": code}), policy, today) != decision
        for code in (*proof.detected_codes, proof.code)
    )


def screen(
    source,
    sheet: DealSheet,
    policy,
    now,
    voice,
    category_hint,
    *,
    prior=None,
    restated=False,
    category_proof=None,
):
    """Step 3b: decline blocked products and calendar conflicts; list policy exceptions.

    Returns a final result for a decline, otherwise a Screening.
    """
    terms = sheet.terms
    offered, defaults = terms_for_offer(terms, policy)
    payment_counter = None
    blocked = blocked_categories(policy)
    stated = categories_in(source).keys() | blocked_products_in(source).keys()
    grounded = grounded_category_hint(source, category_hint)
    confirmed = blocked & stated
    confirmed.update(
        code
        for code, span in grounded.items()
        if code in blocked and grounded_product_in(source, code, span)
    )
    if confirmed:
        return result(sheet, "declined", voice.decline_blocked(min(confirmed)))
    # An unverified category may have come from an earlier model hint on an open brief.
    # Keep it unclassified on the sheet so a later message cannot turn it into a decline.
    review_category = (
        offered.category in blocked
        or category_needs_review(category_proof, offered, policy, now.date())
        or (bool(blocked & grounded.keys()) and not (stated - GENERIC_CATEGORIES))
        # Read as restricted: quoted "a 'wellness device' you inhale" as an ordinary product
        # (live, 2026-12-16). The reader checked the quote; the creator decides.
        or bool(getattr(category_hint, "restricted", False))
    )
    if review_category:
        # Preserve a verified restriction for the inbox and the approval re-check.
        restricted = category_proof and category_proof.verdict == "restricted"
        category = "restricted" if restricted else "unclassified"
        sheet.terms = terms.model_copy(update={"category": category})
        offered = offered.model_copy(update={"category": category})
    # A replacement can be identified even when the creator must review it.
    # Persist that obligation independently of the product code across clarifications.
    if prior and (prior.rejected_product or "category_review" in (prior.review_reasons or [])):
        review_category = True
        sheet.review_reasons = ["category_review"]
    stop, reasons = policy_result(offered, policy, now.date())
    # Decision D1: longer payment terms than the creator's get the creator's own term, stated
    # in the quote. Only a brand that asks again after hearing it goes to the creator, and a
    # package that goes to the creator anyway keeps the brand's term for her to decide.
    # A verified non-negotiable condition already rules out that counter.
    insisted = bool(sheet.mandatory_payment or (prior and prior.payment_countered and restated))
    # A term the creator already approved is hers, never countered back (memory M10).
    approved_quote = (prior.quote or {}) if prior else {}
    approved_term = "payment_terms" in (approved_quote.get("approved_reasons") or ()) and (
        offered.payment_days == (approved_quote.get("offer_terms") or {}).get("payment_days")
    )
    if not stop and reasons == ["payment_terms"] and not (insisted or approved_term):
        payment_counter = offered.payment_days
        offered = offered.model_copy(update={"payment_days": policy["maximum_net_days"]})
        reasons = []
    if stop == "active_conflict":
        ends = conflict_end(offered, policy)
        return result(
            sheet.model_copy(update={"reschedule_after": ends}),
            "declined",
            voice.decline_conflict(ends),
        )
    return Screening(offered, defaults, reasons, review_category, payment_counter), stop


def offer_key(sheet: DealSheet) -> str:
    """The live offer a confirmation belongs to: its id, or its total where none is stored."""
    total = (sheet.quote or {}).get("total")
    return sheet.offer_id or f"total:{total}"


def firm_counter_key(terms: Terms, policy: dict, amount: str) -> str:
    return fingerprint(
        {
            "amount": amount,
            "currency": "USD",
            "terms": terms.model_dump(mode="json", exclude={"brand_amount"}),
            "policy": {key: policy.get(key) for key in ("rates", "rules_version", "policy_version")},
        }
    )


def price(
    source,
    sheet: DealSheet,
    previous: DealSheet,
    reading: TurnReading,
    screening: Screening,
    policy,
    *,
    first_turn,
    scope_request,
    act: str | None = None,
) -> Pricing:
    """Step 5: price the package and apply the brand's budget, ceilings and floors."""
    held_offer = None
    terms, offered = sheet.terms, screening.offered
    reasons = list(screening.reasons)
    if screening.review_category and "category_review" not in reasons:
        reasons.append("category_review")
    stage = price_stage(
        offered, None if first_turn else previous, set(reading.patch), policy, source=source, act=act
    )
    list_quote = compute_quote(offered, policy, 0)
    # A budget at or above the rate card never earns a discount on top of a premium.
    if terms.brand_amount and Decimal(terms.brand_amount) >= Decimal(list_quote["total"]):
        stage = 0
    priced_total = Decimal(compute_quote(offered, policy, stage)["total"])
    published = previous.published_price
    previous_quote = published.quote if published else (previous.quote or {})
    previous_terms = previous.published_terms or previous.terms.model_dump(mode="json")
    current_terms = terms.model_dump(mode="json")
    same_work = all(previous_terms.get(field) == current_terms[field] for field in ESSENTIAL)
    premium = Decimal(previous_quote.get("brand_offer_adjustment", "0")) if same_work else Decimal(0)
    list_total = Decimal(list_quote["total"])
    same_package = package(previous.published_terms) == package(offered.model_dump(mode="json"))
    latest = Decimal(terms.brand_amount or "0")
    target = None
    if not (published or scope_request or reasons or sheet.counter_budget_blocked):
        target = first_counter(offered, latest, policy, source)
    opening_counter = target is not None and target < list_total
    retains_first_counter = bool(
        published and published.first_counter and same_package and stage == published.stage
    )
    if opening_counter:
        stage = 1
        priced_total = target
    elif retains_first_counter:
        priced_total = max(priced_total, min(list_total, Decimal(published.quote["total"])))
    # A discount the brand already negotiated survives a larger package: the new items and
    # rights are added at the rate card, and the earlier discount stays (never below floors).
    carried = carried_discount(previous_quote, offered, policy)
    if carried and (not scope_request or scope_request.get("usage_choice")):
        deepest = Decimal(compute_quote(offered, policy, DEEPEST)["total"])
        priced_total = min(priced_total, max(list_total - carried, deepest))
    highest = Decimal(previous.highest_brand_amount or "0") if same_package else Decimal(0)
    sheet.highest_brand_amount = money(max(highest, latest)) if max(highest, latest) else None
    if not same_package:
        sheet.concession_anchor = None
        sheet.final_countered = None
        sheet.firm_counter_key = None
        sheet.pushed_back = None
    else:
        sheet.final_countered = sheet.final_countered or previous.final_countered
        sheet.firm_counter_key = previous.firm_counter_key if same_work else None
        sheet.pushed_back = sheet.pushed_back or previous.pushed_back
    counter_key = firm_counter_key(offered, policy, terms.brand_amount) if terms.brand_amount else None
    budget = max(latest, highest) if latest else Decimal(0)
    # A figure is a budget for the package it was named for. Measured against that package
    # (not the last quote), it stays stale after the scope grows and then shrinks part-way:
    # 7,000 for an organic video is not a budget for the video with 60 days of ads just
    # because 90 days were on the table in between.
    named_now = "brand_amount" in reading.patch
    if named_now or not sheet.terms.brand_amount:
        sheet.budget_terms = (
            package(offered.model_dump(mode="json")) if sheet.terms.brand_amount else None
        )
    stale_budget = not named_now and scope_grew(offered, sheet.budget_terms or previous.published_terms)
    if scope_request:
        budget_floor = Decimal(scope_request["displayed_total"])
    else:
        budget_floor = Decimal(0) if stale_budget else budget
    amount = max(priced_total + premium, budget_floor)
    if scope_request and scope_request.get("ours"):
        amount = budget_floor
    if not scope_request:
        # A budget above the rate card is not a reason to charge more than the rate card.
        amount = min(amount, max(list_total, priced_total))
    ceiling = published_ceiling(previous_quote, offered, budget)
    if ceiling is not None:
        amount = min(amount, ceiling)

    if (
        published
        and published.quote
        and same_package
        and same_work
        and "brand_amount" in reading.patch
        and terms.brand_amount
        and not (scope_request or reasons or first_turn or terms.noncash_description)
    ):
        # The same package, a new number from the brand: one consistent rule over our last
        # price, whatever words the number came in ("1800?", "we can offer 1,800").
        ask = Decimal(published.quote["total"])
        offer = Decimal(terms.brand_amount)
        offered_before = Decimal(previous.highest_brand_amount or "0")
        anchor = previous.concession_anchor or previous.highest_brand_amount
        if counter_blocked(source, policy) or (offer < offered_before and offered_before >= ask):
            # A step back after we met the brand's offer moves nothing.
            amount = ask
        else:
            firm = firm_offer(source, act)
            repeated = counter_key is not None and counter_key == previous.firm_counter_key
            amount = next_ask(
                list_total,
                floor_total(offered, policy),
                ask,
                offer,
                anchor=Decimal(anchor) if anchor else None,
                firm=firm,
                deepest=Decimal(compute_quote(offered, policy, DEEPEST)["total"]),
                countered=repeated,
            )
            if firm and amount > offer:
                sheet.final_countered = True
                sheet.firm_counter_key = counter_key
        sheet.concession_anchor = money(offer) if amount < ask else anchor
    elif (
        published
        and published.quote
        and same_package
        and same_work
        and "brand_amount" not in reading.patch
        and not (scope_request or reasons or first_turn)
    ):
        amount = held_price(sheet, previous, stage, priced_total)

    amount = capped_by_best_offer(sheet, previous, offered, amount, scope_request or reasons)
    # Publish discounts as a single adjustment against the rate-card breakdown.
    quote = list_quote
    if amount < list_total:
        quote = discounted_quote(list_quote, amount)
    elif amount > list_total:
        quote["brand_offer_adjustment"] = money(amount - list_total)
        quote["total"] = money(amount)
    amount = money(amount)
    quote["offer_terms"] = offered.model_dump(mode="json")
    if terms.noncash_description:
        amount = "0.00"
    elif (
        "brand_amount" in reading.patch
        and terms.brand_amount
        and firm_offer(source, act)
        and Decimal(terms.brand_amount) < floor_total(offered, policy)
    ):
        # Audit plan §5.1: a final offer under the floor is held, never accepted. The price
        # stays, and the brand is offered the creator's decision; only the same final number
        # declared again after that goes to the creator. A lowball (under half the floor)
        # never does.
        offer = Decimal(terms.brand_amount)
        if offer >= floor_total(offered, policy) * LOWBALL_SHARE:
            if same_package and counter_key is not None and counter_key == previous.firm_counter_key:
                amount = terms.brand_amount
                reasons.append("below_floor")
            else:
                sheet.final_countered = True
                sheet.firm_counter_key = counter_key
                held_offer = terms.brand_amount
    return Pricing(
        stage,
        quote,
        amount,
        reasons,
        premium,
        budget,
        stale_budget,
        opening_counter,
        retains_first_counter,
        held_offer,
        bool(sheet.pushed_back),
    )


def revised_price(sheet, amount):
    """A higher brand figure is a proposal. Publish it before seeking assent."""
    quote = sheet["quote"].copy()
    standard = (
        Decimal(quote["total"])
        + Decimal(quote.pop("negotiated_discount", "0"))
        - Decimal(quote.pop("brand_offer_adjustment", "0"))
    )
    quote["total"] = amount
    if Decimal(amount) > standard:
        quote["brand_offer_adjustment"] = money(Decimal(amount) - standard)
    elif Decimal(amount) < standard:
        quote["negotiated_discount"] = money(standard - Decimal(amount))
    quote["offer_terms"] = quote["offer_terms"] | {"brand_amount": amount}
    sheet["terms"] = sheet["terms"] | {"brand_amount": amount}
    sheet["brand"] = sheet["brand"] | {"latest_amount": amount}
    sheet["highest_brand_amount"] = money(
        max(Decimal(amount), Decimal(sheet.get("highest_brand_amount") or 0))
    )
    sheet["quote"] = quote


def published_alternative(alternative: dict | None, published) -> dict | None:
    """The smaller package at the price the brand already saw for it, when that was lower.

    A Reel offered at USD 1,050 is not offered again at USD 1,200 as the way to fit a budget."""
    if not (alternative and published and published.quote.get("offer_terms")):
        return alternative
    seen = published.quote
    if package(seen["offer_terms"]) != package(alternative["offer_terms"]):
        return alternative
    if Decimal(seen["total"]) >= Decimal(alternative["total"]):
        return alternative
    return {**seen, "offer_terms": alternative["offer_terms"]}


def same_package_offer(offer: dict | None, other: dict | None) -> bool:
    """Two offers with the same items, rights and total: the brand's figure may differ."""
    if not offer or not other:
        return False
    keys = ("deliverables", "paid_usage_days", "exclusivity_days")
    left, right = offer.get("offer_terms") or {}, other.get("offer_terms") or {}
    return Decimal(offer["total"]) == Decimal(other["total"]) and all(
        left.get(key) == right.get(key) for key in keys
    )


def cheaper_options(terms: Terms, policy: dict, limit: int = 2) -> list[dict]:
    """Smaller packages to name when the brand objects to the price without a number, at the
    standard rate: organic use only, one unit fewer, or the cheapest other format. Most
    expensive first: the closest to what the brand asked for."""
    if not terms.deliverables or any(rate_for(policy, line.code) is None for line in terms.deliverables):
        return []
    total = Decimal(compute_quote(terms, policy, 0)["total"])
    scopes = []
    if terms.paid_usage_days:
        scopes.append(
            terms.model_copy(
                update={
                    "paid_usage_days": 0,
                    "usage_channel": None,
                    "usage_territory": None,
                    "usage_deliverables": None,
                }
            )
        )
    lines = list(terms.deliverables)
    for index, line in enumerate(lines):
        if line.quantity > 1:
            fewer = [
                *lines[:index],
                line.model_copy(update={"quantity": line.quantity - 1}),
                *lines[index + 1 :],
            ]
            scopes.append(terms.model_copy(update={"deliverables": fewer}))
    if len(lines) > 1:
        for index in range(len(lines)):
            scopes.append(
                terms.model_copy(update={"deliverables": [*lines[:index], *lines[index + 1 :]]})
            )
    if not scopes:
        held = {line.code for line in lines}
        others = sorted(
            (rate_for(policy, code)[0], code)
            for code in policy.get("rates") or {}
            if code not in held and rate_for(policy, code)
        )
        scopes += [
            terms.model_copy(update={"deliverables": [Deliverable(code=code, quantity=1)]})
            for _, code in others[:1]
        ]
    options = []
    for scope in scopes:
        quote = compute_quote(scope, policy, 0)
        if Decimal(quote["total"]) < total:
            quote["offer_terms"] = scope.model_dump(mode="json")
            options.append(quote)
    options.sort(key=lambda quote: Decimal(quote["total"]), reverse=True)
    return options[:limit]


def alternative_stage(pricing: "Pricing") -> int:
    """The concession stage the smaller package is priced at.

    A trade in scope can make a smaller package affordable: "can you do better?" with no new number
    holds the price, so it never cheapens the alternative either (live test, USD 1,200 to 1,135).
    """
    if pricing.first_counter:
        return 0
    # The step a push on the full package earned is not a discount on the smaller one.
    return max(0, pricing.stage - int(pricing.pushed))


def scope_alternative(
    terms: Terms, policy: dict, stage: int, budget: Decimal, *, premium=Decimal(0), previous=None
):
    """The best smaller package for a budget under the price (audit plan §5.2, N6).

    Every sub-package is considered: fewer units of any line, fewer started 30-day periods of
    paid usage, less exclusivity. Each is priced at the brand's current concession stage, and
    the one with the highest total at or under the budget wins, provided it is at least
    ``ALTERNATIVE_FIT`` of the budget: offering much less for nearly the same money teaches
    brands to lowball, and a package far under the budget is not an answer to it. A smaller
    package is offered at its own price, never raised to the budget.
    """
    lines = list(terms.deliverables)
    unit_options = [range(line.quantity, -1, -1) for line in lines]

    def shorter(days: int | None) -> list[int]:
        # Rights are priced per started 30-day period: 61 days, then 60, 30 and none.
        if not days:
            return [0]
        return list(dict.fromkeys([days, *range((days - 1) // 30 * 30, -1, -30)]))

    usage_options = shorter(terms.paid_usage_days)
    exclusivity_options = shorter(terms.exclusivity_days)
    combinations = len(usage_options) * len(exclusivity_options)
    for options in unit_options:
        combinations *= len(options)
    if combinations > ALTERNATIVE_SEARCH_LIMIT:
        # A very large package: look one unit of one line at a time instead.
        unit_options = [range(line.quantity, max(line.quantity - 1, 0) - 1, -1) for line in lines]

    best, best_key = None, None
    for quantities in itertools.product(*unit_options):
        kept = [
            line.model_copy(update={"quantity": quantity})
            for line, quantity in zip(lines, quantities, strict=True)
            if quantity
        ]
        if not kept:
            continue
        for usage_days in usage_options:
            for exclusivity_days in exclusivity_options:
                smaller = (
                    tuple(quantities) != tuple(line.quantity for line in lines)
                    or usage_days != (terms.paid_usage_days or 0)
                    or exclusivity_days != (terms.exclusivity_days or 0)
                )
                if not smaller:
                    continue
                updates = {
                    "deliverables": kept,
                    "paid_usage_days": usage_days,
                    "exclusivity_days": exclusivity_days,
                }
                if not usage_days:
                    updates |= {
                        "usage_channel": None,
                        "usage_territory": None,
                        "usage_deliverables": None,
                    }
                scope = terms.model_copy(update=updates)
                if scope.usage_deliverables:
                    codes = {line.code for line in kept}
                    scoped = [code for code in scope.usage_deliverables if code in codes]
                    scope = scope.model_copy(update={"usage_deliverables": scoped or None})
                # A scope reduction is a new offer. Stop at the first affordable
                # authorized price instead of copying a larger package's discount.
                for step in range(stage + 1):
                    quote = round_offer(compute_quote(scope, policy, step), scope, policy)
                    if Decimal(quote["total"]) + premium <= budget:
                        break
                # A concession on the full package does not renegotiate an existing
                # alternative. Reproduce its price under today's policy before ranking.
                if previous and package(previous.get("offer_terms")) == package(
                    scope.model_dump(mode="json")
                ):
                    for prior_stage in range(DEEPEST + 1):
                        prior = round_offer(compute_quote(scope, policy, prior_stage), scope, policy)
                        if Decimal(prior["total"]) + premium == Decimal(previous["total"]):
                            quote = prior
                            break
                total = Decimal(quote["total"]) + premium
                if not budget * ALTERNATIVE_FIT <= total <= budget:
                    continue
                # Highest total first; on a tie, keep more units, then more rights.
                key = (total, sum(quantities), usage_days, exclusivity_days)
                if best_key is None or key > best_key:
                    if premium:
                        quote["total"] = money(total)
                        quote["brand_offer_adjustment"] = money(premium)
                    quote["offer_terms"] = scope.model_dump(mode="json")
                    best, best_key = quote, key
    return best
