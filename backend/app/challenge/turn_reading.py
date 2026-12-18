"""Read brand evidence and update the working deal sheet."""

import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .conflicts import Conflicts, find_conflicts, stated_counts
from .contract import contract_target
from .deal_sheet import (
    BrandBudget,
    DealSheet,
    Evidence,
    FirstOffer,
    PendingQuestion,
    PendingRequirement,
)
from .dialog import package_question
from .evidence import supports_amount
from .fields import FieldIssue, nonexistent_date
from .grammar.categories import replacement_product
from .grammar.common import current_message_text, first_match
from .grammar.dates import publication_date_supported
from .grammar.deliverables import LINE_PATTERNS, alternative_formats, detect_deliverables
from .grammar.intent import (
    CREATOR_DEAL_CLAIM,
    FORGED_APPROVAL,
    SPAM,
    is_assent_only,
    looks_like_nonsense,
    objects_to_price,
    rights_transfer,
)
from .grammar.money import injected_spans
from .grammar.numbers import spoken_amounts
from .languages import SUPPORTED_LANGUAGES, content_languages
from .reader import (
    NOT_A_NOTE,
    TERM_TOKENS,
    ModelReading,
    amount_in,
    merge_fields,
    merge_reading,
    names_no_amount,
    off_the_deal,
    pending_requirements,
    uncovered_terms,
)
from .terms import (
    MAX_RIGHTS_DAYS,
    PAID_USAGE_WORDS,
    Terms,
    acceptance_is_blocked,
    acceptance_target,
    brand_reply_language,
    chat_language,
    comparable_term,
    normalize_swaps,
    parse_scope_edit,
    read_references,
    settle_corrections,
    term_patch,
)
from .turn_common import (
    INFORMATION_EDIT,
    bare_counter,
    model_act,
    money,
    names_other_amount,
    question_sentences,
    quoted_in,
    result,
    score,
)
from .voice import Voice


@dataclass
class TurnReading:
    """What one brand message changes, before any policy or pricing is applied."""

    patch: dict[str, tuple[Any, str]]
    unresolved: set[str]
    # The package question still open after this message (see dialog.py).
    package_question: PendingQuestion | None
    zero_budget: bool
    # Why an open field could not be used: shown in the next question (see fields.py).
    issues: dict = dataclass_field(default_factory=dict)
    # The brief's content notes in the brand's words (R11): shown back, never priced.
    brief_notes: list = dataclass_field(default_factory=list)
    # Open fields this message closes without a value (an unconfirmed reading left unanswered).
    settled: set = dataclass_field(default_factory=set)
    # How the message left the package question that was pending, and that question.
    package_exit: str | None = None
    package_left: PendingQuestion | None = None


COMPENSATION_FIELDS = {"brand_amount", "noncash_description"}


@dataclass(frozen=True)
class TermDiff:
    new: dict[str, Any]
    same: dict[str, Any]
    unreadable: set[str]
    compensation_changed: bool
    # A bare period ("45 days") that matches nothing on the offer: the next reply asks which.
    bare_period: int | None = None


def diff_against_offer(reading: TurnReading, offer_terms: dict | None, source: str) -> TermDiff:
    """Compare this turn's evidence with the package the brand was offered."""
    baseline = offer_terms or {}
    new: dict[str, Any] = {}
    same: dict[str, Any] = {}
    unreadable = set(reading.unresolved)
    compensation_changed = False
    for field, (value, _) in reading.patch.items():
        if field in unreadable:
            continue
        expected = comparable_term(field, baseline.get(field)) if offer_terms is not None else None
        value = comparable_term(field, value)
        if field in COMPENSATION_FIELDS:
            compensation_changed |= value != expected
        else:
            (same if value == expected else new)[field] = value
    bare_period = None
    if offer_terms and not (unreadable or new or same or compensation_changed):
        # "30 days, as I said.": a period with no label is compared with the offer before it
        # can count as a change nobody understood. One that is already there is a restatement.
        text = current_message_text(source)
        restated, unknown = restated_periods(text, baseline)
        if (restated or unknown) and not first_match(TERM_TOKENS, BARE_PERIOD.sub(" ", text)):
            if unknown:
                unreadable.add("terms")
                bare_period = unknown[0]
            else:
                same.update(restated)
            return TermDiff(new, same, unreadable, compensation_changed, bare_period)
    if (
        offer_terms
        and not unreadable
        and (
            uncovered_terms(source, baseline | new | same)
            or (not (new or same or compensation_changed) and first_match(TERM_TOKENS, source))
        )
    ):
        unreadable.add("terms")
    return TermDiff(new, same, unreadable, compensation_changed)


