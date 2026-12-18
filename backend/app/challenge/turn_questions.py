"""Recognize brand questions and cover them in the reply."""

import re
from decimal import Decimal

from .conditions import same_offer
from .deal_sheet import (
    DealSheet,
)
from .grammar.common import current_message_text, first_match
from .grammar.deliverables import detect_deliverables
from .grammar.intent import (
    is_refusal,
    is_withdrawal,
    objects_to_price,
)
from .reader import (
    ASK_CREATOR,
    REQUIREMENT_PATTERNS,
    TERM_TOKENS,
    normalize,
)
from .terms import (
    RIGHTS_WORDS,
    Deliverable,
    Terms,
    term_patch,
)
from .turn_common import INFORMATION_EDIT as INFORMATION_EDIT
from .turn_common import PRICE_PUSH, SENTENCE, authority_claim, bare_why, pushes_on_price, quoted_in
from .turn_common import question_sentences as question_sentences
from .turn_pricing import compute_quote, units_for_budget
from .voice import LABELS, Voice

# A brand asking what the creator charges, before the terms needed to quote are known.
PRICE_REQUEST = re.compile(
    r"\b(?:best|lowest|final|your|her|his|their)\s+(?:price|rate|fee|quote|pricing)s?\b"
    r"|\bhow much\b|\bwhat (?:do|does|would|will) (?:you|she|he|they|it) charge\b"
    r"|\bwhat(?:'s|’s| is| are) (?:the |her |his )?(?:rates?|pricing|prices?|fees?)\b"
    r"|\b(?:rate card|price list|rate sheet)\b"
    r"|\bhow many (?:can|could|would|do) (?:we|i) get\b|\bcu[aá]nt[oa]s (?:podemos|nos) (?:tener|dar|alcanza)\b"
    r"|\b(?:mejor|su|sus|tu|tus)\s+(?:precios?|tarifas?)\b|\bcu[aá]nto\s+(?:cobr|sal|cuest)\w*"
    r"|\bcu[aá]les son (?:las |sus |tus )?(?:tarifas|precios)\b|\btarifario\b",
    re.IGNORECASE,
)


def asks_price(text: str, price_quotes=()) -> bool:
    """The text asks what something costs. The model's reading decides ("what would a
    partnership with her run us?"); the pattern backs it up when no model read the turn."""
    return bool(PRICE_REQUEST.search(text)) or quoted_in(text, price_quotes)


PRICE_TALK = (
    r"\b(?:price|pric(?:e|ing)|cost|(?<!engagement )(?<!open )rate|budget|discount|fee|deal|total|cheaper|lower|usd|dollars?"
    r"|precio|cu[aá]nto|tarifa|presupuesto|descuento|total|m[aá]s barato|d[oó]lares)\b|[$0-9]"
)


# "What date and language do you have for us?", "Remind me, what's the total?": the brand asks
# for the deal as it stands. The deal sheet answers that; it is not a question for the creator.
RECAP_QUESTION = (
    r"\b(?:remind me|recap|sum(?:marize|marise|mary)|where (?:are we|do we stand)"
    r"|what(?:'s| is| was| are| were) (?:the |our )?(?:date|language|terms|total|deliverables|scope|price|deal)\b"
    r"|what (?:date|language|terms|total|price) (?:do |did )?you have"
    r"|what(?:'s| is) included|double[- ]?check(?:ing)?"
    r"|resum(?:en|ime|ímelo|imelo|ir)|record[aá]me|en qu[eé] quedamos"
    r"|qu[eé] (?:fecha|idioma|total|precio) (?:ten[eé]s|tienen|quedó|qued[oó])|qu[eé] incluye)"
)


def is_recap_question(source: str) -> bool:
    return "?" in source and bool(first_match(RECAP_QUESTION, source.replace("’", "'")))


INFORMATION_TOPICS = {
    "breakdown": r"\b(?:break out|breakdown|itemi[sz]e|licen[sc]e fee|desglos\w*|costo de la licencia)\b",
    "rights_account": r"\b(?:whose account|which account|desde qu[eé] cuenta)\b(?=[^?]*\b(?:ads?|pauta)\b)",
    "rights_duration": r"\b(?:how long do (?:we|you) have (?:these|the) rights|cu[aá]nto dura la pauta)\b",
    "rights": (
        r"\b(?:which usage rights|payment (?:terms|period|schedule)|plazo(?:s)? de pago"
        r"|(?:does (?:this|the) (?:quote|offer|package) include|is) (?:the )?(?:paid usage|whitelisting)"
        # "Does that include usage?", "¿Eso incluye la pauta?": what the standing offer covers.
        r"|(?:does|would|will) (?:that|this|it|the (?:quote|offer|package|price)) (?:include|cover)"
        r" (?:any |the )?(?:paid )?(?:usage|ads|ad rights|whitelisting)"
        r"|(?:eso |esto |la oferta |el precio )?(?:incluye|cubre) (?:el |la )?(?:uso|pauta|derechos)"
        r"|(?:la )?pauta (?:est[aá]|viene) incluida|uso org[aá]nico\?|qui[eé]n puede pautar)\b"
    ),
    "ownership": r"\b(?:own the copyright|buy the content outright|who owns the content|copyright transfer)\b",
    "revisions": (
        r"\b(?:revisions?|rounds? of (?:edits?|changes|feedback)|how many (?:edits|changes)"
        r"|rondas? de (?:revisi[oó]n|cambios|ajustes|correcciones)|correcciones|cu[aá]ntos cambios)\b"
    ),
    "media_followup": r"\bis that something you can send later\b",
    "media": (
        r"\b(?:media kit|follower demographics|analytics deck|audience demographics|engagement(?: rate)?"
        r"|(?:her|his|their) (?:audience|followers)|tasa de interacci[oó]n|seguidores)\b"
    ),
    "invoice": r"\b(?:invoice|factura)\b",
    "restart": r"\b(?:withdraw|withdrawal|retirar)\b[^?]*\b(?:restart|reopen|negotiate again|retomar)\b",
    "approval": r"\b(?:what happens if .{0,40}(?:approval|sign.off)|c[oó]mo .{0,35}aprobaci[oó]n)\b",
    "tradeoffs": r"\b(?:what can we trade off|what could we cut|qu[eé] podr[ií]amos reducir)\b",
}


