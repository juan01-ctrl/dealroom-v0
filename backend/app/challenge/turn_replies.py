"""Compose the code-owned reply to each kind of turn."""

import re
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import date, datetime, timedelta
from decimal import Decimal

from .conditions import same_offer
from .deal_sheet import (
    DealSheet,
    Evidence,
    PendingQuestion,
    PendingRequirement,
)
from .evidence import comparison_amount
from .grammar.categories import (
    named_product,
)
from .grammar.common import current_message_text, first_match
from .grammar.dates import date_evidence, publication_date_supported, vague_timing
from .grammar.deliverables import detect_deliverables
from .grammar.intent import (
    ACCEPTANCE,
    CONDITIONAL,
    CREATOR_DEAL_CLAIM,
    FORGED_APPROVAL,
    NOT_ACCEPTANCE,
    acknowledgment_language,
    assent_clauses,
    contains_assent,
    content_claims,
    is_assent_only,
    is_short_assent,
    rights_transfer,
)
from .grammar.money import injected_spans
from .grammar.numbers import spoken_amounts
from .reader import (
    ASK_CREATOR,
    EVENT_CUE,
    EXCLUSIVE,
    ModelReading,
    amount_in,
    event_details,
    refusal_topic,
    requirement_stance,
)
from .scope_coverage import assess_scope, extend_scope, item_request, needs_check, resolves_scope
from .terms import (
    Deliverable,
    Terms,
    acceptance_is_blocked,
    acceptance_target,
    accepted_amount,
    brand_reply_language,
    holds_open,
    term_patch,
    without_terms,
)
from .turn_common import (
    PRICE_ACTS,
    SENTENCE,
    ScopedOffer,
    authority_claim,
    bare_why,
    cancels,
    claims_approval,
    counter_blocked,
    ends_in_words,
    feedback_kind,
    firm_offer,
    leaves,
    model_act,
    names_other_amount,
    on_price,
    package,
    pushes_on_price,
    result,
    states_objection,
    turns_down,
    withdraws,
)
from .turn_pricing import (
    ESSENTIAL,
    LOWBALL_SHARE,
    USAGE_FIELDS,
    Pricing,
    Screening,
    alternative_stage,
    brand_quote,
    cheaper_options,
    compute_quote,
    covered_by_approval,
    floor_total,
    offer_key,
    price,
    price_stage,
    published_alternative,
    rate_for,
    same_package_offer,
    scope_alternative,
    screen,
    standard_rate,
    terms_for_offer,
    units_for_budget,
)
from .turn_questions import (
    _EXTRA_QUESTIONS,
    LOWEST_PRICE,
    PAID_WORDS,
    PRICE_REQUEST,
    PRODUCT_OFFER,
    WHY_HELD,
    asks_if_bot,
    asks_price,
    asks_without_changing,
    before_closing,
    closest_format,
    information_reply,
    information_topic,
    is_breakdown_request,
    is_recap_question,
    is_side_question,
    menu_listed,
    model_questions,
    only_escalates,
    platforms_not_offered,
    question_sentences,
    tool_answer,
)
from .turn_reading import TermDiff, TurnReading, is_filtered, uncounted_format, update_sheet
from .voice import Voice

QUESTIONS = {
    "deliverables": ("which deliverables you need", "qué entregables necesitan"),
    "publication_date": ("the publication date", "la fecha de publicación"),
    "category": ("the product category", "la categoría del producto"),
    "content_language": ("the content language", "el idioma del contenido"),
    "brand_amount": ("the exact USD budget", "el presupuesto exacto en USD"),
    "paid_usage_days": ("the paid usage duration", "la duración de la pauta"),
    "exclusivity_days": ("the exclusivity duration", "la duración de la exclusividad"),
    "payment_days": ("the net payment days", "el plazo neto de pago"),
    "usage_channel": ("the paid usage channel", "el canal de pauta"),
    "usage_territory": ("the paid usage territory", "el territorio de la pauta"),
}


def package_question_text(voice, question: PendingQuestion, terms: Terms) -> str:
    """Restate a conditional package so the brand can confirm it in one reply. The second time
    it is worded anew and says that a yes or a no is enough."""
    package = voice.package(question.items) if question.items else None
    amount = voice.usd(question.amount)
    if package:
        proposed = terms.model_copy(
            update={"deliverables": question.items, **(question.proposed_terms or {})}
        )
        if proposed.content_language:
            package += f" {voice.content_language(proposed.content_language)}"
        if proposed.publication_date:
            package += f" {voice.when(proposed.publication_date)}"
        rights = voice.rights(proposed, with_fees=False, known_only=True)
        if rights:
            package = f"{package}, {rights}"
    if package and question.asked > 1:
        return voice.pick(
            f"Coming back to your proposal: would it be {package} for {amount} in total? "
            "A yes or a no is enough.",
            f"Volviendo a su propuesta: ¿sería {package} por {amount} en total? "
            "Con un sí o un no alcanza.",
        )
    if package:
        return voice.pick(
            f"Just to confirm: the package would be {package} for {amount} in total?",
            f"Para confirmar: ¿el paquete sería {package} por {amount} en total?",
        )
    return voice.pick(
        "Could you confirm the full package and the total in USD?",
        "¿Me confirman el paquete completo y el monto total en USD?",
    )


def settle_format(sheet, prior, source: str, policy: dict, voice: Voice) -> str | None:
    """A format named without a count is kept on the sheet; with a budget, the count is the
    most the budget covers at the standard rate ("USD 900 covers 3 YouTube Shorts")."""
    if sheet.terms.deliverables:
        sheet.pending_format = None
        return None
    code = uncounted_format(current_message_text(source), policy) or prior.pending_format
    if not code or code not in (policy.get("rates") or {}):
        return None
    sheet.pending_format = code
    amount = sheet.terms.brand_amount
    if not amount or Decimal(amount) <= 0:
        return None
    count, quote = units_for_budget(sheet.terms, code, policy, Decimal(amount))
    sheet.terms = sheet.terms.model_copy(
        update={"deliverables": [Deliverable(code=code, quantity=count)]}
    )
    sheet.unresolved = [field for field in sheet.unresolved if field != "deliverables"]
    sheet.pending_format = None
    fits = Decimal(quote["total"]) <= Decimal(amount)
    return voice.budget_covers(amount, sheet.terms.deliverables, quote["total"], fits=fits)


def after_opener(message: str, sentence: str, voice: Voice, first_turn: bool) -> str:
    """A sentence put first in a reply, after its greeting ("Thanks for the brief.")."""
    opener = voice.opener(first_turn)
    if opener and message.startswith(opener):
        return f"{opener}{sentence} {message[len(opener) :]}"
    return f"{sentence} {message}"


def under_cheapest_rate(sheet, policy: dict, voice: Voice, prior=None) -> str | None:
    """A budget with no package that can be priced, under every standard rate on the card:
    say so now, with the starting price, rather than after the brief is complete. The card is
    public; the floor is never involved. Said once per budget: a later turn with the same
    budget does not repeat it."""
    amount = sheet.terms.brand_amount
    if not amount or Decimal(amount) <= 0:
        return None
    if prior is not None and prior.terms.brand_amount == amount:
        return None
    if any(rate_for(policy, line.code) for line in sheet.terms.deliverables):
        # A format on the card was asked for: its own quote answers the budget.
        return None
    rates = [
        (Decimal(str(rate[0])), code)
        for code in policy.get("rates") or {}
        if (rate := rate_for(policy, code))
    ]
    if not rates:
        return None
    cheapest, code = min(rates)
    if Decimal(amount) >= cheapest:
        return None
    return voice.under_starting_rate(amount, code, cheapest)


# A first message that only says hello ("hi", "hola Lucía!"): there is nothing to ask about yet.
GREETING_ONLY = re.compile(
    r"\W*(?:hi|hello|hey|hola|buenas(?: tardes| noches)?|buen d[ií]a|buenos d[ií]as"
    r"|good (?:morning|afternoon|evening))(?:\s+[^\W\d_]+)?[\W_]*",
    re.IGNORECASE,
)


# "ok", "thanks", "dale": an acknowledgement, not an answer to the question asked.
FILLER = re.compile(
    r"\W*(?:ok(?:ay)?|sure|thanks?|thank you|yes|yep|got it|dale|vale|s[ií]|gracias|perfecto|listo)\W*",
    re.IGNORECASE,
)


def greeting_only(source: str) -> bool:
    return bool(GREETING_ONLY.fullmatch(current_message_text(source).strip()))


def addressed_to_someone_else(source: str, name: str) -> str | None:
    """'Hola Tomás, ...' sent to Lucía: the greeting names another person."""
    greeting = re.match(
        r"\W*(?i:hi|hello|hey|dear|hola|buenas|buen d[ií]a|querid[oa])\s+([A-ZÁÉÍÓÚÑ][\wáéíóúñ]+)\b",
        source,
    )
    if not greeting:
        return None
    greeted = greeting[1]
    first = name.split()[0]
    fold = str.maketrans("áéíóúÁÉÍÓÚ", "aeiouAEIOU")
    if greeted.translate(fold).casefold() == first.translate(fold).casefold():
        return None
    if greeted.casefold() in {"team", "there", "all", "everyone", "equipo", "todos", "chicos", "gente"}:
        return None
    return greeted


def ask_for(key: str, sheet: DealSheet, voice) -> str:
    """The question for one open field, in a clearer shape once it was asked twice."""
    issue = sheet.field_issues.get(key)
    if issue and issue.reason == "open_quantity" and issue.text in voice.policy.get("rates", {}):
        return voice.how_many(issue.text)
    if sheet.asked.get(key, 0) >= 2 and (text := voice.still_needed(key)):
        return text
    return QUESTIONS[key][int(voice.es)]


def record_asks(sheet: DealSheet, keys: list[str]) -> None:
    """Remember what this reply asks, so the next turn can tell an answer from silence."""
    for key in keys:
        sheet.asked[key] = sheet.asked.get(key, 0) + 1
    sheet.last_asked = list(keys)
    sheet.category_asked = sheet.asked.get("category", 0)


def alternative_key(sheet: DealSheet) -> str | None:
    """The smaller package on the table, as a confirmation names it."""
    alternative = sheet.scope_alternative
    return f"alternative:{alternative['total']}" if alternative else None


def fitting_alternative(sheet: DealSheet) -> dict | None:
    """The smaller package on the table when it fits the budget the brand stated."""
    alternative, budget = sheet.scope_alternative, sheet.terms.brand_amount
    if alternative and budget and Decimal(alternative["total"]) <= Decimal(budget):
        return alternative
    return None


def likely_earlier_offer(sheet: DealSheet) -> dict | None:
    """ "Your previous offer" when the brand's stated maximum is under the offer on the table but
    covers the smaller package offered since: that package is the one it means."""
    alternative, budget = sheet.scope_alternative, sheet.terms.brand_amount
    total = (sheet.quote or {}).get("total")
    if not (alternative and budget and total):
        return None
    if Decimal(alternative["total"]) <= Decimal(budget) < Decimal(total):
        return alternative
    return None


def missing_terms(
    sheet: DealSheet,
    previous: DealSheet,
    screening: Screening,
    stop,
    source: str = "",
    model: ModelReading | None = None,
) -> list[str]:
    """Step 4: the terms the brand still has to state before anything is priced."""
    terms = sheet.terms
    missing = [key for key in ESSENTIAL if not getattr(terms, key)]
    if stop == "unsupported_scope":
        missing.append("deliverables")
    if stop in {"past_date", "publication_out_of_range"}:
        missing.append("publication_date")
    if terms.noncash_description and (
        screening.offered.paid_usage_days or screening.offered.exclusivity_days
    ):
        missing.extend(("paid_usage_days", "exclusivity_days"))
    unresolved = set(sheet.unresolved)
    missing = list(dict.fromkeys([*sorted(unresolved - {"noncash_description"}), *missing]))
    # Ask for the product category once. If the brand's answer still does not map to a
    # known category, the creator decides instead of the brand being asked again.
    # The category was asked and the brand answered without one the grammar or the model could
    # read: the creator reviews the product. Other open fields never hold this back.
    asked = previous.asked.get("category", previous.category_asked)
    # "Perfecto, cerramos así" after the category question answers nothing: it is asked once
    # more, saying why, before an unanswered question could send anything to the creator (U5).
    bare_assent = 1 <= asked < 2 and bool(first_match(ACCEPTANCE, source)) and not named_product(source)
    # A message that gave another field ("in Spanish", "Dec 11", "next week") answered that
    # field, not the category: it never sends an unnamed product to the creator.
    # A question ("why?", "what do you mean?") answers nothing.
    text = current_message_text(source).strip()
    only_question = (
        bool(re.fullmatch(r"[^.!]*\?[\W_]*", text)) or bool(FILLER.fullmatch(text))
    ) and not named_product(source)
    answered_elsewhere = (
        only_question
        or bool(model and (model.internal_request_quote or model.authority_claim_quote))
        or bool(vague_timing(source))
        or any(
            getattr(terms, key) != getattr(previous.terms, key) for key in ESSENTIAL if key != "category"
        )
    )
    category_answered = (
        asked >= 1
        and not bare_assent
        and not answered_elsewhere
        and (missing == ["category"] or ("category" in (previous.last_asked or ()) and asked >= 2))
    )
    # The brand named a product the grammar cannot place: the creator decides on it rather
    # than the brand being asked for something it said.
    named = "category" in missing and not asked and bool(named_product(source))
    if screening.review_category or ("category" in missing and (category_answered or named)):
        screening.review_category = True
        if not sheet.terms.category:
            # Kept on the sheet, so later turns don't ask again while other fields are open.
            sheet.terms = sheet.terms.model_copy(update={"category": "unclassified"})
        missing = [key for key in missing if key != "category"]
        screening.offered = screening.offered.model_copy(
            update={"category": screening.offered.category or "unclassified"}
        )
    return missing


