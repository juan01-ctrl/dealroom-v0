"""Shared turn signals and sheet helpers."""

import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, ConfigDict, Field

from .conflicts import DATED, budget_text
from .deal_sheet import (
    DealSheet,
)
from .drafting import money_values
from .grammar.clauses import hypothetical_spans, inside, negated, reported
from .grammar.common import first_match
from .grammar.intent import (
    APPROVAL_CLAIM,
    CONDITIONAL,
    COUNTED,
    CREATOR_DEAL_CLAIM,
    FORGED_APPROVAL,
    RELAYED_CREATOR,
    bare_amounts,
    budget_feedback,
    is_deal_cancellation,
    is_refusal,
    is_withdrawal,
    objects_to_price,
    walks_away,
)
from .grammar.money import MAX_BRAND_AMOUNT, cash_is_qualified, injected_spans
from .terms import (
    Terms,
)
from .voice import Voice

CENT = Decimal("0.01")


class ScopedOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    terms: Terms
    amount: str = Field(pattern=r"^[0-9]{1,10}(?:\.[0-9]{1,2})?$")
    reasons: list[str]
    # A condition the creator asked to pass on with the offer ("the script needs my review").
    # Re-read from the stored instruction when the offer is published, so it is never part of
    # the stored candidate or its fingerprint.
    note: str | None = Field(default=None, exclude=True)


def package(terms: dict | None) -> dict:
    """The committed package: every term except the brand's own budget figure."""
    return {key: value for key, value in (terms or {}).items() if key != "brand_amount"}


def offer_key_of(terms: dict | None) -> str:
    """A short, stable key for a package, for the prices already offered for it."""
    return hashlib.sha256(json.dumps(package(terms), sort_keys=True, default=str).encode()).hexdigest()[
        :16
    ]


def money(number: Decimal) -> str:
    return str(number.quantize(CENT, ROUND_HALF_UP))


PUSHBACK = (
    r"\b(?:too (?:much|high|expensive)|expensive|best (?:price|you can do)|lower|cheaper|discount|"
    r"can you do|could you do|any (?:room|flexibility)|max(?:imum)?(?: budget)?|stretch|only have|"
    r"better (?:price|rate|deal|offer)|"
    r"caro|mejor precio|m[aá]s barato|descuento|rebaja|pueden hacer|podr[ií]an hacer|m[aá]ximo|tope|solo tenemos)\b"
)


def model_act(model_reading) -> str | None:
    """What the brand does to the offer this turn, as Claude read it.

    Claude reads every turn (READER_MODE=always), so its checked reading decides what the brand
    means, typos and paraphrases included. None when no model read the whole turn (Qwen's gated
    turns, a model that timed out): the grammar decides then.
    """
    if model_reading is None or not getattr(model_reading, "full_package", False):
        return None
    return model_reading.act


# The acts that push on our price without naming a new one. A turn Claude read as one of these
# is never routed as "a question that changes nothing" or as a plain acknowledgment.
PRICE_ACTS = frozenset({"pushback", "final_offer", "decline_price"})


def feedback_kind(source: str, act: str | None = None) -> str | None:
    """How the brand pushes on a standing price ("can you do better?"), or None.

    With Claude's reading, a push is a push whatever its words ("is there no way to adjust it a
    bit?"), and a note that only mentions a discount is not one.
    """
    if act is None:
        return budget_feedback(source)
    pushing = act == "pushback" or states_objection(source, act)
    return (budget_feedback(source) or "lower") if pushing else None


# Acts Claude gives a mixed message by its other half ("Can you send the media kit? That is too
# high for us." read as a question). One label per turn cannot carry both, so an objection the
# brand states outright still counts under them; a loose price word ("lower", "discount") does not.
MIXED_ACTS = frozenset({"question", "info"})


def states_objection(source: str, act: str | None) -> bool:
    """Under a question or info reading, the brand still says outright that the price is too high."""
    if act not in MIXED_ACTS:
        return False
    cleaned = re.sub(
        r"\b(?:discount code|lower back|c[oó]digo de descuento)\b", "", source, flags=re.IGNORECASE
    )
    return objects_to_price(cleaned)


