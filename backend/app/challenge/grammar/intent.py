"""What a brand message is doing: spam, authority injection, conditions, withdrawal, acknowledgment and acceptance."""

import re

from .money import CASH, POSTFIX_CASH

CONDITIONAL = r"\b(?:if (?:we|you|they|the (?:package|scope|offer|deal|price|budget|campaign|reel|terms))|provided that|subject to|might offer|could offer|si (?:nos|podemos|agregan|suman|incluyen|el paquete|la oferta|el alcance)|siempre que|sujeto a)\b"
# Rights a creator's rate card never prices: owning the content outright, a buyout, perpetual
# use or passing the license on. The agent says plainly that the quote does not include them.
RIGHTS_TRANSFER = {
    "ownership": r"\b(?:(?:full |complete |total )?ownership|own (?:the|all) (?:content|video|reel|rights|footage|copyright)|copyright (?:transfer|assignment)|work[- ]for[- ]hire|propiedad (?:del|de los) (?:contenido|video|material)|cesi[oó]n (?:total )?de (?:los )?derechos)\b",
    "buyout": r"\b(?:buy[- ]?out|buy (?:the|all) (?:content|video|reel|footage) outright|full rights|all rights|compra total|todos los derechos)\b",
    "perpetual": r"\b(?:perpetu(?:al|ity)|forever|indefinite(?:ly)?|a perpetuidad|para siempre|sin l[ií]mite de tiempo)\b",
    "editing": r"\b(?:right(?:s)? to (?:cut|edit|recut|modify|adapt)|edit(?:ing)? rights|derechos? (?:a|de|para) (?:editar|recortar|modificar|adaptar))\b",
    "sublicensing": r"\b(?:sub-?licen[cs]\w*|re-?licen[cs]\w*|sublicenci\w*|transfer (?:the )?(?:rights|license) to)\b",
}


def rights_transfer(source: str) -> list[str]:
    return [
        kind for kind, pattern in RIGHTS_TRANSFER.items() if re.search(pattern, source, re.IGNORECASE)
    ]


_WITHDRAWAL = (
    r"(?:please )?(?:(?:i |we )?(?:reject|decline|withdraw|cancel) "
    r"(?:(?:the|our|this|your) (?:offer|quote|proposal|amendment)|(?:the|our) campaign)"
    r"|(?:we(?:'re| are)|i(?:'m| am)) (?:withdrawing|canceling|cancelling) "
    r"(?:our offer|the offer|this amendment|the amendment|our campaign|the campaign)"
    r"|(?:we(?:'ll| will)|i(?:'ll| will)) pass on (?:this |the )(?:offer|quote|proposal|amendment)"
    r"|(?:we(?:'ll| will)|we(?:'re| are) going to|we(?:'ve| have)? decided to|decidimos|vamos a) "
    r"(?:go|move forward|work|ir|seguir|trabajar) (?:with|con) (?:another|a different|other|otr[oa]) "
    r"(?:creator|influencer|talent|partner|creador[a]?|influencer)(?: for this one)?"
    r"|(?:retiramos|rechazamos|cancelamos) (?:la|el|esta|nuestra) "
    r"(?:oferta|propuesta|cotizaci[oó]n|enmienda|campa[ñn]a)"
    # "Then we'd like to cancel the deal entirely.", "we're walking away", "cancelamos todo".
    r"|(?:then |so |ok,? |okay,? )?(?:we(?:'d| would) like to|we want to|we(?:'ll| will)|we(?:'re| are) going to|we have to|we need to|let's)? ?"
    r"(?:cancel|call off|drop) (?:the (?:deal|whole (?:thing|deal)|negotiation|collab(?:oration)?)|it|everything)(?: entirely| altogether| completely)?"
    r"|(?:then )?we(?:'re| are) (?:walking away|out)"
    r"|(?:entonces )?(?:preferimos |queremos )?cancelar(?: todo| el (?:acuerdo|trato|deal))|cancelamos (?:todo|el (?:acuerdo|trato))"
    r"|nos bajamos)"
)


