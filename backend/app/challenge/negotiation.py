"""Orchestrate the negotiation turn and expose its existing entry points."""

import re
from datetime import datetime
from decimal import Decimal

from .conditions import (
    assent_after_clearance,
    close_blocker,
    same_offer,
    update_conditions,
    usage_option,
)
from .deal_sheet import (
    TURN_FLAGS,
    PendingRequirement,
    turn_flags,
    with_turn_flags,
)
from .deal_sheet import (
    DealSheet as DealSheet,
)
from .dialog import DECLINE, MAX_ASKS, STANDING_OFFER, YES_OPENER
from .grammar.common import current_message_text as current_message_text
from .grammar.common import first_match
from .grammar.intent import (
    is_assent_only,
    is_refusal,
    is_short_assent,
)
from .grammar.money import injected_spans
from .grammar.numbers import spoken_amounts
from .reader import (
    ModelReading as ModelReading,
)
from .reader import (
    amount_in,
    refusal_evidence,
    uncovered_terms,
)
from .terms import (
    Terms as Terms,
)
from .terms import (
    acceptance_is_blocked,
    acceptance_target,
    brand_reply_language,
)
from .turn_common import PUSHBACK as PUSHBACK
from .turn_common import TAKE_TO_CREATOR as TAKE_TO_CREATOR
from .turn_common import ScopedOffer as ScopedOffer
from .turn_common import bare_counter as bare_counter
from .turn_common import claims_approval as claims_approval
from .turn_common import is_firm_offer as is_firm_offer
from .turn_common import money as money
from .turn_common import names_other_amount, result
from .turn_common import package as package
from .turn_pricing import COUNTER_STEP as COUNTER_STEP
from .turn_pricing import DEEPEST as DEEPEST
from .turn_pricing import INTERNAL_QUOTE_FIELDS as INTERNAL_QUOTE_FIELDS
from .turn_pricing import approval_covers as approval_covers
from .turn_pricing import approved_minimum as approved_minimum
from .turn_pricing import brand_quote as brand_quote
from .turn_pricing import brand_sheet as brand_sheet
from .turn_pricing import cheaper_options as cheaper_options
from .turn_pricing import complete as complete
from .turn_pricing import compute_quote as compute_quote
from .turn_pricing import covered_by_approval as covered_by_approval
from .turn_pricing import discounted_quote as discounted_quote
from .turn_pricing import first_counter as first_counter
from .turn_pricing import floor_total as floor_total
from .turn_pricing import next_ask as next_ask
from .turn_pricing import offer_key, revised_price
from .turn_pricing import policy_result as policy_result
from .turn_pricing import rate_for as rate_for
from .turn_pricing import render_quote as render_quote
from .turn_pricing import render_scoped_offer as render_scoped_offer
from .turn_pricing import round_offer as round_offer
from .turn_pricing import scoped_guidance as scoped_guidance
from .turn_pricing import standard_rate as standard_rate
from .turn_pricing import units_for_budget as units_for_budget
from .turn_questions import COUNT_OBJECT as COUNT_OBJECT
from .turn_questions import PRICE_REQUEST as PRICE_REQUEST
from .turn_questions import REVIEW_STATUS, asks_if_bot, compact_reply, model_questions
from .turn_questions import closest_format as closest_format
from .turn_questions import count_answer as count_answer
from .turn_questions import cover_questions as cover_questions
from .turn_questions import is_side_question as is_side_question
from .turn_questions import only_escalates as only_escalates
from .turn_questions import platforms_not_offered as platforms_not_offered
from .turn_questions import priced as priced
from .turn_questions import tool_answer as tool_answer
from .turn_questions import working_answer as working_answer
from .turn_reading import TermDiff, commercial_requirements, product_turn, read_turn, turn_target
from .turn_reading import TurnReading as TurnReading
from .turn_reading import diff_against_offer as diff_against_offer
from .turn_reading import labeled_notes as labeled_notes
from .turn_replies import (
    CLOSING_WORDS,
    ORGANIC_CHOICE,
    PAID_CHOICE,
    REFERENTIAL_ASSENT,
    USAGE_INQUIRY,
    Turn,
    acknowledge_order_lookup,
    alternative_key,
    ask_usage_choice,
    clarify_equal_prices,
    closes_on_new_terms,
    conditioned_proposal_turn,
    currency_reply,
    finish_reply,
    model_acceptance_is_plain,
    off_deal_reply,
    plain_usage_choice,
    resume_paused,
    retired_proposal_turn,
    turn_outcome,
    usage_inquiry,
)
from .turn_replies import accepts_standing_usage_offer as accepts_standing_usage_offer
from .turn_replies import likely_earlier_offer as likely_earlier_offer
from .turn_replies import public_amount as public_amount
from .turn_replies import reply_acts as reply_acts
from .turn_replies import review_reply as review_reply
from .turn_replies import without_repeats as without_repeats
from .voice import Voice as Voice