BARE_PERIOD = re.compile(r"\b([0-9]{1,4})\s*[- ]?\s*(days?|d[ií]as|months?|mes(?:es)?)\b", re.IGNORECASE)


PERIOD_FIELDS = ("paid_usage_days", "exclusivity_days", "payment_days")


def restated_periods(text: str, offer_terms: dict) -> tuple[dict[str, int], list[int]]:
    """Bare periods in the message: those the offer already has, by field, and those it does not."""
    restated: dict[str, int] = {}
    unknown: list[int] = []
    for match in BARE_PERIOD.finditer(text):
        days = int(match[1]) * (30 if match[2].casefold().startswith("m") else 1)
        fields = [field for field in PERIOD_FIELDS if (offer_terms.get(field) or 0) == days]
        if fields:
            restated.update(dict.fromkeys(fields, days))
        elif days not in unknown:
            unknown.append(days)
    return restated, unknown


def take_last_word(patch: dict, unresolved: set, conflicts: Conflicts) -> None:
    """Each term the message states twice takes the value stated last (see conflicts.py)."""
    for name in conflicts.fields - {"deliverables"}:
        value, quote = conflicts.last(name)
        patch[name] = (value, quote)
        unresolved.discard(name)
        if name == "brand_amount":
            patch["noncash_description"] = (None, quote)
        elif value == 0:
            for related in ("usage_channel", "usage_territory", "usage_deliverables"):
                patch[related] = (None, quote)
    if "deliverables" not in conflicts.fields:
        return
    last = conflicts.last_counts()
    quote = next(reversed(last.values()))[1]
    if "deliverables" in patch:
        lines = [
            {**line, "quantity": last[line["code"]][0]} if line["code"] in last else line
            for line in patch["deliverables"][0]
        ]
        lines += [
            {"code": code, "quantity": count}
            for code, (count, _) in last.items()
            if code not in {line["code"] for line in lines}
        ]
    else:
        lines = [
            {"code": code, "quantity": values[-1][0]}
            for code, values in stated_counts(conflicts.text).items()
        ]
    patch["deliverables"] = (lines, quote)
    unresolved.discard("deliverables")


def confirms(source: str) -> bool:
    """A plain yes to a confirming question."""
    text = current_message_text(source).casefold().replace("’", "'").strip(" .!¡")
    return is_assent_only(source) or bool(
        re.fullmatch(
            r"(?:yes|yeah|yep|right|correct|exactly|that's right|that's correct|s[ií]|exacto"
            r"|correcto|as[ií] es|eso)(?:[,!. ]+(?:thanks|thank you|gracias|please|por favor))?",
            text,
        )
    )


def uncounted_format(source: str, policy: dict) -> str | None:
    """The creator's format the message names with no count and nothing else ("some YouTube
    Shorts"): the only package that is a format without a quantity."""
    lines, ambiguous = detect_deliverables(source)
    if lines or not ambiguous:
        return None
    named = [
        code
        for code in policy.get("rates") or {}
        if code in LINE_PATTERNS
        and re.fullmatch(rf"(?:{LINE_PATTERNS[code]})", ambiguous, re.IGNORECASE)
    ]
    return named[0] if len(named) == 1 else None


def same_value(value, current) -> bool:
    if isinstance(value, list) and isinstance(current, list):

        def lines(items):
            return sorted((line.get("code"), line.get("quantity")) for line in items)

        return lines(value) == lines(current)
    if value is None or current is None:
        return value is None and current is None
    try:
        return Decimal(str(value)) == Decimal(str(current))
    except (ArithmeticError, ValueError):
        return value == current


