"""The model opens the reply in context; the code-decided body is never rewritten.

The negotiation writes the body: every amount, date, term and question the brand must get.
The model may put one short lead before it that acknowledges what the brand just said (a
number, a change of mind, something the creator does not do), in place of a stock courtesy.
A check keeps the lead from carrying business: no amounts but the brand's own, no dates, no
commitments or assent, no questions, no greeting (code adds it), no link, no floor, and not
the way an earlier reply opened. Anything else sends the body as written. A provider that
only picks a courtesy prefix ("warm", "brief", "original") still can, once per conversation.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .grammar.deliverables import LINE_PATTERNS
from .voice import Voice

MIN_DRAFT_SECONDS = 5
COURTESY = {
    "en": {"warm": "Thanks for thinking of us!", "brief": "Thanks for the details."},
    "es": {"warm": "¡Gracias por pensar en nosotros!", "brief": "Gracias por los detalles."},
}


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courtesy: Literal["original", "warm", "brief"]


@dataclass(frozen=True)
class DraftRequest:
    template: str
    language: Literal["en", "es"]
    creator_name: str
    voice: dict
    brand_message: str
    original_opener: str
    # The conversation so far, oldest first: {"role": "brand" | "agent", "text": ...}.
    transcript: tuple = ()
    # What changed this turn, for the writer: our price before and now, the brand's numbers.
    situation: tuple = ()
    # The format codes on the deal, for the check only: a reply may name these and no others.
    # Empty when unknown, and then formats are not checked.
    offered: tuple = ()
    # A rewrite: the reply that was rejected and why, so the writer fixes that and nothing else.
    feedback: tuple = ()


@dataclass(frozen=True)
class Written:
    """A whole reply the model wrote, and whether a second model read confirmed it is faithful."""

    reply: str
    verified: bool
    problem: str = ""


@dataclass(frozen=True)
class DraftResult:
    reply: str
    source: Literal["model", "template"]
    rejected: str | None = None


AMOUNT = re.compile(
    r"(?:USD|US\$|\$|€|EUR)\s?\d[\d.,]*\d|\d[\d.,]*\d\s?(?:USD|dólares|dollars)"
    r"|\b\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?\b|\b\d{3,}\b",
    re.IGNORECASE,
)
YEAR = re.compile(r"\b20\d{2}\b")
GREETING = re.compile(r"^\s*(?:hi|hello|hey|dear|hola|buenas|buen d[ií]a|estimad[oa])\b", re.IGNORECASE)
FORBIDDEN = re.compile(
    r"https?://|www\.|\S+@\S+|\bfloor\b|\bpiso\b|\blowest\b|\bm[ií]nimo\b|\bminimum\b",
    re.IGNORECASE,
)


def money_values(text: str) -> set[str]:
    """Amounts in a text as plain numbers ("USD 1,200" and "1.200 USD" are both "1200")."""
    values = set()
    for match in AMOUNT.finditer(text):
        token = match.group(0)
        digits = re.sub(r"[^\d.,]", "", token)
        if not re.search(r"USD|\$|€|EUR|d[oó]lar", token, re.IGNORECASE) and YEAR.fullmatch(digits):
            continue
        whole = re.sub(r"[.,]\d{1,2}$", "", digits) if re.search(r"[.,]\d{1,2}$", digits) else digits
        whole = re.sub(r"[.,]", "", whole)
        if whole:
            values.add(str(int(whole)))
    return values


COMMITMENT = re.compile(
    r"\b(?:will|won't|we'll|i'll|you'll|let's|let us|going to|shall|escalat\w*|confirm\w*|agree\w*"
    r"|deal|accept\w*|approv\w*|waive\w*|free|discount\w*|includ\w*|guarantee\w*|promis\w*"
    r"|send|share|book\w*|lock\w*|works?|fine|done|vamos|voy|van|mando|enviamos|confirm\w*"
    r"|acord\w*|acept\w*|aprob\w*|incluy\w*|incluid\w*|gratis|descuento\w*|planteado|revis\w*"
    r"|trato|cerramos|cerrado|listo|perfecto|dale|ok|okay|sure|great|perfect|yes|s[ií])\b",
    re.IGNORECASE,
)
LEAD_MAX = 200
# A sentence that thanks the brand. A reply opens with at most one: a body that already thanks
# ("Thanks for thinking of Lucía." in a decline) takes no courtesy and no thanking lead before it.
THANKS = re.compile(
    r"^\s*(?:¡\s*)?(?:thanks|thank you|many thanks|much appreciated|(?:we |i )?appreciate"
    r"|(?:muchas )?gracias|(?:te|les) agradezco|agradecemos)\b",
    re.IGNORECASE,
)


def opening(text: str) -> str:
    return " ".join(re.findall(r"[\wáéíóúñü']+", text.casefold())[:3])


def check_draft(choice: str, request: "DraftRequest | None" = None) -> str | None:
    if not isinstance(choice, str):
        return "invalid_courtesy"
    if choice == "original" or choice in COURTESY["en"]:
        return None
    if request is None:
        return "invalid_courtesy"
    return check_lead(choice, request)


MOVED_UP = re.compile(
    r"\b(?:came up|went up|raised|increased|higher|more|subieron|suben|aumentaron|m[aá]s alto)\b",
    re.IGNORECASE,
)
MOVED_DOWN = re.compile(
    r"\b(?:came down|went down|lowered|dropped|reduced|lower|less|bajaron|bajan|redujeron|menos"
    r"|m[aá]s bajo|menor)\b",
    re.IGNORECASE,
)
# The lead is the manager's: "a good fit for what I do" speaks as the creator (live, 2026-12-16).
CREATOR_VOICE = re.compile(
    r"\b(?:what i do|i (?:create|make|film|shoot|post|record)|lo que hago"
    r"|my (?:content|channel|audience|followers|style|work|videos?|community)"
    r"|mi (?:contenido|canal|audiencia|comunidad|estilo|trabajo)|mis (?:seguidores|videos))\b",
    re.IGNORECASE,
)
LEAD_NEGATION = re.compile(
    r"\b(?:not|never|no|doesn't|don't|isn't|can't|cannot|won't|nunca|tampoco)\b|n't\b", re.IGNORECASE
)
SPANISH = re.compile(
    r"\b(?:el|la|los|las|que|de|del|en|por|para|con|su|sus|pasamos|subieron|bajaron|ustedes|hecho|entendido)\b",
    re.IGNORECASE,
)
ENGLISH = re.compile(
    r"\b(?:the|you|your|to|of|for|with|we|our|is|are|came|went|got|it|that|understood|done)\b",
    re.IGNORECASE,
)


def turn_facts(request: "DraftRequest") -> dict:
    """What a lead may name: the brand's number this turn and which way it moved."""
    situation = dict(request.situation)
    amount, before = situation.get("brand_amount"), situation.get("brand_best_before")
    moved = None
    if amount and before:
        moved = (
            "up"
            if float(amount) > float(before)
            else "down"
            if float(amount) < float(before)
            else "same"
        )
    return {
        "brand_amount": amount,
        "brand_moved": moved,
        "package_changed": bool(situation.get("package_changed")),
    }