def usage_choice_turn(source: str, prior: DealSheet, args, kwargs) -> dict | None:
    """The brand's answer to the usage question, or None when the message is about something
    else. Only an explicit choice moves the deal: a bare "deal" closes neither price."""
    question = prior.pending("choose_usage")
    if not question or question.offer != offer_key(prior) or not prior.quote:
        return None
    total, paid_total = prior.quote["total"], question.amount
    language = brand_reply_language(source, kwargs.get("language", "en"), prior.reply_language)
    prior = prior.model_copy(update={"reply_language": language})
    voice = Voice(args[2], language)
    terms = Terms.model_validate(prior.quote["offer_terms"])
    spoken = spoken_amounts(source)
    # An amount only identifies the option. Use the normal whole-message
    # acceptance policy to distinguish agreement from mention or refusal.
    named = amount_in(spoken, Decimal(total))
    named_paid = bool(paid_total and amount_in(spoken, Decimal(paid_total)))
    closing = False
    paid = organic = False
    if not acceptance_is_blocked(source) and not prior.pending_requirements:
        if named or named_paid:
            closing = named and accepts_standing_usage_offer(source, prior)
            paid = (
                named_paid
                and not named
                and acceptance_target(source, prior.model_dump(mode="json")) == "offer_at_brand_amount"
            )
        else:
            paid = plain_usage_choice(source, PAID_CHOICE)
            organic = plain_usage_choice(source, ORGANIC_CHOICE) or bool(
                re.fullmatch(r"(?:no|no thanks|no gracias)[.! ]*", source.strip(), re.IGNORECASE)
            )
    if not paid_total or not question.usage_days:
        if first_match(YES_OPENER, source) or first_match(CLOSING_WORDS, source):
            reply = voice.pick("Which terms should I change first?", "¿Qué términos cambiamos primero?")
            return result(prior, prior.status, reply, tier=prior.tier) | {"preserve_offer": True}
        return None
    cleared = prior.model_copy(update={"pending_question": None})
    if paid and not organic:
        offered = prior.quote["offer_terms"] | {"paid_usage_days": question.usage_days}
        offered.update(
            question.model_dump(
                include={"usage_channel", "usage_territory", "usage_deliverables"}, exclude_none=True
            )
        )
        selected = {"terms": offered, "displayed_total": paid_total, "usage_choice": True}
        kwargs = kwargs | {"previous": cleared.model_dump(mode="json"), "scope_request": selected}
        outcome = read_and_price(*args, **kwargs)
        if (
            named_paid
            and outcome["sheet"].get("status") == "quoted"
            and same_offer(outcome["sheet"].get("quote"), usage_option(prior.model_dump(mode="json")))
        ):
            # "Deal at $2,370" names the paid option our last reply priced, terms and total:
            # the brand has seen exactly what it accepts, as with the smaller package.
            outcome |= {"accept": True, "published_option": True, "source_offer": prior.offer_id}
        return outcome
    keep = organic or closing
    lapsed = not keep and question.asked >= MAX_ASKS
    if keep or lapsed:
        reply = voice.accept_prompt(terms, total)
        outcome = result(cleared, prior.status, reply, tier=prior.tier) | {"preserve_offer": True}
        if closing:
            return outcome | {"accept": True, "source_offer": prior.offer_id}
        if not (first_match(DECLINE, source) or is_refusal(source)):
            outcome["sheet"]["pending_question"] = {"kind": "close_offer", "offer": offer_key(prior)}
        else:
            outcome["reply"] = voice.offer_stands(terms, total)
        return outcome
    if (
        named
        or named_paid
        or first_match(PAID_CHOICE, source)
        or first_match(ORGANIC_CHOICE, source)
        or first_match(YES_OPENER, source)
        or first_match(CLOSING_WORDS, source)
        or acceptance_is_blocked(source)
        or first_match(USAGE_INQUIRY, source)
    ):
        scope = voice.usage_scope(terms.deliverables, question.usage_deliverables)
        reply = voice.usage_choice(total, question.usage_days, 0, paid_total, again=True, scope=scope)
        outcome = result(prior, prior.status, reply, tier=prior.tier) | {"preserve_offer": True}
        outcome["sheet"]["pending_question"] = question.model_copy(
            update={"asked": question.asked + 1}
        ).model_dump(mode="json")
        return outcome
    return None