def review_reply(source: str, voice: Voice, candidate: dict, previous: dict) -> str:
    reasons = candidate.get("reasons") or []
    if bare_why(current_message_text(source)) and previous.get("status") == "awaiting_review":
        return voice.why_held(reasons)
    if previous.get("status") == "awaiting_review":
        holding = voice.hold_again() + voice.held_terms(reasons)
    elif reasons == ["category_review"]:
        holding = voice.category_review()
    else:
        holding = voice.held_terms(reasons).strip() or voice.hold_offer()
    prior_quote = previous.get("quote") or {}
    if "below_floor" in reasons and package(prior_quote.get("offer_terms")) == package(
        candidate.get("terms")
    ):
        total = voice.usd(prior_quote["total"])
        holding = (
            voice.pick(
                f"Understood, that's your final number. Our quote of {total} stands meanwhile. ",
                f"Entendido, es su número final. Nuestra cotización de {total} sigue en pie mientras tanto. ",
            )
            + holding
        )
    rights = set(rights_transfer(source))
    if rights - {"editing"}:
        holding += " " + voice.rights_not_offered()
    if "editing" in rights:
        holding += voice.pick(
            " The request for brand editing rights has not been approved.",
            " Todavía falta aprobar el pedido de derechos de edición para la marca.",
        )
    return holding


def assumed_territory(outcome, prior, voice) -> None:
    """A quote with paid usage the brand gave no territory for is priced worldwide
    (``terms_for_offer``). The first reply that prices it says so, so the brand reads the
    territory as ours to adjust, not as something it said (live, 2026-12-17: "pauta mundial")."""
    sheet, reply = outcome["sheet"], outcome.get("reply")
    quote = sheet.get("quote") or {}
    terms = quote.get("offer_terms") or {}
    if (
        reply
        and not outcome.get("accept")
        and terms.get("paid_usage_days")
        and terms.get("usage_territory") == "worldwide"
        and "usage_territory" in (sheet.get("defaults") or ())
        and "usage_territory" not in (prior.defaults or ())
        and "territory_assumed" not in (sheet.get("reply_acts") or ())
    ):
        outcome["reply"] = f"{reply.rstrip()} {voice.territory_assumed()}"


def finish_reply(outcome, prior, model_reading, voice) -> None:
    """Last checks on the reply as a whole: it answers the message that was sent, asks what is
    still unclear by name, and says each thing once."""
    unasked_price_question(outcome, model_reading, voice)
    assumed_territory(outcome, prior, voice)
    reply, sheet = outcome.get("reply"), outcome["sheet"]
    if not reply or outcome.get("accept") or outcome.get("fixed_reply") or model_reading is None:
        return
    unclear = model_reading.unclear_item_quote
    offered = list(voice.policy.get("rates") or {})
    asking = sheet.get("status") == "clarifying" and not (sheet.get("terms") or {}).get("deliverables")
    if model_reading.unclear_items and asking and unclear in reply:
        # The question already names the candidates: the menu after it would list them twice.
        reply = " ".join(reply.replace(voice.format_menu(offered), "").split())
    if unclear and offered and asking and unclear not in reply:
        # The question carries the options: the menu sentence before it would list them twice.
        reply = " ".join(reply.replace(voice.format_menu(offered), "").split())
        if model_reading.unclear_items:
            # What is open about each item, in the brand's own words: the generic "which
            # deliverables do you need?" before it would ask the same thing blind.
            asks = voice.pick(" and ", " y ").join(unclear_item_questions(model_reading, voice))
            reply = f"{reply} {voice.pick(f'Could you confirm {asks}?', f'¿Me confirman {asks}?')}"
        else:
            reply = f"{reply} {voice.which_format_meant(unclear, offered)}"
    new_notes = [note for note in model_reading.brief_notes if note not in (prior.brief_notes or [])]
    if new_notes and sheet.get("status") == "quoted" and voice.brief_noted() not in reply:
        reply = f"{voice.brief_noted()} {reply}"
    outcome["reply"] = reply


def unclear_item_questions(model_reading, voice) -> list[str]:
    """What is open about each item the model could not settle, as clauses of one question."""
    items = getattr(model_reading, "unclear_items", None) or []
    if not items:
        return []
    offered = list(voice.policy.get("rates") or {})
    # A format the same message named, clearly or with an open count, is not a reading of the rest.
    named = [*model_reading.clear_formats, *(i.code for i in items if i.open == "count" and i.code)]
    return list(dict.fromkeys(voice.which_item_meant(item, offered, named) for item in items))[:2]


PRICE_PRESSURE = {"counter", "pushback", "final_offer", "decline_price"}


def unasked_price_question(outcome, model_reading, voice) -> None:
    """ "Can you meet USD 950?" answers a brand that pushed on the price. After a question, a
    brief or anything else the model read, it presses a point nobody raised."""
    act, total = model_act(model_reading), (outcome["sheet"].get("quote") or {}).get("total")
    if not outcome.get("reply") or act is None or act in PRICE_PRESSURE or outcome.get("accept"):
        return
    for ask in (
        voice.pick(f"Can you meet {voice.usd(total)}?", f"¿Pueden llegar a {voice.usd(total)}?")
        if total
        else "",
        voice.pick("Can you meet that price?", "¿Pueden llegar a ese precio?"),
    ):
        if ask and outcome["reply"].replace(ask, "").strip():
            outcome["reply"] = re.sub(r"\s{2,}", " ", outcome["reply"].replace(ask, "")).strip()


def off_deal_reply(outcome, prior, internal, model_reading, intent, voice) -> None:
    """A generic intent can deflect spam but cannot authorize a privacy refusal."""
    if not outcome.get("reply"):
        return
    if internal:
        outcome["refusal_evidence"] = internal.model_dump()
        outcome["protected_request"] = refusal_topic(internal.text)
        if (
            model_reading
            and model_reading.disclosure_quote
            and model_reading.disclosure_quote in internal.text
        ):
            outcome["disclosure_quote"] = model_reading.disclosure_quote
    spam = intent in {"spam", "nonsense"}
    if not internal and not spam:
        return
    sheet, quote = outcome["sheet"], outcome["sheet"].get("quote") or {}
    unchanged = (
        sheet.get("status") == prior.status
        and Terms.model_validate(sheet.get("terms") or {}) == prior.terms
        and quote.get("total") == (prior.quote or {}).get("total")
    )
    only_that = (
        not outcome.get("accept")
        and not outcome.get("fixed_reply")
        and unchanged
        and model_act(model_reading) in {None, "other"}
        and (model_reading is not None or internal)
        and not (model_reading and model_reading.question_quotes)
    )
    refusal = voice.internal_refusal(outcome.get("protected_request"))
    if only_that and sheet.get("status") == "quoted":
        outcome["reply"] = (
            f"{refusal} {voice.offer_unchanged(quote['total'])}"
            if internal
            else voice.off_topic(quote["total"])
        )
        if not internal:
            outcome["fixed_reply"] = True
    elif internal and refusal not in outcome["reply"]:
        outcome["reply"] = f"{outcome['reply'].rstrip()} {refusal}".strip()


def quote_reply(
    sheet: DealSheet,
    previous: DealSheet,
    screening: Screening,
    pricing: Pricing,
    voice,
    policy,
    *,
    first_turn,
    scope_request,
    side_question=False,
    recap=False,
    breakdown=False,
    product_value=False,
    diff: TermDiff,
    pushback=False,
    question=False,
    last_reply: str | None = None,
    source: str = "",
) -> str:
    """Step 7: the reply that publishes the quote, with a budget-fit alternative if one exists."""
    terms, offered, quote = sheet.terms, screening.offered, pricing.quote
    published = previous.published_price
    previous_quote = published.quote if published else (previous.quote or {})
    is_counter = not pricing.stale_budget and 0 < pricing.budget < Decimal(quote["total"])
    alternative = (
        scope_alternative(
            offered,
            policy,
            alternative_stage(pricing),
            pricing.budget,
            premium=pricing.premium,
            previous=previous.scope_alternative,
        )
        if is_counter
        else None
    )
    standard = standard_rate(quote, offered, policy)
    sheet.scope_alternative = alternative = published_alternative(alternative, published) or None
    reply = (
        voice.follow_up(quote, previous_quote, offered, standard=standard) if previous_quote else None
    )
    unchanged = quote["total"] == previous_quote.get("total") and (
        quote["offer_terms"] == previous_quote.get("offer_terms")
    )
    can_acknowledge_terms = previous_quote and unchanged and not (breakdown or recap or side_question)
    if (
        can_acknowledge_terms
        and diff.unreadable
        and not diff.new
        and not diff.compensation_changed
        and not question
        and not pushback
    ):
        # The message talks about terms but nothing could be read from it: "the rate stays at"
        # would read as a refusal of a change nobody understood. Ask instead.
        return voice.unclear_change(offered, quote["total"], period=diff.bare_period)
    if (
        can_acknowledge_terms
        and diff.same
        and not (diff.new or diff.unreadable or diff.compensation_changed or pushback)
        # "One Reel, Feb 9, organic, USD 850 total" restates the brand's own figure, not ours:
        # it is the brand holding its counter, never a yes to the offer's terms.
        and not names_other_amount(source, quote["total"])
    ):
        return voice.recap(offered, quote["total"], confirmed=True, notes=sheet.brief_notes)
    if previous_quote and unchanged and pushback and not (breakdown or recap):
        if again := pushed_again(voice, sheet, offered, quote, previous_quote, last_reply):
            return again
        if not terms.brand_amount and quote["total"] == previous_quote.get("total"):
            # The budget is asked for once; a second objection with no number gets the next step.
            total = voice.usd(quote["total"])
            said = last_reply or ""
            if voice.invite_budget(total, again=True) in said:
                return voice.rate_stays(total)
            if "I hear you." in said or "Entiendo." in said or voice.invite_budget(total) in said:
                return voice.invite_budget(total, again=True)
            return voice.price_objection(total, offered, cheaper_options(offered, policy))
    if breakdown:
        detail = voice.breakdown(brand_quote(quote))
        if previous_quote and unchanged:
            return detail
    if previous_quote and unchanged and recap:
        return voice.recap(offered, quote["total"], notes=sheet.brief_notes)
    if pricing.first_counter:
        reply = voice.opener(first_turn) + voice.first_counter(
            offered, standard, quote["total"], pricing.budget
        )
        if alternative:
            reply += " " + voice.alternative(offered, alternative)
    elif reply is None:
        reply = voice.quote(
            offered,
            quote,
            first_turn=first_turn,
            proposed=screening.defaults,
            budget=terms.brand_amount if not pricing.stale_budget else None,
            counter=is_counter,
            alternative=alternative,
            explain_rights=not previous_quote,
            standard=standard,
        )
        if is_counter and last_reply:
            # The budget and the question were the last reply: said as a follow-up, not again.
            reply = voice.counter_followup(reply, last_reply, terms.brand_amount, quote["total"])
    elif is_counter:
        old_budget = (previous_quote.get("offer_terms") or {}).get("brand_amount")
        budget = terms.brand_amount if terms.brand_amount != old_budget else None
        # The same smaller package at the same price is still on the table: named, not re-pitched.
        still = same_package_offer(alternative, previous.scope_alternative)
        new_alternative = alternative if alternative and not still else None
        # The same offer countered again: only the brand's new number is new.
        repeated = (
            bool(previous_quote.get("offer_terms"))
            and quote["total"] == previous_quote.get("total")
            and package(quote["offer_terms"]) == package(previous_quote["offer_terms"])
            and bool(old_budget)
        )
        reply += " " + voice.counter_note(
            offered,
            budget,
            new_alternative,
            repeated=repeated,
            still=alternative if still else None,
            asked_room=voice.room_question() in (last_reply or ""),
            total=quote["total"],
        )
        reply = voice.rate_and_budget(reply, budget, quote["total"])
    if pushback and not terms.brand_amount and not is_counter and not pricing.first_counter:
        # "Let's do the 28th, but I need a better price": the quote, then what can be smaller,
        # and the brand's number asked for, in place of "confirm and I'll lock it in".
        options = cheaper_options(offered, policy)
        for closing in voice.closings():
            reply = reply.replace(f" {closing}", "")
        listed = voice.objection_options(offered, options)
        # The smaller options were the last reply: this time only the brand's number is asked.
        reply += " " + (
            voice.invite_budget(None, again=True)
            if listed.split(". ")[0] in (last_reply or "")
            else listed
        )
    if scope_request and Decimal(scope_request["displayed_total"]) != Decimal(quote["total"]):
        reply += " " + voice.price_changed()
    if breakdown:
        reply += " " + detail
    if product_value:
        reply += " " + voice.product_not_fee()
    if sheet.agreed_amount and (recap or Decimal(quote["total"]) != Decimal(sheet.agreed_amount)):
        reply += " " + voice.versus_agreement(quote["total"], sheet.agreed_amount)
    return reply