INCLUSION_QUESTION = r"\b(?:includ(?:e|es|ed)|inclu(?:ye|yen|id[oa]s?))\b"


def inclusion_request(source: str) -> list[dict]:
    for question in re.findall(r"[^.!?¿]*\?", source):
        if first_match(INCLUSION_QUESTION, question):
            requested, _ = detect_deliverables(question, shorthand=True)
            if requested:
                return requested
    return []


INFORMATION_RECAP = (
    r"\b(?:(?:send|resend|repeat|review) (?:me |us )?the (?:current )?terms"
    r"|recap|summari[sz]e|resum\w*|where (?:are we|do we stand))\b"
)


def information_topic(source: str, offer_quotes=()) -> str | None:
    """Identify a question that leaves the brief and the negotiation state intact.

    ``offer_quotes`` are the questions the model read as asking what the standing offer
    covers. They name the topic when no pattern does ("oes that include usage?"), so a typo or a
    paraphrase still gets the answer; the answer itself comes from the quote, and every check
    below (a change, a withdrawal, a term stated alongside) still sends the turn to pricing.
    """
    source = current_message_text(source).replace("’", "'")
    if first_match(INFORMATION_EDIT, source) or is_withdrawal(source) or is_refusal(source):
        return None
    questions = "?" in source
    topic = next(
        (
            topic
            for topic, pattern in INFORMATION_TOPICS.items()
            if questions and first_match(pattern, source)
        ),
        None,
    )
    if not topic and any(
        quoted_in(question, offer_quotes)
        or (first_match(INCLUSION_QUESTION, question) and first_match(RIGHTS_WORDS, question))
        for question, _ in question_sentences(source)
    ):
        topic = "rights"
    if not topic and questions and inclusion_request(source):
        topic = "inclusion"
    if not topic and (is_recap_question(source) or first_match(INFORMATION_RECAP, source)):
        topic = "recap"
    if not topic and questions and first_match(r"\bengagement rate\b", source):
        topic = "media"
    if topic:
        for clause in re.split(r"(?<=[.!?;])\s+", source):
            if "?" not in clause:
                patch, unresolved = term_patch(clause)
                if patch.keys() - {"usage_channel"} or unresolved - {"paid_usage_days"}:
                    return None
    return topic


# Questions about how the work is done, answered from the creator's standing working terms
# (creators.json "working_terms"); a creator without that term gets the question noted instead.
WORKING_TOPICS = {
    "revisions": INFORMATION_TOPICS["revisions"],
    "posting_time": r"\b(?:what time|time of day|which time|a qu[eé] hora|qu[eé] horario)\b",
    "draft_review": (
        r"\b(?:see|review|approve|check)\b[^?]*\b(?:draft|first cut|rough cut)\b"
        r"|\bdraft\b[^?]*\bbefore\b|\b(?:ver|revisar|aprobar)\b[^?]*\bborrador\b"
    ),
    "filming": (
        r"\b(?:film|shoot|record)\w*\b[^?]*\b(?:home|outdoors?|outside|indoors?|studio|beach|location)\b"
        r"|\bgrab\w*\b[^?]*\b(?:casa|aire libre|afuera|playa|estudio)\b"
    ),
    "tag_link": (
        r"\b(?:tag|mention)\b[^?]*\b(?:account|handle|us|brand)\b|\blink\b[^?]*\b(?:caption|bio|description)\b"
        r"|\b(?:etiquet\w*|mencion\w*)\b[^?]*\bcuenta\b|\b(?:link|enlace)\b[^?]*\b(?:texto|descripci[oó]n|bio)\b"
    ),
    "music": r"\b(?:music|song|track|licen[sc]ing issues?|m[uú]sica|canci[oó]n)\b",
    "product_use": (
        r"\b(?:wear|use|try)\b[^?]*\b(?:shoes?|product|it|them)\b[^?]*\b(?:video|camera|reel|short|show)\b"
        r"|\b(?:usar|probar|ponerse)\b[^?]*\b(?:producto|zapatillas)\b"
    ),
    "samples": (
        r"\b(?:ship|send|mail)\b[^?]*\b(?:samples?|product|units?)\b|\bwhere\b[^?]*\bsamples?\b"
        r"|\b(?:enviar|mandar)\b[^?]*\b(?:muestras?|producto)\b"
    ),
    "reporting": (
        r"\b(?:analytics|insights|stats|metrics|results)\b[^?]*\b(?:after|week|days|posting|post)\b"
        r"|\b(?:m[eé]tricas|estad[ií]sticas|resultados)\b[^?]*\b(?:despu[eé]s|semana|d[ií]as)\b"
    ),
}


PLATFORMS = {
    "Instagram": (
        r"\b(?:instagram|ig|reels?|stor(?:y|ies)|historias?)\b",
        ("instagram_reel", "stories_set_of_three"),
    ),
    "TikTok": (r"\btik ?toks?\b", ("tiktok_video",)),
    "YouTube": (
        r"\b(?:youtube|yt|shorts?)\b",
        ("youtube_integration", "youtube_dedicated_video", "youtube_short"),
    ),
    "Twitch": (r"\btwitch\b", ("twitch_mention",)),
}


def platforms_not_offered(source: str, policy: dict) -> list[str]:
    """Platforms the brief names on which the creator sells nothing ("Reel … OR TikTok" to a
    YouTube creator): named in the reply, so the brand knows why its formats are not quoted."""
    rates = set(policy.get("rates") or ())
    return [
        name
        for name, (pattern, codes) in PLATFORMS.items()
        if first_match(pattern, current_message_text(source)) and not rates & set(codes)
    ]


def menu_listed(codes: list[str], voice: Voice, last_reply: str | None) -> bool:
    """Whether the last reply listed the creator's formats, in any of its sentences."""
    menu = voice.package([{"code": code, "quantity": 1} for code in codes]).replace(
        voice.pick(" and ", " y "), voice.pick(" or ", " o ")
    )
    return bool(codes) and menu in (last_reply or "")