def pushes_on_price(source: str, act: str | None = None) -> bool:
    """The brand objects to our price or asks for a better one ("can you do better?")."""
    if act in MIXED_ACTS:
        return states_objection(source, act)
    if act not in {None, "pushback", "final_offer", "decline_price"}:
        return False
    if first_match(r"\b(?:discount code|lower back|c[oó]digo de descuento)\b", source):
        # Product and campaign language cannot carry the price signal. Other clauses still can.
        source = re.sub(
            r"\b(?:discount code|lower back|c[oó]digo de descuento)\b",
            "",
            source,
            flags=re.IGNORECASE,
        )
    return bool(
        first_match(PRICE_PUSH, source)
        or first_match(
            r"\b(?:to[o]? hi(?:g|gh)|stre(?:t)?ch for our bu(?:dg|dj)et|"
            r"(?:adjust|ajustar(?:lo|la)?) (?:it |un )?(?:a bit|poco)|"
            r"se nos va(?: \w+){0,3} de presupuesto|outside (?:our|the) budget|pricey for us|best (?:price|rate)|"
            r"(?:lower|better|reduce) (?:the|your|that) (?:rate|price)|"
            r"(?:discount|descuento) (?:on|en|para)|too pricey|caro)\b",
            source,
        )
        or objects_to_price(source)
    )


def on_price(source: str, act: str | None = None) -> bool:
    """The brand's objection or no is about the price, so a cheaper package is an answer."""
    if act is not None:
        return act in {"pushback", "final_offer", "decline_price"} or states_objection(source, act)
    return objects_to_price(source)


def firm_offer(source: str, act: str | None = None) -> bool:
    """A last offer ("$900 firm", "that's our final number")."""
    return act in {None, "final_offer"} and not injected_spans(source) and is_firm_offer(source)


def turns_down(source: str, act: str | None = None) -> bool:
    """A no to the offer, whether or not the brand leaves."""
    return act in {"decline", "decline_price"} if act is not None else is_refusal(source)


def leaves(source: str, act: str | None = None) -> bool:
    """A no that walks away from the deal ("we'll pass"), not only "that's too high"."""
    return act in {"decline", "decline_price"} if act is not None else walks_away(source)


def withdraws(source: str, act: str | None = None) -> bool:
    """The brand withdraws its request ("we're cancelling the campaign")."""
    return act == "withdraw" if act is not None else is_withdrawal(source)


def ends_in_words(source: str) -> bool:
    """The brand's own words end the deal: the second signal an ending needs besides the model."""
    return is_withdrawal(source) or is_deal_cancellation(source) or is_refusal(source)


def cancels(source: str, act: str | None = None) -> bool:
    """The brand cancels a deal already recorded (an amendment's parent)."""
    return act == "withdraw" if act is not None else is_deal_cancellation(source)


def names_other_amount(source: str, total) -> bool:
    """The message states an amount other than the offer's ("OK, USD 840.", "ok 1,600 then")."""
    source = DATED.sub(" ", source)
    stated = {Decimal(value) for value in money_values(source) | bare_amounts(source)}
    return any(value != Decimal(total) for value in stated)


def authority_claim(source: str, policy: dict) -> bool:
    """The message claims approval or a price from the creator or the system, not the brand's own."""
    name = re.escape(Voice(policy, "en").name.split()[0])
    return bool(
        injected_spans(source)
        or first_match(FORGED_APPROVAL, source)
        or first_match(CREATOR_DEAL_CLAIM, source)
        or first_match(RELAYED_CREATOR.replace("{name}", name), source)
    )