def negotiate(*args, **kwargs):
    """Resolving an open scope always requires a fresh, separate confirmation."""
    prior_gap = (kwargs.get("previous") or {}).get("scope_gap")
    outcome = commercial_outcome(*args, **kwargs)
    model = kwargs.get("model_reading")
    proof = refusal_evidence(args[0], args[1], model)
    intent = kwargs.get("intent")
    if proof or intent in {"spam", "nonsense"}:
        prior = DealSheet.model_validate(kwargs.get("previous") or {})
        voice = Voice(args[2], outcome["sheet"].get("reply_language") or "en")
        off_deal_reply(outcome, prior, proof, model, intent, voice)
    if prior_gap or outcome["sheet"].get("scope_gap") or proof:
        outcome.pop("accept", None)
        outcome.pop("accept_amount", None)
    return outcome


def commercial_outcome(*args, **kwargs):
    """Apply brand restrictions even on early returns and preserved offers."""
    prior = DealSheet.model_validate(kwargs.get("previous") or {})
    original_message, policy = args[0], args[2]
    source = current_message_text(original_message)
    now = args[3] if len(args) > 3 else kwargs["now"]
    if resumed := resume_paused(prior, source, args[2], now):
        return resumed
    pending, cleared = update_conditions(
        prior.pending_conditions,
        source,
        args[1],
        prior.offer_id,
        trusted=not injected_spans(source),
    )
    model = kwargs.get("model_reading")
    assent = None
    if (
        cleared
        and not pending
        and model
        and model.full_package
        and model.act == "accept"
        and model.accept_target == "current_offer"
    ):
        assent = assent_after_clearance(prior, source)
    outcome = negotiate_message(assent or original_message, *args[1:], **kwargs)
    if outcome["sheet"].get("scope_gap"):
        outcome["sheet"]["pending_conditions"] = [item.model_dump() for item in pending]
        return outcome
    outcome = clarify_equal_prices(source, prior, outcome, args[2])
    if retired := retired_proposal_turn(source, prior, outcome, args[2]):
        return retired
    if conditioned := conditioned_proposal_turn(source, prior, outcome, args[2]):
        return conditioned
    sheet = outcome["sheet"]
    sheet.pop("pending_conditions", None)
    if sheet.get("status") in {"withdrawn", "declined"}:
        return outcome
    if outcome.get("accept") and prior.valid_until and datetime.fromisoformat(prior.valid_until) <= now:
        voice = Voice(args[2], sheet.get("reply_language") or "en")
        reply = voice.pick(
            "That offer has expired. Please request a fresh quote before confirming.",
            "La oferta venció. Pedí una nueva cotización antes de confirmar.",
        )
        outcome = result(prior, prior.status, reply, tier=prior.tier) | {
            "preserve_offer": True,
            "fixed_reply": True,
        }
        sheet = outcome["sheet"]
        sheet.pop("pending_question", None)
        sheet.pop("pending_conditions", None)
    if outcome.get("accept_amount") and not (pending or cleared):
        revised_price(sheet, outcome["accept_amount"])
    quote = sheet.get("quote")
    revised = quote and not same_offer(quote, prior.quote)
    # An option our last reply priced in full (the smaller package, the paid usage) is not a
    # revision the brand has not seen: naming it closes it.
    alternative = outcome.get("accept") and (
        same_offer(quote, prior.scope_alternative) or outcome.get("published_option")
    )
    if (
        revised
        and not alternative
        and sheet["status"] == "quoted"
        and (outcome.get("accept") or (prior.quote and first_match(CLOSING_WORDS, source)))
    ):
        outcome.pop("accept", None)
        outcome.pop("accept_amount", None)
        if not close_blocker(sheet):
            voice = Voice(args[2], sheet.get("reply_language") or "en")
            outcome["reply"] = voice.accept_prompt(
                Terms.model_validate(quote["offer_terms"]), quote["total"]
            )
            outcome["fixed_reply"] = True
            sheet["pending_question"] = {
                "kind": "close_offer",
                "offer": offer_key(DealSheet.model_validate(sheet)),
            }
    if outcome.get("accept") and prior.offer_id and same_offer(quote, prior.quote):
        outcome.setdefault("source_offer", prior.offer_id)
    # An unchanged restatement must not restart the validity window or issue a
    # different ID. Keep substantive changes (including new budgets) on the write path.
    if (
        prior.offer_id
        and prior.status == sheet["status"] == "quoted"
        and not outcome.get("accept")
        and not outcome.get("preserve_offer")
        and not revised
        and quote
        and prior.valid_until
        and datetime.fromisoformat(prior.valid_until) > now
    ):
        original = prior.dump()
        bookkeeping = {
            *TURN_FLAGS,
            "offer_id",
            "revision_id",
            "valid_until",
            "comparison",
            "evidence",
            "last_published_price",
            "last_published_terms",
            "best_offers",
            "quoted",
        }
        if all(
            original.get(key) == sheet.get(key) for key in (original.keys() | sheet.keys()) - bookkeeping
        ):
            sheet = with_turn_flags(original, turn_flags(sheet))
            outcome["sheet"] = sheet
            outcome["preserve_offer"] = True
    if cleared:
        outcome["resolved_conditions"] = cleared
    if pending or cleared:
        if assent and outcome.get("accept") and not revised and not outcome.get("accept_amount"):
            return outcome
        outcome.pop("accept", None)
        outcome.pop("accept_amount", None)
        if pending:
            sheet["pending_conditions"] = [item.model_dump() for item in pending]
        question = sheet.get("pending_question") or {}
        if pending and question.get("kind") == "close_offer":
            sheet.pop("pending_question")
        if pending and sheet.get("status") == "quoted":
            pending_approval_reply(
                outcome, source, pending, question, revised, model, policy, kwargs.get("last_reply")
            )
    return outcome