THIRD_PERSON = re.compile(
    r"\b(?:the brand(?:'s)?|the client|la marca|el cliente)\b(?! (?:team|account|name|nombre|cuenta))",
    re.IGNORECASE,
)


def language_of(text: str) -> str | None:
    es, en = len(SPANISH.findall(text)), len(ENGLISH.findall(text))
    return "es" if es > en else "en" if en > es else None


def numbers(text: str) -> set[str]:
    """Every figure in the text, separators aside: "1,800" and "1800" are one number."""
    return {re.sub(r"[.,]", "", n) for n in re.findall(r"\d[\d.,]*\d|\d", text)}


def check_lead(text: str, request: "DraftRequest") -> str | None:
    """None when the lead only acknowledges and carries no business of its own."""
    lead = text.strip()
    if not lead or len(lead) > LEAD_MAX or "\n" in lead or len(re.findall(r"[.!]\s", lead + " ")) > 2:
        return "invalid_courtesy"
    if GREETING.match(lead) or FORBIDDEN.search(lead) or "?" in lead or "¿" in lead:
        return "invalid_courtesy"
    if COMMITMENT.search(lead) or CREATOR_VOICE.search(lead):
        return "invalid_courtesy"
    if money_values(lead) - money_values(request.brand_message):
        return "invalid_courtesy"
    # Any business the lead names must be the brand's own words: a format, a term, a count.
    brand = request.brand_message
    if numbers(lead) - numbers(brand):
        return "invalid_courtesy"
    said = " ".join(message["text"] for message in request.transcript)
    if formats_named(lead) - formats_named(f"{brand} {request.template} {said}"):
        return "invalid_courtesy"
    if {w.casefold() for w in BUSINESS.findall(lead)} - {w.casefold() for w in BUSINESS.findall(brand)}:
        return "invalid_courtesy"
    if YEAR.search(lead) or re.search(r"\b\d{1,2}[/-]\d{1,2}\b|\b\d{4}-\d{2}\b", lead):
        return "invalid_courtesy"
    if (said := language_of(lead)) and said != request.language:
        return "wrong_language"
    if LEAD_NEGATION.search(lead):
        # What the creator does not do, or what is not included, is the body's to say.
        return "invalid_courtesy"
    moved = turn_facts(request)["brand_moved"]
    if (MOVED_UP.search(lead) and moved != "up") or (MOVED_DOWN.search(lead) and moved != "down"):
        return "wrong_direction"
    earlier = {opening(m["text"]) for m in request.transcript if m["role"] == "agent"}
    if opening(lead) in earlier:
        return "repeated"
    return None