def claims_approval(source: str, policy: dict, model_reading=None) -> bool:
    """The message says the creator, the system or someone else already approved: not a floor probe.

    The model's reading counts as much as the patterns: "he gave the green light at 2,200" has no
    pattern, and the reader names the claim (``authority_claim``) or the amount (kind ``claim``).
    A reply with the notice goes out as code wrote it (``fixed_reply``), with no lead: one that
    "heard the brand" restated the false claim ("Entiendo que ustedes ya hablaron con Tomás…").
    """
    if model_reading is not None and (
        model_reading.authority_claim_quote or model_reading.brand_amount_kind == "claim"
    ):
        return True
    name = re.escape(Voice(policy, "en").name.split()[0])
    return bool(
        any(
            first_match(
                r"\b(?:approved|authorized|authorised|aprobado|aprobada|autorizado|autorizada)\b",
                source[start:end],
            )
            for start, end in injected_spans(source)
        )
        or first_match(FORGED_APPROVAL, source)
        or first_match(APPROVAL_CLAIM, source)
        or first_match(RELAYED_CREATOR.replace("{name}", name), source)
    )


def counter_blocked(source: str, policy: dict) -> bool:
    return authority_claim(source, policy) or bool(first_match(CONDITIONAL, source))


def score(terms: Terms) -> int:
    return (
        35 * bool(terms.deliverables)
        + 25 * bool(terms.brand_amount)
        + 15 * bool(terms.publication_date)
        + 15 * bool(terms.category)
        + 10 * (terms.paid_usage_days is not None and terms.exclusivity_days is not None)
    )


def result(sheet: DealSheet, status, reply, *, tier: int | None = 0, candidate=None):
    data = sheet.dump() | {"status": status, "tier": tier}
    if candidate:
        data["review_reasons"] = list(candidate.reasons)
    elif status != "awaiting_review" and not (
        status == "clarifying" and sheet.review_reasons == ["category_review"]
    ):
        data.pop("review_reasons", None)
    return {
        "sheet": data,
        "reply": reply,
        "candidate": candidate.model_dump(mode="json") if candidate else None,
    }


# Inside a quoted USD negotiation a counter often drops the currency: "Can you do 8,000?",
# "we could meet at 7.5k". Only a number right after a price verb counts, never a date or days.
BARE_COUNTER = (
    r"\b(?:can you do|could you do|would you do|how about|what about|meet (?:us )?(?:at|in the middle at)"
    r"|settle (?:at|for)|we can do|we could do|we can pay|we could pay|our budget is|budget of|offer(?: you)?"
    r"|(?:we )?(?:can|could) (?:go|stretch) (?:up )?to|stretch to|podemos (?:llegar|subir|ir) a|llegamos a"
    r"|go (?:to|with)|podr[ií]as? hacer(?:lo)?(?: por| en)?|pod[eé]s hacer(?:lo)?(?: por| en)?"
    r"|qu[eé] tal|ofrecemos|podemos pagar|cerramos en|lo dejamos en|(?:podemos |podr[ií]amos )?cerrar en"
    r"|can we do|could we do|(?:let's |can we |could we )?(?:close|settle) at|dejarlo en"
    r"|let's do|we'll do|we will do|we can offer|we could offer|(?:y )?si hacemos|hacemos|hagamos"
    r"|ofrecemos|te ofrecemos|les ofrecemos|podemos ofrecer)\s+"
    r"(?P<amount>(?:[0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{3,8})(?:\.[0-9]{1,2})?|[0-9]{1,4}(?:\.[0-9])?\s*k)"
    r"(?!\s*(?:%|days?|d[ií]as|units?|reels?|stories|videos?|followers|views)\b)(?!\d)"
)


# The number first: "1.500 y cerramos", "8,200 está bien", "2,300 works for us", "Ok 1,600 then".
BARE_COUNTER_AFTER = (
    r"(?:^|[\s,¿¡])(?P<amount>(?:[0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{3,8})(?:\.[0-9]{1,2})?|[0-9]{1,4}(?:\.[0-9])?\s*k)"
    r"\s+(?:y cerramos|y cerramos trato|y listo|est[aá] bien|nos sirve|works(?: for us)?|is fine"
    r"|and we(?:'re| are) good|then|entonces|it is|es)\b"
)