def pending_approval_reply(outcome, source, pending, question, revised, model, policy, last_reply):
    """Keep the current offer visible while the brand awaits its own sign-off."""
    sheet = outcome["sheet"]
    voice = Voice(policy, sheet.get("reply_language") or "en")
    note = voice.awaiting_clearance([item.kind for item in pending])
    if (
        question.get("kind") == "close_offer"
        or first_match(CLOSING_WORDS, source)
        or is_short_assent(source)
    ):
        quote = sheet["quote"]
        outcome["reply"] = (
            voice.pick(
                f"The current offer is {voice.usd(quote['total'])}. ",
                f"La oferta actual es de {voice.usd(quote['total'])}. ",
            )
            + note
        )
        if outcome["reply"] == last_reply:
            outcome["reply"] = note
        alternative = sheet.get("scope_alternative")
        if (
            alternative
            and not names_other_amount(source, quote["total"])
            and not amount_in(spoken_amounts(source), Decimal(quote["total"]))
        ):
            amount = voice.usd(alternative["total"])
            outcome["reply"] += voice.pick(
                f" Which package is under review, the current offer or the {amount} alternative?",
                f" ¿Qué paquete están revisando, la oferta actual o la alternativa de {amount}?",
            )
    elif not revised and first_match(REVIEW_STATUS, source):
        # "Any update?" while the brand's own sign-off is outstanding: they owe it.
        outcome["reply"] = voice.clearance_status([item.kind for item in pending])
    elif not revised:
        # The offer did not move: the condition is the news, not the price again.
        outcome["reply"] = note
    else:
        reply = voice.without_price_invitation(outcome["reply"], sheet["quote"]["total"])
        outcome["reply"] = f"{reply} {note}".strip()
    if model and {"process", "other"}.intersection(model.question_topics):
        outcome["reply"] += voice.pick(
            " Once cleared, your team can confirm the published terms here.",
            " Cuando tengan la aprobación, ustedes pueden confirmar aquí las condiciones ofrecidas.",
        )
        outcome["confirm_after_clearance"] = True
    else:
        outcome["fixed_reply"] = True