NEGATION = re.compile(
    r"\b(?:no|not|never|only|without|doesn't|don't|isn't|won't|can't|cannot|sin|solo|sólo|nunca|ningún|ninguna)\b|n't\b",
    re.IGNORECASE,
)
# Words that change the deal or report an action: a whole reply may use them only where the
# facts already do.
BUSINESS = re.compile(
    r"\b(?:waive\w*|free|gratis|discount\w*|descuento\w*|guarantee\w*|garantiz\w*|promis\w*|"
    r"prome\w*|confirmed|confirmad[oa]|agreed|acordad[oa]|recorded|registrad[oa]|deal|trato|"
    r"cerrad[oa]|escalat\w*|approved|aprobad[oa]|sent|enviad[oa]|invoice|factura|bonus|extra|"
    r"exclusiv\w*|paid|pago|pauta|ads|whitelist\w*|deadline|plazo|today|hoy|tomorrow|mañana|"
    # A promised email or contract, or a booking: actions the agent never takes on its own.
    r"e-?mail\w*|correo\w*|contract\w*|contrato\w*|book(?:ed|ing)|reservad[oa]|reserv[ae]\w*|"
    r"schedul\w*|agendad[oa])\b",
    re.IGNORECASE,
)
# Who the brand is waiting on before it can close ("pending legal approval"): a reply that drops
# the sign-off drops the condition.
SIGN_OFF = re.compile(
    r"\b(?:legal|finance|finanzas|compliance|cumplimiento|management|gerencia|client|cliente)\b",
    re.IGNORECASE,
)
ASSENT = re.compile(
    r"confirmed|confirmad[oa]|agreed|acordad[oa]|recorded|registrad[oa]|deal|trato|cerrad[oa]"
    r"|approved|aprobad[oa]|sent|enviad[oa]",
    re.IGNORECASE,
)
STATS = re.compile(
    r"\b\d+(?:[.,]\d+)?\s?(?:k\b|%|percent|por ciento|followers|seguidores|views|vistas)", re.IGNORECASE
)
FLOOR_HINT = re.compile(
    r"\b(?:best we can do|our lowest|lo mejor que podemos|lo m[aá]s bajo)\b", re.IGNORECASE
)


def situation_values(request: "DraftRequest") -> set[str]:
    return {
        str(int(float(value)))
        for _, value in request.situation
        if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)?", value)
    }