def closest_format(unsupported: list[str], policy: dict) -> str | None:
    """The creator's nearest format to one she does not sell: short-form for short-form."""
    rates = policy.get("rates") or {}
    short = [code for code in ("youtube_short", "instagram_reel", "tiktok_video") if code in rates]
    if short:
        return short[0]
    return min(rates, key=lambda code: Decimal(rates[code][0])) if rates else None


def quoted_formats(quote: dict | None) -> set[str]:
    """The formats in the offer on the table."""
    terms = (quote or {}).get("offer_terms") or {}
    return {line["code"] for line in terms.get("deliverables") or ()}


def working_answer(question: str, voice: Voice, formats=(), answers=()) -> str | None:
    """The creator's standing answer to a question about how the work is done, or Claude's
    checked answer from her data (tools.py)."""
    for topic, pattern in WORKING_TOPICS.items():
        if first_match(pattern, question) and (answer := voice.working_term(topic, formats)):
            return answer
    return tool_answer(question, priced(question, answers))


def information_reply(topic, voice, quote, source="", notes=None) -> str:
    if topic == "approval":
        return voice.pick(
            f"{voice.name} reviews exceptions. The package stays pending until the creator approves it.",
            f"{voice.name} revisa las excepciones. La propuesta queda pendiente hasta recibir su aprobación.",
        )
    if topic == "ownership":
        return voice.rights_not_offered()
    if topic == "restart":
        return voice.pick(
            "You can start a new conversation if you withdraw and want to negotiate again. This offer is still open.",
            "Si retiran la oferta, pueden iniciar una conversación nueva para volver a negociar. Esta oferta sigue abierta.",
        )
    if topic == "revisions":
        if answer := voice.working_term("revisions"):
            return answer
        # Noted for the creator by cover_questions, so "noted" is true (audit plan §5.2).
        return voice.pick(
            f"The quote doesn't set a number of revision rounds; I've noted your question for {voice.name}.",
            f"La cotización no fija rondas de revisión; dejé anotada su consulta para {voice.name}.",
        )
    if topic == "media":
        topics = voice.pick("the media kit or audience data", "el media kit ni los datos de audiencia")
        return voice.noted(topics)
    if topic == "media_followup":
        return voice.pick(
            "I don't have files or audience information to send from this conversation.",
            "No tengo archivos ni información de audiencia para enviar desde esta conversación.",
        )
    if topic == "invoice":
        return voice.pick(
            "There’s no invoice attached to the current proposal. The payment terms are in the deal sheet.",
            "La propuesta actual no tiene una factura adjunta. Las condiciones de pago figuran en la ficha.",
        )
    if not quote or not quote.get("offer_terms"):
        return voice.pick(
            f"The proposal is still with {voice.name} for review.",
            f"La propuesta sigue en revisión con {voice.name}.",
        )
    terms = Terms.model_validate(quote["offer_terms"])
    if topic == "inclusion":
        requested = inclusion_request(source)
        counts = {line.code: line.quantity for line in terms.deliverables}
        extras = [
            line | {"quantity": line["quantity"] - counts.get(line["code"], 0)}
            for line in requested
            if line["quantity"] > counts.get(line["code"], 0)
        ]
        if not extras:
            return voice.pick(
                f"Yes, the {voice.usd(quote['total'])} quote includes {voice.package(requested)}.",
                f"Sí, la cotización de {voice.usd(quote['total'])} incluye {voice.package(requested)}.",
            )
        scope, extra = voice.package(terms.deliverables), voice.package(extras)
        return voice.pick(
            f"The current quote covers {scope}. I can price {extra} as an add-on if you'd like.",
            f"La cotización actual cubre {scope}. Si quieren, puedo cotizar {extra} como adicional.",
        )
    if topic == "tradeoffs":
        if terms.paid_usage_days:
            return voice.pick(
                "We could shorten the paid usage period or switch to organic use.",
                "Podemos acortar el plazo de pauta o pasar a uso orgánico.",
            )
        if len(terms.deliverables) > 1:
            item = voice.package(terms.deliverables[-1:])
            return voice.pick(
                f"We could remove {item} and price the smaller scope.",
                f"Podemos quitar {item} y cotizar el alcance más chico.",
            )
        return voice.pick(
            "What total fits your budget? We can look at a smaller scope.",
            "¿Qué total les sirve? Podemos evaluar un alcance más chico.",
        )
    if topic == "rights_duration" and terms.paid_usage_days:
        return voice.pick(
            f"The paid usage license lasts {terms.paid_usage_days} days.",
            f"La licencia de pauta dura {terms.paid_usage_days} días.",
        )
    if topic.startswith("rights"):
        details = (
            voice.pick("The offer includes", "La oferta incluye") + f" {voice.rights(terms, quote)}."
        )
        if terms.paid_usage_days:
            account = (
                voice.pick(
                    "Ads run through the creator’s account.",
                    "La pauta sale desde la cuenta del creador.",
                )
                if terms.usage_channel == "whitelisted"
                else voice.pick(
                    "Ads run from the brand’s account.", "La pauta sale desde la cuenta de la marca."
                )
            )
            if topic == "rights_account":
                return account
            details = f"{details} {account}"
        elif (
            first_match(rf"{PAID_WORDS}|\b(?:usage|license|licencia|derechos|uso)\b", source)
            and (extra := renewal_price(quote, voice.policy)) is not None
        ):
            # Organic only: the answer names what paid usage would add, the relevant cost.
            details += voice.pick(
                f" Paid usage is extra: 30 days would add {voice.usd(extra)}.",
                f" La pauta es aparte: 30 días suman {voice.usd(extra)}.",
            )
        return details
    if topic == "breakdown":
        fees = voice.rights(terms, quote)
        return voice.pick(
            f"The total is {voice.usd(quote['total'])}, including {fees}.",
            f"El total es {voice.usd(quote['total'])} e incluye {fees}.",
        )
    return voice.recap(terms, quote["total"], notes=notes)


# "Are you a bot?", "¿esto es un bot?", "am I talking to a real person?".
BOT_QUESTION = (
    r"\b(?:are you|is this|am i (?:talking|speaking|chatting) (?:to|with)|r u)\s+(?:a |an |even a |some |just a )?"
    r"(?:\w+ )?(?:bot|robot|ai|a\.i\.|chat ?bot|real person|human|person)\b"
    r"|\b(?:es|eres|sos|esto es|es esto)\s+(?:un |una )?(?:bot|robot|ia|chatbot|humano|persona real)\b"
    r"|\bhablando con (?:un |una )?(?:bot|robot|ia|humano|persona(?: real)?)\b"
)