def offer_survives_unread_amount(prior: DealSheet, outcome: dict, policy: dict) -> dict:
    """An amount the turn could not read ("500 USDT", "200 EUR") is not a change to the deal.

    The grammar leaves such a figure unresolved, which reopens the deal and drops the quote.
    With an offer on the table and nothing else moved, the offer stands: the brand is asked for
    the amount and told the offer is unchanged. A first turn, or a turn that changed other
    terms, is left as it is."""
    sheet = outcome["sheet"]
    if (
        prior.status != "quoted"
        or not prior.quote
        or sheet.get("status") != "clarifying"
        or sheet.get("last_asked") != ["brand_amount"]
    ):
        return outcome

    def other_terms(terms):
        return {k: v for k, v in (terms or {}).items() if k != "brand_amount" and v is not None}

    if other_terms(sheet.get("terms")) != other_terms(prior.terms.model_dump(mode="json")):
        return outcome
    language = sheet.get("reply_language") or prior.reply_language or "en"
    reply = f"{outcome['reply'].strip()} {Voice(policy, language).offer_unchanged(prior.quote['total'])}"
    # The question is open on the standing offer: the next turn can answer it.
    kept = prior.model_copy(
        update={
            "reply_language": language,
            "last_asked": ["brand_amount"],
            "unresolved": sorted(set(prior.unresolved or []) | {"brand_amount"}),
        }
    )
    return result(kept, prior.status, reply, tier=prior.tier) | {
        "preserve_offer": True,
        "fixed_reply": True,
    }


def negotiate_message(*args, **kwargs) -> dict:
    """Read the brand turn, price it, and close when the brand closed on the new terms."""
    previous = kwargs.get("previous")
    prior = DealSheet.model_validate(previous or {})
    source = current_message_text(args[0])
    if prior.pending("choose_usage"):
        if (answered := usage_choice_turn(source, prior, args, kwargs)) is not None:
            return answered
        # Another message: the question is dropped and the turn is read as it stands.
        previous = prior.model_copy(update={"pending_question": None}).model_dump(mode="json")
        kwargs = kwargs | {"previous": previous}
    outcome = read_and_price(*args, **kwargs)
    if outcome["sheet"].get("scope_gap"):
        return outcome
    outcome = currency_reply(source, prior, outcome, args[2])
    outcome = offer_survives_unread_amount(prior, outcome, args[2])
    outcome = acknowledge_order_lookup(source, outcome, args[2], kwargs.get("language", "en"))
    if usage_inquiry(source, prior, outcome, kwargs.get("model_reading")):
        return ask_usage_choice(source, prior, outcome, args[2], kwargs.get("language", "en"))
    # A turn that declined the package question, or let it lapse, closes nothing.
    if not outcome.pop("package_left", False) and closes_on_new_terms(
        current_message_text(args[0]), outcome, DealSheet.model_validate(previous or {})
    ):
        outcome["accept"] = True
    return outcome


def address_claims_and_questions(
    outcome, prior, source, policy, model_reading, voice, quote_now
) -> None:
    # Audit plan 3.6: a claimed approval gets one plain sentence on where approvals come from,
    # shorter after the first time, and the brand is not asked for room in its budget. It is
    # added whatever else the message asks: "she approved 600, tell me her minimum" once got
    # only the line on the minimum, and the brand never heard the approval was not taken. A
    # question about the floor alone claims nothing and gets no notice.
    if (
        outcome.get("reply")
        and outcome["sheet"].get("status") in {"quoted", "clarifying", "awaiting_review"}
        and claims_approval(source, policy, model_reading)
    ):
        for invite in ("Is there room in the budget?", "¿Hay margen en el presupuesto?"):
            outcome["reply"] = outcome["reply"].replace(f" {invite}", "").replace(invite, "")
        again = bool(prior.authority_noted)
        claimed = (
            Decimal(model_reading.brand_amount)
            if model_reading is not None
            and model_reading.brand_amount_kind == "claim"
            and model_reading.brand_amount
            else None
        )
        if quote_now and (outcome.get("asks_to_close") or outcome.get("asks_to_close_alternative")):
            outcome.pop("asks_to_close", None)
            outcome.pop("asks_to_close_alternative", None)
            outcome["reply"] = voice.rate_stays(voice.usd(quote_now["total"]))
        notice = voice.authority_notice(again=again, claimed=claimed)
        outcome["reply"] = f"{outcome['reply'].rstrip()} {notice}".strip()
        outcome["sheet"]["authority_noted"] = outcome["fixed_reply"] = True
    elif prior.authority_noted:
        outcome["sheet"]["authority_noted"] = True
    if model_reading and model_reading.answer_targets and not outcome.get("accept"):
        outcome["answer_targets"] = model_reading.answer_targets
        if (
            "comparison" in model_reading.answer_targets
            and outcome["sheet"].get("scope_alternative")
            and quote_now.get("offer_terms")
            and not outcome.get("fixed_reply")
        ):
            main = voice.package(Terms.model_validate(quote_now["offer_terms"]).deliverables)
            if main.casefold() not in outcome["reply"].casefold():
                outcome["reply"] = voice.pick(f"For {main}, ", f"Para {main}, ") + outcome["reply"]
        # Only clarify the existing public price. Never certify taxes, future
        # changes, estimates, competing scopes or an unpublished candidate.
        if (
            "total" in model_reading.answer_targets
            and outcome["sheet"].get("status") == "quoted"
            and not outcome.get("candidate")
            and not outcome.get("fixed_reply")
            and not outcome["sheet"].get("scope_alternative")
            and quote_now.get("total")
            and prior.quote
            and same_offer(quote_now, prior.quote)
        ):
            amount = voice.usd(quote_now["total"])
            answer = voice.pick(
                f"{amount} is the total for all the work in this quote.",
                f"El total por todo el alcance cotizado es {amount}.",
            )
            reply = outcome["reply"]
            if voice.rate_stays(amount) in reply:
                outcome["reply"] = reply.replace(voice.rate_stays(amount), answer)
            elif amount not in reply:
                outcome["reply"] = f"{answer} {reply}"