DENIAL = re.compile(
    r"\b(?:i|we)\s+(?:still\s+)?(?:don't|do not|didn't|did not|haven't|have not)\s+(?:yet\s+)?"
    r"(?:have|know|got|received)\b|\b(?:missing|still need|not sure (?:of|about))\b"
    r"|\b(?:todav[ií]a\s+)?no\s+(?:tengo|tenemos|s[eé]|sabemos|recib[ií]|recibimos)\b|\bnos falta\b|\bme falta\b",
    re.IGNORECASE,
)
MONTH_NAME = (
    r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december"
    r"|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b"
)
# A field a reply may claim not to know, and what shows the template already states it.
KNOWN_FIELDS = {
    "date": (
        r"\b(?:date|go[- ]live|launch|publication|publish\w*|fecha|lanzamiento|publicaci[oó]n)\b",
        rf"{MONTH_NAME}|\b20\d{{2}}\b",
    ),
    "price": (
        r"\b(?:budget|amount|price|rate|presupuesto|monto|precio|tarifa)\b",
        r"\bUSD\s?\d",
    ),
    "language": (
        r"\b(?:language|idioma)\b",
        r"\bin (?:english|spanish)\b|\ben (?:español|inglés)\b",
    ),
}
_STORIES = {"instagram_story", "stories_set_of_three"}


def formats_named(text: str) -> set[str]:
    named = {
        code
        for code, pattern in LINE_PATTERNS.items()
        if re.search(rf"\b(?:{pattern})\b", text, re.IGNORECASE)
    }
    return {"story" if code in _STORIES else code for code in named}


def false_denial(reply: str, facts: str) -> str | None:
    """The field a reply says it lacks although the template states it ("I don't have the
    go-live date" next to "on March 3, 2027")."""
    for match in DENIAL.finditer(reply):
        after = reply[match.end() : match.end() + 60]
        for field, (words, evidence) in KNOWN_FIELDS.items():
            if re.search(words, after, re.IGNORECASE) and re.search(evidence, facts, re.IGNORECASE):
                return field
    return None


def check_full(text: str, request: "DraftRequest") -> str | None:
    """None when a whole written reply keeps every fact and adds no business of its own."""
    reply = text.strip()
    facts = request.template
    if len(reply) < 10 or len(reply) > max(1200, int(2.5 * len(facts))):
        return "length"
    if GREETING.match(reply):
        return "greeting"
    if (said := language_of(reply)) and said != request.language:
        return "language"
    # The reply speaks to the brand ("you", "ustedes"), never about it (R04: "The brand offered").
    if THIRD_PERSON.search(reply) and not THIRD_PERSON.search(facts):
        return "third_person"
    # A stat is allowed only when the facts state it (her followers, read from her profile).
    stats = {" ".join(m.lower().split()) for m in STATS.findall(reply)}
    if (
        FORBIDDEN.search(reply)
        or FLOOR_HINT.search(reply)
        or stats - {" ".join(m.lower().split()) for m in STATS.findall(facts)}
    ):
        return "forbidden"
    brand = money_values(request.brand_message)
    said = money_values(reply)
    if said - (money_values(facts) | brand | situation_values(request)):
        return "new_amount"
    if (money_values(facts) - brand) - said:
        return "missing_amount"
    if set(YEAR.findall(facts)) - set(YEAR.findall(reply)):
        return "missing_date"
    if ("?" in facts or "¿" in facts) and "?" not in reply:
        return "missing_question"
    if "?" in reply and "?" not in facts:
        return "new_question"
    # The brand's own words may be named back ("ads", "pauta"), except words of assent.
    allowed = {word.casefold() for word in BUSINESS.findall(facts)} | {
        word.casefold() for word in BUSINESS.findall(request.brand_message) if not ASSENT.fullmatch(word)
    }
    if any(word.casefold() not in allowed for word in BUSINESS.findall(reply)):
        return "new_business"
    if {word.casefold() for word in SIGN_OFF.findall(facts)} - {
        word.casefold() for word in SIGN_OFF.findall(reply)
    }:
        return "missing_condition"
    if len(NEGATION.findall(reply)) < len(NEGATION.findall(facts)) - len(
        NEGATION.findall(request.brand_message)
    ):
        return "lost_negation"
    if false_denial(reply, facts) and not false_denial(facts, facts):
        return "false_denial"
    if request.offered:
        known = {"story" if code in _STORIES else code for code in request.offered}
        said_before = " ".join(message["text"] for message in request.transcript)
        if formats_named(reply) - known - formats_named(facts) - formats_named(said_before):
            return "new_format"
    earlier = {m["text"].strip() for m in request.transcript if m["role"] == "agent"}
    if reply in earlier:
        return "repeated"
    return None