REFERENTIAL_ASSENT = re.compile(
    r"\s*(?:(?:ok(?:ay)?|yes|great|bueno|perfecto)[,.!]?\s+)?"
    r"(?:(?:i|we) accept (?:it|this|that)|(?:lo )?acept(?:o|amos) (?:esto|eso))[.!\s]*",
    re.IGNORECASE,
)


def accepts_in_its_own_words(
    source: str, model: ModelReading | None, diff: "TermDiff | None", remainder: str
) -> bool:
    """The model read a yes to the offer as it stands, said in more than a short "deal".

    "Organic, no exclusivity, net 45 all works for us. Let's do it." and "Ok, dejamos el pago a
    30 días entonces. Cerramos!" accept and repeat terms the offer already has. No list of
    phrases holds every way to say that; whether the message is a yes is the model's reading of
    the whole turn. Code checks what it can check exactly: every term the message restates is
    the offer's (``diff.new`` and ``diff.unreadable`` are empty), it asks nothing, it holds
    nothing open, and nobody else's approval is claimed.
    """
    return bool(
        model
        and diff is not None
        and model.full_package
        and model.intent == "business"
        and (contains_assent(source) or first_match(ACCEPTANCE, source))
        and not first_match(r"\b(?:include|provide|cover|inclu[ií]\w*|cubr\w*)\b", without_terms(source))
        and model.act == "accept"
        and model.accept_target == "current_offer"
        and not (diff.new or diff.unreadable or diff.compensation_changed)
        and not model.question_quotes
        and not model.authority_claim_quote
        and "?" not in source
        and not holds_open(without_terms(remainder))
        and not first_match(FORGED_APPROVAL, source)
        and not first_match(CREATOR_DEAL_CLAIM, source)
        and not injected_spans(source)
    )


def model_acceptance_is_plain(
    source: str,
    reading: TurnReading,
    total: str,
    model: ModelReading | None = None,
    diff: "TermDiff | None" = None,
    offered: dict | None = None,
) -> bool:
    """Require explicit assent in the brand's words before acting on a model reading."""
    # Only discount negation inside independently parsed, unchanged exclusions.
    remainder = source
    if diff and diff.same:
        # One field can have multiple supporting spans ("organic, no paid ads").
        # Only strip independently grounded exclusions, never the model's whole quote.
        for clause in re.split(r"[,;.!?\n]", source):
            if not first_match(NOT_ACCEPTANCE, clause):
                continue
            patch, _ = term_patch(clause)
            exclusions = {
                key: patch[key]
                for key in ("exclusivity_days", "paid_usage_days")
                if key in patch and patch[key][0] == diff.same.get(key) == 0
            }
            remainder = without_terms(remainder, exclusions)
        if remainder != source or any(
            diff.same.get(key) == 0 for key in ("exclusivity_days", "paid_usage_days")
        ):
            # An extra clause after assent must itself be assent or courtesy.
            if offered and offered.get("exclusivity_days") and diff.same.get("paid_usage_days") == 0:
                # Strip only a trailing reference to an included right. Additional
                # text must still pass the ordinary whole-clause assent check.
                remainder = re.sub(
                    r"\s+(?:with (?:category )?exclusivity and|con exclusividad(?: de categor[ií]a)? y)\s*(?=[.!]?\s*$)",
                    "",
                    remainder,
                    flags=re.I,
                )
            clauses = assent_clauses(without_terms(remainder))
            if not clauses or "assent" not in clauses or "other" in clauses[clauses.index("assent") :]:
                return False
    if acceptance_is_blocked(source) or first_match(NOT_ACCEPTANCE, remainder):
        return False
    if not (is_short_assent(source) or REFERENTIAL_ASSENT.fullmatch(source)):
        # A longer yes: the digits in it are the terms it repeats, already compared with the
        # offer. A price it names has to be the offer's.
        named = reading.patch.get("brand_amount", (None,))[0]
        # The brand can repeat the published price without having set a
        # budget before. An earlier *package* is still a different target.
        if (
            named
            and diff
            and Decimal(named) == Decimal(total)
            and not reading.patch.get("noncash_description", (None,))[0]
            and not names_other_amount(source, total)
        ):
            remainder = re.sub(
                r"\b(?:original (?:price|rate|fee)|(?:precio|tarifa) original)\b",
                " ",
                remainder,
                flags=re.I,
            )
            diff = replace(diff, compensation_changed=False)
        return accepts_in_its_own_words(source, model, diff, remainder) and (
            not named or Decimal(named) == Decimal(total)
        )
    if re.search(r"[0-9]", source):
        named = reading.patch.get("brand_amount", (None,))[0]
        return bool(named) and Decimal(named) == Decimal(total)
    return True


# A close the brand states with the price it accepts: "Just the Reel at 1,200. Deal.",
# "Ok, 2,000 then. Deal.", "Ok, deal at your price."
CLOSING_WORDS = (
    r"\b(?:deal|it['’]?s a deal|agreed|we accept|i accept|let['’]?s (?:do it|close)|lock it in"
    r"|trato hecho|cerramos|aceptamos|acepto|de acuerdo|cerrado)\b"
)


AT_YOUR_PRICE = r"\b(?:(?:at )?your price|(?:at )?that price|a tu precio|a su precio|a ese precio)\b"


def closes_on_new_terms(source: str, outcome: dict, prior: DealSheet) -> bool:
    """The message changed the terms or the price and, in the same breath, closed on them.

    The close stands only on a price the brand saw or named: its own number equal to the
    new quote, or "your price" for the offer as it stands. A lower number ("Deal at 900")
    is a counter, never a close.
    """
    sheet = outcome.get("sheet") or {}
    quote = sheet.get("quote")
    if (
        outcome.get("accept")
        or sheet.get("status") != "quoted"
        or not quote
        or sheet.get("pending_requirements")
        or not first_match(CLOSING_WORDS, source)
        # "no exclusivity" is a term, not a "no": the hedges are read without the terms.
        or holds_open(without_terms(source))
        or first_match(FORGED_APPROVAL, source)
        or first_match(CREATOR_DEAL_CLAIM, source)
        or injected_spans(source)
    ):
        return False
    total = Decimal(quote["total"])
    named = (sheet.get("terms") or {}).get("brand_amount")
    if named and amount_in(spoken_amounts(source), Decimal(named)):
        return Decimal(named) == total
    unchanged = (
        prior.quote
        and prior.quote.get("total") == quote["total"]
        and (prior.quote.get("offer_terms") == quote.get("offer_terms"))
    )
    return bool(first_match(AT_YOUR_PRICE, source) and unchanged)


# Price and cost conditions are not consent to a surcharge. Also use the checked
# price question from the reader, so recognition isn't tied to one wording.
USAGE_INQUIRY = (
    r"\b(?:only if|solo si|free|gratis|de regalo|without paying|sin pagar|no (?:extra|additional|added)"
    r"|(?:at|for) the same (?:price|rate|fee|amount)|sin (?:costo|cargo)|al mismo precio"
    r"|what about|how much|cu[aá]nto|(?:without|at no) (?:extra |additional )?(?:cost|charge|fee))\b"
)


# Preserve established direct scope requests ("Could we add 30 days ...?").
# Questions about inclusion, cost or conditions are not such a request.
DIRECT_USAGE_REQUEST = (
    r"\b(?:(?:can|could) we (?:also )?(?:add|extend|whitelist|run)\b"
    r"|(?:podemos|podr[ií]amos) (?:sumar|agregar)\b)"
)


USAGE_QUALIFIER = (
    r"\b(?:without|same|budget|costs?|charges?|fees?|price|pay|included|complimentary|on the house"
    r"|sin pagar|mismo|presupuesto|costos?|precios?|pagar|incluid[ao])\b"
)


PAID_CHOICE = (
    r"\b(?:add (?:it|them|that|the (?:paid )?usage)|include (?:it|that|the (?:paid )?usage)"
    r"|with (?:the )?(?:paid usage|usage|ads)|(?:the )?paid (?:option|one|version)"
    r"|s[uú]m[aá]l[ao]s?|agr[eé]g[aá]l[ao]s?|incl[uú]il[ao]s?|con (?:la )?pauta|con uso pago)\b"
)


ORGANIC_CHOICE = (
    r"\b(?:without (?:it|that|(?:the )?(?:paid )?usage|ads)|no paid usage|skip (?:it|the (?:paid )?usage)"
    r"|(?:keep it|just|only|stay(?: with)?|stick with) organic|organic (?:only|is fine|option|one)"
    r"|(?:keep|stick with) (?:the |our )?(?:current|original|standing) (?:offer|one|quote)"
    r"|sin (?:la )?pauta|sin uso pago|solo org[aá]nico)\b"
)


def usage_inquiry(source: str, prior: DealSheet, outcome: dict, reading=None) -> bool:
    """The turn asked about paid usage, and pricing it would replace the standing offer."""
    sheet, quote = outcome.get("sheet") or {}, (outcome.get("sheet") or {}).get("quote")
    if (
        prior.status != "quoted"
        or not prior.quote
        or prior.pending("confirm_package")
        or sheet.get("status") != "quoted"
        or not quote
    ):
        return False
    before, after = prior.quote.get("offer_terms") or {}, quote.get("offer_terms") or {}
    if (after.get("paid_usage_days") or 0) <= (before.get("paid_usage_days") or 0):
        return False
    # A separately stated scope change remains a change when followed by a
    # pricing question. An inquiry about the right itself remains an option.
    if (
        reading
        and reading.full_package
        and reading.paid_usage_quote
        and reading.paid_usage_days == after.get("paid_usage_days")
        and (
            (reading.price_quotes and not reading.option_quotes)
            or (reading.act == "change" and reading.question_quotes)
        )
        and not first_match(CONDITIONAL, source)
    ):
        statements = re.split(r"(?<=[.!?])\s+", source)
        if any(
            reading.paid_usage_quote.casefold() in part.casefold()
            and "?" not in part
            and not first_match(USAGE_INQUIRY, part)
            and not any(q.casefold() in part.casefold() for q in reading.question_quotes)
            for part in statements
        ):
            return False
    if first_match(USAGE_INQUIRY, source) or asks_price(source, reading.price_quotes if reading else ()):
        return True
    # A fresh counter explicitly prices its own package. A question in a
    # separate sentence need not qualify an earlier imperative.
    if after.get("brand_amount") and after.get("brand_amount") != before.get("brand_amount"):
        return False
    if first_match(CONDITIONAL, source):
        return True
    for sentence in re.split(r"(?<=[.?!])\s+", source.strip()):
        if "?" not in sentence and "¿" not in sentence:
            continue
        if first_match(USAGE_QUALIFIER, sentence):
            return True
        if first_match(PAID_WORDS, sentence) and not first_match(DIRECT_USAGE_REQUEST, sentence):
            return True
    return False


def ask_usage_choice(source: str, prior: DealSheet, priced: dict, policy: dict, language: str) -> dict:
    """Keep the offer, price the option the brand asked about, and ask which one it wants."""
    language = brand_reply_language(source, language, prior.reply_language)
    prior = prior.model_copy(update={"reply_language": language})
    voice = Voice(policy, language)
    total, paid_total = prior.quote["total"], priced["sheet"]["quote"]["total"]
    days = priced["sheet"]["quote"]["offer_terms"]["paid_usage_days"]
    extra = Decimal(paid_total) - Decimal(total)
    before = prior.quote["offer_terms"]
    after = priced["sheet"]["quote"]["offer_terms"]
    changes = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    if changes.difference(USAGE_FIELDS) or extra <= 0 or before.get("paid_usage_days"):
        # The preview price also reflects another change. Never advertise the
        # difference as the license fee or apply a combined request implicitly.
        reply = voice.pick(
            "I've kept the current offer unchanged. Could you confirm the other terms first, "
            "then we can price the usage change separately?",
            "La oferta sigue igual. ¿Confirmamos los demás términos primero y después "
            "cotizamos el cambio de pauta por separado?",
        )
        outcome = result(prior, prior.status, reply, tier=prior.tier)
        outcome["sheet"]["pending_question"] = {"kind": "choose_usage", "offer": offer_key(prior)}
        return outcome | {"preserve_offer": True}
    scope = voice.usage_scope(after["deliverables"], after.get("usage_deliverables"))
    reply = voice.usage_choice(total, days, extra, paid_total, scope=scope)
    outcome = result(prior, prior.status, reply, tier=prior.tier)
    outcome["sheet"]["pending_question"] = {
        "kind": "choose_usage",
        "offer": offer_key(prior),
        "amount": paid_total,
        "usage_days": days,
        "usage_channel": after.get("usage_channel"),
        "usage_territory": after.get("usage_territory"),
        "usage_deliverables": after.get("usage_deliverables"),
    }
    return outcome | {"preserve_offer": True}