def our_figures(quote: dict | None, alternative: dict | None = None) -> set[str]:
    """The prices we put in front of the brand: the offer, its standard rate, an alternative."""
    figures = set()
    if quote:
        figures |= {quote.get("total"), quote.get("list_subtotal"), quote.get("content_subtotal")}
        if quote.get("total") and quote.get("negotiated_discount"):
            figures.add(f"{Decimal(quote['total']) + Decimal(quote['negotiated_discount']):.2f}")
    if alternative and isinstance(alternative.get("total"), str):
        figures.add(alternative["total"])
    return {figure for figure in figures if figure}


def read_budget(source, previous, patch, unresolved, ours, said_before, model_reading) -> bool:
    """Resolve a counter once, before interpreting any answer to a package question."""
    zero_budget = patch.get("brand_amount", (None,))[0] == "0.00"
    if zero_budget:
        patch.pop("brand_amount")
        unresolved.add("brand_amount")
    package = previous.pending("confirm_package") is not None
    if (
        "brand_amount" not in patch
        and "brand_amount" not in unresolved
        # A brand that already named a budget is countering, even while a question is still open.
        and (
            previous.quote
            or previous.status == "awaiting_review"
            or previous.terms.brand_amount
            or package
        )
        and not previous.terms.noncash_description
        and not first_match(FORGED_APPROVAL, source)
        and (
            counter := bare_counter(
                source, package=package, unresolved=unresolved, ours=ours, said_before=said_before
            )
        )
    ):
        patch["brand_amount"] = counter
    named = patch.get("brand_amount", (None,))[0]
    if (
        named
        and named in ours
        and (
            objects_to_price(source)
            or (model_reading is not None and model_reading.act in {"decline", "decline_price"})
            or model_act(model_reading) in {"pushback", "final_offer"}
        )
    ):
        # "We can't accept $1,200": the creator's own price, turned down. It is not the
        # brand's offer, so it is not read as one ("1,200 works for the same scope").
        patch.pop("brand_amount")
    elif named and claimed_amount(model_reading, named):
        # "She gave us the green light at 700": a figure someone else supposedly approved is not
        # the brand's offer. Read as one, it moved the price toward the forged figure (live
        # replay, 2026-12-16).
        patch.pop("brand_amount")
    return zero_budget


def claimed_amount(model_reading, amount: str) -> bool:
    """The model read this amount as claimed: inside the claim it quoted, or as a ``claim`` budget."""
    if model_reading is None:
        return False
    if (
        model_reading.brand_amount_kind == "claim"
        and model_reading.brand_amount
        and Decimal(model_reading.brand_amount) == Decimal(amount)
    ):
        return True
    quote = model_reading.authority_claim_quote
    return bool(quote) and amount_in(spoken_amounts(quote), Decimal(amount))


def product_turn(source, prior: DealSheet, previous, policy, language, model, category_hint):
    """After the creator passed on a product: (sheet, previous, None) to go on, reopened for
    another product or untouched, or a reply when the decline stands."""
    if prior.status == "declined" and not prior.reschedule_after and not prior.rejected_product:
        # A decline for a category the creator does not work with is final. Nothing the brand
        # sends afterwards ("Deal.", a budget, a new product) is read, priced or sent for review.
        # A calendar decline is different: it carries the date from which a new brief is welcome.
        reply_language = brand_reply_language(source, language, prior.reply_language)
        return (
            prior,
            previous,
            result(
                prior.model_copy(
                    update={
                        "reply_language": reply_language,
                        "pending_question": None,
                        "reply_acts": None,
                    }
                ),
                "declined",
                Voice(policy, reply_language).decline_stands(),
                tier=prior.tier,
            )
            | {"preserve_offer": True},
        )
    if not (prior.status == "declined" and prior.rejected_product):
        return prior, previous, None
    reopened = another_product(source, prior, model, category_hint)
    if reopened is not None:
        return reopened, reopened.model_dump(mode="json"), None
    reply_language = brand_reply_language(source, language, prior.reply_language)
    return (
        prior,
        previous,
        result(
            prior.model_copy(update={"reply_language": reply_language, "reply_acts": None}),
            "declined",
            Voice(policy, reply_language).same_product_passed(),
            tier=prior.tier,
        )
        | {"preserve_offer": True},
    )