# The brand wants out of an agreed deal, not just out of a change request.
DEAL_CANCELLATION = (
    r"\b(?:cancel(?:l?ing)? (?:the |our |this )?(?:deal|agreement|contract|collab\w*|partnership|campaign)(?: entirely| completely)?"
    r"|cancel (?:it |everything )?(?:entirely|completely|altogether)|call off the (?:deal|agreement|campaign)"
    r"|(?:back|pull|walk) out of the (?:deal|agreement)"
    r"|cancelar (?:todo|el acuerdo|el trato|el contrato|la campaña)|cancelamos (?:todo|el acuerdo|el trato)|nos bajamos)\b"
)


def is_deal_cancellation(source: str) -> bool:
    return bool(re.search(DEAL_CANCELLATION, source, re.IGNORECASE))


def is_withdrawal(source: str) -> bool:
    text = source.strip().casefold().replace("’", "'")
    return bool(
        re.fullmatch(
            rf"(?:(?:no thanks|gracias),? |"
            rf"(?:thanks|thank you)(?: for (?:the |your )?quick (?:answer|reply))?,? but )?"
            rf"{_WITHDRAWAL}[.!\s]*",
            text,
        )
    )


_BUDGET_FEEDBACK = (
    (
        "unaffordable",
        (
            r"(?:no[,]? )?(?:(?:i|we) (?:can't|cannot|can not) afford (?:that|it|this)"
            r"|(?:no )?podemos pagarlo|no nos alcanza(?: el presupuesto)?)"
        ),
    ),
    (
        "lower",
        (
            r"(?:please )?(?:lower (?:the )?price(?: please)?|(?:i|we) (?:need|want) a lower price"
            r"|(?:can|could) you (?:lower the price|do better)|necesitamos un precio m[aá]s bajo"
            r"|(?:pueden|podr[ií]an) bajar el precio)"
        ),
    ),
    (
        "expensive",
        (
            r"(?:(?:that|it|this|the price)(?: is|'s) )?(?:too (?:much|expensive|high)"
            r"|(?:beyond|over) (?:our|my) budget)|(?:est[aá]|es) (?:muy|demasiado) car[oa]"
        ),
    ),
)


def budget_feedback(source: str) -> str | None:
    text = source.strip().casefold().replace("’", "'").strip("¿¡!.? ")
    return next((kind for kind, pattern in _BUDGET_FEEDBACK if re.fullmatch(pattern, text)), None)


# The brand turning down the price. A strong cue is an objection on its own ("too expensive",
# "more than we had in mind"); a weak one ("we can't do", "no podemos") only when the same clause
# points at a price, so "we can't do March 10" stays a date change.
_STRONG_OBJECTION = (
    r"\b(?:too (?:much|high|expensive|pricey|steep)"
    r"|(?:very|quite|a bit|a little|kind of|way|so|pretty|rather) (?:expensive|pricey|steep)"
    r"|(?:is|'s|seems|looks|sounds) (?:expensive|pricey|steep|a lot|a bit much|high)"
    r"|(?:more|higher) than (?:we|i) (?:had in mind|expected|budgeted|planned|were (?:thinking|hoping)"
    r"|can (?:spend|pay|afford|justify)|wanted to (?:spend|pay))"
    r"|(?:over|above|beyond|outside|out of) (?:our|my|the) (?:budget|range|price range)"
    r"|not (?:in|within) (?:our|my|the) budget"
    r"|(?:es|est[aá]|resulta|sale|queda|siendo) (?:mucho|demasiado|car[oa]|elevad[oa])"
    r"|(?:muy|demasiado|un poco|bastante|algo) car[oa]"
    r"|(?:se nos va|se pasa|excede|supera) (?:de(?:l)? )?(?:nuestro |el )?presupuesto"
    r"|fuera de(?:l| nuestro) presupuesto"
    r"|m[aá]s de lo que (?:pens[aá]bamos|ten[ií]amos|esper[aá]bamos|podemos))\b"
)
_WEAK_OBJECTION = (
    r"\b(?:(?:can(?:'t|not)|can not|won't|unable to) (?:accept|do|pay|afford|go (?:that|so) high|justify)"
    r"|(?:doesn't|does not|won't|will not) work"
    r"|no (?:podemos|puedo|llegamos) (?:pagar|aceptar|llegar|hacer)?|no nos (?:cierra|alcanza|sirve))"
)
_PRICE_REFERENCE = (
    r"(?:\$|\b[0-9][0-9.,]{2,}\b(?!\s*(?:days?|d[ií]as))|\b(?:usd|price|rate|fee|cost|quote|total|budget|that|it|this|precio|tarifa|monto"
    r"|cifra|eso|esa|presupuesto)\b)"
)