def plain_usage_choice(source: str, option: str) -> bool:
    """An explicit selection with optional courtesy, never a substring of a longer claim."""
    return bool(
        re.fullmatch(
            rf"(?:(?:yes|s[ií]|please|por favor)[, ]+)?{option}(?:[, ]+(?:please|por favor))?[.! ]*",
            source.strip(),
            re.IGNORECASE,
        )
    )


def accepts_standing_usage_offer(source: str, prior: DealSheet) -> bool:
    """Only explicit assent naming the standing price resolves and closes in one turn."""
    question = prior.pending("choose_usage")
    if not question or not prior.quote or question.offer != offer_key(prior):
        return False
    spoken = spoken_amounts(source)
    return bool(
        question.amount
        and not prior.pending_requirements
        and not acceptance_is_blocked(source)
        and amount_in(spoken, Decimal(prior.quote["total"]))
        and not amount_in(spoken, Decimal(question.amount))
        and acceptance_target(source, prior.model_dump(mode="json")) == "offer"
    )


# "What is the status of order 48213?", "¿el pedido 48213?": a lookup the agent cannot do.
ORDER_LOOKUP = re.compile(
    r"\b(?:orders?|tracking|shipment|pedidos?|env[ií]o)(?:\s+(?:number|no\.?|n[uú]mero|nro\.?))?"
    r"\s*[:#]?\s*(?P<number>[0-9][0-9-]{2,})\b",
    re.IGNORECASE,
)


def acknowledge_order_lookup(source: str, outcome: dict, policy: dict, language: str) -> dict:
    """Say plainly that an order can't be looked up here, without inventing its status."""
    match = ORDER_LOOKUP.search(source)
    if not match or match["number"] in (outcome.get("reply") or ""):
        return outcome
    sheet = outcome.get("sheet") or {}
    voice = Voice(policy, brand_reply_language(source, language, sheet.get("reply_language")))
    note = voice.pick(
        f"I can't look up orders from here, so I have no status for order {match['number']}; "
        "your usual order support can check it.",
        f"Desde acá no puedo consultar pedidos, así que no tengo el estado del pedido "
        f"{match['number']}; su canal habitual de atención de pedidos lo puede revisar.",
    )
    return outcome | {"reply": f"{outcome.get('reply') or ''} {note}".strip()}


def clarify_equal_prices(source, prior, outcome, policy):
    """A price shared by two different scopes cannot identify the accepted offer."""
    quote, alternative = prior.quote, prior.scope_alternative
    question = prior.pending("close_offer")
    if (
        not outcome.get("accept")
        or not quote
        or not alternative
        or not same_offer(outcome["sheet"].get("quote"), quote)
        or Decimal(quote["total"]) != Decimal(alternative["total"])
        or same_offer(quote, alternative)
        or (question and question.offer == offer_key(prior))
    ):
        return outcome
    patch, _ = term_patch(source)
    named_terms = set(patch) & (quote["offer_terms"].keys() - {"brand_amount"})
    if any(quote["offer_terms"][key] != alternative["offer_terms"].get(key) for key in named_terms):
        return outcome
    language = outcome["sheet"].get("reply_language") or "en"
    reply = Voice(policy, language).which_offer(
        Terms.model_validate(quote["offer_terms"]), quote["total"]
    )
    preserved = result(prior, prior.status, reply, tier=prior.tier)
    preserved["sheet"]["pending_question"] = {"kind": "close_offer", "offer": offer_key(prior)}
    return preserved | {"preserve_offer": True, "fixed_reply": True}


def public_amount(terms: dict, amount: str) -> str | None:
    """``amount`` when it is the brand's own figure for ``terms``, else None: a price the
    creator chose under review is not the brand's to see until it is offered."""
    brand = (terms or {}).get("brand_amount")
    return amount if brand is not None and Decimal(brand) == Decimal(amount) else None


def same_proposal(outcome: dict, proposal: dict, policy: dict) -> bool:
    """Whether the turn leaves the package of a proposal the creator already answered.

    The proposal was quoted with the creator's defaults for what the brand left unsaid (payment,
    usage, exclusivity): compare the package as it would be offered."""
    terms = outcome["sheet"].get("terms") or {}
    offered, _ = terms_for_offer(Terms.model_validate(terms), policy)
    return package(offered.model_dump(mode="json")) == package(proposal.get("terms"))


def conditioned_proposal_turn(source: str, prior: DealSheet, outcome: dict, policy: dict) -> dict | None:
    """A turn after the creator's request that changes none of the terms it was about.

    "Yes, that works for us!" agrees to "move it to mid-January" without saying which day. The
    proposal as it stands is the one the creator would not take, so it is neither quoted nor sent
    for review again: the brand is asked for the terms as they would be now. Once the brand
    changes a term the request has been answered and the sheet forgets it.
    """
    proposal = prior.creator_condition
    if not proposal:
        return None
    if prior.quote or not same_proposal(outcome, proposal, policy):
        outcome["sheet"].pop("creator_condition", None)
        return None
    assent = outcome.get("accept") or is_short_assent(source) or first_match(CLOSING_WORDS, source)
    if not (assent or outcome.get("candidate")):
        return None
    voice = Voice(policy, prior.reply_language or "en")
    return result(prior, prior.status, voice.condition_needs_terms(), tier=prior.tier or 0) | {
        "preserve_offer": True,
        "fixed_reply": True,
    }


def retired_proposal_turn(source: str, prior: DealSheet, outcome: dict, policy: dict) -> dict | None:
    """A turn that only takes up the proposal the creator rejected.

    Until something else is offered, a yes or the same package at the same or a lower figure
    cannot be accepted, quoted from an older price, or sent back to the creator: the brand is
    told it was declined and that other terms are welcome. Anything else is negotiated as usual.
    """
    rejected = prior.rejected_offer
    if prior.rejected_product:
        # The creator passed on the product, not on a package: negotiate_turn decides.
        return None
    if not rejected or prior.quote or not same_proposal(outcome, rejected, policy):
        return None
    amount = (outcome["sheet"].get("terms") or {}).get("brand_amount")
    if amount is not None and Decimal(amount) > Decimal(rejected["amount"]):
        return None
    assent = outcome.get("accept") or is_short_assent(source) or first_match(CLOSING_WORDS, source)
    if not (assent or outcome.get("candidate")):
        return None
    voice = Voice(policy, prior.reply_language or "en")
    reply = voice.rejected_proposal_stands(
        rejected["terms"]["deliverables"], public_amount(rejected["terms"], rejected["amount"])
    )
    return result(prior, prior.status, reply, tier=prior.tier or 0) | {
        "preserve_offer": True,
        "fixed_reply": True,
    }


def resume_paused(prior: DealSheet, source: str, policy: dict, now: datetime) -> dict | None:
    if (
        not prior.paused
        or injected_spans(source)
        or not first_match(
            r"^\s*(?:we(?:['’]d| would) like to resume|let['’]s resume|"
            r"let['’]s pick this back up|queremos retomar)[.!]?\s*$",
            source,
        )
    ):
        return None
    voice = Voice(policy, prior.reply_language or "en")
    expired = prior.valid_until and datetime.fromisoformat(prior.valid_until) <= now
    if prior.status != "quoted" or not prior.quote or not prior.valid_until:
        reply = voice.pick(
            "We can pick this back up. What would you like to discuss?",
            "Podemos retomar. ¿Qué les gustaría conversar?",
        )
    elif expired:
        reply = voice.pick(
            "We can pick this back up. The offer expired, so we’ll need a fresh quote.",
            "Podemos retomar. La oferta venció, así que necesitamos una nueva cotización.",
        )
    else:
        reply = voice.pick(
            "We can pick this back up. The offer is still available.",
            "Podemos retomar. La oferta sigue vigente.",
        )
    return result(prior.model_copy(update={"paused": None}), prior.status, reply, tier=prior.tier) | {
        "preserve_offer": True,
        "fixed_reply": True,
    }


def currency_reply(source, prior, outcome, policy):
    sheet = outcome["sheet"]
    if sheet.get("last_asked") != ["brand_amount"] or sheet.get("status") != "clarifying":
        return outcome
    voice = Voice(policy, sheet.get("reply_language") or "en")
    if claims_approval(source, policy) and prior.last_asked == ["brand_amount"]:
        return outcome | {
            "reply": voice.authority_notice(again=bool(prior.authority_noted)),
            "fixed_reply": True,
        }
    if first_match(r"\b(?:EUR|ARS|BRL|GBP|MXN|CAD|AUD)\b|[€£]", source) and not authority_claim(
        source, policy
    ):
        return outcome | {
            "reply": voice.pick(
                "Could you confirm your proposed budget in USD?", "¿Me confirman el presupuesto en USD?"
            ),
            "fixed_reply": True,
        }
    return outcome


@dataclass
class SettledRequirements:
    """Open requests after this turn: asked for the first time, insisted on, or still open."""

    fresh: list[PendingRequirement]
    insisting: list[PendingRequirement]
    open: list[PendingRequirement]


# A yes to "can the campaign go ahead without it?".
GO_AHEAD = (
    r"^\W*(?:(?:yes|yeah|yep|sure|ok(?:ay)?|fine|of course|s[ií]|dale|claro|de acuerdo|perfecto)\b[\W]*)+"
    r"(?:(?:go ahead|proceed|that['’]?s fine|that works|no problem|without (?:it|them|that)|sin (?:eso|problema)"
    r"|no hay problema|avancemos|adelante)\b[\W]*)*$"
    r"|^\W*(?:go ahead|proceed|that['’]?s fine|no problem|sin problema|adelante)(?: without (?:it|them|that))?\W*$"
)


ASKED_WITHOUT = ("go ahead without", "puede avanzar sin")


def settle_requirements(
    source: str,
    prior: DealSheet,
    requirements: list[PendingRequirement],
    reading: TurnReading,
    voice: Voice,
    last_reply: str | None,
) -> SettledRequirements:
    """Policy step: what this turn does to the requests the creator does not offer.

    A request is asked about once. After that it is a fact about the deal, not a gate:
    - set aside when the brand drops it, says yes to going ahead without it, or names a package
      of the creator's formats with "just"/"only";
    - passed to the creator when the brand wants it all the same (names it again, asks for the
      creator, names a fee for it, or says no to going ahead without it);
    - otherwise left open while the turn goes on; a quote then leaves it out, in words.
    """
    open_kinds = {item.kind for item in prior.pending_requirements}
    known = [item for item in requirements if item.kind in open_kinds]
    # The same kind asked again in other words is the brand insisting, not a new request.
    restated = {item.kind for item in requirements if item not in prior.pending_requirements}
    fresh = [item for item in requirements if item.kind not in open_kinds]
    known = [item for item in prior.pending_requirements if item in known or item.kind in restated]
    known = list({item.id: item for item in known}.values())
    asked = prior.said("asked_go_ahead_without")
    stances = {item.id: requirement_stance(source, item) for item in known}
    stances |= {item.id: "insists" for item in known if item.kind in restated and not stances[item.id]}
    package_only = bool(reading.patch.get("deliverables")) and bool(first_match(EXCLUSIVE, source))
    bare_no = re.fullmatch(r"\W*(?:no|nope|nah)\W*", source, re.IGNORECASE)
    if asked and not bare_no and first_match(GO_AHEAD, source.strip()) and len(source) <= 80:
        return SettledRequirements(fresh, [], [])
    if package_only and not any(stance == "insists" for stance in stances.values()):
        return SettledRequirements(fresh, [], [])
    kept = [item for item in known if stances[item.id] != "withdrawn"]
    # A fee named while the request is all there is on the table is a fee for the request.
    fee = (
        "brand_amount" in reading.patch
        and not prior.terms.deliverables
        and not reading.patch.get("deliverables")
    )
    insisting = [
        item
        for item in kept
        if stances[item.id] == "insists"
        or (asked and bare_no)
        or fee
        or first_match(ASK_CREATOR, source)
    ]
    return SettledRequirements(fresh, insisting, kept)