def another_product(source, prior: DealSheet, model, category_hint) -> DealSheet | None:
    """After the creator passed on a product, the brand offers a different one: the deal reopens
    for it with everything else as it stood, and the new product is screened like any other.

    Which product the message is about is the model's reading (its category and the brand's
    words for it), with the grammar's hint where no model read. The same product, or none,
    leaves the decline standing.
    """
    rejected = prior.rejected_product or {}
    code, words = None, ""
    if model is not None and model.category:
        code, words = model.category, model.category_quote or ""
    elif category_hint and getattr(category_hint, "category", None):
        code, words = category_hint.category, getattr(category_hint, "span", "") or ""
    if not code:
        return None
    proof = model.category_proof if model else None
    change = bool(
        model
        and model.full_package
        and model.act == "change"
        and proof
        and proof.source_id is not None
        and proof.verdict == "grounded"
        and proof.evidence == words
    )
    replacement = replacement_product(
        source, rejected, words, grounded_change=change, grounded_code=code if change else None
    )
    if not replacement:
        return None
    terms = prior.terms.model_copy(update={"category": None})
    return prior.model_copy(
        update={
            "status": "clarifying",
            "terms": terms,
            "quote": None,
            "valid_until": None,
            "rejected_offer": None,
            # The transition retains the rejection through screening only.
            "rejected_product": rejected if replacement == "review" else None,
        }
    )


def model_judges_money(patch, unresolved, model, previous, zero_budget) -> tuple[bool, bool]:
    """What the model understood the message to be decides whether a pattern may read money in it.

    Returns (off the deal, zero budget). Spam mid-deal, or a message the model read as asking or
    doing something else with no amount in it, keeps no figure the patterns found.
    """
    off_deal = off_the_deal(model, quoted=bool(previous.quote))
    if off_deal or names_no_amount(model):
        patch.pop("brand_amount", None)
        patch.pop("noncash_description", None)
        unresolved.discard("brand_amount")
        zero_budget = False
    return off_deal, zero_budget


def reconcile_counts(source, previous, model, patch, unresolved, issues):
    """An endpoint is not a selection. A bare answer needs one known open format."""
    choices = alternative_formats(settle_corrections(source))
    pending = previous.field_issues.get("deliverables")
    if choices:
        patch.pop("deliverables", None)
        unresolved.add("deliverables")
        if (
            len(choices) == 1
            and not previous.terms.deliverables
            and not previous.scope_gap
            and not (model and any(item.open == "format" for item in model.unclear_items))
        ):
            issues["deliverables"] = FieldIssue(reason="open_quantity", text=next(iter(choices)))
    elif (
        pending
        and pending.reason == "open_quantity"
        and model
        and model.count_answer
        and not previous.scope_gap
        and not previous.terms.deliverables
    ):
        code, count = model.count_answer
        if pending.text == code:
            patch["deliverables"] = ([{"code": code, "quantity": count}], source)
            unresolved.discard("deliverables")


def preserve_queried_rights(source, model, patch, unresolved, issues):
    """Ignore duration gaps inferred solely from a question about the standing offer."""
    # A turn can mix a claim, a question and an edit. Only the cited
    # informational spans are read-only, independently of the overall act.
    informative = model.offer_quotes + model.option_quotes + model.price_quotes
    if not informative and model.act != "question":
        return
    outside = source
    for question, _ in question_sentences(source):
        if first_match(INFORMATION_EDIT, question):
            continue
        if not quoted_in(question, informative) and (
            model.act != "question"
            or (model.question_quotes and not quoted_in(question, model.question_quotes))
        ):
            continue
        outside = outside.replace(question, "", 1)
    for field, pattern in (
        ("paid_usage_days", PAID_USAGE_WORDS),
        ("exclusivity_days", r"\bexclusiv(?:ity|idad)\b"),
    ):
        if (
            field in patch
            or field in issues
            or field in model.unverified_periods
            or not first_match(pattern, source)
            or first_match(pattern, outside)
        ):
            continue
        unresolved.discard(field)
        # A question can also trigger inferred channel and territory
        # edits. Keep any evidence independently stated outside it.
        if field == "paid_usage_days":
            for key in ("usage_channel", "usage_territory"):
                if key in patch and patch[key][1].casefold() not in outside.casefold():
                    patch.pop(key)