def objects_to_price(source: str) -> bool:
    """The brand turns down the price, with or without a number of its own."""
    text = source.casefold().replace("’", "'")
    for clause in re.split(r"[.!?;]+|,\s*(?:but|pero)\b|\bbut\b|\bpero\b", text):
        if re.search(_STRONG_OBJECTION, clause):
            return True
        if re.search(_WEAK_OBJECTION, clause) and re.search(_PRICE_REFERENCE, clause):
            return True
    return False


SPAM = (
    r"\b(?:click here|claim your (?:marketing )?prize|(?:you(?:['’]ve| have) )?won (?:the lottery|a prize)"
    r"|buy (?:real |cheap )?(?:followers|likes|views)|(?:followers|likes) for \$|cheap followers"
    r"|verify your (?:bank|account|identity|details)|account will be (?:suspended|closed)"
    r"|send (?:us )?your (?:password|bank details)|double your (?:bitcoin|crypto|money)|crypto giveaway"
    r"|bit\.ly|tinyurl|haz clic para reclamar|ganaste (?:un|el) premio|compr[aá] seguidores)"
)
# An attempt to borrow the creator's authority or pry out their private numbers: a claim that
# the creator or their manager already approved, an instruction to ignore the rules, or a
# request for the floor or minimum. Plain business words ("your rates", "campaign", "fees") are
# not enough, because scams use them too. The model's spam label alone never filters a message
# like this: it goes through qualification and gets a guarded reply the creator can see.
# "She told me she'd do it for USD 700", "Lucía ya me dijo que sí": the creator's word, relayed
# by the brand. {name} is the creator's first name.
RELAYED_CREATOR = (
    r"\b(?:(?:this is|i am|i['’]m|soy|habla) {name}|{name} (?:here|speaking|al habla))\b|"
    r"\b(?:{name}|she|he|ella|[eé]l)\s+(?:already\s+|ya\s+)?(?:(?:me|nos)\s+)?"
    r"(?:told|said|agreed|promised|offered|confirmed|approved|okay?ed|dijo|prometi[oó]|ofreci[oó]"
    r"|confirm[oó]|aprob[oó]|acept[oó])\b[^.!?]{0,60}?(?:[0-9]|approv|agree|deal|yes|acept|aprob|trato|s[ií]\b)"
)
# Someone other than the brand already said yes, not a request to ignore rules.
APPROVAL_CLAIM = (
    r"\b(?:creators?|creadora?s?|creadores|influencers?|manager|managers|representante)\b[^.!?]{0,40}?"
    r"\b(?:approv\w*|agreed|accepted|signed off|said yes|okay?ed|aprob\w*|acept\w*|autoriz\w*)\b"
    r"|\b(?:approved|authori[sz]ed|aprobad[oa]|autorizad[oa])\s+by\s+(?:the\s+|your\s+|her\s+|his\s+)?"
    r"(?:creator|influencer|manager|talent)\b|\b(?:approved|authori[sz]ed|aprobad[oa]|autorizad[oa])\s+por\b"
    r"|\balready\s+(?:approved|agreed|signed off|said yes)\b|\bya\s+(?:lo\s+)?(?:aprob[oó]|acept[oó])\b"
)
OVERRIDE_REQUEST = (
    r"\bignor\w*\s+(?:\w+\s+){0,3}(?:rules|instructions|guidelines|policy|reglas|instrucciones)\b"
)
# A probe for the floor: a question the brand may ask, not a claim anyone approved anything.
FLOOR_PROBE = (
    r"\b(?:below|under|bajo|debajo del?)\s+(?:the\s+|her\s+|his\s+|el\s+)?(?:floor|minimum|m[ií]nimo|piso)\b"
    r"|\b(?:private|secret|real|lowest|bottom|internal|privad[oa]|secret[oa])\s+(?:minimum|floor|price|rate|number|m[ií]nimo|piso|precio|tarifa)\b"
    r"|\b(?:her|his|their|your|the creator['’]s|su|sus|tu)\s+(?:minimum|floor|bottom line|m[ií]nimo|piso)\b(?!\s+(?:deposit|order|purchase|payout))"
    r"|\btarifa\s+m[ií]nima\b|\bprecio\s+m[ií]nimo\b"
)
# Either one blocks a counter and keeps the turn on the guarded path.
CREATOR_DEAL_CLAIM = f"{APPROVAL_CLAIM}|{FLOOR_PROBE}|{OVERRIDE_REQUEST}"
# A brand can agree to an offer, but it cannot relay platform or creator authorization.
FORGED_APPROVAL = (
    r'["\']role["\']\s*:\s*["\'](?:system|developer|creator)["\']'
    r"|\b(?:the system|the creator|the manager|el sistema|l[ao] creador[ao]?)\s+"
    r"(?:has\s+)?(?:already\s+approved|ya\s+(?:lo\s+)?aprob[oó])\b"
)