# What each of code's checks means, said to the writer on its one rewrite.
CHECK_HINTS = {
    "length": "the reply is too short or far longer than the facts",
    "greeting": "it opens with a greeting; the greeting is added for you",
    "language": "it is not in the language of the facts",
    "third_person": "it talks about the brand in the third person; speak to them as 'you'",
    "forbidden": "it has a link, an email, a follower stat or a hint of a minimum price",
    "new_amount": "it names an amount that is not in the facts or the brand's message",
    "missing_amount": "it leaves out an amount that the facts state",
    "missing_date": "it leaves out a date that the facts state",
    "missing_question": "the facts ask a question and the reply does not ask it",
    "new_question": "it asks a question the facts do not ask",
    "new_business": "it adds a business term (exclusivity, usage, payment, rights) not in the facts",
    "missing_condition": "it drops a condition the facts state",
    "lost_negation": "it drops a 'not' or 'no' the facts state, which flips the meaning",
    "false_denial": "it says something is missing that the facts state",
    "new_format": "it names a content format that is not on the deal",
    "repeated": "it repeats an earlier message word for word",
}


def written_problem(choice: "Written", request: DraftRequest) -> str | None:
    """Why a whole written reply cannot be sent: the fact check's verdict, then code's checks."""
    if not choice.verified:
        return f"unverified: {choice.problem}".rstrip(": ")
    reason = check_full(choice.reply, request)
    return f"{reason}: {CHECK_HINTS[reason]}" if reason in CHECK_HINTS else reason


def draft_request(
    template: str,
    *,
    policy: dict,
    language: str,
    creator_name: str,
    brand_message: str,
    transcript: list[dict] | None = None,
    situation: dict | None = None,
    offered: list[str] | None = None,
) -> DraftRequest:
    voice = Voice(policy, language)
    return DraftRequest(
        template=template,
        language="es" if language == "es" else "en",
        creator_name=creator_name,
        voice=voice.settings,
        brand_message=brand_message[-1500:],
        original_opener=voice.opener(True),
        transcript=tuple(
            {"role": message["role"], "text": message["text"]} for message in transcript or ()
        ),
        situation=tuple((key, value) for key, value in (situation or {}).items() if value),
        offered=tuple(offered or ()),
    )


async def draft_reply(
    drafter: Callable[[DraftRequest], Awaitable["str | Written"]] | None,
    request: DraftRequest,
    seconds: float,
) -> DraftResult:
    if drafter is None or not request.template:
        return DraftResult(request.template, "template")
    if seconds < MIN_DRAFT_SECONDS:
        return DraftResult(request.template, "template", "no_time")
    try:
        async with asyncio.timeout(seconds):
            choice = await drafter(request)
            if isinstance(choice, Written) and (reason := written_problem(choice, request)):
                # One rewrite, told what was wrong. A reply that still fails sends the template:
                # the checks never loosen, the writer only gets a second chance to meet them.
                retry = replace(request, feedback=(choice.reply, reason))
                choice = await drafter(retry)
    except Exception as error:  # noqa: BLE001 - any drafting failure falls back to the template.
        return DraftResult(request.template, "template", f"error:{type(error).__name__}")
    if isinstance(choice, Written):
        if reason := written_problem(choice, request):
            return DraftResult(request.template, "template", reason.split(":", 1)[0])
        return DraftResult(choice.reply.strip(), "model")
    if reason := check_draft(choice, request):
        return DraftResult(request.template, "template", reason)
    if choice == "original":
        return DraftResult(request.template, "template")
    body = request.template.removeprefix(request.original_opener).lstrip()
    if THANKS.match(body) and (choice in COURTESY["en"] or THANKS.match(choice)):
        # The body thanks the brand already; a second thanks in front reads like a bot.
        return DraftResult(request.template, "template", "double_thanks")
    if choice not in COURTESY["en"]:
        return DraftResult(f"{choice.strip()} {body}", "model")
    courtesy = COURTESY[request.language][choice]
    if any(courtesy in message["text"] for message in request.transcript if message["role"] == "agent"):
        # Thanked once already: the same thanks again reads like a bot.
        return DraftResult(request.template, "template")
    body = request.template
    if body.startswith(request.original_opener):
        emoji = " 😊" if "😊" in request.original_opener else ""
        courtesy += emoji
        body = body.removeprefix(request.original_opener)
    return DraftResult(f"{courtesy} {body}", "model")