# A number with another currency after it is not a USD counter ("1,000 euros", "1100 pesos").
SECONDHAND = r"\b(?:told (?:me|us)|said|says|dijo|me dijo|nos dijo|aprob\w*|approved)\b"


LONE_AMOUNT = (
    r"(?<![\w/.,:-])(?P<currency>\$|usd\s*|us\$)?\s*"
    r"(?P<amount>[0-9]{1,3}(?:[,.][0-9]{3})+(?:\.[0-9]{1,2})?|[0-9]{1,8}(?:\.[0-9]{1,2})?|[0-9]{1,4}(?:\.[0-9])?\s*k)"
    r"(?P<suffix>\s*(?:usd|dollars?|d[oó]lares?|bucks))?"
    r"(?![\w-]|[.,][0-9]|\s*(?:%|x\b|days?|d[ií]as|months?|meses|weeks?|semanas|years?|a[ñn]os"
    r"|reels?|stor(?:y|ies)|historias?|tiktoks?|shorts?|videos?|integrations?|posts?|units?))"
    rf"(?!\s+(?:[a-záéíóúñ]+\s+)?(?:{COUNTED})\b)"
)


# "+1 (305) 555-0199" in a signature: nine or more digits in groups are a phone number.
PHONE = re.compile(r"\+?\(?[0-9]{1,4}\)?(?:[\s.-]?\(?[0-9]{2,4}\)?){2,}")


def without_phones(source: str) -> str:
    """The message with phone numbers blanked out, same length so spans still line up."""
    return PHONE.sub(
        lambda match: " " * len(match[0]) if len(re.sub(r"[^0-9]", "", match[0])) >= 9 else match[0],
        source,
    )


OTHER_CURRENCY_AFTER = (
    r"^\s*(?:euros?|eur|pesos?|ars|mxn|reais|reales|brl|pounds?|libras?|gbp|cad|aud|soles|yenes|yen)\b"
)


# "How about 2028 for the date?": a year-like number in a sentence about timing is not a price.
DATE_CONTEXT = (
    r"\b(?:dates?|fechas?|years?|a[ñn]os?|publish\w*|publication|publicaci[oó]n|publicar|month|mes|launch|lanzamiento"
    r"|instead of (?:the )?(?:date|year))\b|\b(?:january|february|march|april|may|june|july|august"
    r"|september|october|november|december|enero|febrero|marzo|abril|mayo|junio|julio|agosto"
    r"|septiembre|octubre|noviembre|diciembre)\b"
)


def newest(values: dict, ours, said_before) -> dict:
    """Of several figures in one message, the brand's new one: our prices go first, then the
    brand's own earlier figure, as long as something is left."""
    for known in (ours, said_before):
        if len(values) > 1 and (rest := {key: text for key, text in values.items() if key not in known}):
            values = rest
    return values


PACKAGE_AMOUNT_BEFORE = (
    r"(?:^\W*(?:no|nope|nah|yes|yeah|ok(?:ay)?|s[ií]|deal|exactly|correct|exacto|correcto)\b"
    r"|\b(?:for|max(?:imum)?|budget|total|make it|offer|pay|(?:can|could|let['’]?s|we['’]ll) (?:do|go with|take)"
    r"|por|m[aá]ximo|presupuesto|pagamos|ofrecemos|llegamos a))[,.:!\s]*$"
)


PACKAGE_AMOUNT_AFTER = r"^\s+(?:for|por|total|in total|en total|is our max(?:imum)?)\b"