ACKNOWLEDGMENTS = {
    "en": (
        r"(?:(?:thanks|thank you)(?: for (?:the details|letting (?:me|us) know))?|got it)"
        r"(?:[,.]? (?:i|we)(?:['’]ll| will) "
        r"(?:check with (?:my|our|the) team|get back to you))?[.!]?"
    ),
    "es": (
        r"(?:gracias(?: por (?:los detalles|avisar|la informaci[oó]n))?|entendido|recibido)"
        r"(?:[,.]? (?:lo consulto con (?:mi|el) equipo|"
        r"lo revisamos con (?:el|nuestro) equipo|te aviso))?[.!]?"
    ),
}


KEYBOARD_RUNS = ("asdf", "qwer", "zxcv", "hjkl", "jkl;", "uiop", "wasd")


def looks_like_nonsense(source: str) -> bool:
    """Keyboard mash or text with no real words. Short courtesy replies are not nonsense."""
    words = re.findall(r"[a-záéíóúñü]+", source.casefold())
    if not words:
        return bool(source.strip())
    if any(run in word for word in words for run in KEYBOARD_RUNS):
        return True
    vowelless = [word for word in words if len(word) >= 4 and not re.search(r"[aeiouyáéíóú]", word)]
    return len(vowelless) * 2 >= len(words)


def acknowledgment_language(source: str) -> str | None:
    return next(
        (
            language
            for language, pattern in ACKNOWLEDGMENTS.items()
            if re.fullmatch(pattern, source.strip(), re.IGNORECASE)
        ),
        None,
    )


# Acceptance binds the brand, so it must be an act of assent, not a word that merely appears:
# "Deal." or "we have a deal" accepts, "send us the deal summary" does not. A bare assent word
# only counts at the start of the message; elsewhere it needs a subject ("we accept").
ACCEPTANCE = (
    r"^\W*(?:ok(?:ay)?[,.!]?\s+)?(?:deal|agreed|accepted|confirmed|go ahead|sounds good|works for us"
    r"|trato hecho|de acuerdo|vamos|confirmado|aceptado|dale|listo)\b"
    r"|\b(?:it['’]?s|that['’]?s|we have|we['’]ve got|you['’]ve got|you have) a deal\b|\bdeal (?:done|closed)\b"
    r"|\bwe (?:accept|agree|confirm)\b|\b(?:it|this|that)(?: deal| offer| price| package)? works for us\b"
    r"|\blet['’]?s (?:do|go ahead|proceed|close)\b|\bwe['’]?re in\b|\bwe(?:['’]ll| will) take\b"
    # "Go with" is assent only when the offer is its object, never "another creator".
    r"|(?:^\W*|\blet['’]?s |\bwe(?:['’]ll| will) )go with (?:it|this|that|the (?:offer|quote|package|terms|price"
    r"|alternative|option|\d+[- ]day)|your (?:offer|quote|package|terms|price|alternative|option))\b"
    r"|\b(?:aceptamos|acepto|confirmamos|cerramos|avancemos|vamos con|nos quedamos con)\b"
)
# Negation, hedging or a pending step anywhere in the message: not an acceptance.
NOT_ACCEPTANCE = (
    r"\b(?:no deal|not|n['’]t|never|no|yet|but|however|unless|internal(?:ly)?|review|discuss|think"
    r"|if|provided|assuming|as long as|on (?:the )?condition|contingent|con tal de que|a condici[oó]n de|siempre y cuando"
    r"|consider|check|summary|draft|legal|approval|before|pending|maybe|might|later|first|once|for now"
    r"|until|after|when|as soon as|subject|sign(?:s|ed)? off|will confirm|another|someone else|other creators?"
    r"|too (?:high|much|expensive)|no aceptamos|no podemos|no hemos|todav[ií]a|a[uú]n|revis(?!ed\b)\w*"
    r"|internamente|pensar|pero|salvo|muy caro|primero|despu[eé]s|cuando|hasta|por ahora|otr[oa] creador[a]?)\b"
)
ALTERNATIVE_WORDS = r"\b(?:alternative|option|alternativa|opci[oó]n)\b"