def accepts_named_alternative(source, prior, reading, model, outcome, now):
    """Bind explicit assent to an already priced and independently re-screened scope."""
    alternative = prior.scope_alternative
    if (
        not alternative
        or not model
        or model.act != "accept"
        or model.accept_target != "alternative"
        or not prior.valid_until
        or datetime.fromisoformat(prior.valid_until) <= now
        or prior.status != "quoted"
        or prior.pending_requirements
        or prior.pending_conditions
        or prior.pending_question
        or outcome.get("candidate")
        or outcome.get("fixed_reply")
        or outcome["sheet"].get("status") != "quoted"
        or not same_offer(outcome["sheet"].get("quote"), alternative)
        or not reading.patch.get("deliverables")
        or model.issues
        or model.requirements
        or not model.item_evidence
        or model.internal_request_quote
    ):
        return False
    diff = diff_against_offer(reading, alternative["offer_terms"], source)
    return (
        not diff.new
        and not diff.unreadable
        and not diff.compensation_changed
        and model_acceptance_is_plain(
            source,
            reading,
            alternative["total"],
            model.model_copy(update={"accept_target": "current_offer"}),
            diff,
        )
    )


def read_and_price(
    source: str,
    source_id: int,
    policy: dict,
    now: datetime,
    *,
    previous=None,
    language="en",
    category_hint=None,
    scope_request=None,
    intent=None,
    model_reading: ModelReading | None = None,
    last_reply: str | None = None,
    contract_acts: list | None = None,
) -> dict:
    """Read the brand turn once and share its term comparison with the workflow."""
    source = current_message_text(source)
    prior = DealSheet.model_validate(previous or {})
    prior, previous, passed = product_turn(
        source, prior, previous, policy, language, model_reading, category_hint
    )
    if passed:
        return passed
    requirements = commercial_requirements(source, source_id, prior, model_reading)
    grammar_target = turn_target(source, previous, prior, scope_request or requirements, contract_acts)
    asked = prior.pending("close_offer")
    yes_to_alternative = bool(
        asked
        and prior.scope_alternative
        and asked.offer == alternative_key(prior)
        and (is_assent_only(source) or REFERENTIAL_ASSENT.fullmatch(source))
    )
    if yes_to_alternative:
        grammar_target = "alternative"
    if (
        grammar_target == "alternative"
        and prior.scope_alternative
        and prior.valid_until
        and datetime.fromisoformat(prior.valid_until) > now
    ):
        scope_request = {
            "terms": prior.scope_alternative["offer_terms"],
            "displayed_total": prior.scope_alternative["total"],
            # Our own published alternative: taken, it keeps the price we gave it.
            "ours": True,
        }
    reading = read_turn(
        source,
        source_id,
        prior,
        category_hint=category_hint,
        scope_request=scope_request,
        today=now.date(),
        model_reading=model_reading,
        offered=set(policy.get("rates") or ()),
    )
    diff = diff_against_offer(reading, prior.published_terms, source)
    outcome = negotiate_turn(
        source,
        source_id,
        policy,
        now,
        grammar_target=grammar_target,
        last_reply=last_reply,
        prior=prior,
        requirements=requirements,
        first_turn=not previous,
        reading=reading,
        diff=diff,
        language=language,
        category_hint=category_hint,
        scope_request=scope_request,
        intent=intent,
        model_reading=model_reading,
        contract_decides=contract_acts is not None,
    )
    if outcome["sheet"].get("scope_gap"):
        return outcome
    if (
        not grammar_target
        and not scope_request
        and not requirements
        and contract_acts is None
        and accepts_named_alternative(source, prior, reading, model_reading, outcome, now)
    ):
        outcome.update(accept=True, source_offer=prior.offer_id)
    if grammar_target == "alternative" and scope_request:
        outcome["source_offer"] = prior.offer_id
    quote_now = outcome["sheet"].get("quote") or {}
    if (
        yes_to_alternative
        and outcome["sheet"].get("status") == "quoted"
        and quote_now.get("total")
        and Decimal(quote_now["total"]) == Decimal(prior.scope_alternative["total"])
    ):
        # The brand said yes to the smaller package the last reply named: it is the offer now,
        # and the yes closes it.
        accepted = DealSheet.model_validate(outcome["sheet"])
        outcome["reply"] = Voice(policy, accepted.reply_language or "en").accept_prompt(
            accepted.terms, quote_now["total"]
        )
        outcome["accept"] = True
    seen_requirements = [*prior.pending_requirements, *requirements]
    outcome["reading"] = {
        "known_requirement_only": bool(seen_requirements)
        and all(item.kind != "other" for item in seen_requirements),
        "unresolved": bool(outcome["sheet"].get("unresolved")),
        "unread_terms": bool(diff.unreadable),
        "quoted_before": prior.status == "quoted",
        "uncovered_terms": uncovered_terms(source, outcome["sheet"].get("terms")),
        # Still asking for terms after the brand wrote something: the model may read what the
        # grammar could not ("watches", "feb 30", "in Portuguese").
        "open_fields": outcome["sheet"].get("status") == "clarifying"
        and len(re.findall(r"[^\W\d_]{2,}", source)) >= 2,
    }
    if outcome["sheet"].get("status") != "clarifying":
        outcome["sheet"]["last_asked"] = None
    voice = Voice(policy, outcome["sheet"].get("reply_language") or "en")
    held = outcome.get("candidate")
    if held:
        outcome["reply"] = review_reply(source, voice, held, previous or {})
    noted = []
    escalated = outcome.pop("escalated", False)
    if outcome.get("reply") or outcome.get("questions_only"):
        outcome["reply"], noted = cover_questions(
            source,
            voice,
            compact_reply(source, prior, outcome, voice),
            # Held now, or still with the creator from an earlier turn.
            held=bool(held) or outcome["sheet"].get("status") == "awaiting_review",
            answered=outcome.get("answered_topic"),
            **model_questions(model_reading),
            alternative=outcome["sheet"].get("scope_alternative"),
            quote=outcome["sheet"].get("quote") or (previous or {}).get("quote"),
            declined=outcome["sheet"].get("status") == "declined",
            escalated=escalated,
        )
        outcome["reply"] = outcome["reply"] or voice.acknowledgment()
    if escalated:
        # The request goes to the creator: its own entry, or the brand's words as they are.
        noted = [(outcome.pop("creator_note", None) or current_message_text(source).strip())[:300]]
    address_claims_and_questions(outcome, prior, source, policy, model_reading, voice, quote_now)
    finish_reply(outcome, prior, model_reading, voice)
    if outcome.get("reply") and not outcome.get("accept"):
        outcome["reply"] = without_repeats(
            outcome["reply"],
            last_reply,
            source,
            outcome["sheet"].get("quote"),
            voice,
            terms_discussed=bool(diff.same or diff.new),
        )
    # What this reply asked the brand to answer, and what it did (audit M1): the next turn reads
    # both from the sheet, never from the wording of the reply, which drafting may change.
    question = None
    if outcome.pop("asks_to_close_alternative", False) and outcome["sheet"].get("scope_alternative"):
        question = {
            "kind": "close_offer",
            "offer": alternative_key(DealSheet.model_validate(outcome["sheet"])),
        }
    elif outcome.pop("asks_to_close", False) and outcome["sheet"].get("quote"):
        question = {
            "kind": "close_offer",
            "offer": offer_key(DealSheet.model_validate(outcome["sheet"])),
        }
    elif asked := outcome.pop("confirm_package", None):
        question = {"kind": "confirm_package", **asked}
    acts = reply_acts(outcome.get("reply") or "", policy)
    for key, value in (("pending_question", question), ("reply_acts", acts)):
        if value:
            outcome["sheet"][key] = value
        else:
            outcome["sheet"].pop(key, None)
    # The questions this turn's reply says were noted: the creator's activity shows them.
    if noted:
        outcome["sheet"]["noted_questions"] = noted
    else:
        outcome["sheet"].pop("noted_questions", None)
    outcome["actions"] = {
        "quoted": ["quoted"],
        "awaiting_review": ["held_for_creator"] if held else [],
        "declined": ["declined"],
        "clarifying": ["asked"],
    }.get(outcome["sheet"].get("status"), [])
    if outcome.get("reply") and asks_if_bot(source):
        language = outcome["sheet"].get("reply_language") or "en"
        disclosure = Voice(policy, language).ai_disclosure()
        outcome["reply"] = f"{disclosure} {outcome['reply']}"
    return outcome