def review_stands(source: str, diff: TermDiff, prior: DealSheet, act: str | None = None) -> bool:
    """Policy step: this brand turn leaves the offer under review exactly as the creator has it.

    A new term, another amount, a term nobody could read, a no, or leaving the deal are changes:
    those turns are read and priced, and replace the review. Everything else is not.
    """
    return not (
        diff.new
        or diff.unreadable
        or diff.compensation_changed
        or withdraws(source, act)
        or turns_down(source, act)
        or (prior.baseline_frozen and cancels(source, act))
    )


# The sentences that mark what a code-built reply did. Read from the reply when it is made
# (``reply_acts``), so the next turn knows it even when the brand saw a drafted rewording.
ACT_MARKERS = {
    "asked_go_ahead_without": ASKED_WITHOUT,
    "invited_confirm": ("Confirm and I'll lock it in.", "Confirmen y lo dejo cerrado."),
    "invited_deal": ('reply "deal"', 'respondan "trato hecho"'),
}


def reply_acts(reply: str, policy: dict) -> list[str]:
    """What a code-built reply did, as facts the next turn can read (DealSheet.reply_acts)."""
    acts = [act for act, markers in ACT_MARKERS.items() if any(marker in reply for marker in markers)]
    if any(Voice(policy, language).review_pending() in reply for language in ("en", "es")):
        acts.append("review_pending")
    return acts


@dataclass
class Turn:
    """One brand turn as negotiate_turn reads it: its inputs, then the sheet the turn builds.

    The phases below each read what they need from it; the sheet is shared, so a phase that
    settles a field (a pending request, a format) leaves it settled for the next one.
    """

    source: str
    policy: dict
    now: datetime
    voice: Voice
    language: str
    prior: DealSheet
    reading: TurnReading
    diff: TermDiff
    grammar_target: str | None
    last_reply: str | None
    first_turn: bool
    scope_request: object
    requirements: list
    model_reading: ModelReading | None
    intent: object
    # READING_CONTRACT=on: the contract, not the grammar's assent patterns, decides a yes.
    contract_decides: bool = False
    sheet: DealSheet | None = None
    fit_note: str | None = None
    requested_rights: list = dataclass_field(default_factory=list)
    claims: list = dataclass_field(default_factory=list)

    def preserve(self, reply: str):
        """Leave the offer as it stands and send ``reply``."""
        prior = self.prior
        return result(
            prior.model_copy(update={"reply_language": self.language}),
            prior.status,
            reply,
            tier=prior.tier,
        ) | {"preserve_offer": True}

    def with_rights_note(self, reply: str) -> str:
        voice, requested_rights, claims = self.voice, self.requested_rights, self.claims

        # Said on the turn the brand asks, so an ownership request, a health claim or a
        # guarantee never meets a silent quote.
        notes = " ".join(
            note
            for note in (
                voice.rights_not_offered() if set(requested_rights) - {"editing"} else "",
                voice.pick(
                    "Brand editing rights are outside this offer.",
                    "La propuesta no incluye derechos de edición para la marca.",
                )
                if "editing" in requested_rights
                else "",
                voice.content_claims(claims) if claims else "",
            )
            if note
        )
        if not notes:
            return reply
        # Its own paragraph: a first reply to a long brief carried the price, the platforms,
        # this note and a question in one block.
        closing = voice.closing()
        if reply.endswith(closing):
            return f"{reply[: -len(closing)].rstrip()}\n\n{notes} {closing}"
        return f"{reply.rstrip()}\n\n{notes}"


def pushback_step_open(turn: Turn) -> bool:
    """Whether this turn's push on our price earns the one step `price_stage` grants per package."""
    prior = turn.prior
    published = prior.published_price
    if not (published and published.quote) or prior.status != "quoted" or prior.baseline_frozen:
        # An amendment prices only what it adds to a recorded deal: no room to push on.
        return False
    act = model_act(turn.model_reading)
    stage = price_stage(prior.terms, prior, set(), turn.policy, source=turn.source, act=act)
    return stage > published.stage


def is_current_assent(turn: Turn):
    model = turn.model_reading
    prior = turn.prior
    return bool(
        model
        and model.act == "accept"
        and model.accept_target == "current_offer"
        and not model.question_quotes
        and prior.quote
        and prior.status == "quoted"
        and model_acceptance_is_plain(
            turn.source,
            turn.reading,
            prior.quote["total"],
            model,
            turn.diff,
            prior.quote.get("offer_terms"),
        )
    )


def standing_offer_reply(turn: Turn):
    """An offer is on the table and the turn changes nothing: answer it and leave the offer."""
    source, prior, diff, voice = turn.source, turn.prior, turn.diff, turn.voice
    scope_request, requirements, grammar_target = (
        turn.scope_request,
        turn.requirements,
        turn.grammar_target,
    )
    preserve = turn.preserve
    if not (scope_request or requirements) and prior.status in {"quoted", "awaiting_review"}:
        act = model_act(turn.model_reading)
        if pushback_step_open(turn) and not leaves(source, act):
            return None
        if (
            prior.status == "quoted"
            and not (diff.new or diff.compensation_changed)
            and "?" not in source
            and first_match(r"^\s*(?:quick note|just a heads-up|solo para avisar)\s*[:—-]", source)
        ):
            return preserve(voice.pick("Thanks for the heads-up.", "Gracias por avisar.")) | {
                "fixed_reply": True
            }
        if (
            prior.status == "quoted"
            and not (diff.new or diff.compensation_changed or "?" in source)
            and (comparison := comparison_amount(source))
        ):
            amount = f"USD {comparison:,.2f}".removesuffix(".00")
            question = voice.pick(
                f"Is {amount} your budget for this package, or are you sharing it as a comparison?",
                f"¿{amount} es su presupuesto para este paquete o lo mencionan como referencia?",
            )
            if turn.last_reply != question:
                return preserve(question) | {"fixed_reply": True}
        model = turn.model_reading
        if (
            prior.quote
            and prior.scope_alternative
            and model
            and model.full_package
            and not (diff.compensation_changed or set(diff.new) - {"deliverables"})
            and (
                "package_choice" in model.question_topics
                or (model.accept_target in {"alternative", "unclear"} and model.offer_quotes)
            )
        ):
            terms = Terms.model_validate(prior.quote["offer_terms"])
            main = voice.package(terms.deliverables)
            price = voice.usd(prior.quote["total"])
            option = voice.option(terms, prior.scope_alternative)
            return preserve(
                voice.pick(
                    f"Which would you like to confirm: {main} for {price}, or {option}?",
                    f"¿Qué prefieren confirmar: {main} por {price} o {option}?",
                )
            ) | {"answered_topic": "package_choice"}
        topic = information_topic(source, turn.model_reading.offer_quotes if turn.model_reading else ())
        ack = acknowledgment_language(source)
        if (
            prior.status == "awaiting_review"
            and not topic
            and (
                ack
                or first_match(
                    r"^\s*(?:for clarity,?\s+)?we(?:['’]re| are) not confirming(?: any deal)?"
                    r"(?: in this message| yet)?[.!]?\s*$",
                    source,
                )
            )
        ):
            topic = "recap"
        # "Can we keep net 60? Can you send the media kit?": the term change is read and priced;
        # the question is covered alongside it (cover_questions), never in its place. A
        # deliverable named in the question ("are the 3 Stories included?") is what it asks about.
        if topic and is_current_assent(turn):
            return None
        if topic and not (set(diff.new) - {"deliverables"} or diff.compensation_changed):
            answers = model_questions(turn.model_reading)["tool_answers"]
            found = [
                answer
                for question, _ in question_sentences(source)
                if (answer := tool_answer(question, answers))
            ]
            if topic in {"media", "media_followup"} and found:
                # The creator's own data answers it (tools.py): nothing to note for her.
                return preserve(" ".join(dict.fromkeys(found))) | {"answered_topic": topic}
            return preserve(information_reply(topic, voice, prior.quote, source, prior.brief_notes)) | {
                "answered_topic": topic
            }
        if prior.status == "awaiting_review" and review_stands(
            source, diff, prior, model_act(turn.model_reading)
        ):
            # The offer is with the creator, and that is a fact about the deal: a message that
            # changes nothing ("ok", "any update?", a side question) leaves it there. Re-pricing
            # the turn from its own words would put the earlier price back on the table and
            # take the decision away from the creator.
            reasons = prior.review_reasons or []
            if bare_why(source) or first_match(WHY_HELD, source):
                return preserve(voice.why_held(reasons))
            return preserve(voice.review_pending(again=prior.said("review_pending")))
        act = model_act(turn.model_reading)
        if prior.quote and not withdraws(source, act):
            if pushback_step_open(turn) and not leaves(source, act):
                # The first push on our price with a reachable budget earns a step: it is
                # priced below, not answered with a request for a final number or a goodbye.
                return None
            # Feedback on the old price cannot consume a verified counter or edit.
            if diff.compensation_changed or diff.new:
                return None
            if feedback := feedback_kind(source, act):
                budget = prior.terms.brand_amount
                reviewable = budget is not None and Decimal(budget) >= LOWBALL_SHARE * Decimal(
                    prior.quote["total"]
                )
                said = voice.price_feedback(
                    feedback,
                    prior.quote["total"],
                    amendment=prior.baseline_frozen,
                    budget=budget,
                    reviewable=reviewable,
                )
                if budget is not None and turn.last_reply:
                    # The same push again: the next step, not the same sentences once more.
                    again = voice.price_feedback_again(prior.quote["total"], budget, reviewable)
                    if said in turn.last_reply:
                        # "in", not "==": the last reply may carry the package that fits.
                        said = again
                    elif again in turn.last_reply:
                        said = voice.price_feedback_holding(prior.quote["total"], budget)
                if (
                    prior.scope_alternative
                    and budget is not None
                    and Decimal(budget) < Decimal(prior.quote["total"])
                ):
                    # The package that fits the budget stays on the table: holding the price is
                    # an answer only when the brand still sees a way to stay within its number.
                    option = voice.alternative(prior.terms, prior.scope_alternative)
                    if option not in said:
                        said = f"{said} {option}"
                return preserve(said)
            if turns_down(source, act):
                smaller = fitting_alternative(prior) if on_price(source, act) else None
                return preserve(voice.refused(prior.terms, smaller))
            if ack and not grammar_target:
                return preserve(voice.acknowledgment())
    return None


def yes_fits_two_offers(prior: DealSheet, source: str, total: str) -> bool:
    """A bare "deal" after a reply that showed two prices, from a brand whose stated ceiling is
    under the main one: it may mean the smaller package that fits. Closing the larger one would
    record an agreement above what the brand said it can pay (live, 2026-12-16: "our absolute
    max is 2,250" … "Deal, send it over" closed at USD 2,450)."""
    ceiling = prior.terms.brand_amount
    return bool(
        prior.scope_alternative
        and ceiling
        and Decimal(ceiling) < Decimal(total)
        and not re.search(r"[0-9]", source)
    )