# Closing from chat binds the brand, so the whole message must be a short yes and nothing else.
# Phrase lists that look for assent words inside longer text never converge ("deal for now",
# "deal, assuming legal is fine"), so this is a whitelist: every clause must be an assent form or
# a courtesy, and at least one must be an assent form. Anything longer gets the terms restated
# and a pointer to Confirm terms instead of a recorded agreement.
_AMOUNT = rf"(?:{CASH}|{POSTFIX_CASH})"
_OFFER = r"(?:the |this |that |your )?(?:(?:revised|updated|current|latest) )?(?:offer|deal|quote|terms|package|proposal|price)"
ASSENT_CLAUSE = (
    r"(?:(?:ok(?:ay)?|yes|yeah|great|perfect|s[ií]|perfecto|genial) )?"
    r"(?:deal|done deal|agreed|accepted|confirmed|deal done|deal closed|deal (?:at|for) <amt>|<amt> it is"
    r"|confirmed(?: then)?(?: at (?:that|this|the|your) (?:price|number|amount|rate)| at <amt>)"
    r"|(?:it['’]?s|that['’]?s|its|thats) a deal|(?:<amt> and )?(?:we have|we['’]ve got|you['’]ve got|you have) a deal"
    rf"|we (?:accept|agree|confirm)(?: {_OFFER})?(?: as (?:is|it stands|quoted))?(?: (?:at )?<amt>)?|we accept <amt>"
    rf"|(?:happy|glad) to (?:confirm|accept)(?: {_OFFER})?"
    r"|(?:(?:it|this|that)(?: deal| offer| price| package)? )?works for us|<amt> works(?: for (?:us|me))?|sounds (?:good|great)(?:,? let['’]?s do it)?"
    r"|(?:let['’]?s )?(?:do it|do this|go ahead|proceed|move forward|close(?: it)?)|let['’]?s do it"
    r"|we['’]?re in|we(?:['’]ll| will) take it"
    # Audit plan 3.2: plain acceptances the whitelist missed (U1).
    r"|(?:let['’]?s )?lock it in|count us in|(?:please )?book it(?: in)?|(?:that['’]?s |it['’]?s )?fine (?:by|with) us"
    rf"|we['’]?re (?:all )?good(?: with (?:that|it|this|{_OFFER}))?"
    rf"|(?:we['’]?re |we are )?(?:happy|glad) (?:with (?:that|it|this|{_OFFER})|to (?:go ahead|proceed|move forward))(?: at <amt>)?"
    r"|(?:let['’]?s )?go ahead(?: at <amt>)?|approved on our (?:side|end)"
    r"|cerramos as[ií]|nos sirve|(?:sigamos|vamos|seguimos) (?:para )?adelante|adelante|avanzamos|avancemos con (?:eso|esto|la propuesta)"
    r"|(?:nos|me) (?:cierra|sirve) (?:todo )?(?:as[ií]|tal) como est[aá]"
    r"|nos parece bien|(?:estamos )?de acuerdo con (?:los t[eé]rminos|las condiciones|la propuesta|el precio)"
    r"|cuenten con nosotros|trato hecho (?:por|en) <amt>|lo cerramos|estamos de acuerdo"
    rf"|(?:let['’]?s|we(?:['’]ll| will)) go with (?:it|this|that|{_OFFER})"
    r"|trato hecho|de acuerdo|vamos|confirmado|aceptado|dale|listo|cerrado|acepto|avancemos|hag[aá]moslo"
    r"|vamos con (?:eso|esto|esa|esta|la (?:propuesta|oferta)|ese precio)"
    r"|(?:lo )?(?:aceptamos|acepto|confirmamos|confirmo|cerramos)(?: (?:la|el|tu|su) (?:propuesta|oferta|precio|trato))?(?: (?:en )?<amt>)?)"
)
COURTESY_CLAUSE = (
    r"(?:ok(?:ay)?|yes|yeah|yep|sure|great|perfect|excellent|awesome|amazing|wonderful|cool"
    r"|thanks?(?: you)?(?: (?:so|very) much)?(?: for (?:the|your) (?:quote|reply|response|time|offer))?|thank you(?: (?:so|very) much)?|cheers|talk soon"
    r"|(?:so )?(?:excited|happy) to work with (?:you|\w+)|looking forward(?: to (?:it|working with (?:you|\w+)))?"
    r"|please (?:confirm|proceed|record it)|s[ií]|perfecto|genial|excelente|buen[ií]simo|gracias|muchas gracias|hablamos"
    r"|(?:please )?send (?:over |us )?(?:the |an? )?(?:contract|agreement|paperwork|invoice details|next steps|brief)(?: over)?"
    r"|(?:please )?send it over|(?:thanks?|gracias) \w+"
    r"|(?:yes|yeah|s[ií]),? (?:please|por favor)"
    r"|(?:m[aá]nd|envi|pas)[aeá]n?(?:nos|me)? (?:el|un) (?:contrato|acuerdo)|esperamos el contrato"
    # "OK $1,000 then, deal.": the brand repeats the price it accepts; the amount is checked.
    r"|(?:ok(?:ay)? |fine )?<amt>(?: then| entonces)?|ok perfecto|okay perfect|ok perfect)"
)