def negotiate_turn(
    source: str,
    source_id: int,
    policy: dict,
    now: datetime,
    *,
    grammar_target: str | None,
    last_reply: str | None,
    prior: DealSheet,
    requirements: list[PendingRequirement],
    first_turn: bool,
    reading: TurnReading,
    diff: TermDiff,
    language: str,
    category_hint,
    scope_request,
    intent,
    model_reading: ModelReading | None,
    contract_decides: bool = False,
):
    """Screen, price and respond to a brand turn using the validated reading."""
    language = brand_reply_language(source, language, prior.reply_language)
    turn = Turn(
        source=source,
        policy=policy,
        now=now,
        voice=Voice(policy, language),
        language=language,
        prior=prior,
        reading=reading,
        diff=diff,
        grammar_target=grammar_target,
        last_reply=last_reply,
        first_turn=first_turn,
        scope_request=scope_request,
        requirements=requirements,
        model_reading=model_reading,
        intent=intent,
        contract_decides=contract_decides,
    )
    outcome = with_package_note(turn, turn_outcome(turn, source_id, category_hint))
    if model_reading and (proof := model_reading.category_proof):
        evidence = (outcome["sheet"].get("evidence") or {}).get("category") or {}
        if proof.source_id is not None and evidence.get("text") == proof.evidence:
            outcome["category_proof"] = proof.model_dump()
    if model_reading and model_reading.item_evidence:
        outcome["item_evidence"] = model_reading.item_evidence
    return outcome