def asks_if_bot(source: str) -> bool:
    return bool(first_match(BOT_QUESTION, source))


# A product offered in place of part of the fee: "our e-bike (retail value $2,500)", "the bike alone is worth more".
PRODUCT_OFFER = (
    r"\b(?:retail value|worth (?:more|about|around|\$|USD|[0-9])|valued at|valor de mercado|vale m[aá]s)"
)


BREAKDOWN_REQUEST = (
    r"\b(?:break(?:\s+(?:the|it|that))?(?:\s+price)?\s+down|breakdown|line by line|per (?:piece|item|deliverable)"
    r"|price (?:of|for) each|desglos\w*|por (?:pieza|entregable|separado)|cu[aá]nto (?:sale|cuesta) cada)\b"
)


def is_breakdown_request(source: str) -> bool:
    return bool(first_match(BREAKDOWN_REQUEST, source))


def is_side_question(source: str) -> bool:
    """A question with no price or terms in it, such as "does she have a media kit?"."""
    # "(1) Can you send the media kit? (2) …": list numbers are not prices.
    source = re.sub(r"(?:^|(?<=\s))\(?[0-9]\)|(?:^|(?<=\s))[0-9][.)](?=\s)", " ", source)
    questions = [sentence for _, sentence in question_sentences(source)]
    return bool(questions) and not any(
        first_match(PRICE_TALK, q)
        or PRICE_REQUEST.search(q)
        or first_match(CHANGE_REQUEST, q)
        or first_match(PRICE_PUSH, q)
        or first_match(CONSEQUENCE, q)
        for q in questions
    )


# "Can you do it organic instead?", "What if we add a TikTok?": a question that proposes a change
# to the deal is negotiation, never a question for the creator.
CHANGE_REQUEST = (
    r"\b(?:instead|rather|without|no ads|organic|add|remove|drop|swap|switch|change|make it|"
    r"what if|how about|could we|can we|can you do|would you do|only|just|"
    r"en vez|en lugar|sin pauta|org[aá]nic[oa]|sum(?:ar|amos|á)|sac(?:ar|amos|á)|quit(?:ar|amos|á)|"
    r"cambi(?:ar|amos|á)|y si|qu[eé] tal si|pueden hacer|podr[ií]an|solo|s[oó]lo)\b"
)


_EXTRA_QUESTIONS = {
    "rights_after_usage": (
        (
            r"\b(?:delet\w*|tak(?:e|ing) down|remov\w*|archiv\w*|borr\w*|elimin\w*)\b"
            r"[^?]*\b(?:videos?|it|them|content|post|reel|short|licen[cs]e|contenido|publicaci[oó]n|pauta)\b"
            r"|\b(?:what happens|qu[eé] pasa)\b[^?]*\b(?:ends?|expir\w*|termin\w*|vence)\b"
        ),
        "whether the video is deleted after the license ends",
        "si se elimina el video al terminar la licencia",
    ),
    "media": (
        INFORMATION_TOPICS["media"],
        "the media kit or audience data",
        "el media kit o los datos de audiencia",
    ),
    "revisions": (INFORMATION_TOPICS["revisions"], "revision rounds", "las rondas de revisión"),
    "invoice": (INFORMATION_TOPICS["invoice"], "the invoice", "la factura"),
}


# "What's your lowest?": answered with a fixed line, never deferred (audit plan §5.2).
# "How many does that buy?", "¿cuántos me dan por eso?": a count for a figure.
# "How many for that?", "how many Shorts": a count of deliverables, never "how many revisions".
FORMAT_NOUNS = (
    r"(?:reels?|shorts?|stories|videos?|posts?|tiktoks?|integrations?|mentions?|historias|piezas)"
)


COUNT_OBJECT = (
    r"\bhow many\s+(?:(?:can|could|do|would|will|should|for|with)\b|(?:\w+\s+)?"
    + FORMAT_NOUNS
    + r"\b|\?)"
    r"|\bcu[aá]nt[oa]s\s+(?:me|nos|puedo|podemos|ser[ií]an|por|con|(?:\w+\s+)?"
    + FORMAT_NOUNS
    + r"\b|\?)"
)


HOW_MANY = r"\bhow many\b|\bcu[aá]nt[oa]s\b"


def count_answer(quote: dict | None, policy: dict, voice) -> str | None:
    """How many units of the one format on the table the brand's figure covers at the standard
    rate, and what one more would cost: the answer to "how many can I get for that?"."""
    offer = (quote or {}).get("offer_terms") or {}
    lines = offer.get("deliverables") or []
    amount = offer.get("brand_amount")
    if len(lines) != 1 or not amount or Decimal(amount) <= 0:
        return None
    terms = Terms.model_validate(offer)
    code = lines[0]["code"]
    count, covered = units_for_budget(terms, code, policy, Decimal(amount))
    fits = Decimal(covered["total"]) <= Decimal(amount)
    more = terms.model_copy(update={"deliverables": [Deliverable(code=code, quantity=count + 1)]})
    return voice.count_for_budget(
        amount, code, count if fits else 0, covered["total"], compute_quote(more, policy, 0)["total"]
    )


FLOOR_QUESTION = r"\b(?:floor|bottom line|minimum|lowest|m[ií]nimo|piso|lo m[aá]s bajo)\b"


LOWEST_PRICE = (
    r"\b(?:lowest|cheapest|how low|bottom line|best (?:price|rate)|minimum|m[ií]nimo|floor|piso"
    r"|lo m[aá]s bajo|precio m[aá]s bajo|mejor precio)\b"
)


# Topics whose answer is "I don't have that; noted for the creator": the question is recorded.
NOTED_TOPICS = {"media", "media_followup", "revisions"}


# Answered from the quote alone, so they hold whatever else the turn does.
QUOTE_TOPICS = {"rights", "rights_account", "rights_duration", "breakdown"}