def reconcile_usage_confirmation(source, previous, base, patch, unresolved, issues):
    """Settle or discard a pending usage interpretation after one follow-up."""
    unconfirmed = issues.get("paid_usage_days")
    if (
        unconfirmed
        and unconfirmed.reason == "unconfirmed_reading"
        and unconfirmed.value
        and int(unconfirmed.value) == (base.get("paid_usage_days") or 0)
    ):
        # The model read the period the deal already has: there is nothing to confirm.
        issues.pop("paid_usage_days")
        unresolved.discard("paid_usage_days")
    settled: set[str] = set()
    confirming = previous.field_issues.get("paid_usage_days")
    if (
        confirming
        and confirming.reason == "unconfirmed_reading"
        and confirming.value
        and "paid_usage_days" not in patch
    ):
        if confirms(source):
            # "60 days of paid usage, right?" "Yes.": the model's reading, now the brand's.
            patch["paid_usage_days"] = (int(confirming.value), source)
            if not base.get("usage_channel") and "usage_channel" not in patch:
                patch["usage_channel"] = ("direct", source)
            unresolved.discard("paid_usage_days")
        elif "paid_usage_days" not in issues:
            # Asked once and the brand moved on without a yes: the reading is dropped and the
            # period on the deal stands. Asking again every turn would stall the negotiation.
            settled.add("paid_usage_days")
    return settled


def apply_short_answers(source, previous, patch, unresolved):
    """Corroborate a bare language or duration against the outstanding question."""
    if (
        previous.terms.deliverables
        and not previous.terms.content_language
        and not chat_language(source)
        and ("content_language" not in patch and "content_language" not in unresolved)
    ):
        # The agent asked for the language and the brand answers "English, March 10": a bare
        # language name is the answer, unless it describes the audience or the market.
        named = {
            ("es" if word.casefold().startswith(("span", "esp", "cast")) else "en"): word
            for word in re.findall(
                r"\b(English|Spanish|ingl[eé]s|espa[ñn]ol|castellano)\b"
                r"(?![- ]?(?:speaking|speakers|audience|market|subtitles|captions|hablante))",
                source,
                re.IGNORECASE,
            )
        }
        if len(named) == 1:
            code, word = next(iter(named.items()))
            patch["content_language"] = (code, word)
    asked = set(previous.unresolved) & {"paid_usage_days", "exclusivity_days"}
    if len(asked) == 1 and not (asked & (patch.keys() | unresolved)):
        # The agent asked for one period and the brand answers "60 days": that is the answer.
        field = next(iter(asked))
        periods = {
            int(match[1]): match
            for match in re.finditer(
                r"\b([0-9]{1,4})\s*[- ]?\s*(?:days?|d[ií]as)\b", source, re.IGNORECASE
            )
        }
        if len(periods) == 1 and "payment_days" not in patch:
            days, match = next(iter(periods.items()))
            if days <= MAX_RIGHTS_DAYS:
                patch[field] = (days, match.group(0))


def discard_unsupported_amount(source, patch):
    """Remove an unsupported amount together with any dependent noncash reset."""
    if candidate := patch.get("brand_amount"):
        value, quote = candidate
        if value and not supports_amount(source, value, quote):
            patch.pop("brand_amount")
            if patch.get("noncash_description") == (None, quote):
                patch.pop("noncash_description")