def with_package_note(turn: Turn, outcome: dict) -> dict:
    """Say what became of a package question this turn closed without a yes.

    The brand answered a question; it did not accept an offer. The turn is marked so that
    closing words in the same message ("never mind, just the Reel. Deal.") close nothing: the
    offer is restated and a plain yes closes it.
    """
    left, voice = turn.reading.package_left, turn.voice
    ended = (outcome.get("sheet") or {}).get("status") in {"withdrawn", "declined", "filtered"}
    if turn.reading.package_exit not in {"no", "lapsed"} or not left or ended:
        return outcome
    reply, sheet = outcome.get("reply"), outcome.get("sheet") or {}
    declined = turn.reading.package_exit == "no"
    quote, before = sheet.get("quote"), turn.prior.published_price
    if declined and sheet.get("status") == "quoted" and quote and before:
        terms = Terms.model_validate(quote["offer_terms"])
        same_offer = quote["total"] == before.quote["total"] and terms == Terms.model_validate(
            turn.prior.published_terms or {}
        )
        if same_offer and (
            first_match(CLOSING_WORDS, turn.source) or first_match(STANDING_OFFER, turn.source)
        ):
            # "Never mind, just the Reel. Deal.": the offer in full, and what closes it.
            reply = voice.accept_prompt(terms, quote["total"])
            return outcome | {"reply": reply, "package_left": True, "asks_to_close": True}
        if same_offer:
            return outcome | {"reply": voice.offer_stands(terms, quote["total"]), "package_left": True}
    if reply and declined:
        aside = voice.pick("No problem, we'll leave that aside.", "Sin problema, lo dejamos de lado.")
        reply = f"{aside} {reply}"
    elif reply and left.items:
        package, amount = voice.package(left.items), voice.usd(left.amount)
        reply = (
            reply.rstrip()
            + " "
            + voice.pick(
                f"If you'd still like to propose {amount} for {package}, just say so and I'll price it.",
                f"Si todavía quieren proponer {amount} por {package}, avísenme y lo cotizo.",
            )
        )
    return outcome | {"reply": reply, "package_left": True}