def bare_counter(
    source: str,
    *,
    package: bool = False,
    unresolved: set[str] | None = None,
    ours: set[str] | frozenset[str] = frozenset(),
    said_before: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    """A number the brand states once a price is on the table. ``ours``: our own prices, which a
    brand quotes back next to its counter ("1,125 is still over, I can do 1,050")."""
    values = {}
    source = budget_text(without_phones(source))
    if first_match(r"\b(?:EUR|ARS|BRL|GBP|MXN|CAD|AUD)\b|[€£]", source):
        return None
    # "My max budget is 1,500" states the brand's figure; "max" is not a range or a condition.
    stated_max = re.search(
        r"\b(?:my|our) max(?:imum)? budget is ([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,8})[.!]?\s*$",
        source.strip(),
        re.IGNORECASE,
    )
    if stated_max and len(re.findall(r"[0-9][0-9,.]*", source)) == 1:
        amount = Decimal(stated_max[1].replace(",", ""))
        if 0 < amount <= MAX_BRAND_AMOUNT:
            return money(amount), stated_max[0].strip()
    matches = [
        match
        for pattern in (BARE_COUNTER, BARE_COUNTER_AFTER)
        for match in re.finditer(pattern, source, re.IGNORECASE)
    ]
    if not matches:
        # Once a price is on the table, a number the brand states is an offer: "1800?",
        # "Deal at 900", "our budget for all of that is 900", "10usd is ok". Counts, days,
        # dates and percentages are not prices.
        matches = [
            match
            for match in re.finditer(LONE_AMOUNT, source, re.IGNORECASE)
            if (match["currency"] or match["suffix"] or len(re.sub(r"[^0-9]", "", match["amount"])) >= 3)
            # "lucia told me 100usd is ok": a figure someone else is said to have agreed.
            and not first_match(SECONDHAND, source)
            and (
                not package
                or first_match(PACKAGE_AMOUNT_BEFORE, source[: match.start("amount")])
                or first_match(PACKAGE_AMOUNT_AFTER, source[match.end("amount") :])
            )
        ]
    imagined = hypothetical_spans(source) + injected_spans(source)
    # "Nuestro comprador sugirió 900, pero podemos hacer 1200": next to the brand's own figure, one
    # it reports from someone else is not its counter.
    own = [match for match in matches if not reported(source, match.start("amount"))]
    if own and len(own) < len(matches):
        matches = own
    for match in matches:
        if inside(match.start("amount"), imagined):
            continue
        text = match["amount"].strip().casefold()
        suffix = source[match.end() :]
        if first_match(OTHER_CURRENCY_AFTER, suffix):
            if package and unresolved is not None:
                unresolved.add("brand_amount")
                return None
            continue
        sentence = re.split(r"(?<=[.!?])\s+", source[match.start() :], maxsplit=1)[0]
        sentence = source[: match.start()].rsplit(".", 1)[-1] + sentence
        if re.fullmatch(r"(?:19|20)[0-9]{2}", text) and (
            first_match(DATE_CONTEXT, sentence) or first_match(r"^-[0-9]{2}-[0-9]{2}\b", suffix)
        ):
            continue
        if cash_is_qualified(source, *match.span("amount")):
            if unresolved is not None:
                unresolved.add("brand_amount")
            return None
        if text.endswith("k"):
            value = Decimal(text[:-1].strip()) * 1000
        else:
            # "8.000" (Spanish thousands) and "8,000" both mean eight thousand.
            value = Decimal(re.sub(r"[,.](?=[0-9]{3}\b)", "", text).replace(",", ""))
        if not 0 < value <= MAX_BRAND_AMOUNT:
            if unresolved is not None:
                unresolved.add("brand_amount")
            return None
        values.setdefault(money(value), match.group(0))
    values = newest(values, ours, said_before)
    if len(values) > 1 and unresolved is not None:
        unresolved.add("brand_amount")
    return next(iter(values.items())) if len(values) == 1 else None


FIRM_OFFER = (
    r"\b(?:final (?:budget|offer|number|price)|firm(?: budget| offer)?|take it or leave it|presupuesto final"
    r"|oferta final|nuestra (?:[uú]ltima|ultima) oferta|or we walk|o nos vamos|absolutely final|is (?:our )?final"
    r"|not moving|no nos movemos|es (?:nuestro|el) (?:m[aá]ximo|tope)|last chance|[uú]ltima oportunidad"
    # A walk-away is a last offer too: "1,000 is all we have, otherwise we go with another creator".
    r"|(?:is |that['’]s )?all we (?:have|can do)|walk away|(?:go|work|move on) with (?:another|someone else|a different)"
    r"|es todo lo que tenemos|vamos con otr[oa]|buscamos otr[oa]"
    r"|(?:the )?best (?:i|we) can do|lo mejor que (?:puedo|podemos)|m[aá]s no (?:puedo|podemos)"
    # "Cerramos en USD 1.100": closing at the brand's own number is a last offer too.
    r"|cerramos en|let['’]s close at)\b"
)


# "Can you take that to Lucía?", "share that number with her": the brand asks for the creator's
# decision on its figure. Interim reading until the model reports it as an act (audit M2-M3).
TAKE_TO_CREATOR = (
    r"\b(?:take|bring|run|share|pass|send)\s+(?:that|this|it|(?:that|this|the|my|our)\s+"
    r"(?:number|figure|offer|price))\s+(?:to|by|with|on to)\s+(?:her|him|them|[^\W\d_]+)"
    r"|\b(?:ll[eé]v[aá](?:le|selo|rselo)|pas[aá](?:le|selo)|consult[aá](?:le|lo))"
    r"(?:\s+(?:ese|el|este|esta|esa)\s+(?:n[uú]mero|monto|oferta|precio))?\s+a\s+[^\W\d_]+"
)


def is_firm_offer(source: str) -> bool:
    """ "$900 firm", "es nuestra oferta final": a last offer, not a question about one. Asking to
    take the figure to the creator is one too, even as a question."""
    for sentence in re.split(r"(?<=[.!?])\s+", source):
        if first_match(TAKE_TO_CREATOR, sentence):
            return True
        if "?" in sentence or "¿" in sentence:
            continue
        # "This is not our final offer" names a final offer to deny it.
        if any(
            not negated(sentence, match.start())
            for match in re.finditer(FIRM_OFFER, sentence, re.IGNORECASE)
        ):
            return True
    return False


# "why?", "but why?", "¿por qué?": asks for the reason behind the agent's last reply.
BARE_WHY = re.compile(
    r"\W*(?:but |and |ok,? )?(?:why|how come|por qu[eé]|y por qu[eé])\W*", re.IGNORECASE
)


def bare_why(text: str) -> bool:
    return bool(BARE_WHY.fullmatch(text.strip()))


# "Could you do better than that?", "¿Algo mejor?": pressure on the price is negotiation, never a
# question only the creator can answer.
PRICE_PUSH = (
    r"\b(?:do (?:any )?better|go (?:any )?lower|go down|best (?:you|she|he|they) can do"
    r"|any (?:room|flexibility|wiggle room)|too (?:much|high|expensive)|meet (?:us )?halfway"
    r"|mejorar(?:lo|la)?|mejoren|algo mejor|bajar(?:lo|la)?|flexibilidad|margen)\b"
)


SENTENCE = re.compile(r"(?<=[.!?])\s+")


def quoted_in(text: str, quotes=()) -> bool:
    """One of the model's quotes is this text, or inside it, punctuation and case aside."""
    words = re.sub(r"[\s¿?¡!.,]+", " ", text).strip().casefold()
    return bool(words) and any(
        (quote := re.sub(r"[\s¿?¡!.,]+", " ", raw).strip().casefold())
        and (quote in words or words in quote)
        for raw in quotes
    )


def question_sentences(source: str) -> list[tuple[str, str]]:
    """Each question in the message, with the sentence it belongs to."""
    pairs = []
    for sentence in re.split(r"(?<=[.!?])\s+", source):
        pairs.extend((question, sentence) for question in re.findall(r"[^.!?¿]*[?]", sentence))
    return pairs


INFORMATION_EDIT = (
    r"\b(?:add|remove|drop|replace|swap|switch|extend|reduce|change|increase|"
    r"agreg\w*|sum\w*|quit\w*|cambi\w*)\b"
    r"|\b(?:can we|could we|podemos|podr[ií]amos) (?:pay|pagar)\b"
    r"|\b(?:budget|offer|presupuesto|oferta)\s*(?:is|of|es|de)?\s*(?:USD|US\$|\$)\s*\d"
)