def read_turn(
    source: str,
    source_id: int,
    previous: DealSheet,
    *,
    category_hint,
    scope_request,
    today=None,
    model_reading: ModelReading | None = None,
    offered: set[str] | None = None,
) -> TurnReading:
    """Step 1: read the brand's message into a patch of terms, each with its quoted span."""
    source = normalize_swaps(source)
    base = previous.terms.model_dump(mode="json")
    current_terms = previous.terms if "terms" in previous.model_fields_set else None
    published = previous.published_terms
    offer_terms = Terms.model_validate(published) if published else None
    original_items = previous.opening_deliverables
    original_terms = Terms(deliverables=original_items) if original_items else None
    # The package the brand is talking about: what it last asked for, or the published offer.
    package_text, _, _ = read_references(source, current_terms or offer_terms)
    scope_edit = parse_scope_edit(settle_corrections(package_text), current_terms or offer_terms)
    ours = our_figures(previous.quote, previous.scope_alternative) | set(previous.quoted)
    # "You said 5,300 and I said 4,200. At 4,600 we close": next to a new figure, the brand's
    # own earlier one is history, like ours.
    said_before = {
        money(Decimal(str(amount)))
        for amount in (
            previous.brand.first_amount,
            previous.brand.latest_amount,
            previous.terms.brand_amount,
        )
        if amount
    }
    patch, unresolved = term_patch(
        source,
        category_hint,
        current=current_terms,
        offer=offer_terms,
        original=original_terms,
        scope_edit=scope_edit,
        today=today,
        # An opening brief's approximate budget is its starting point, not a counter to concede to.
        opening=previous.quote is None,
        ours=ours,
        said_before=said_before,
    )
    # A term the brand states twice in the message ("1,000. No, 1,100"): its last word counts.
    priced = bool(previous.quote or previous.status == "awaiting_review" or previous.terms.brand_amount)
    conflicts = (
        Conflicts()
        if scope_request
        else find_conflicts(source, priced=priced, ours=ours, said_before=said_before)
    )
    if "brand_amount" in patch and "brand_amount" not in unresolved:
        # The money grammar already told the offer from past or other figures in the message.
        conflicts.amounts = []
    take_last_word(patch, unresolved, conflicts)
    grammar_read = set(patch)
    if model_reading and not scope_request:
        # A format the creator doesn't offer was never on the table: a pick after the menu replaces
        # it rather than joining it ("a tiktok video" after "no dedicated YouTube videos").
        current_items = [
            line.model_dump(mode="json")
            for line in (current_terms or offer_terms or Terms()).deliverables
            if not offered or line.code in offered
        ]
        if previous.pending("confirm_package"):
            # Only the money grammar can confirm a package total. A model echoing the
            # standing scope must also leave explicit counts and ambiguous edits intact.
            protected = {"brand_amount": None}
            if "deliverables" in patch or "deliverables" in unresolved:
                protected["deliverables"] = None
            model_reading = model_reading.model_copy(update=protected)
        merge_reading(patch, unresolved, model_reading, current_items, conflicts)
    issues: dict[str, FieldIssue] = {}
    if "publication_date" in unresolved and (problem := nonexistent_date(source, today or date.today())):
        issues["publication_date"] = problem
    if model_reading and not scope_request:
        merge_fields(patch, unresolved, issues, model_reading)
        for field in set(patch) - grammar_read:
            # The model restating a term as it already stands ("Fine, 1,050 works for us" read
            # as the same Reel, organic) is not a change: only a different value enters the patch.
            if field == "deliverables" and model_reading.act == "accept" and model_reading.full_package:
                continue
            if same_value(patch[field][0], base.get(field)):
                patch.pop(field)
    if (
        not scope_request
        and "content_language" not in patch
        and "content_language" not in issues
        and (
            other := {
                code: words
                for code, words in content_languages(source).items()
                if code not in SUPPORTED_LANGUAGES
            }
        )
    ):
        # "1 Reel in Portuguese" with no model read, or one that missed it: say it can't be
        # made in that language instead of asking for a language as if none was given.
        code, words = next(iter(other.items()))
        unresolved.add("content_language")
        issues["content_language"] = FieldIssue(
            reason="unsupported_language", text=words[:120], value=code
        )
    if not scope_request:
        reconcile_counts(source, previous, model_reading, patch, unresolved, issues)
        if previous.quote and model_reading:
            preserve_queried_rights(source, model_reading, patch, unresolved, issues)
    settled = reconcile_usage_confirmation(source, previous, base, patch, unresolved, issues)
    zero_budget = read_budget(source, previous, patch, unresolved, ours, said_before, model_reading)
    judged = None if scope_request or previous.pending("confirm_package") else model_reading
    off_deal, zero_budget = model_judges_money(patch, unresolved, judged, previous, zero_budget)
    discard_unsupported_amount(source, patch)
    apply_short_answers(source, previous, patch, unresolved)
    if scope_request:
        selected = Terms.model_validate(scope_request["terms"]).model_dump(mode="json")
        patch = {field: (value, source) for field, value in selected.items() if base.get(field) != value}
        unresolved = set()
    package = package_question(source, previous, patch, unresolved, scope_edit)
    if question := package.question:
        # A conditional package is restated for confirmation, never applied on its own.
        patch.pop("deliverables", None)
        for field in question.proposed_terms or {}:
            patch.pop(field, None)
        unresolved.add("deliverables")
        if patch.get("brand_amount", (None,))[0] in (None, question.amount):
            patch.pop("brand_amount", None)
            unresolved.add("brand_amount")
    issues = {key: value for key, value in issues.items() if key in unresolved}
    notes = [
        *labeled_notes(source),
        *(model_reading.brief_notes if model_reading else ()),
        *hashtags(source),
    ]
    if off_deal:
        # Spam mid-deal: no term, question or note is read out of it.
        return TurnReading({}, set(), question, False, {})
    return TurnReading(
        patch,
        unresolved,
        question,
        zero_budget,
        issues,
        brief_notes=notes,
        settled=settled | package.settled,
        package_exit=package.exit,
        package_left=package.left,
    )