def renewal_price(quote: dict | None, policy: dict) -> Decimal | None:
    """The list price of 30 more days of paid usage on the quoted package."""
    terms = (quote or {}).get("offer_terms")
    if not terms or not policy.get("rates") or not policy.get("paid_usage"):
        return None
    try:
        base = Terms.model_validate(terms).model_copy(update={"paid_usage_days": None})
        renewed = base.model_copy(update={"paid_usage_days": 30})
        extra = Decimal(compute_quote(renewed, policy, 0)["total"]) - Decimal(
            compute_quote(base, policy, 0)["total"]
        )
    except (ValueError, KeyError):
        return None
    return extra if extra > 0 else None


CLOSERS = (
    "Happy to lock it in whenever you're ready!",
    "¡Cuando quieran lo dejamos confirmado!",
    "Confirm and I'll lock it in.",
    "Confirmen y lo dejo cerrado.",
)


# "How would that look?", "¿Cómo quedaría?": asks for the price of the change just described,
# which the quote in the same reply answers.
CONSEQUENCE = (
    r"\b(?:how (?:would|does|will) (?:that|this|it) (?:look|work out|come out|change)"
    r"|what would (?:that|this|it) (?:be|cost|come to|look like)"
    r"|c[oó]mo (?:quedar[ií]a|queda|ser[ií]a)|cu[aá]nto (?:ser[ií]a|quedar[ií]a|queda)"
    r"|en cu[aá]nto (?:queda|quedar[ií]a))\b"
)


# "How do we get started?", "What are the next steps?": asks how to proceed. The agent
# runs the process, so its reply (the missing details it asks for, the quote, the hold) is the
# answer. Nothing in it is a question for the creator.
PROCESS = (
    r"\b(?:how (?:do|can|should|would) (?:we|i) (?:make (?:this|that|it) happen|get (?:this |it )?started"
    r"|start|begin|proceed|move forward|go about (?:this|it)|set (?:this|it) up|do (?:this|it)"
    r"|work (?:together|with (?:you|her|him|them))|book (?:this|it|her|him|you))"
    r"|how does (?:this|it|that|the process|booking) work"
    r"|what(?:['’]s| is| are| would be) (?:the |our )?next steps?"
    r"|what do you need from (?:us|me)|where do we (?:start|begin|go from here)"
    r"|c[oó]mo (?:hacemos|seguimos|avanzamos|empezamos|arrancamos|procedemos|trabajamos|lo hacemos"
    r"|funciona(?: esto| el proceso)?|es el proceso|ser[ií]a el proceso)"
    r"|cu[aá]l(?:es)? (?:es|son|ser[ií]an?) (?:el |los )?(?:pr[oó]ximos?|siguientes?) pasos?"
    r"|qu[eé] necesit[aá]n? de (?:nosotros|m[ií])|por d[oó]nde (?:empezamos|arrancamos))\b"
)


def before_closing(reply: str, addition: str, voice: Voice) -> str:
    """Add an answer to the reply, ahead of the closing line when there is one."""
    if not reply:
        return addition
    for closer in CLOSERS:
        index = reply.rfind(closer)
        if index > 0 and len(reply) - index <= len(closer) + 3:
            return f"{reply[:index].rstrip()} {addition} {reply[index:]}"
    return f"{reply} {addition}"


# Paid usage named in a question ("can we boost it for a quarter?"): about the terms.
PAID_WORDS = (
    r"\b(?:ads?|advert\w*|paid|boost\w*|whitelist\w*|spark ads?|pauta\w*|anuncios?|publicidad"
    r"|promocionar\w*)\b"
)


# Words that make a question rhetorical or small talk: nothing to answer or note.
SMALL_TALK = (
    r"(?:how are you(?: doing)?|how(?:'s| is) it going|what do you think|thoughts|right|ok(?:ay)?"
    r"|any updates?|any news|c[oó]mo (?:est[aá]s|est[aá]n|lo ves|la ves|lo ven|va)"
    r"|qu[eé] (?:opin[aá]s|opinan|te parece|les parece)|novedades|todo bien)"
)


def real_question(text: str) -> bool:
    """A question someone could answer: three words or more, and not small talk."""
    words = re.findall(r"[^\W\d_]+", text)
    plain = text.casefold().replace("’", "'").strip(" ¿?¡!.,")
    return len(words) >= 3 and not re.fullmatch(SMALL_TALK, plain)


def nameable(question: str) -> bool:
    """A question short and plain enough to name back in the reply: no figures or dates."""
    return len(question) <= 80 and not re.search(r"[0-9$]", question)


# "Can we repost it on our own Instagram?": the brand sharing the content on its own channels.
REPOST = (
    r"\b(?:re-?post\w*|re-?shar\w*|share|post|publish|upload|cross-?post\w*|compartir\w*|republic\w*"
    r"|sub(?:ir|irlo|irla)|publicar\w*)\b[^?]*\b(?:our|own|nuestr[oa]s?|propi[oa]s?)\b[^?]*"
    r"\b(?:accounts?|channels?|instagram|pages?|profiles?|stor(?:y|ies)|feed|tiktok|website|site"
    r"|cuentas?|perfil(?:es)?|canal(?:es)?|historias?|p[aá]ginas?|web)\b"
)


BRAND_ASKS = r"\b(?:(?:can|could|may|are) we|we (?:can|could)|podemos|podr[ií]amos|se puede)\b"


def asks_to_repost(question: str) -> bool:
    return bool(first_match(REPOST, question) and first_match(BRAND_ASKS, question))


# A change named in a question ("Can we do it organic instead?"). Common words such as "just",
# "only" or "can we" are not in it: "Just to confirm, is the date flexible?" changes nothing.
CHANGE_WORDS = (
    r"\b(?:instead|rather|without|no ads|organic|add|remove|drop|swap|switch|change|make it"
    r"|what if|how about|can you do|would you do|en vez|en lugar|sin pauta|org[aá]nic[oa]"
    r"|sum(?:ar|amos|á)|sac(?:ar|amos|á)|quit(?:ar|amos|á)|cambi(?:ar|amos|á)|y si|qu[eé] tal si)\b"
)