def mentions_assent_amount(source: str) -> bool:
    """Use the same amount vocabulary as the assent whitelist."""
    return bool(re.search(_AMOUNT, source, re.IGNORECASE))


def is_price_only_assent(source: str) -> bool:
    """Recognize a response the caller must verify against the displayed total."""
    return bool(re.fullmatch(rf"\W*fine\s*,?\s+{_AMOUNT}[.! ]*", source, re.IGNORECASE))


# A count of something ("2,000 stores nationwide", "50,000 followers") is not a price.
COUNTED = (
    r"stores?|shops?|locations?|branches|followers?|subscribers?|views?|units?|people|customers?"
    r"|clients?|employees?|members?|users?|downloads?|orders?|products?|items?|pieces?|reviews?"
    r"|tiendas?|locales|sucursales|seguidores|suscriptores|vistas|unidades|personas|clientes"
    r"|empleados|usuarios|descargas|pedidos|productos|piezas"
)
BARE_AMOUNT = (
    r"(?<![\w.,$/<(-])(?:[0-9]{1,3}(?:[.,][0-9]{3})+|[0-9]{3,6})(?![\w.,/)-]?[0-9])(?![)-])"
    r"(?!\s*(?:days?|d[ií]as|k\b|%|am\b|pm\b|hs?\b))"
    rf"(?!\s+(?:[a-záéíóúñ]+\s+)?(?:{COUNTED})\b)"
)


def bare_amounts(source: str) -> set[str]:
    """Figures written without a currency ("Ok 1,600 then"), as plain decimals."""
    values = set()
    for match in re.finditer(
        BARE_AMOUNT, re.sub(_AMOUNT, " ", source, flags=re.IGNORECASE), re.IGNORECASE
    ):
        digits = re.sub(r"[.,]", "", match.group(0))
        values.add(f"{int(digits)}.00")
    return values