def published_offer_reply(turn: Turn):
    """A turn on a published quote: a yes that closes it, or one that needs the terms back."""
    source, prior, diff, voice, language = turn.source, turn.prior, turn.diff, turn.voice, turn.language
    scope_request, requirements, grammar_target = (
        turn.scope_request,
        turn.requirements,
        turn.grammar_target,
    )
    reading, model_reading = turn.reading, turn.model_reading
    preserve = turn.preserve
    published_quote = prior.quote
    if (
        not (
            scope_request
            or requirements
            or prior.pending_requirements
            or prior.pending("confirm_package")
        )
        and prior.status == "quoted"
        and published_quote
    ):
        offer_terms = Terms.model_validate(published_quote["offer_terms"])
        total = published_quote["total"]
        # A restated yes may carry a question about the paperwork ("can you send over the
        # agreement?"); acceptance_target already checked that nothing else is asked.
        if not (diff.new or diff.unreadable) and (
            grammar_target == "offer" or not acceptance_is_blocked(source)
        ):
            model_target = (
                model_reading.accept_target if model_reading and model_reading.act == "accept" else None
            )
            direct_assent = not prior.scope_alternative and REFERENTIAL_ASSENT.fullmatch(source)
            model_assent = model_target == "current_offer" and model_acceptance_is_plain(
                source, reading, total, model_reading, diff, published_quote.get("offer_terms")
            )
            invited_yes = prior.said("invited_deal") and bool(
                re.fullmatch(r"\W*(?:yes|yeah|yep|s[ií])\W*", source, re.IGNORECASE)
            )
            invited_confirm = prior.said("invited_confirm") and bool(
                re.fullmatch(r"\W*confirm(?:ed|o|amos|en|ado)?\W*", source, re.IGNORECASE)
            )
            # The last reply restated this offer and asked for a yes: a plain yes closes it.
            question = prior.pending("close_offer")
            confirmed = bool(
                question
                and question.offer == offer_key(prior)
                # The reply named one offer, so "I accept that" can only mean that offer, even
                # when a smaller alternative was mentioned earlier.
                and (is_assent_only(source) or REFERENTIAL_ASSENT.fullmatch(source))
                and not names_other_amount(source, total)
            )
            accepted = (
                grammar_target in {"offer", "offer_at_brand_amount"}
                or invited_yes
                or invited_confirm
                or confirmed
            )
            earlier_offer = (
                first_match(ACCEPTANCE, source) or first_match(r"\bI accept\b", source)
            ) and first_match(
                r"\b(?:(?:earlier|previous|original|first|old) (?:offer|quote|one)"
                r"|(?:oferta|propuesta|cotizaci[oó]n) (?:anterior|original|inicial)"
                r"|(?:la primera|an earlier one))\b",
                source,
            )
            if not accepted and (
                earlier_offer or model_target in {"earlier_offer", "alternative", "unclear"}
            ):
                if likely := likely_earlier_offer(prior):
                    return preserve(
                        voice.which_earlier_offer(offer_terms, total, likely, prior.terms.brand_amount)
                    ) | {"asks_to_close_alternative": True}
                return preserve(voice.which_offer(offer_terms, total)) | {"asks_to_close": True}
            if turn.contract_decides:
                # The contract read the turn: a yes is its accept (now grammar_target), or a plain
                # yes to the question our last reply asked. Assent patterns decide nothing.
                direct_assent = model_assent = False
            if (
                (accepted or model_assent)
                and not confirmed
                and yes_fits_two_offers(prior, source, total)
            ):
                return preserve(voice.which_offer(offer_terms, total)) | {"asks_to_close": True}
            if (accepted or direct_assent or model_assent) and (
                grammar_target != "offer_at_brand_amount" or prior.offer_id
            ):
                outcome = result(
                    prior.model_copy(update={"reply_language": language}),
                    "quoted",
                    voice.accept_prompt(offer_terms, total),
                    tier=prior.tier,
                )
                outcome["accept"] = True
                outcome["source_offer"] = prior.offer_id
                if grammar_target == "offer_at_brand_amount":
                    outcome["accept_amount"] = accepted_amount(source)
                return outcome
        # A yes that cannot close as written ("Perfecto.", "Deal, once legal signs off", "Deal. When
        # do you need the product?") gets the exact terms back and is asked for a plain yes, never
        # the price restated as if it were a counter.
        statements = [part for part in re.split(r"(?<=[.!?])\s+", source) if "?" not in part]
        if not (diff.new or diff.unreadable or names_other_amount(source, total)) and (
            (grammar_target == "restate" and (not diff.same or contains_assent(source)))
            or (acceptance_is_blocked(source) and any(contains_assent(part) for part in statements))
            # "Perfecto.", "Deal?": a yes, or a question whether there is one.
            or (grammar_target is None and is_assent_only(source.replace("?", ".")))
        ):
            return preserve(voice.accept_prompt(offer_terms, total)) | {"asks_to_close": True}
        if grammar_target == "alternative":
            return preserve(voice.which_offer(offer_terms, total)) | {"asks_to_close": True}
        # "Do you delete the video after the license?" names a term without changing one.
        after_license_only = all(
            first_match(_EXTRA_QUESTIONS["rights_after_usage"][0], question)
            for question in re.findall(r"[^.!?¿]*\?", source)
        )
        # A term word with nothing read ("is the date flexible?", "her own videos?") is not a
        # change nobody understood when the message only asks.
        word_only = diff.unreadable == {"terms"} and not reading.patch and not reading.unresolved
        unchanged = not (
            diff.new
            or (diff.unreadable and not (after_license_only or word_only))
            or diff.compensation_changed
        )
        if unchanged and "brand_amount" not in reading.patch and only_escalates(source):
            # "Please ask Lucía." with nothing to ask her: find out what to take to her.
            return preserve(voice.ask_what_to_pass())
        act = model_act(turn.model_reading)
        pushing = pushback_step_open(turn) or act in PRICE_ACTS or states_objection(source, act)
        if (
            unchanged
            and "brand_amount" not in reading.patch
            and not pushing
            and asks_without_changing(source)
        ):
            # Questions that change nothing: the reply is their answers (cover_questions), never
            # the rate restated as filler.
            return preserve("") | {"questions_only": True}
    return None


def prepare_sheet(turn: Turn, source_id: int) -> None:
    """The sheet this turn builds on: what was read, a settled format, rights asked for."""
    source, prior, reading, policy, voice = (
        turn.source,
        turn.prior,
        turn.reading,
        turn.policy,
        turn.voice,
    )
    language, now, requirements = turn.language, turn.now, turn.requirements
    sheet = update_sheet(prior, reading, source_id, language, now)
    model = turn.model_reading
    if model and model.mandatory_payment_quote and model.payment_days == sheet.terms.payment_days:
        sheet.mandatory_payment = Evidence(message_id=source_id, text=model.mandatory_payment_quote)
    elif "payment_days" not in reading.patch and sheet.terms.payment_days == prior.terms.payment_days:
        sheet.mandatory_payment = prior.mandatory_payment
    proof = turn.model_reading.category_proof if turn.model_reading else None
    if (
        proof
        and proof.evidence
        and proof.source_id is not None
        and "category" in reading.patch
        and reading.patch["category"][1] == proof.evidence
    ):
        sheet.evidence["category"] = Evidence(message_id=proof.source_id, text=proof.evidence)
    # Before screening and pricing: a budget and a format named without a count are a package.
    fit_note = settle_format(sheet, prior, source, policy, voice)
    if not prior.published_price:
        blocked_budget = (
            counter_blocked(source, policy)
            if "brand_amount" in reading.patch
            else prior.counter_budget_blocked
        )
        sheet.counter_budget_blocked = blocked_budget or None
    sheet.pending_requirements = requirements
    languages = policy.get("content_languages") or []
    if (
        sheet.terms.deliverables
        and not sheet.terms.content_language
        and "content_language" not in sheet.unresolved
        and len(languages) == 1
    ):
        # A creator who only makes content in one language never needs to ask for it: the
        # quote states it, and a brand that wants another language says so.
        sheet.terms = sheet.terms.model_copy(update={"content_language": languages[0]})
    requested_rights = rights_transfer(source)
    if requested_rights or prior.rights_not_offered:
        sheet.rights_not_offered = sorted(set(prior.rights_not_offered or ()) | set(requested_rights))
    claims = content_claims(source)
    turn.sheet, turn.fit_note = sheet, fit_note
    turn.requested_rights, turn.claims = requested_rights, claims


def ending_reply(turn: Turn):
    """The brand walks away, cancels, or the message is filtered."""
    source, prior, sheet, voice, first_turn = (
        turn.source,
        turn.prior,
        turn.sheet,
        turn.voice,
        turn.first_turn,
    )
    reading, intent = turn.reading, turn.intent
    # A plain no while the creator is still deciding ends the request: the pending approval is
    # superseded with this turn, so the creator is never asked to approve a deal the brand left.
    # A plain no while a question is open ("Not interested then, thanks.") ends the request too;
    # a bare "No." may just answer the question, so it does not.
    bare_no = re.fullmatch(r"\W*(?:no|nope)\W*", source, re.IGNORECASE)
    act = model_act(turn.model_reading)
    cancelling = not first_turn and prior.baseline_frozen and cancels(source, act)
    if (
        (withdraws(source, act) and (not first_turn or ends_in_words(source)))
        or cancelling
        or (
            not first_turn
            # A no to the package question declines the package, not the deal.
            and reading.package_exit != "no"
            and (prior.status == "awaiting_review" or (prior.status == "clarifying" and not bare_no))
            and turns_down(source, act)
        )
    ):
        if act is not None and not first_turn and not ends_in_words(source):
            # Ending is final: the conversation takes no more messages. Claude's reading alone
            # ("we'll circle back on this one") says goodbye and leaves the offer where it is.
            pause = turn.preserve(voice.left_open(amendment=prior.baseline_frozen))
            pause["sheet"]["paused"] = True
            return pause | {"fixed_reply": True}
        if cancelling:
            # Only the creator can release a signed deal: flag it and keep the agreement.
            flagged = sheet.model_copy(update={"cancel_requested": True})
            return result(flagged, "withdrawn", voice.cancel_flagged())
        return result(sheet, "withdrawn", voice.withdrawn(amendment=prior.baseline_frozen))
    if is_filtered(source, prior, reading, intent):
        return result(sheet.model_copy(update={"score": 0}), "filtered", None)
    return None


EVENT_FIELDS = {"date": "event_date", "place": "event_location"}


# What a short "when?" can be about besides the event: the deal's own steps and content.
DEAL_TOPIC = (
    r"\b(?:quote|price|rate|offer|invoice|contract|payment|video|reel|short|stories|integration"
    r"|post|publish\w*|live|cotizaci[oó]n|precio|tarifa|oferta|factura|contrato|pago|publica\w*"
    r"|integraci[oó]n|historias)\b"
)


EVENT_LOGISTICS_QUESTION = (
    r"\b(?:where|when|what date|which (?:city|venue|day)|d[oó]nde|cu[aá]ndo|qu[eé] (?:fecha|d[ií]a|ciudad|lugar))\b"
    r"[^?]*\?"
)


def content_date(text: str, today, language: str):
    """The one date in the sentences that do not name the event, if it is a publication date."""
    sentences = [part for part in re.split(r"(?<=[.!?;])\s+|\n+", text) if part.strip()]
    rest = " ".join(part for part in sentences if not first_match(EVENT_CUE, part))
    found, _ = date_evidence(rest, today, day_first=language == "es") if rest else (None, False)
    if found and publication_date_supported(found[0], today):
        return found[0]
    return None


def attendance_note(item: PendingRequirement, *, corrected=False) -> str:
    """The creator-visible entry for an in-person request: what, when and where."""
    lead = "Updated in-person request" if corrected else "In-person request"
    return (
        f"{lead}: {item.evidence.text.strip()[:160]}. Event date {item.event_date}; "
        f"location {item.event_location}."
    )


def attendance_reply(turn: Turn, settled: SettledRequirements):
    """An in-person request: the event's date and place first, then one request to the creator.

    Attendance is outside the creator's priced formats, so it is an inquiry. Only the missing
    details are asked for; once both are in the brand's words the request goes to the creator
    once, with them, and a later change of date or place goes once more as an update. The event
    date is never the content's publication date, and a fee named for the event is not a budget.
    Mixed with other extras, the usual one question about them is asked instead.
    """
    source, prior, voice = turn.source, turn.prior, turn.voice
    candidates = list({item.id: item for item in [*settled.open, *settled.fresh]}.values())
    attending = [item for item in candidates if item.kind == "in_person"]
    if not attending or any(item.kind != "in_person" and not item.escalated for item in candidates):
        return None
    item = attending[0]
    fresh = item in settled.fresh
    asked = bool(set(prior.last_asked or ()) & set(EVENT_FIELDS.values()))
    text = current_message_text(source)
    cue = bool(first_match(EVENT_CUE, text))
    deliverables = turn.reading.patch.get("deliverables")
    when, where = event_details(
        source,
        turn.now.date(),
        spanish=turn.language == "es",
        whole=not deliverables,
        exclude=(voice.name,),
    )
    package = voice.package(turn.sheet.terms.deliverables) if turn.sheet.terms.deliverables else None
    note, asks_back = None, False
    if item.escalated:
        # Once passed on, only a message about the event can change it: a date or a name in
        # "can the video go live on March 25?" or "send the invoice to Acme" is not the event's.
        if not cue:
            return None
        changed = {
            field: value
            for field, value in (("event_date", when), ("event_location", where))
            if value and value != getattr(item, field)
        }
        if not changed:
            return None
        updated = item.model_copy(update=changed)
        reply = voice.attendance_passed(updated.event_date, updated.event_location, corrected=True)
        note, missing = attendance_note(updated, corrected=True), []
    else:
        # A turn about something else ("could he do a TikTok?") leaves the request open.
        # "¿Y dónde sería?": the brand asks the agent for the event's own logistics.
        asks_back = (
            bool(first_match(EVENT_LOGISTICS_QUESTION, text))
            and (cue or (len(text.split()) <= 5 and not first_match(DEAL_TOPIC, text)))
            and not (when or where)
        )
        if not (fresh or cue or when or where or asks_back or item in settled.insisting):
            return None
        updated = item.model_copy(
            update={
                "event_date": when or item.event_date,
                "event_location": where or item.event_location,
            }
        )
        missing = [key for key, field in EVENT_FIELDS.items() if not getattr(updated, field)]
        if missing and asks_back:
            reply = voice.attendance_unknown(missing)
        elif missing:
            again = asked and not (when or where)
            reply = voice.attendance_details(missing, again=again, package=package)
        else:
            updated = updated.model_copy(update={"escalated": True})
            reply = voice.attendance_passed(updated.event_date, updated.event_location, package=package)
            note = attendance_note(updated)
    # A message about the event changes nothing commercial: a fee is the event's, not a budget,
    # and its date is not the content's publication date.
    base = turn.sheet
    if not deliverables:
        base = base.model_copy(
            update={
                "terms": base.terms.model_copy(update={"brand_amount": prior.terms.brand_amount}),
                "brand": prior.brand,
                "highest_brand_amount": prior.highest_brand_amount,
                "budget_terms": prior.budget_terms,
            }
        )
    publication = base.terms.publication_date
    if when and str(publication or "") == when != str(prior.terms.publication_date or ""):
        publication = prior.terms.publication_date
    if when and deliverables and not publication:
        # "One Short on Feb 13. The event is on March 15": the other sentence dates the content.
        publication = content_date(text, turn.now.date(), turn.language) or publication
    if publication != base.terms.publication_date:
        issues = {key: value for key, value in base.field_issues.items() if key != "publication_date"}
        base = base.model_copy(
            update={
                "terms": base.terms.model_copy(update={"publication_date": publication}),
                "field_issues": issues,
            }
        )
    kept = [updated if entry.id == item.id else entry for entry in candidates]
    held = base.model_copy(
        update={
            "reply_language": turn.language,
            "pending_requirements": kept,
            "last_asked": [EVENT_FIELDS[key] for key in missing] or None,
        }
    )
    outcome = result(held, "clarifying", reply, tier=1) | (
        {"answered_topic": "event_logistics"} if asks_back else {}
    )
    return outcome | ({"escalated": True, "creator_note": note} if note else {})