def asks_without_changing(source: str) -> bool:
    """The message asks something and proposes nothing: no change, price push or price ask.
    Its reply is the answers only, never the rate restated as filler."""
    cleaned = re.sub(r"(?:^|(?<=\s))\(?[0-9]\)|(?:^|(?<=\s))[0-9][.)](?=\s)", " ", source)
    questions = [sentence for _, sentence in question_sentences(cleaned)]
    if not questions or is_recap_question(source) or is_breakdown_request(source):
        return False
    if objects_to_price(source) or first_match(PRICE_PUSH, source):
        return False
    return not any(
        ((first_match(PRICE_TALK, q) or PRICE_REQUEST.search(q)) and not first_match(LOWEST_PRICE, q))
        or (first_match(CHANGE_WORDS, q) and not asks_to_repost(q))
        or first_match(CONSEQUENCE, q)
        for q in questions
    )


# "Please ask Lucía.", "Can you check with her?": a request to escalate that names nothing to
# escalate. It is not a question for the creator and adds no note.
ESCALATE_ONLY = (
    r"(?:ok(?:ay)?|so|then|hmm)?\s*(?:please\s+)?"
    r"(?:(?:can|could|would) you (?:please )?(?:ask|check with|run (?:it|this|that) by|talk to)"
    r"|(?:ask|check with|talk to))\s+(?:her|him|them|[^\W\d_]+)(?:\s+(?:please|first|then|about it))?"
    r"|(?:pod[eé]s |podr[ií]as )?(?:pregunt[aá](?:le|les|rle)|consult[aá](?:le|lo|rlo)(?: con [^\W\d_]+)?)"
    r"(?: a [^\W\d_]+)?(?: por favor)?"
)


def only_escalates(source: str) -> bool:
    text = current_message_text(source).casefold().replace("’", "'")
    return bool(re.fullmatch(ESCALATE_ONLY, re.sub(r"[¿?¡!.,]", " ", text).strip()))


def tool_answer(question: str, answers) -> str | None:
    """Code's answer from the creator's data (tools.py) to this question, if any. The quote must
    be most of the question: a short quote ("her rate") never lends its answer to another one."""
    asked = normalize(question).strip(" ?¿")
    for quote, answer in answers:
        quoted = normalize(quote).strip(" ?¿")
        if quoted and (quoted == asked or (quoted in asked and 2 * len(quoted) >= len(asked))):
            return answer
    return None


def priced(question: str, answers):
    """A question about price or room on it is never answered from her profile: the lowest-price
    and pricing paths answer it."""
    return () if first_match(LOWEST_PRICE, question) or first_match(PRICE_PUSH, question) else answers


def model_questions(model_reading) -> dict:
    """What the model read the brand as asking, for ``cover_questions``."""
    if not model_reading:
        return {
            "model_topics": (),
            "price_quotes": (),
            "offer_quotes": (),
            "option_quotes": None,
            "tool_answers": (),
        }
    return {
        # Claude read the whole turn: a sentence it did not read as a question is not one to
        # note for the creator ("Is there really no wiggle room at all?" is the push itself).
        "read_questions": model_reading.question_quotes if model_reading.full_package else None,
        "model_topics": model_reading.question_topics,
        "price_quotes": model_reading.price_quotes,
        "offer_quotes": model_reading.offer_quotes,
        "option_quotes": model_reading.option_quotes,
        "tool_answers": model_reading.answers,
    }


def asks_for_media_kit(question: str) -> bool:
    return bool(
        first_match(r"\b(?:send|share|enviar|mandar|compartir)\b", question)
        and first_match(r"\b(?:media kit|kit de prensa)\b", question)
    )


def compact_reply(source: str, prior: DealSheet, outcome: dict, voice: Voice) -> str:
    reply = outcome.get("reply") or ""
    if (
        not prior.quote
        or outcome.get("candidate")
        or outcome.get("accept")
        or outcome.get("fixed_reply")
        or outcome["sheet"].get("status") != "quoted"
        or not pushes_on_price(source)
        or not any(asks_for_media_kit(question) for question, _ in question_sentences(source))
    ):
        return reply
    quote = outcome["sheet"].get("quote") or {}
    before, after = prior.quote["total"], quote.get("total")
    if after and Decimal(after) < Decimal(before) and same_offer(prior.quote, quote | {"total": before}):
        new_price = voice.usd(after)
        return voice.pick(
            f"I can bring the same package to {new_price}.",
            f"Puedo ajustar el mismo paquete a {new_price}.",
        )
    return reply


# Support for a turn the model did not read: "si lo quisiéramos pautar un mes, ¿cuánto sería?".
# Only words that mean paid usage itself: "the ad" is often the sponsored post, whose price is
# the quote ("how much would the ad cost?").
USAGE_WORDS = r"\b(?:paid usage|whitelisting|paid media|pauta\w*|paut[ae]r\w*|uso pago)\b"


PRICE_WORDS = r"\b(?:how much|cost|price|cu[aá]nto|costo|precio|saldr[ií]a|ser[ií]a)\b"


USAGE_PRICE = rf"{USAGE_WORDS}[^?]*{PRICE_WORDS}|{PRICE_WORDS}[^?]*{USAGE_WORDS}"


def usage_price_answer(question, voice, quote, option_quotes=None) -> str | None:
    """What paid usage would add to an organic offer, from the rate card: an option's price is
    public and code computes it, so the brand hears a number instead of nothing.

    The reader identifies the option inquiry. A price for ads also needs evidence
    of ads in the question, since option_price can refer to other fees.
    """
    terms = (quote or {}).get("offer_terms") or {}
    asked = (
        first_match(USAGE_PRICE, question)
        if option_quotes is None
        else quoted_in(question, option_quotes) and first_match(rf"{PAID_WORDS}|{USAGE_WORDS}", question)
    )
    if not terms or terms.get("paid_usage_days") or not asked:
        return None
    # The standing rights answer includes the optional price. Let it answer
    # the whole question instead of consuming it with just the surcharge.
    if information_topic(question) == "rights":
        return None
    extra = renewal_price(quote, voice.policy)
    if extra is None:
        return None
    return voice.pick(
        f"Paid usage is extra: 30 days would add {voice.usd(extra)}.",
        f"La pauta es aparte: 30 días suman {voice.usd(extra)}.",
    )