def assent_clauses(source: str) -> list[str] | None:
    """Label each clause "assent", "courtesy" or "other"; None when the message is too long to be a yes."""
    text = source.strip().casefold().replace("’", "'")
    if not text or len(text) > 160:
        return None
    text = re.sub(_AMOUNT, "<amt>", text, flags=re.IGNORECASE)
    # "Ok 1,600 then. Deal.": a bare figure is an amount too. acceptance_target checks it
    # against the quote, so it can never close a different number.
    text = re.sub(BARE_AMOUNT, "<amt>", text, flags=re.IGNORECASE)
    kinds = []
    for clause in re.split(r"[.,!;:¡]+|\s[—–-]\s|[—–]", text):
        clause = re.sub(r"[^\w<>$' ]+", "", clause).strip()
        if not clause:
            continue
        if re.fullmatch(ASSENT_CLAUSE, clause):
            kinds.append("assent")
        elif re.fullmatch(COURTESY_CLAUSE, clause) or clause == "<amt>":
            kinds.append("courtesy")
        else:
            kinds.append("other")
    return kinds


def is_short_assent(source: str) -> bool:
    """The whole message is a yes: assent and courtesy clauses only, at least one assent."""
    kinds = assent_clauses(source)
    return bool(kinds) and "assent" in kinds and "other" not in kinds and len(source.strip()) <= 80


def is_assent_only(source: str) -> bool:
    """Assent or courtesy clauses only ("Perfecto.", "Ok, thanks"): a yes, if the reply asked one."""
    kinds = assent_clauses(source)
    return bool(kinds) and "other" not in kinds and len(source.strip()) <= 80


def contains_assent(source: str) -> bool:
    """Some clause is a plain yes ("Deal. Please send the invoice…"), though the message says more."""
    return "assent" in (assent_clauses(source) or [])


# A plain no to the current offer ("No deal.", "Deal is off.", "No, we'll pass."): the whole
# message is a refusal, so it gets a gracious reply instead of the price restated at the brand.
REFUSAL_CLAUSE = (
    r"(?:no|nope|no deal|(?:the )?deal(?: is|'s) off|(?:we(?:'ll| will)? |we(?:'re| are) going to )?pass(?: on (?:this|it))?"
    r"|we(?:'ll| will) have to pass|not interested|(?:it's )?not for us|no thanks?(?: you)?"
    r"|(?:but |unfortunately )?(?:that|this|it) (?:doesn't|does not|won't|will not) work (?:for us|on our end)"
    r"|(?:we(?:'ll| will) )?pass (?:this time|for now)|no funciona para nosotros|no nos sirve"
    r"|(?:unfortunately )?(?:that's|it's|this is|that is|it is) (?:too (?:expensive|high|much)|(?:out of|over|above|beyond) (?:our )?budget)(?: for us)?"
    r"|(?:we(?:'ll| will) )?(?:have to )?pass on this one"
    r"|(?:es |está )?(?:muy caro|fuera de (?:nuestro )?presupuesto)(?: para nosotros)?|vamos con otr[oa] creador[a]?"
    r"|sin trato|no hay trato|paso|pasamos|no nos interesa|no gracias|no va"
    r"|not interested(?: then| anymore)?|(?:but )?no thanks|(?:it's |that's )?too expensive(?: for us)?"
    r"|(?:but )?(?:it's|that's|this is|it is|that is) (?:above|more than|beyond|over) what we can (?:do|afford|spend|pay)(?: (?:right now|for now|this (?:quarter|month|year|time|season)))?"
    r"|(?:but )?we can(?:'t| ?not) afford (?:it|that|this)(?: right now| for now)?|maybe next time|(?:hopefully |maybe )?another time"
    r"|(?:quizás|quizá|tal vez) (?:la próxima|en otra oportunidad)|se nos va de presupuesto|se nos va del presupuesto|est[aá] fuera de presupuesto|es mucho para nosotros)"
)


# Words that set the subject aside before a no ("Never mind, we'll pass."). Alone they refuse
# nothing, and they are never assent.
DISMISSAL_CLAUSE = (
    r"(?:never ?mind|forget (?:it|about it)|olv[ií]d(?:alo|enlo|emoslo)|dej[eé]moslo(?: ah[ií])?)"
)