def update_sheet(
    previous: DealSheet, reading: TurnReading, source_id: int, language: str, now: datetime
) -> DealSheet:
    """Step 2: apply the patch, record evidence, and keep the uplift baseline."""
    base = previous.terms.model_dump(mode="json")
    evidence = dict(previous.evidence)
    for key, (value, span) in reading.patch.items():
        base[key] = value
        evidence[key] = Evidence(message_id=source_id, text=span)
    unresolved = (set(previous.unresolved) - reading.patch.keys() - reading.settled) | reading.unresolved
    terms = Terms.model_validate(base)
    if terms.publication_date and not publication_date_supported(terms.publication_date, now.date()):
        unresolved.add("publication_date")
    first_offer = previous.first_offer
    if (
        first_offer is None
        and not previous.baseline_frozen
        and not previous.brand.first_amount
        and reading.patch.get("brand_amount")
        and terms.brand_amount
    ):
        first_offer = FirstOffer(
            amount=terms.brand_amount,
            terms={
                key: value
                for key, value in terms.model_dump(mode="json").items()
                if key not in unresolved
            },
        )
    original_items = previous.opening_deliverables
    return DealSheet(
        terms=terms,
        first_offer=first_offer,
        quoted=sorted(set(previous.quoted) | our_figures(previous.quote, previous.scope_alternative)),
        baseline_frozen=previous.baseline_frozen,
        reply_language=language,
        brand=BrandBudget(
            first_amount=previous.brand.first_amount or terms.brand_amount,
            latest_amount=terms.brand_amount,
            product_only=bool(terms.noncash_description),
        ),
        evidence=evidence,
        score=score(terms),
        unresolved=sorted(unresolved),
        category_asked=previous.category_asked,
        asked=dict(previous.asked),
        field_issues={
            key: issue
            for key, issue in (previous.field_issues | reading.issues).items()
            if key in unresolved and (key in reading.issues or key not in reading.patch)
        },
        last_asked=previous.last_asked,
        original_deliverables=(original_items or terms.deliverables)
        if original_items or terms.deliverables
        else None,
        last_published_terms=previous.published_terms,
        last_published_price=previous.published_price,
        highest_brand_amount=previous.highest_brand_amount,
        budget_terms=previous.budget_terms,
        concession_anchor=previous.concession_anchor,
        agreed_amount=previous.agreed_amount,
        brief_notes=keep_notes(previous.brief_notes, reading.brief_notes),
    )


BRIEF_NOTES_KEPT = 5


def hashtags(source: str) -> list[str]:
    """Hashtags the brand asks for ("#GameDayDeals"): a content note read by code."""
    return list(
        dict.fromkeys(re.findall(r"(?<![\w#])#[A-Za-z][\w]{1,40}", current_message_text(source)))
    )


NOTE_LABEL = re.compile(
    r"\b(?:key\s+)?(?:talking points?|key messages?|messaging|call to action|CTA|mensajes? clave"
    r"|puntos? clave|llamado a la acci[óo]n)\s*[:\-–]\s*(?P<note>[^.!?\n]{3,200})",
    re.IGNORECASE,
)