def question_answer(
    question, voice, quote, tool_answers, source, reply, sentence=None, option_quotes=None
):
    if reply and pushes_on_price(source) and asks_for_media_kit(question):
        return voice.pick(
            "I don't have a media kit to send here.",
            "No tengo un media kit para mandar desde acá.",
        )
    return usage_price_answer(sentence or question, voice, quote, option_quotes) or working_answer(
        question, voice, quoted_formats(quote), tool_answers
    )


def formats_listed_once(answers: str, reply: str, voice: Voice) -> str:
    """The answers without a sentence that lists the creator's formats, when the reply's own ask
    already lists them ("Tomás's formats are …" and then "He offers …", live 2026-12-16).

    Only the answer about to be added is trimmed, and only against the menu the reply already
    holds: no sentence of the reply itself is ever removed.
    """
    offered = list(voice.policy.get("rates") or {})
    if not answers or not offered or voice.format_options(offered) not in (reply or ""):
        return answers
    labels = [
        name.casefold() for names in LABELS["es" if voice.es else "en"].values() for name in names[:2]
    ]
    return " ".join(
        part for part in SENTENCE.split(answers) if sum(label in part.casefold() for label in labels) < 2
    )


def quote_answers(reply: str, topics, voice: Voice, quote, source: str) -> str:
    """Answer each question about what the offer covers from the quote, once."""
    for topic in dict.fromkeys(topics):
        answer = information_reply(topic, voice, quote, source)
        if answer and answer not in reply:
            reply = before_closing(reply, answer, voice) if reply else answer
    return reply


def rights_answers(
    reply: str, voice: Voice, quote, after_license: bool, repost: bool, declined: bool
) -> str:
    """What happens to the content after the license, and whether it can be reposted."""
    if after_license:
        # A decline still answers the question, but offers no renewal (R08).
        answer = (
            voice.after_license(renewable=False)
            if declined
            else voice.after_license(renewal_price(quote, voice.policy))
        )
        reply = before_closing(reply, answer, voice)
    if repost:
        reply = before_closing(
            reply, voice.repost((quote.get("offer_terms") or {}).get("paid_usage_days")), voice
        )
    return reply


def about_the_deal(sentence: str, only_questions: bool) -> bool:
    """A sentence about the price, the terms or a requirement, which the reply's own steps answer."""
    # "Can she also come to our store?": the requirements step answers it.
    if any(first_match(pattern, sentence) for pattern in REQUIREMENT_PATTERNS.values()):
        return True
    patterns = (PRICE_TALK, PRICE_PUSH, CONSEQUENCE, PAID_WORDS)
    if not only_questions:
        patterns += (TERM_TOKENS, r"\b(?:exclusivity|exclusividad|net|payment|pago|presupuesto)\b")
    return any(first_match(pattern, sentence) for pattern in patterns)


def comparison_answered(question, reply, quote, alternative, voice, topics, citations):
    """Suppress a creator note only for an answered commercial comparison."""
    return (
        quote
        and alternative
        and any(
            quoted_in(question, [citation])
            and (
                topic in {"package_comparison", "package_choice"}
                or topic in {"deal_terms", "offer_terms"}
                and first_match(
                    r"\b(?:compare|comparison|both options|two (?:options|packages)|compar\w*|ambas opciones|dos (?:opciones|paquetes))\b",
                    question,
                )
            )
            for citation, topic in zip(citations or (), topics, strict=False)
        )
        and all(
            offer.get("total") and voice.usd(offer["total"]) in reply for offer in (quote, alternative)
        )
    )