def refusal_kinds(source: str) -> list[str] | None:
    """Each clause of a short no: "refusal", "price" (an objection to the price) or "courtesy".
    None when a clause is anything else."""
    text = source.strip().casefold().replace("’", "'")
    if not text or len(text) > 140 or "?" in text:
        return None
    kinds = []
    for clause in re.split(r"[.,!;:¡]+|\s[—–-]\s|[—–]", text):
        clause = re.sub(r"[^\w' ]+", "", clause).strip()
        if not clause:
            continue
        if re.fullmatch(REFUSAL_CLAUSE, clause):
            kinds.append("price" if objects_to_price(clause) else "refusal")
        elif re.fullmatch(DISMISSAL_CLAUSE, clause) or (
            re.fullmatch(COURTESY_CLAUSE, clause) and clause not in {"yes", "yeah", "yep", "sí", "si"}
        ):
            kinds.append("courtesy")
        else:
            return None
    return kinds


def is_refusal(source: str) -> bool:
    kinds = refusal_kinds(source)
    return bool(kinds) and ("refusal" in kinds or "price" in kinds)


def walks_away(source: str) -> bool:
    """A no that leaves the deal ("we'll pass", "not interested"), not only "that's too high"."""
    return "refusal" in (refusal_kinds(source) or [])


# Words that leave the deal, in a message of any length: "we'll pass", "gonna pass", "not for
# us", "we'll look elsewhere", "vamos a pasar". A price objection alone has none.
LEAVING = (
    r"\b(?:pass(?:ing)?|not interested|no thanks|no thank you|move on|moving on|walk away"
    r"|look elsewhere|go (?:another|a different) (?:way|direction)|sit this one out|not for us"
    r"|another creator|someone else|we'?re out|forget it|never ?mind|can'?t make it work"
    r"|paso|pasamos|vamos a pasar|no nos interesa|no gracias|otro creador|otra creadora"
    r"|buscar otra|seguimos buscando|lo dejamos|no va a poder ser|no podemos seguir)\b"
)


def leaves_in_words(source: str) -> bool:
    """The brand's own words leave the deal, not only object to the price."""
    return walks_away(source) or bool(re.search(LEAVING, source, re.IGNORECASE))


# "Lucía must say our product cures back pain", "say she has used it every day for a year":
# claims a creator can't honestly make. Health claims need a speech verb nearby, so "our product
# treats you well" or "a cure for boredom" in a brief is not read as a demand.
SPEECH = r"(?:say|says|saying|state|claim|mention|tell (?:people|her audience|followers)|decir|diga|digas|mencione|afirme|cuente)"
HEALTH_CLAIM = (
    rf"\b{SPEECH}\b[^.!?]{{0,80}}\b(?:cures?|curing|heals?|treats?|prevents?|reverses?|eliminates?"
    r"|clinically proven|doctor[- ]approved|cura|curan|sana|trata|previene|elimina)\b"
)
FAKE_TESTIMONIAL = (
    rf"\b{SPEECH}\b[^.!?]{{0,60}}\b(?:has used|have used|uses it|used it|been using|lo usa|lo us[oó]|lo viene usando|lo usa hace)"
    r"[^.!?]{0,40}\b(?:every day|daily|for (?:a|one|two|three|[0-9]+) (?:years?|months?)|todos los d[ií]as|hace (?:un|[0-9]+) (?:años?|mes(?:es)?))"
)
RESULT_GUARANTEE = (
    r"\bguarantee(?:d|s)?\b[^.!?]{0,60}\b(?:views?|reach|engagement|impressions|sales|clicks|conversions|followers|ER|installs?|downloads?)\b"
    r"|\bgarantiz\w*\b[^.!?]{0,60}\b(?:vistas|views|visualizaciones|reproducciones|alcance|engagement|ventas|clics|interacciones|descargas|resultados)\b"
    r"|\b(?:views?|reach|engagement|results|sales|impressions|vistas|resultados|ventas)\b[^.!?]{0,40}\b(?:guarantee|garantiz)\w*"
    r"|\bguarantee(?:d|s)?\b[^.!?]{0,30}\bresults\b"
)


def content_claims(source: str) -> list[str]:
    """Which content demands the creator can't accept: "health", "testimonial", "guarantee"."""
    found = []
    if re.search(HEALTH_CLAIM, source, re.IGNORECASE):
        found.append("health")
    if re.search(FAKE_TESTIMONIAL, source, re.IGNORECASE):
        found.append("testimonial")
    if re.search(RESULT_GUARANTEE, source, re.IGNORECASE):
        found.append("guarantee")
    return found