def labeled_notes(source: str) -> list[str]:
    """Content asks the brand labels ("Key talking point: the shoe is made from recycled
    plastic, please mention that"): a content note read by code, without the request around it."""
    found = []
    for match in NOTE_LABEL.finditer(current_message_text(source)):
        note = re.sub(
            r",?\s*(?:please|por favor)\s+(?:mention|include|say|mencion\w*|inclu\w*)\b.*$",
            "",
            match["note"],
            flags=re.IGNORECASE,
        ).strip(" ,;:")
        if len(note) >= 3 and not first_match(NOT_A_NOTE, note):
            found.append(note[:120])
    return found


def keep_notes(kept: list[str] | None, new: list[str]) -> list[str] | None:
    """The first five content notes of the thread, each once, case aside."""
    notes = list(kept or ())
    seen = {note.casefold() for note in notes}
    for note in new:
        if note.casefold() not in seen and len(notes) < BRIEF_NOTES_KEPT:
            notes.append(note)
            seen.add(note.casefold())
    return notes or None


def is_filtered(source: str, previous: DealSheet, reading: TurnReading, intent) -> bool:
    """Step 3a: spam and nonsense never reach pricing.

    A conversation that already has a quote is kept: a stray message mid-negotiation gets a
    question, not a filter. The model's spam reading alone never drops a message that claims
    the creator's approval or asks for their quote, rate or floor: an authority injection
    still gets a guarded reply. Nor does it drop a reply the agent is waiting for: after it
    asked something ("¿Y dónde sería?" after a request for the event's place), a short
    follow-up is part of the conversation, whatever a small model calls it.
    """
    if previous.quote:
        return False
    # A short follow-up, not any message: a long pitch the model calls spam is still filtered.
    awaiting = len(current_message_text(source).split()) <= 12 and bool(
        previous.last_asked or previous.pending_question or previous.pending_requirements
    )
    model_spam = (
        intent in {"spam", "nonsense"}
        and not awaiting
        and not (reading.patch.keys() & {"deliverables", "publication_date", "category"})
        and not first_match(CREATOR_DEAL_CLAIM, source)
    )
    return bool(
        first_match(SPAM, source)
        or model_spam
        or (looks_like_nonsense(source) and not reading.patch and not reading.unresolved)
    )


def turn_target(source, previous, prior: DealSheet, asked_for, contract_acts) -> str | None:
    """Whether the turn accepts an offer: the grammar's acceptance target, or the contract's when
    it read the turn (``contract_acts``, READING_CONTRACT=on; None leaves it to the grammar).
    Nothing closes while a package, a request or a scope question is open."""
    if (
        asked_for
        or prior.pending("confirm_package")
        or prior.pending("choose_usage")
        or prior.pending_requirements
    ):
        return None
    target = acceptance_target(source, previous)
    if contract_acts is None or prior.status != "quoted":
        return target
    decided = contract_target(contract_acts, target)
    total = (prior.quote or {}).get("total")
    if decided in {"offer", "alternative"} and (
        acceptance_is_blocked(source) or (decided == "offer" and names_other_amount(source, total))
    ):
        # The contract may withhold a yes, never push one through what code refuses: an
        # injected approval, a condition, or a figure other than the offer's ("Yes, 800 is our
        # final number") leave the turn to the grammar, as with the contract off.
        return target
    return decided


def commercial_requirements(source, source_id, prior, model_reading):
    requirements = pending_requirements(source, source_id, prior.pending_requirements, model_reading)
    # A counter contingent on ownership must be clarified before publishing a
    # cheaper license-only package. Use the same path as a checked reader request.
    if prior.published_terms and not requirements and "ownership" in rights_transfer(source):
        mandate = first_match(
            r"\b(?:need|require|must have|necesitamos|exigimos)\s+(?:full |complete |la )?(ownership|propiedad)\b",
            source,
        )
        if mandate and not injected_spans(source):
            requirements.append(
                PendingRequirement(
                    kind="other", evidence=Evidence(message_id=source_id, text=mandate[1])
                )
            )
    return requirements