def requirement_reply(turn: Turn):
    """A request the creator does not price (an event, a buyout): asked once, then passed on."""
    source, prior, sheet, voice, policy = turn.source, turn.prior, turn.sheet, turn.voice, turn.policy
    requirements, reading, last_reply, language = (
        turn.requirements,
        turn.reading,
        turn.last_reply,
        turn.language,
    )
    with_rights_note = turn.with_rights_note
    if requirements:
        settled = settle_requirements(source, prior, requirements, reading, voice, last_reply)
        if (outcome := attendance_reply(turn, settled)) is not None:
            return outcome
        menu = None if sheet.terms.deliverables else list(policy["rates"])
        if menu and menu_listed(menu, voice, last_reply):
            # The formats were the last reply: the brand has them on screen.
            menu = None
        if settled.fresh:
            # A request the creator does not offer is asked about once.
            pending = [(item.kind, item.evidence.text) for item in settled.fresh]
            return result(
                sheet,
                "clarifying",
                with_rights_note(voice.confirm_unpriced_requirements(pending, formats=menu)),
                tier=1,
            )
        if settled.insisting:
            # The brand wants it all the same: the creator hears about it once, with the brand's
            # own words, and the brand is told so once. Nothing else in the turn is read as a
            # change to the package: an amount here is a fee for the request, a date its date.
            kinds = [item.kind for item in settled.insisting]
            passing = not all(item.escalated for item in settled.insisting)
            kept = [
                item.model_copy(update={"escalated": True}) if item in settled.insisting else item
                for item in settled.open
            ]
            held = prior.model_copy(update={"reply_language": language, "pending_requirements": kept})
            reply = voice.requirement_passed(kinds, formats=menu, again=not passing)
            outcome = result(held, "clarifying", reply, tier=1)
            return outcome | ({"escalated": True} if passing else {})
        # Asked once already and not insisted on: the request waits in the background while the
        # turn goes on. A quote sets it aside and says so.
        sheet.pending_requirements = settled.open
        requirements = settled.open
        turn.requirements = requirements
    return None


def format_reply(turn: Turn, missing: list, stop):
    """Terms are missing and the format is the question: a greeting, a count, the menu."""
    source, prior, sheet, voice, policy = turn.source, turn.prior, turn.sheet, turn.voice, turn.policy
    reading, last_reply, first_turn = turn.reading, turn.last_reply, turn.first_turn
    with_rights_note = turn.with_rights_note
    if first_turn and not reading.patch and greeting_only(source):
        # "hi" gets a hello and an open question, not a form to fill in.
        record_asks(sheet, ["deliverables"])
        return result(sheet, "clarifying", voice.greeting(list(policy["rates"])), tier=1)
    if question := reading.package_question:
        return result(
            sheet,
            "clarifying",
            package_question_text(voice, question, sheet.terms),
            tier=1,
        ) | {
            "fixed_reply": True,
            "confirm_package": question.model_dump(mode="json", exclude={"kind"}, exclude_none=True),
        }
    if "deliverables" in missing:
        _, ambiguous = detect_deliverables(source)
        shorts = re.fullmatch(
            r"(?:youtube|yt) shorts|shorts (?:de|en) youtube", ambiguous, re.IGNORECASE
        )
        # A format named without a count, now or earlier ("some YouTube Shorts", then "not
        # sure yet"): ask how many of it, never the whole menu again.
        code = "youtube_short" if shorts else sheet.pending_format
        rate = rate_for(policy, code) if code else None
        if rate and voice.how_many(code) in (last_reply or "") and sheet.terms.brand_amount is None:
            # Asked already and the brand doesn't know yet: the unit price helps it decide.
            sheet.pending_format = code
            record_asks(sheet, ["deliverables"])
            return result(
                sheet, "clarifying", with_rights_note(voice.count_unsure(code, rate[0])), tier=1
            )
        if rate:
            sheet.pending_format = code
            message = voice.clarify(
                [voice.how_many(code)],
                first_turn=first_turn,
                # The unit rate is what lets the brand answer "how many".
                price_asked=True,
                standard_rates=[(code, rate[0])],
            )
            if not first_turn and sheet.terms.brand_amount is None:
                message += " " + voice.pick(
                    "If you share a budget, I can tell you how many it covers.",
                    "Si me comparten un presupuesto, les digo cuántos cubre.",
                )
            record_asks(sheet, ["deliverables"])
            return result(sheet, "clarifying", with_rights_note(message), tier=1)
    unsupported = [line.code for line in sheet.terms.deliverables if rate_for(policy, line.code) is None]
    if stop == "unsupported_scope" and unsupported:
        if prior.last_asked == ["deliverables_choice"] and "deliverables" not in reading.patch:
            # The menu is already on screen ("ok"): ask for the pick, don't repeat the refusal.
            message = voice.which_format(list(policy["rates"]))
        elif (
            prior.last_asked == ["deliverables_choice"]
            or menu_listed(list(policy["rates"]), voice, last_reply)
        ) and (closest := closest_format(unsupported, policy)):
            # Another format she doesn't sell, right after the menu: point at the nearest one
            # instead of listing them all again.
            message = voice.unsupported_again(unsupported, closest, rate_for(policy, closest)[0])
        else:
            message = voice.unsupported_scope(
                unsupported,
                list(policy["rates"]),
                first_turn=first_turn,
                addressed_to=addressed_to_someone_else(source, voice.name),
            )
        if under_card := under_cheapest_rate(sheet, policy, voice, prior):
            message = after_opener(message, under_card, voice, first_turn)
        record_asks(sheet, ["deliverables_choice"])
        return result(sheet, "clarifying", with_rights_note(message), tier=1)
    return None


def clarification_fields(turn, missing, sheet, voice):
    issue_notes = {
        key: note
        for key in missing
        if (issue := sheet.field_issues.get(key)) and (note := voice.issue_note(issue))
    }
    asked_keys = [key for key in missing if key in QUESTIONS and key not in issue_notes][:3]
    questions = [ask_for(key, sheet, voice) for key in asked_keys]
    if "deliverables" in asked_keys and (
        open_items := unclear_item_questions(turn.model_reading, voice)
    ):
        # The brand did say what it wants, in words that leave one thing open: ask that thing,
        # in its words, instead of "which deliverables do you need?" as if it had said nothing.
        at = asked_keys.index("deliverables")
        questions[at : at + 1] = (
            [" ".join(open_items)]
            if len(open_items) == 1
            else [voice.pick(" and ", " y ").join(open_items)]
        )
    return issue_notes, asked_keys, questions


def questions_reply(turn: Turn, missing: list, stop):
    """Terms are missing: ask for them, at most three at a time, saying why when it helps."""
    source, prior, sheet, voice, policy = turn.source, turn.prior, turn.sheet, turn.voice, turn.policy
    reading, last_reply, first_turn, fit_note = (
        turn.reading,
        turn.last_reply,
        turn.first_turn,
        turn.fit_note,
    )
    with_rights_note = turn.with_rights_note
    assert sheet is not None
    # A field whose answer could not be used gets its own sentence saying why.
    issue_notes, asked_keys, questions = clarification_fields(turn, missing, sheet, voice)
    # Asked last turn and still open with nothing new to say: never the same question again.
    repeat = bool(asked_keys) and set(asked_keys) <= set(prior.last_asked or ()) and not reading.patch
    if stop == "past_date" and sheet.terms.publication_date:
        # Say why the date is asked again: "confirm the publication date" alone reads as if
        # the brand never gave one.
        passed = voice.when(sheet.terms.publication_date)[3:]
        questions = [
            voice.pick(
                f"a new publication date, since {passed} has already passed",
                f"una nueva fecha de publicación, porque el {passed} ya pasó",
            )
            if key == "publication_date"
            else question
            for key, question in zip(asked_keys, questions, strict=True)
        ]
    slash = re.search(r"\b([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})\b", source)
    if "publication_date" in missing and slash and max(int(slash[1]), int(slash[2])) <= 12:
        # "03/04/2027" reads as March 4 or April 3: say which two dates are possible.
        first, second = (
            date(int(slash[3]), int(slash[1]), int(slash[2])),
            date(int(slash[3]), int(slash[2]), int(slash[1])),
        )
        questions = [
            voice.pick(
                f"whether {slash[0]} means {voice.when(first)[3:]} or {voice.when(second)[3:]}",
                f"si {slash[0]} es {voice.when(first)[3:]} o {voice.when(second)[3:]}",
            )
            if key == "publication_date"
            else question
            for key, question in zip(asked_keys, questions, strict=True)
        ]
    loose = vague_timing(source) if "publication_date" in asked_keys else None
    noted = sheet.terms.brand_amount if "brand_amount" in reading.patch and not first_turn else None
    price_asked = asks_price(source, turn.model_reading.price_quotes if turn.model_reading else ())
    focused_format_question = bool(
        turn.model_reading
        and (turn.model_reading.unclear_items or (price_asked and missing == ["deliverables"]))
    )
    if (
        focused_format_question
        and asked_keys == ["deliverables"]
        and turn.model_reading is not None
        and not turn.model_reading.unclear_items
    ):
        questions = [
            voice.pick(
                "the platform and format for the content", "la plataforma y el formato del contenido"
            )
        ]
        price_asked = False
    menu_priced = False
    if reading.zero_budget and "brand_amount" in missing:
        other_questions = [
            question
            for key, question in zip(asked_keys, questions, strict=True)
            if key != "brand_amount"
        ]
        message = voice.pick(
            "Did you mean a product-only collaboration, or is there a paid budget in USD?",
            "¿Se refieren a una colaboración solo por canje o hay un presupuesto en USD?",
        )
        if other_questions:
            message += " " + voice.clarify(other_questions, first_turn=False, price_asked=price_asked)
    else:
        # "What do you charge?" before any format: the list price of every format she sells.
        # List prices are public; the floors are never named (plan: answering, pre-scope price).
        # "What's the lowest?" is not answered by list prices: it keeps "depends on the scope".
        menu_priced = (
            price_asked
            and not sheet.terms.deliverables
            and bool(policy.get("rates"))
            and not focused_format_question
            and not first_match(LOWEST_PRICE, source)
        )
        standard_rates = [
            (line.code, rate_for(policy, line.code)[0])
            for line in sheet.terms.deliverables
            if rate_for(policy, line.code)
        ] or [(code, rate_for(policy, code)[0]) for code in policy["rates"] if menu_priced]
        objection = pushes_on_price(source, model_act(turn.model_reading))
        price_asked = price_asked or objection
        # Only the date or the language missing: neither changes the price, so the package
        # is priced now instead of a rate per unit.
        package_quote = None
        if (
            sheet.terms.deliverables
            and set(missing) <= {"publication_date", "content_language"}
            and all(rate_for(policy, line.code) for line in sheet.terms.deliverables)
        ):
            package_quote = compute_quote(sheet.terms, policy, 0)
            package_quote["offer_terms"] = sheet.terms.model_dump(mode="json")
        if issue_notes and not questions:
            message = voice.opener(first_turn) + " ".join(issue_notes.values())
        else:
            message = voice.clarify(
                questions,
                first_turn=first_turn,
                noted_amount=noted,
                price_asked=price_asked,
                standard_rates=standard_rates if price_asked else (),
                repeat=repeat and not price_asked,
                package_quote=package_quote,
            )
            if objection and package_quote and not sheet.terms.brand_amount:
                message += " " + voice.objection_options(
                    sheet.terms, cheaper_options(sheet.terms, policy)
                )
            if issue_notes:
                message += " " + " ".join(issue_notes.values())
    if asked_keys and bare_why(current_message_text(source)):
        # "why?" after a question: give the reason, then ask again.
        message = voice.why_asking() + " " + message
    if loose and not first_turn:
        # "next week" answered the date question in part: say so before asking for the day.
        message = voice.loose_timing(loose) + message
    menu_shown = menu_listed(list(policy.get("rates") or ()), voice, last_reply)
    if (
        "deliverables" in missing
        and "deliverables" not in sheet.field_issues
        and policy.get("rates")
        and not (menu_shown or menu_priced or focused_format_question)
    ):
        # Name the formats, so "which deliverables?" is answerable and never asked blind twice.
        message += " " + voice.format_menu(
            list(policy["rates"]), elsewhere=platforms_not_offered(source, policy)
        )
    if note := fit_note or under_cheapest_rate(sheet, policy, voice, prior):
        message = after_opener(message, note, voice, first_turn)
    record_asks(sheet, [*asked_keys, *issue_notes])
    return result(sheet, "clarifying", with_rights_note(message), tier=1)