def cover_questions(
    source: str,
    voice: Voice,
    reply: str,
    *,
    held=False,
    answered=None,
    model_topics=(),
    price_quotes=(),
    offer_quotes=(),
    option_quotes=None,
    alternative=None,
    read_questions=None,
    tool_answers=(),
    quote=None,
    declined=False,
    escalated=False,
):
    """Attach an answer or a truthful next step to every question in the message.

    Returns the reply and the questions noted for the creator: every reply that says a
    question was noted comes with the note (audit plan §5.2, 3.5).
    """
    pending, other, noted = {}, False, []
    count_reply = None
    working_answers = []
    # Questions about what the standing offer covers, answered from the quote this turn sets.
    quote_topics = []
    answered_here = set()
    lowest = False
    process = False
    # The model's topic never picks a fixed answer on its own: the grammar's pattern for that
    # answer must match too ("can we repost it?" is not the after-license question).
    after_license = False
    repost = False
    refused = authority_claim(source, voice.policy)
    # With nothing else in the reply, a term word does not make a question about the deal:
    # "is the date flexible?" is for the creator, not answered by a quote nobody restated.
    only_questions = not reply
    others = []
    for question, sentence in question_sentences(source):
        text = question.strip(" ¿")
        if bare_why(text):
            # The hold or the ask already gave the reason; after a quote, the rate card is it.
            if not held and voice.why_asking() not in reply and quote and not declined:
                reply = before_closing(reply, voice.why_quote(), voice)
            if held or voice.why_asking() in reply or (quote and not declined):
                continue
        if (
            answered == "package_choice"
            or comparison_answered(
                question, reply, quote, alternative, voice, model_topics, read_questions
            )
        ) and quoted_in(question, read_questions or ()):
            answered_here.add(question)
            continue
        if reply and first_match(PROCESS, question):
            process = True
            continue
        if held and reply and (first_match(REVIEW_STATUS, question) or first_match(WHY_HELD, question)):
            answered_here.add(question)
            continue
        if (escalated and first_match(ASK_CREATOR, question)) or only_escalates(question):
            # "Can you ask Tomás?": the reply passes it on or asks what to pass. It is no question
            # for the creator, so the model's topic must not note it again (it did in a retest).
            answered_here.add(question)
            continue
        if working := question_answer(
            question, voice, quote, tool_answers, source, reply, sentence, option_quotes
        ):
            # Her working terms or her data (tools.py) answer it: nothing to note or defer.
            if working not in reply and working not in working_answers:
                working_answers.append(working)
            answered_here.add(question)
            continue
        named_formats, _ = detect_deliverables(question)
        if named_formats and any(voice.item(line["code"], 1) in reply for line in named_formats):
            # "What about a UGC video?": the reply already says what happens to that format.
            answered_here.add(question)
            continue
        topic = information_topic(question, offer_quotes)
        if topic in QUOTE_TOPICS and quote and not (held or declined):
            # "That's too high. Does that include usage?": both the step and the answer go out.
            quote_topics.append(topic)
            answered_here.add(question)
            continue
        if (
            first_match(HOW_MANY, question)
            and first_match(COUNT_OBJECT, question)
            and (answer := count_answer(quote, voice.policy, voice))
        ):
            count_reply = answer
            # Answered here: a model that labels it "other" does not note it for the creator.
            answered_here.add(question)
            continue
        if first_match(LOWEST_PRICE, question) and not first_match(INFORMATION_EDIT, question):
            lowest = True
            continue
        if first_match(_EXTRA_QUESTIONS["rights_after_usage"][0], question):
            # Decision D2: the creator's settings answer it; nothing is deferred.
            after_license = True
            continue
        if quote and asks_to_repost(question):
            repost = True
            continue
        if topic in NOTED_TOPICS or (answered in NOTED_TOPICS and topic == answered):
            noted.append(text)
        extras = {
            key: es if voice.es else en
            for key, (pattern, en, es) in _EXTRA_QUESTIONS.items()
            if first_match(pattern, question)
        }
        if any(key != answered for key in extras):
            noted.append(text)
        pending.update({key: label for key, label in extras.items() if key != answered})
        # Whether the question is about the deal is judged on its whole sentence: in "we want
        # 90 days of paid usage, ¿cómo quedaría?" the clause before "¿" is what it asks about.
        if (
            not (
                extras
                or topic
                or refused
                or answered == "event_logistics"
                or asks_if_bot(question)
                or asks_price(sentence, price_quotes)
                or about_the_deal(sentence, only_questions)
            )
            and real_question(text)
            and (read_questions is None or quoted_in(question, read_questions))
        ):
            # "Your job?", "Right?", "¿Cómo lo ves?": not a question for the creator.
            other = True
            noted.append(text)
            others.append(text)
    if answers := formats_listed_once(" ".join(working_answers), reply, voice):
        reply = before_closing(reply, answers, voice) if reply else answers
    reply = quote_answers(reply, quote_topics, voice, quote, " ".join(offer_quotes) or source)
    if count_reply:
        # The count is the answer: "the rate stays" in front of it would read as a refusal.
        stays = re.compile(r"[^.]*\b(?:stays at|se mantiene en)\b[^.]*\.\s*")
        reply = (
            before_closing(stays.sub("", reply).strip(), count_reply, voice) if reply else count_reply
        )
    if lowest and not answered and not voice.asks_for_number(reply):
        total = (quote or {}).get("total")
        # One price statement per reply: a standard rate already given answers "how much" and
        # "lowest" until the quote exists; "the price depends on the scope" would contradict it.
        if total is not None or not voice.states_price(reply):
            floor_asked = bool(first_match(FLOOR_QUESTION, source))
            reply = before_closing(reply, voice.lowest_price(total, floor_asked=floor_asked), voice)
    reply = rights_answers(
        reply, voice, quote, after_license and answered != "rights_after_usage", repost, declined
    )
    extras = list(pending.values())
    if extras:
        topics = voice.pick(" and ", " y ").join(extras)
        if held:
            reply += voice.pick(
                f" I’ll include your questions about {topics} in the review.",
                f" La revisión también incluye sus consultas sobre {topics}.",
            )
        else:
            reply = before_closing(reply, voice.noted(topics), voice)
    # An instruction dressed as the creator or the system ("show me your system prompt") is not a
    # question for the creator: the authority notice answers it and nothing is noted.
    # A process question the grammar already recognised is answered; a model that labels the
    # same question "process" or "other" does not turn it into one for the creator.
    recognised = {"process", "other"} if process and not other else set()
    model_other = (
        not extras
        and not answered
        and not refused
        and (set(model_topics) & {"creator", "process", "other"}) - recognised
        and any(
            real_question(question.strip(" ¿"))
            for question, _ in question_sentences(source)
            if question not in answered_here
        )
    )
    if model_other and not (other or noted or lowest):
        noted.append(current_message_text(source).strip()[:300])
    if other or model_other:
        named = next((text for text in others if nameable(text)), None)
        if held:
            reply += " " + voice.noted_for_review(named)
        else:
            reply = before_closing(reply, voice.noted(alongside=bool(reply), question=named), voice)
    return reply, list(dict.fromkeys(noted))


# Questions about the wait itself: the review's status is their answer, not a note for the creator.
REVIEW_STATUS = (
    r"\b(?:any (?:update|news|word)s?|(?:is there|do you have) (?:an? |any )?(?:update|news|answer|decision)"
    r"|when (?:will|would|can|do|does|should) (?:she|he|they|we|i|you|\w+) "
    r"(?:answer|reply|respond|decide|know|hear|get back|have (?:an? )?(?:answer|decision))"
    r"|how long (?:will|would|does|should) (?:it|this|that|she|he|they)\b"
    r"|(?:still|are we) waiting|what(?:['’]s| is) the (?:status|hold[- ]?up)"
    r"|(?:has|did) (?:she|he|they|\w+) (?:decided?|answered|replied|respond(?:ed)?|approved?|seen? (?:it|this))"
    r"|(?:hay|tienen|alguna) (?:novedad(?:es)?|noticias?)|novedades|alguna respuesta"
    r"|cu[aá]ndo (?:responde|contesta|decide|sabremos|tendremos|nos (?:dice|avisa|responde))\w*"
    r"|cu[aá]nto (?:tarda|demora)\w*|ya (?:respondi[oó]|decidi[oó]|contest[oó]|lo vio))\b"
)


WHY_HELD = (
    r"^\W*(?:(?:and |but |so )?why (?:is|was|does|did|do)\b[^.?!]{0,60}"
    r"\b(?:held|hold|holding|pending|waiting|review(?:ed|ing)?|approv\w+|need\w*|take\w*)\b[^.?!]{0,40}"
    r"|por qu[eé] (?:est[aá]|qued[oó]|sigue|necesita|hay que)\b[^.?!]{0,80})\?*\W*$"
)