def quoted_reply(turn: Turn, screening):
    """Every term is known: price the package, hold an exception for the creator, or quote."""
    source, prior, sheet, voice, policy = turn.source, turn.prior, turn.sheet, turn.voice, turn.policy
    reading, diff, last_reply, first_turn, now = (
        turn.reading,
        turn.diff,
        turn.last_reply,
        turn.first_turn,
        turn.now,
    )
    scope_request, model_reading, fit_note = turn.scope_request, turn.model_reading, turn.fit_note
    with_rights_note = turn.with_rights_note
    pricing = price(
        source,
        sheet,
        prior,
        reading,
        screening,
        policy,
        first_turn=first_turn,
        scope_request=scope_request,
        act=model_act(model_reading),
    )
    # Step 6: exceptions go to the creator unless they already approved this exact package.
    previous_quote = prior.quote or (prior.published_price.quote if prior.published_price else {})
    reasons = pricing.reasons
    if (
        "below_floor" not in reasons
        and not sheet.terms.noncash_description
        and Decimal(pricing.amount) < floor_total(screening.offered, policy)
    ):
        # A total under the floor is an exception however the turn reached it: a final offer
        # declared now, or a price the creator approved earlier and this turn keeps. The second
        # is covered by that approval and keeps its mark; anything else is theirs to decide.
        reasons = [*reasons, "below_floor"]
    if covered_by_approval(
        previous_quote, screening.offered, reasons, pricing.amount, pricing.quote, policy
    ):
        for key in ("creator_approval", "approved_reasons", "approved_terms", "approved_total"):
            if key in previous_quote:
                pricing.quote[key] = previous_quote[key]
    elif reasons:
        candidate = ScopedOffer(terms=screening.offered, amount=pricing.amount, reasons=reasons)
        held = sheet.model_copy(
            update={"defaults": screening.defaults, "stage": pricing.stage, "pending_requirements": []}
        )
        return result(held, "awaiting_review", None, tier=3, candidate=candidate)

    sheet.stage = pricing.stage
    sheet.first_counter = pricing.first_counter or pricing.retains_first_counter or None
    sheet.counter_budget_blocked = None
    sheet.quote = pricing.quote
    sheet.defaults = screening.defaults
    sheet.payment_countered = True if screening.payment_counter else prior.payment_countered
    sheet.valid_until = (now + timedelta(days=7)).isoformat()
    reply = quote_reply(
        sheet,
        prior,
        screening,
        pricing,
        voice,
        policy,
        first_turn=first_turn,
        scope_request=scope_request,
        side_question=(
            is_side_question(source)
            or bool(
                model_reading
                and set(model_reading.question_topics)
                & {"rights_after_usage", "creator", "process", "other"}
            )
        )
        and not asks_if_bot(source),
        diff=diff,
        pushback=pushes_on_price(source, model_act(model_reading)),
        last_reply=last_reply,
        source=source,
        # A question about the terms is answered, never read as an unclear change.
        question="?" in source or "¿" in source,
        recap=is_recap_question(source),
        breakdown=is_breakdown_request(source),
        product_value=bool(first_match(PRODUCT_OFFER, source)),
    )
    if fit_note:
        reply = after_opener(reply, fit_note, voice, first_turn)
    if pricing.held_offer:
        reply = f"{reply} {voice.take_to_creator(pricing.held_offer, firm=firm_offer(source, model_act(model_reading)))}"
    if screening.payment_counter:
        reply = f"{reply} {voice.payment_standard(screening.payment_counter, screening.offered.payment_days)}"
    if sheet.pending_requirements:
        # A package quoted while a request is still open: the quote leaves the request out and
        # says so, so the brand accepts knowing what it does not include.
        left_out = voice.quote_leaves_out([item.kind for item in sheet.pending_requirements])
        reply = before_closing(reply, left_out, voice)
        sheet.pending_requirements = []
    return result(sheet, "quoted", with_rights_note(reply), tier=3 if sheet.terms.brand_amount else 2)


def scope_question(turn: Turn, source_id: int):
    """Keep the last published offer intact while an unpriced item is unresolved."""
    source, prior, model = turn.source, turn.prior, turn.model_reading
    if not prior.scope_gap and (
        turn.scope_request
        or turn.reading.package_question
        or turn.requirements
        or not needs_check(source, bool(prior.quote))
    ):
        return None
    patch = turn.reading.patch
    terms = prior.terms.model_dump(mode="json")
    for key in ("deliverables", "paid_usage_days"):
        if key in patch:
            terms[key] = patch[key][0]
    coverage = assess_scope(
        source, model, {"terms": terms, "source_id": source_id}, "validated" if model else "fallback"
    )
    if coverage.status == "uncertain":
        for item in prior.terms.deliverables or []:
            coverage.units.setdefault(item.code, item.quantity)
    if prior.scope_gap and coverage.status == "uncertain":
        coverage = extend_scope(prior.scope_gap, coverage)
    elif prior.scope_gap:
        if resolves_scope(
            source,
            prior.scope_gap,
            coverage,
            replacement=bool(
                model and model.act == "change" and model.deliverables and model.item_evidence
            ),
        ):
            prior.scope_gap = None
            return None
        coverage = prior.scope_gap
    if coverage.status != "uncertain":
        return None
    # Existing format and usage questions already handle an unresolved single term.
    if (
        not prior.scope_gap
        and not terms.get("deliverables")
        and not any(item_request(part) for part in coverage.uncovered)
    ):
        return None
    prepare_sheet(turn, source_id)
    if ended := ending_reply(turn):
        return ended
    kept = bool(prior.quote) and not (coverage.covered and "deliverables" in turn.reading.unresolved)
    sheet = prior.model_copy(deep=True) if kept else turn.sheet
    assert sheet is not None
    if prior.scope_gap and not kept:
        sheet.terms.deliverables = prior.terms.deliverables
    sheet.scope_gap = coverage
    sheet.reply_language = "es" if turn.language == "es" else "en"
    sheet.last_asked = ["scope"]
    sheet.pending_question = None
    questions = unclear_item_questions(model, turn.voice)
    reply = turn.voice.missing_scope(again=bool(prior.scope_gap))
    if questions:
        reply = (
            turn.voice.pick("Could you confirm ", "¿Me confirman ")
            + turn.voice.pick(" and ", " y ").join(questions)
            + "?"
        )
    return result(sheet, prior.status if kept else "clarifying", reply, tier=prior.tier) | {
        "fixed_reply": True,
        "preserve_offer": kept,
        "reading": {"unresolved": True, "unread_terms": True},
    }


def turn_outcome(turn: Turn, source_id: int, category_hint):
    """The phases of a brand turn, in order; the first that answers it wins."""
    source, policy, now, prior, reading = turn.source, turn.policy, turn.now, turn.prior, turn.reading
    if question := scope_question(turn, source_id):
        return question
    # Read -> transition: an offer on the table may answer the turn without a new sheet.
    for phase in (standing_offer_reply, published_offer_reply):
        if (outcome := phase(turn)) is not None:
            return outcome
    prepare_sheet(turn, source_id)
    if (outcome := ending_reply(turn)) is not None:
        return outcome
    # Policy: the creator's rules decide what can be offered at all.
    screened = screen(
        source,
        turn.sheet,
        policy,
        now,
        turn.voice,
        category_hint,
        prior=prior,
        restated="payment_days" in reading.patch,
        category_proof=turn.model_reading.category_proof if turn.model_reading else None,
    )
    if isinstance(screened, dict):
        return screened
    screening, stop = screened
    if (outcome := requirement_reply(turn)) is not None:
        return outcome
    # Reply plan: ask for what is missing, or quote.
    if missing := missing_terms(turn.sheet, prior, screening, stop, source, turn.model_reading):
        if (outcome := format_reply(turn, missing, stop)) is not None:
            return outcome
        return questions_reply(turn, missing, stop)
    return quoted_reply(turn, screening)


def without_repeats(
    reply: str,
    last_reply: str | None,
    source: str = "",
    quote=None,
    voice: Voice | None = None,
    *,
    terms_discussed=False,
) -> str:
    """The reply as sent: nothing the last reply said, and the offer's terms stated once."""
    voice = voice or Voice({}, "en")
    return stated_once(
        dropped_repeats(reply, last_reply, source, quote, voice, terms_discussed=terms_discussed),
        voice,
        quote,
    )


def stated_once(reply: str, voice: Voice, quote) -> str:
    """Drop "The offer includes X." when the reply already states X under another lead-in.

    "Proposed terms: organic use only, no exclusivity, net 30." and then "The offer includes
    organic use only, no exclusivity, net 30." (live, 2026-12-16). Checked on the reply as sent:
    a terms line the last reply already said is gone by then, and the answer must stay.
    """
    if not reply or not quote or not quote.get("offer_terms"):
        return reply
    terms = Terms.model_validate(quote["offer_terms"])
    lead = voice.pick("The offer includes", "La oferta incluye")
    for with_fees in (True, False):
        rights = voice.rights(terms, quote, with_fees=with_fees)
        sentence = f"{lead} {rights}."
        if rights and sentence in reply and rights in reply.replace(sentence, "", 1):
            reply = re.sub(r"\s{2,}", " ", reply.replace(sentence, "", 1)).strip()
    return reply


def dropped_repeats(
    reply: str, last_reply: str | None, source: str, quote, voice: Voice, *, terms_discussed=False
) -> str:
    """Drop every sentence the last reply already said, unless nothing would be left: the
    brand read it a moment ago (audit RC5). Short sentences ("Deal.") are kept. The one with our
    price stays when discussing terms or when the brand explicitly asks for it."""
    if not reply or not last_reply:
        return reply
    total = (quote or {}).get("total")
    price = voice.usd(total) if total else None
    asked = bool(PRICE_REQUEST.search(source)) and price
    said = {re.sub(r"\s+", " ", part).strip().casefold() for part in SENTENCE.split(last_reply)}
    kept = []
    for part in SENTENCE.split(reply):
        repeated = re.sub(r"\s+", " ", part).strip().casefold() in said
        if len(part.strip()) < 25 or not repeated:
            kept.append(part)
        elif price and price in part and not asked and terms_discussed:
            kept.append(part)
        elif asked and price in part:
            kept.append(
                voice.pick("As quoted, ", "Como les cotizamos, ") + part[:1].lower() + part[1:]
                if not part.startswith(voice.name)
                else voice.pick("As quoted, ", "Como les cotizamos, ") + part
            )
    if kept and not any("?" in part for part in kept):
        # The question is the reply's next step: said before or not, a reply that had one keeps
        # it. "Noted, USD 3,000." alone left the brand with nothing to answer (live, 2026-12-16).
        asked_again = [part for part in SENTENCE.split(reply) if part.strip().endswith("?")]
        kept += asked_again[-1:]
    return " ".join(kept) if kept else reply


def pushed_again(voice, sheet, offered, quote, previous_quote, last_reply=None) -> str | None:
    """A push after the one it earned a step: ask for the brand's final number or a smaller
    scope, instead of restating the same price."""
    budget = sheet.terms.brand_amount
    if not (sheet.pushed_back and budget and Decimal(budget) < Decimal(quote["total"])):
        return None
    if quote["total"] != previous_quote.get("total"):
        return None
    reply = voice.price_feedback_again(quote["total"], budget, True)
    if last_reply and reply in last_reply:
        # A third push: the same two choices in other words, never the same message twice.
        reply = voice.price_feedback_holding(quote["total"], budget)
    if sheet.scope_alternative:
        reply += " " + voice.alternative(offered, sheet.scope_alternative)
    return reply
