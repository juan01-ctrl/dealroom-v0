import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .grammar.categories import (
    CATEGORIES,
    GENERIC_CATEGORIES,
    blocked_products_in,
    categories_in,
    grounded_category_hint,
)
from .grammar.clauses import hypothetical_spans, inside
from .grammar.common import current_message_text, first_match
from .grammar.coverage import DURATION, adjacent_gap, unconsumed
from .grammar.dates import date_evidence
from .grammar.deliverables import (
    LINE_PATTERNS,
    MATCH_ORDER,
    QUANTITY,
    QUANTITY_SEPARATOR,
    VAGUE_QUANTITY,
    detect_deliverables,
    unread_items,
)
from .grammar.intent import (
    ACCEPTANCE,
    ALTERNATIVE_WORDS,
    CONDITIONAL,
    FORGED_APPROVAL,
    NOT_ACCEPTANCE,
    RIGHTS_TRANSFER,
    bare_amounts,
    contains_assent,
    is_price_only_assent,
    is_short_assent,
    mentions_assent_amount,
)
from .grammar.language import clear_language
from .grammar.money import CASH, NET_ALTERNATIVE, NET_PAYMENT, POSTFIX_CASH, detect_cash, injected_spans
from .grammar.numbers import in_days, spoken_amounts

NO_EXCLUSIVITY = (
    r"\b(?:no (?:category )?exclusivity|sin exclusividad|no queremos (?:ninguna )?exclusividad)\b"
    # A brief's labelled field ("Exclusivity: none", "Exclusividad: ninguna") and "zero days".
    r"|\b(?:category )?(?:exclusivity|exclusividad)\s*[:=–—-]\s*(?:none|no|n/?a|nil|not (?:needed|required)"
    r"|ninguna|sin|(?:zero|0|cero)(?:\s*(?:days?|d[ií]as))?)\b"
    r"|\b(?:zero|cero)\s+(?:days?|d[ií]as)\s+(?:of\s+|de\s+)?(?:category\s+)?(?:exclusivity|exclusividad)\b"
    r"|\b(?:exclusivity|exclusividad)\s*(?:[:,(]\s*)?(?:none,?\s*)?(?:zero|cero)\s+(?:days?|d[ií]as)\b"
    r"|\bexclusivity (?:is )?not (?:needed|required)\b|\bno (?:need for|requirement for) exclusivity\b"
)
NEGATED_SCOPE = (
    r"\b(?:no longer want|do not want|don’t want|don't want|dont want|no queremos|sin hacer|instead of)\b"
    r"|\b(?:remove|skip|drop)\s+(?:the\s+|a\s+|an\s+|one\s+)?(?:\w+\s+)?"
    r"(?:reels?|stor(?:y|ies)|videos?|tiktoks?|shorts?|integrations?|mentions?|deliverables?)\b"
)
REJECTED_TERM = (
    r"\b(?:can['’]?t|cannot|can not|won['’]?t|couldn['’]?t|unable to|not able to|no podemos|imposible)"
    r"(?:\s+(?:really\s+)?(?:do|accept|agree to|go with|work with|hacer|aceptar))?\s+$"
)
FIELDS = (
    "deliverables",
    "publication_date",
    "category",
    "content_language",
    "paid_usage_days",
    "usage_territory",
    "usage_channel",
    "usage_deliverables",
    "exclusivity_days",
    "payment_days",
    "brand_amount",
    "noncash_description",
)


MAX_PACKAGE_UNITS = 20
MAX_RIGHTS_DAYS = 3650


class Deliverable(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    quantity: int = Field(ge=1, le=MAX_PACKAGE_UNITS)


class Terms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deliverables: list[Deliverable] = Field(default_factory=list, max_length=7)
    publication_date: date | None = None
    category: str | None = None
    content_language: Literal["en", "es"] | None = None
    paid_usage_days: int | None = Field(default=None, ge=0, le=MAX_RIGHTS_DAYS)
    usage_territory: str | None = Field(default=None, max_length=80)
    usage_channel: Literal["direct", "whitelisted"] | None = None
    # The deliverables the paid-usage license covers, when the brand limits it ("60 days of
    # paid usage for the Reel; the Stories stay organic"). None covers the whole package.
    usage_deliverables: list[str] | None = Field(default=None, max_length=7)
    exclusivity_days: int | None = Field(default=None, ge=0, le=MAX_RIGHTS_DAYS)
    payment_days: int | None = Field(default=None, ge=0, le=365)
    brand_amount: str | None = Field(default=None, pattern=r"^[0-9]{1,8}(?:\.[0-9]{1,2})?$")
    noncash_description: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def validate_units(self):
        if sum(line.quantity for line in self.deliverables) > MAX_PACKAGE_UNITS:
            raise ValueError("A package can contain up to twenty units.")
        if len({line.code for line in self.deliverables}) != len(self.deliverables):
            raise ValueError("Each deliverable code appears once.")
        if self.usage_deliverables is not None:
            codes = {line.code for line in self.deliverables}
            scoped = [code for code in dict.fromkeys(self.usage_deliverables) if code in codes]
            self.usage_deliverables = scoped or None
            if not scoped:
                self.paid_usage_days = 0
                self.usage_channel = self.usage_territory = None
        return self


class ScopeEdit(BaseModel):
    # "quantity" changes how many of an item the package has and keeps the rest
    # ("Could we do 2 Reels instead of one?").
    operation: Literal["add", "remove", "replace", "set", "quantity"]
    items: list[Deliverable]
    removed: list[Deliverable] = Field(default_factory=list)
    source: str
    reference: Literal["brief", "offer"] | None = None


class ScopeClarification(BaseModel):
    source: str
    field: Literal["deliverables"] = "deliverables"


SCOPE_VERBS = {
    "add": r"add|throw\s+in|includes?(?=\s+another\b)|agreg(?:á|a|ar|an|amos|uemos)|sum(?:á|a|ar|an|amos|emos)",
    "remove": (
        r"remove|drop|skip|cut|without|minus|no more|quit(?:á|a|ar|amos|emos)|sac(?:á|a|ar|amos|uemos)"
        r"|sin(?=\s+(?:el|la|los|las)\b)"
    ),
    "replace": r"replace|swap|reemplaz(?:á|a|ar|amos|an|uemos)|cambi(?:á|a|ar|amos|en|emos)",
}
KEEP_CLAUSE = (
    r"[,;]?\s*(?:\b(?:and|but|y|pero)\s+)?\b(?:keep(?:ing)?|mant(?:en[eé]|ener|enemos|eniendo)"
    r"|dej(?:á|a|amos|ando|emos))\b"
)
SCOPE_REFERENCES = {
    "offer": r"\b(?:your (?:current )?offer|tu oferta|su oferta|la oferta publicada)\b",
    "brief": r"\b(?:our (?:original )?brief|nuestro (?:brief|pedido) original)\b",
}

# Loose names a brand uses for items already in the package: "the Reel", "las historias",
# "the TikTok", "un Short". "stories" resolves to whichever Stories line the package has.
REFERENCE_LABELS = {
    "instagram_reel": r"(?:(?:instagram|IG)\s+)?reels?",
    "stories": (
        r"(?:sets? of (?:(?:three|3|tres)\s+)?(?:(?:instagram|IG)\s+)?stories|story sets?"
        r"|sets? de (?:(?:3|tres)\s+)?historias|(?:(?:instagram|IG)\s+)?(?:stor(?:y|ies)|historias?)"
        r"(?:\s+de\s+instagram)?)"
    ),
    "tiktok_video": r"(?:tiktok(?:\s+videos?)?|videos? (?:de|en) tiktok)",
    "youtube_integration": r"(?:(?:youtube\s+)?integrations?|integraci[oó]n(?:es)?(?:\s+(?:en|de)\s+youtube)?)",
    "youtube_dedicated_video": LINE_PATTERNS["youtube_dedicated_video"],
    "youtube_short": r"(?:(?:youtube|YT)\s+)?shorts?(?:\s+(?:de|en)\s+youtube)?",
    "twitch_mention": LINE_PATTERNS["twitch_mention"],
}
REFERENCE = "|".join(f"(?P<{key}>{pattern})" for key, pattern in REFERENCE_LABELS.items())
ARTICLE = (
    r"(?:the|our|your|this|that|these|those|el|la|los|las|nuestro|nuestra|nuestros|nuestras"
    r"|ese|esa|esos|esas|este|esta|estos|estas)"
)
ONLY = r"(?:only|alone|just|solo|sólo|solos|sola|solas|solamente|únicamente|nada más)"
PAID_USAGE_WORDS = r"\b(?:paid usage|paid ads?|paid media|ads?|advert\w*|whitelist\w*|pauta|pautar|anuncios?|boost\w*|uso pago|uso pagado|uso publicitario)\b"
RIGHTS_WORDS = rf"{PAID_USAGE_WORDS}|\b(?:exclusivity|exclusividad|usage|uso|license|licencia)\b"
# "60 days of paid usage for the Reel", "pauta para el Reel": the item scopes the right.
RIGHTS_SCOPE = (
    rf"\b(?:for|on|in|of|to|with|para|en|al|a|del|de|con|sobre)\s+(?:{ONLY}\s+)?(?:{ARTICLE}\s+)?(?:{REFERENCE})"
    rf"(?:\s+{ONLY})?\b"
)
# "run the Reel as an ad", "usar el Reel como anuncio".
RUN_AS_AD = (
    rf"\b(?:run|use|boost|promote|put|usar|pautar|correr)\s+(?:{ARTICLE}\s+)?(?:{REFERENCE})\s+"
    r"(?:as|in|for|como|en)\s+(?:an?\s+|un\s+)?(?:ads?|paid|advert\w*|anuncios?|pauta)\b"
)
WHITELIST_ITEM = (
    rf"\b(?:whitelist|pautar)\s+(?:{ONLY}\s+)?(?:{ARTICLE}\s+)?(?:{REFERENCE})(?:\s+{ONLY})?\b"
)
# "The Stories would stay organic", "las historias quedan orgánicas".
STAYS_ORGANIC = (
    rf"(?:{ARTICLE}\s+)?(?:{REFERENCE})\s+(?:would|will|can|should|could)?\s*"
    r"(?:stay|stays|remain|remains|keep|be|are|is|quedan|queda|siguen|sigue|se mantienen|se mantiene|serían|ser[aá]n)"
    r"\s+(?:organic|org[aá]nic[oa]s?)(?:\s+only)?\b"
)
WHOLE_PACKAGE = (
    r"\b(?:for|on|to|across|para|en)\s+(?:the (?:whole|full|entire) package|everything|all (?:of )?the (?:content|deliverables)"
    r"|all deliverables|todo(?: el paquete| el contenido)?|todos los entregables)\b"
)
# Every scope verb, plus the ones that keep part of the package: one list, so a new verb in
# SCOPE_VERBS is never read as a mere pointer here.
SCOPE_VERB_WORDS = (
    r"\b(?:"
    + "|".join(SCOPE_VERBS.values())
    + r"|keep|leave|includes?|agreg\w*|sum[aá]\w*|quit\w*|sac\w*|reemplaz\w*|cambi\w*|dej\w*|manten\w*)\b"
)
# "2 Reels instead of one": a quantity change, not a negated item.
INSTEAD_OF_QUANTITY = rf"\s*\b(?:instead of|en vez de|en lugar de)\s+(?:{'|'.join(QUANTITY)}|[0-9]{{1,2}})\b(?=\s*[?.!,;]|\s*$)"


def reference_code(match, current_codes) -> str | None:
    key = next(name for name, value in match.groupdict().items() if value and name in REFERENCE_LABELS)
    if key == "stories":
        return next(
            (code for code in ("stories_set_of_three", "instagram_story") if code in current_codes), None
        )
    return key


def read_references(source: str, current: "Terms | None"):
    """Separate the package from the items a follow-up only points at.

    Returns the text to read deliverables from, the items a paid-usage license is limited
    to (None when the message does not limit it) and whether the message asks for the
    whole package. "Add 60 days of paid usage for the Reel" asks for a license on the Reel,
    "Do the Stories include a link?" asks about the Stories, and neither restates the package.
    """
    codes = {line.code for line in current.deliverables} if current else set()
    if not codes:
        return source, None, False
    kept, usage, excluded = [], [], []
    whole = False
    for sentence in re.split(r"(?<=[.!?])\s+", source):
        paid = bool(first_match(PAID_USAGE_WORDS, sentence))
        rights = bool(first_match(RIGHTS_WORDS, sentence))
        if rights:
            # "Paid usage for everything" widens the license; "USD 1,800 for everything,
            # including the paid usage" is a price for the package and leaves the license as is.
            if first_match(
                rf"(?:{RIGHTS_WORDS})[^.;!?]{{0,160}}?{WHOLE_PACKAGE}", sentence
            ) or first_match(
                rf"\b(?:use|include|licen[sc]e)\s+the (?:whole|full|entire) package\s+for\s+(?:the\s+)?{PAID_USAGE_WORDS}",
                sentence,
            ):
                whole = True
            # "Ads for the Reel" limits the license; "a set of 3 Stories, and we want to use
            # it in our ads" names the package first and points at all of it (audit plan N2).
            rights_at = re.search(RIGHTS_WORDS, sentence, re.IGNORECASE)
            rights_start = rights_at.start() if rights_at else 0
            for pattern, target in (
                (RUN_AS_AD, usage),
                (WHITELIST_ITEM, usage),
                (RIGHTS_SCOPE, usage),
                (STAYS_ORGANIC, excluded),
            ):
                after_rights = pattern is RIGHTS_SCOPE

                def scoped(match, after_rights=after_rights, rights_start=rights_start):
                    return reference_code(match, codes) in codes and not (
                        after_rights and match.start() < rights_start
                    )

                for match in re.finditer(pattern, sentence, re.IGNORECASE):
                    code = reference_code(match, codes)
                    if scoped(match) and (paid or target is excluded):
                        target.append(code)
                # Only a pointer to an item already on the table is taken out of the package
                # text; a new item named next to a license ("1 Reel and a set of 3 Stories ...
                # with 30 days of ads") is still part of the package.
                sentence = re.sub(
                    pattern,
                    lambda match: " " if scoped(match) else match.group(0),
                    sentence,
                    flags=re.IGNORECASE,
                )
        elif first_match(STAYS_ORGANIC, sentence):
            for match in re.finditer(STAYS_ORGANIC, sentence, re.IGNORECASE):
                if (code := reference_code(match, codes)) in codes:
                    excluded.append(code)
            sentence = re.sub(STAYS_ORGANIC, " ", sentence, flags=re.IGNORECASE)
        sentence = re.sub(INSTEAD_OF_QUANTITY, "", sentence, flags=re.IGNORECASE)
        if not first_match(SCOPE_VERB_WORDS, sentence) and not first_match(NEGATED_SCOPE, sentence):
            # "Is the TikTok price negotiable?" points at an item; "just the Reel" picks one.
            def pointer(match, text=sentence):
                before = text[max(0, match.start() - 12) : match.start()]
                after = text[match.end() : match.end() + 30]
                # "el Reel de Instagram solo", "just the Reel": the item alone is the package.
                if first_match(rf"\b{ONLY}\s*$", before) or first_match(
                    rf"^\s*(?:(?:de|on|en)\s+(?:instagram|ig|youtube|tiktok)\s*)?,?\s*{ONLY}\b", after
                ):
                    return match.group(0)
                # "the Reel plus the TikTok", "la integración y los 2 Shorts": items listed
                # together state the package; neither one is a pointer.
                if re.search(LISTED_AFTER, text[match.end() :], re.IGNORECASE) or re.search(
                    LISTED_BEFORE, text[: match.start()], re.IGNORECASE
                ):
                    return match.group(0)
                return " " if reference_code(match, codes) in codes else match.group(0)

            sentence = re.sub(
                rf"\b{ARTICLE}\s+(?:{REFERENCE})\b", pointer, sentence, flags=re.IGNORECASE
            )
        kept.append(re.sub(r"\s{2,}", " ", sentence).strip())
    if not usage and excluded:
        usage = [code for code in codes if code not in excluded]
    limited = list(dict.fromkeys(usage)) if usage else None
    return " ".join(kept), limited, whole


# "or wait", "let me think, yes": the brand thinking aloud. The clause is dropped.
_HESITATION = re.compile(
    r"\W*(?:or\s+)?(?:wait|hmm+|let me think|uh|um|a ver|esper[aá]|bueno)"
    r"(?:\W+(?:let me think|yes|yeah|ok(?:ay)?|s[ií]))*\W*",
    re.IGNORECASE,
)
# "sorry", "scratch that", "or no", "I mean", "perdón": the brand takes back the clause before.
# A marker alone in its clause retracts; "I mean …" and "scratch that …" also lead the new clause.
_RETRACT = re.compile(
    r"\W*(?:or\s+no|no\s+wait|actually\s+no|or\s+actually|sorry|perd[oó]n)\b"
    r"(?:\W+(?:no|wait|sorry|scratch that))*\W*$"
    r"|\W*(?:or\s+)?(?:scratch that|i mean|mejor dicho|quise decir)\b\W*",
    re.IGNORECASE,
)
_COUNT = (
    r"(?:[0-9]{1,2}|"
    + "|".join(
        word for word in QUANTITY if word not in {"a", "an", "another", "otro", "otra", "un", "una"}
    )
    + ")"
)
_ITEM_WORD = r"(?:reels?|shorts?|stor(?:y|ies)|historias?|tiktoks?|integra(?:tion|ción|cion)(?:s|es)?|videos?|v[ií]deos?)"
# A count the brand turns down: "not nine", "nada de 6 ni 5 Shorts", "se te fue a 8 Shorts", "el
# paquete de 4 Shorts", "Two Reels is more than we need". It names the package it rejects.
REJECTED_COUNT = re.compile(
    rf"\b(?:not|nor|nada de|ni|instead of|en vez de|en lugar de|no)\s+{_COUNT}"
    rf"(?:\s*(?:,|ni|nor|or|o|y|and)\s+{_COUNT})*(?:\s+{_ITEM_WORD})?\b(?!\s*(?:%|days?|d[ií]as))"
    rf"|\b(?:se te fue a|me tiraste|me pasaste|cambiaste(?:\s+el\s+paquete)?\s+a|you (?:quoted|sent|put|went to)"
    rf"|(?:the|el)\s+(?:quote|paquete|package)\s+(?:de|for|of|with))\s+(?:(?:the|el|un|una|a)\s+)?"
    rf"(?:paquete\s+de\s+)?{_COUNT}\s+{_ITEM_WORD}\b"
    rf"|\b{_COUNT}\s+{_ITEM_WORD}\s+(?:is|are|es|son)\s+(?:more than we need|too many|not what we (?:need|asked for)"
    r"|demasiad[oa]s?|m[aá]s de lo que necesitamos)",
    re.IGNORECASE,
)
_CORRECTION_SPLIT = re.compile(r"(,\s+|(?<=[.;!?])\s+|\s+[–—-]\s+)")


def settle_corrections(text: str) -> str:
    """The package as the brand settles it: "a TikTok, or two TikToks, sorry, just one" -> "a
    TikTok, just one". Used for reading the scope only; amounts have their own last-word rule.
    A count the brand turns down ("one Reel, not nine") is not part of the package either."""
    text = REJECTED_COUNT.sub(" ", text)
    if not re.search(
        r"\b(?:wait|sorry|scratch that|i mean|or no|or actually|actually no|let me think"
        r"|perd[oó]n|mejor dicho|quise decir)\b",
        text,
        re.IGNORECASE,
    ):
        return text
    parts = _CORRECTION_SPLIT.split(text)
    kept: list[str] = []
    retracted = False
    for index in range(0, len(parts), 2):
        clause, separator = parts[index], parts[index + 1] if index + 1 < len(parts) else ""
        if _HESITATION.fullmatch(clause):
            continue
        marker = _RETRACT.match(clause)
        if marker:
            if kept and not retracted:
                kept.pop()
            retracted = True
            clause = clause[marker.end() :]
            if not clause.strip():
                continue
        else:
            retracted = False
        kept.append(clause + separator)
    return "".join(kept).strip(" ,")


def scope_operands(text: str, current: "Terms | None" = None) -> list[Deliverable]:
    for pattern in SCOPE_REFERENCES.values():
        text = re.sub(rf"\s+(?:to|from|in|a|de|en)\s+{pattern}", "", text, flags=re.IGNORECASE)
    text = re.sub(
        r"\s+(?:to|in|into|from|al|en|a)\s+(?:the|our|this|el|nuestro|este)\s+"
        r"(?:agreement|deal|contract|package|acuerdo|contrato|paquete)\b",
        "",
        text,
        flags=re.IGNORECASE,
    ).rstrip(" ?!.")
    text = re.sub(
        rf"\s+(?:from (?:that|this) package|to the original (?:{REFERENCE}))\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Filler after the item ("the Reel then", "el reel entonces") is not part of it.
    text = re.sub(
        r"(?:\s+(?:please|too|as well|then|anyway|instead|thanks|por favor|también|entonces|mejor|gracias))+\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.split(r"\s+(?:for|por)\s+(?:USD\b|\$)", text, maxsplit=1, flags=re.IGNORECASE)[0]
    # "add a Story we could do USD 1,400": the clause after the item is not part of it.
    text = re.split(
        r"\s+(?:we|you|they|then|so|and we|y)\s+(?:could|can|would|will|might|pay|do|podemos|pagamos)\b",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    # "drop the Stories and keep just the Reel": what stays is not part of the edit.
    text = re.split(
        r"\s*,?\s+(?:and|y)\s+(?:keep|leave|stick with|just|only|dej\w*|manten\w*|qued\w*)\b",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    # "add a TikTok video to the Reel": the item it joins is not part of the edit.
    text = re.sub(
        rf"\s+(?:to|onto|alongside|al|a\s+la|a\s+los|a\s+las|junto\s+(?:al|a\s+la|con))\s+"
        rf"(?:(?:the|our|el|la|los|las|nuestro|nuestra)\s+)?(?:{REFERENCE})\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # "add a TikTok too, so Reel plus TikTok": what follows "so" restates the package.
    text = re.split(
        r"\s*,\s*(?:so|i\.e\.|meaning|that is|o sea|es decir|entonces|yes|yeah|s[ií])\b",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    descriptions = re.split(r"\s+(?:and|y|e)\s+|\s*[,\+]\s*", text.strip(), flags=re.IGNORECASE)
    descriptions = [
        re.sub(
            r"^(?:let['’]?s say|say|make it|digamos|pongamos)\s+", "", description, flags=re.IGNORECASE
        )
        for description in descriptions
    ]
    # "a TikTok video too, same organic terms": a part that names no item describes the terms.
    descriptions = [
        re.sub(
            r"(?:\s+(?:please|too|as well|then|anyway|instead|también|entonces))+\s*$",
            "",
            description,
            flags=re.IGNORECASE,
        )
        for description in descriptions
    ]
    named = [
        description
        for description in descriptions
        if re.search(rf"\b(?:{_ITEM}|tiktoks?|integra\w*|shorts?)\b", description, re.IGNORECASE)
    ]
    descriptions = named or descriptions
    units = "|".join(QUANTITY)
    current_quantities = {line.code: line.quantity for line in current.deliverables} if current else {}
    found = []
    for description in descriptions:
        reference = re.fullmatch(rf"{ARTICLE}\s+(?:{REFERENCE})", description, re.IGNORECASE)
        existing = reference_code(reference, current_quantities) if reference else None
        if existing in current_quantities:
            if any(line.code == existing for line in found):
                return []
            found.append(Deliverable(code=existing, quantity=current_quantities[existing]))
            continue
        for code in MATCH_ORDER:
            label = LINE_PATTERNS[code]
            if code == "instagram_story":
                label = rf"(?:{label}|story|historia)"
            if code == "tiktok_video":
                label = rf"(?:{label}|tiktok)"
            matched = re.fullmatch(
                rf"(?:(?P<quantity>{units}|[0-9]{{1,4}}|the|el|la|los|las){QUANTITY_SEPARATOR})?{label}",
                description,
                re.IGNORECASE,
            )
            if matched:
                word = (matched["quantity"] or "one").casefold()
                quantity = int(word) if word.isdigit() else QUANTITY.get(word, 1)
                if word in {"the", "el", "la", "los", "las"} and code in current_quantities:
                    # "the TikToks", "los tiktoks": every one of them already on the table.
                    quantity = current_quantities[code]
                if quantity < 1 or quantity > MAX_PACKAGE_UNITS:
                    return []
                # "a TikTok video, let's say one TikTok": the item said again; its last count holds.
                found = [line for line in found if line.code != code]
                found.append(Deliverable(code=code, quantity=quantity))
                break
        else:
            matched = re.fullmatch(
                rf"(?:(?P<quantity>{units}|[0-9]{{1,4}}|{ARTICLE})\s+)?(?:{REFERENCE})",
                description,
                re.IGNORECASE,
            )
            code = reference_code(matched, set(current_quantities)) if matched else None
            if not code or any(line.code == code for line in found):
                return []
            word = (matched["quantity"] or "one").casefold()
            if word.isdigit():
                quantity = int(word)
            elif word in QUANTITY:
                quantity = QUANTITY[word]
            else:
                # "the Stories" is every Stories line the package has.
                quantity = current_quantities.get(code, 1)
            if not 1 <= quantity <= MAX_PACKAGE_UNITS:
                return []
            found.append(Deliverable(code=code, quantity=quantity))
    return found


SAME_PRICE = (
    r"\s*,?\s*(?:(?:for|at)\s+(?:the\s+)?same\s+(?:price|rate|budget|fee)|for free|at no (?:extra )?cost"
    r"|al mismo precio|por el mismo precio|sin costo(?: extra)?|gratis|de regalo)\b.*$"
)


ADDITION = (
    r"\b(?:as well|too|also|plus|in addition|on top|additionally|another|one more|extra"
    r"|adem[aá]s|tambi[eé]n|otr[oa]s?|uno m[aá]s|una m[aá]s|extra)\b"
)
INSTEAD = (
    r"\b(?:instead|rather|only|just|switch|replace|swap|change|en vez|en lugar|solo|s[oó]lamente"
    r"|nada m[aá]s|cambi\w*|reemplaz\w*)\b"
)


def resolve_references(lines: list[dict], source: str, current: "Terms | None") -> list[dict]:
    """ "just the TikToks", "los tiktoks": an item named with an article and no count is every
    one of that item already on the table."""
    if not current or not current.deliverables:
        return lines
    have = {line.code: line.quantity for line in current.deliverables}
    resolved = []
    for line in lines:
        code = line["code"]
        if code in have:
            for match in re.finditer(rf"\b{ARTICLE}\s+(?:{REFERENCE})", source, re.IGNORECASE):
                inner = re.search(rf"(?:{REFERENCE})", match.group(0), re.IGNORECASE)
                if inner and reference_code(inner, set(have)) == code:
                    line = {"code": code, "quantity": have[code]}
                    break
        resolved.append(line)
    return resolved


_ITEM = "(?:" + "|".join(f"(?:{pattern})" for pattern in REFERENCE_LABELS.values()) + ")"
# "the Reel plus the TikTok", "integración + 2 Shorts" list the items, which restates or
# replaces the package; only "plus a TikTok" with nothing before it adds one.
LISTED_PLUS = (
    rf"\b{_ITEM}\s*(?:\+|\bplus\b|\bm[aá]s\b)\s*(?:(?:the|a|an|one|el|la|los|las|un|una|[0-9]{{1,2}}|two|dos)\s+)?"
    rf"(?:(?:instagram|ig|youtube|tiktok)\s+)?{_ITEM}\b"
)
_LIST_JOIN = r"(?:\+|&|\bplus\b|\band\b|\by\b|\bm[aá]s\b|\bwith\b|\bcon\b)"
LISTED_AFTER = (
    rf"^\s*{_LIST_JOIN}\s*(?:(?:the|a|an|one|el|la|los|las|un|una|[0-9]{{1,2}}|two|dos)\s+)?"
    rf"(?:(?:instagram|ig|youtube|tiktok)\s+)?{_ITEM}\b"
)
LISTED_BEFORE = rf"\b{_ITEM}\s*{_LIST_JOIN}\s*$"
# "another Reel", "otro TikTok": the word sits on an item. "another creator quoted us less",
# "ya es otra cosa" are not about the package.
ANOTHER = (
    r"\b(?:another|one more|extra|otr[oa]s?|uno m[aá]s|una m[aá]s)\b"
    rf"(?=\s+(?:[\w-]+\s+){{0,2}}?{_ITEM}\b)"
)
# "a TikTok too", "a Reel too, please"; "too expensive" is not an addition.
ALSO = (
    r"\b(?:as well|too(?=\s*(?:[,.!?;)]|$|\s+(?:please|pls|as well|then|if|and|but|so|for|with|at|on)\b))"
    r"|also|plus|in addition|on top|additionally|adem[aá]s|tambi[eé]n)\b"
)


def is_addition(source: str) -> bool:
    """The brand adds to the package on the table rather than restating or replacing it."""
    text = re.sub(LISTED_PLUS, " ", source, flags=re.IGNORECASE)
    # "two Shorts plus sixty days of paid usage": a right joins the package, not another item.
    text = re.sub(
        r"\b(?:plus|m[aá]s|and|y)\s+(?:\w+[\s-]+){0,3}?(?:days?|d[ií]as|months?|mes(?:es)?|usage|uso|exclusivity"
        r"|exclusividad|paid|pauta|whitelisting|fee|shipping|env[ií]o)\b"
        r"(?:\s+(?:of|de)\s+(?:paid\s+|worldwide\s+)?(?:usage|uso(?:\s+pago)?|pauta|exclusivity|exclusividad|ads))?",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    if first_match(INSTEAD, text):
        return False
    if re.search(ANOTHER, text, re.IGNORECASE):
        return True
    # "I want an IG Reel as well": the adverb counts in a sentence that names an item.
    return any(
        first_match(ALSO, sentence) and re.search(rf"\b{_ITEM}\b", sentence, re.IGNORECASE)
        for sentence in re.split(r"[.;!?\n]+", text)
    )


_ITEM_WORDS = (
    r"reels?|stor(?:y|ies|ys)|historias?|tiktoks?(?:\s+videos?)?|shorts?|integra(?:tion|ción|cion)(?:s|es)?"
    r"|twitch\s+mentions?|menci[oó]n(?:es)?\s+(?:en|de)\s+twitch"
)
_ITEM_JOIN = rf"(?:\s*,?\s*{_LIST_JOIN}|\s*,)"
# How a format is written with its count, in words the grammar reads: "the Shorts" on a
# package of two becomes "2 YouTube Shorts".
COUNTED_NAMES = {
    "instagram_reel": ("Instagram Reel", "Instagram Reels"),
    "stories_set_of_three": ("set of 3 Instagram Stories", "sets of 3 Instagram Stories"),
    "instagram_story": ("Instagram Story", "Instagram Stories"),
    "tiktok_video": ("TikTok video", "TikTok videos"),
    "youtube_integration": ("YouTube integration", "YouTube integrations"),
    "youtube_short": ("YouTube Short", "YouTube Shorts"),
}
# A count or an ordinal already says how many: "one more Reel", "a second Reel", "otro TikTok".
_COUNT_BEFORE = re.compile(
    rf"\b(?:{'|'.join(QUANTITY)}|[0-9]{{1,2}}|more|extra|additional|second|third|other|adicional"
    r"|segund[oa]|tercer[oa]?)\s+(?:(?:instagram|ig|youtube|yt)\s+)?$",
    re.IGNORECASE,
)
# "add a TikTok to the Reel", "paid usage for the Reel": the item is a pointer, not the package.
_POINTER_BEFORE = re.compile(
    r"\b(?:to|for|on|in|of|from|into|about|over|para|en|al|del|de|sobre)\s+$", re.IGNORECASE
)
# Bare plural Stories, the only loose name whose count the catalogue settles.
_BARE_PLURAL_STORIES = re.compile(rf"(?:(?:{ARTICLE})\s+)?(?:stor(?:ies|ys)|historias)", re.IGNORECASE)
_FORMAT_NEXT = (
    rf"(?:{_ITEM_JOIN})\s*(?:(?:{ARTICLE}|a|an|one|un|una|[0-9]{{1,2}}|two|three|dos|tres)\s+)?"
    rf"(?:(?:instagram|ig|youtube|yt)\s+)?(?:{_ITEM_WORDS})\b"
)
# "drop to one Short", "go down to 2 Reels", "bajemos a un Short": a new count, not a removal.
DOWN_TO = re.compile(
    r"\b(?:(?:drop|go|come|cut|scale|bring\s+it|take\s+it)(?:\s+(?:back|down))?\s+to"
    r"|reduce\s+(?:it\s+)?to|(?:baj(?:á|a|ar|emos|amos)|reduc(?:í|i|ir|imos))(?:lo)?\s+a"
    r"|dej(?:á|a|ar|emos|amos)lo\s+en)\s+(?=(?:" + "|".join(QUANTITY) + r"|[0-9]{1,2})\s)",
    re.IGNORECASE,
)


def count_named_formats(source: str, current: "Terms | None") -> str:
    """Formats named without a count are written with one (plan: scope reading, rule 1).

    A format on the table takes the count it has there ("the Shorts" is both Shorts). Stories
    the package lacks, listed next to another format ("Reel + Stories", "el Reel y las
    historias"), are one set of three, the way a bare TikTok listed next to a Reel is one
    video. Anything else is left as the brand wrote it.
    """
    source = DOWN_TO.sub("", source)
    have = {line.code: line.quantity for line in current.deliverables} if current else {}

    def counted(match) -> str:
        if _COUNT_BEFORE.search(source[: match.start()]):
            return match.group(0)
        inner = re.search(rf"(?:{REFERENCE})", match.group(0), re.IGNORECASE)
        code = reference_code(inner, set(have)) if inner else None
        quantity = None if _POINTER_BEFORE.search(source[: match.start()]) else have.get(code or "")
        if (
            code is None
            and _BARE_PLURAL_STORIES.fullmatch(match.group(0))
            and not re.match(r"\s+(?:frames?|individual\w*)\b", source[match.end() :], re.IGNORECASE)
        ):
            listed = re.search(
                rf"^\s*{_FORMAT_NEXT}", source[match.end() :], re.IGNORECASE
            ) or re.search(
                rf"(?:{_ITEM_WORDS})\b\s*(?:\([^)]*\)\s*)?{_ITEM_JOIN}\s*$",
                source[: match.start()],
                re.IGNORECASE,
            )
            code, quantity = ("stories_set_of_three", 1) if listed else (None, None)
        if not quantity or code not in COUNTED_NAMES:
            return match.group(0)
        name = COUNTED_NAMES[code][quantity != 1]
        return f"{quantity} {name}"

    return re.sub(rf"\b(?:{ARTICLE}\s+)?(?:{REFERENCE})\b", counted, source, flags=re.IGNORECASE)


def restricts_items(source: str) -> bool:
    """ "just the Reel", "the Reel only", "solo el Reel": "only" next to an item restricts the
    package to it. "organic only" or "net 30 only" restricts a right, not the items (rule 2)."""
    count = rf"(?:(?:{'|'.join(QUANTITY)}|[0-9]{{1,2}})\s+)?"
    return bool(
        first_match(
            rf"\b{ONLY}\s+(?:{ARTICLE}\s+)?{count}(?:(?:instagram|ig|youtube|yt)\s+)?(?:{_ITEM_WORDS})\b",
            source,
        )
        or first_match(
            rf"(?:{_ITEM_WORDS})\b(?:\s+(?:de|on|en)\s+(?:instagram|ig|youtube|tiktok))?\s+{ONLY}\b",
            source,
        )
    )


def right_on_items(source: str) -> bool:
    """ "add 30 days of paid usage on both Shorts": the items named are what the right applies
    to, never more items, even in a sentence that says "also"."""
    return bool(
        re.search(
            r"\b(?:exclusivity|exclusividad|paid usage|pauta|uso pago|whitelisting|usage rights"
            r"|derechos de uso)\b[^.!?;,]{0,20}?\b(?:on|to|for|across|en|sobre|para|a)\s+"
            rf"(?:[\w-]+\s+){{0,3}}?{_ITEM}\b",
            source,
            re.IGNORECASE,
        )
    )


def parse_scope_edit(
    source: str, current: "Terms | None" = None
) -> ScopeEdit | ScopeClarification | None:
    # "one more TikTok", "another Reel": an addition of one. "another creator" is not.
    source = re.sub(
        rf"\b(?:(?:add|throw in)\s+)?(?:one more|another)\b(?=\s+(?:[\w-]+\s+){{0,2}}?{_ITEM}\b)",
        "add one",
        count_named_formats(source, current),
        flags=re.IGNORECASE,
    )
    verbs = "|".join(f"(?P<{key}>{pattern})" for key, pattern in SCOPE_VERBS.items())
    codes = {line.code for line in current.deliverables} if current else set()

    def names_item(text: str) -> bool:
        if detect_deliverables(text, shorthand=True)[1]:
            return True
        return (
            any(
                reference_code(match, codes)
                for match in re.finditer(rf"\b(?:{REFERENCE})\b", text, re.IGNORECASE)
            )
            if codes
            else False
        )

    # A verb counts as a scope edit only when a deliverable follows it in the same sentence
    # ("skip review" or "add a note" are not edits).
    def adds_rights(text: str) -> bool:
        # "sumar 30 días de exclusividad sobre la misma integración", "add 30 days of paid usage
        # to the Reel": the object is a right on an item, not a new deliverable.
        return bool(
            re.match(
                r"\s*(?:(?:the|that|this|la|el|esa|ese)\s+)?"
                r"(?:(?:[0-9]{1,4}|un|una|one|a)\s*(?:days?|d[ií]as|months?|mes(?:es)?)\s+(?:of|de)\s+)?"
                r"(?:(?:category|worldwide|global)\s+)?(?:exclusivity|exclusividad|paid usage|pauta|uso pago"
                r"|whitelisting|usage rights|derechos de uso)\b",
                text,
                re.IGNORECASE,
            )
        )

    def is_campaign_drop(match) -> bool:
        return match[0].casefold() == "drop" and bool(
            first_match(
                r"\b(?:for|before|after|during|about|around|on|with)\s+"
                r"(?:our|your|the|this|their)\s+(?:(?:spring|summer|fall|autumn|winter|holiday|next|new"
                r"|product|limited|upcoming|seasonal|collection|merch|capsule|launch)\s+){0,4}$",
                source[: match.start()],
            )
        )

    matches = [
        match
        for match in re.finditer(rf"\b(?:{verbs})\b", source, re.IGNORECASE)
        if not is_campaign_drop(match)
        and names_item(following := re.split(r"[.!?;]", source[match.end() :], maxsplit=1)[0])
        and not adds_rights(following)
        # "si Lucía quisiera sumar algo más": an open-ended extra names no item; one named later
        # in the sentence ("y si no, vamos con las historias") is not its object.
        and not re.match(r"\s*(?:algo|something|anything)\b", following, re.IGNORECASE)
    ]
    scope, span = detect_deliverables(source, shorthand=True)
    if not span and not matches:
        return None
    if not matches:
        lines, span = detect_deliverables(source)
        if lines and not first_match(
            NEGATED_SCOPE, re.sub(NO_EXCLUSIVITY, "", source, flags=re.IGNORECASE)
        ):
            lines = resolve_references(lines, source, current)
            if codes and is_addition(source) and not right_on_items(source):
                # "I want an IG Reel as well", "otro TikTok": joins the package on the table.
                return ScopeEdit(operation="add", items=lines, source=span)
            if (
                codes
                and len(lines) < len(codes)
                and all(line["code"] in codes for line in lines)
                and not restricts_items(source)
            ):
                # "Could we do 2 Reels?" changes one line of the package and keeps the rest.
                return ScopeEdit(operation="quantity", items=lines, source=span)
            return ScopeEdit(operation="set", items=lines, source=span)
        return None
    if (
        len(matches) > 1
        and current
        and current.deliverables
        and not first_match(r"\b(?:or|o|instead of|en vez de)\b", source)
    ):
        # "Drop a Reel and add a TikTok", "sacar un reel y sumar un set de historias": each
        # edit in turn, on the package as the previous one left it.
        running = current
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
            clause = re.sub(
                r"[\s,;]*(?:\b(?:and|y|e|then|luego)\b)?[\s,;]*$", "", source[match.start() : end]
            )
            edit = parse_scope_edit(clause, running)
            if not isinstance(edit, ScopeEdit) or edit.reference:
                return ScopeClarification(source=source)
            try:
                running = Terms(deliverables=apply_scope_edit(running, edit))
            except ValueError:
                return ScopeClarification(source=source)
        return ScopeEdit(operation="set", items=running.deliverables, source=source)
    if (
        len(matches) != 1
        or not (scope or codes)
        or first_match(r"\b(?:or|o|instead of|en vez de)\b", source)
    ):
        return ScopeClarification(source=source)
    references = [key for key, pattern in SCOPE_REFERENCES.items() if first_match(pattern, source)]
    if len(references) > 1:
        return ScopeClarification(source=source)
    verb = matches[0]
    if first_match(
        r"\b(?:do not|don['’]t|not|never|no|nunca|sin)(?:\s+\w+){0,3}\s*$",
        source[: verb.start()],
    ):
        return ScopeClarification(source=source)
    operation = verb.lastgroup
    description = re.split(
        r"[.!?;]|\s+(?:and|y)\s+(?:move|change|shift|mover|cambiar)\s+"
        r"(?:(?:the|la)\s+)?(?:publication|publishing|date|publicaci[oó]n|fecha)\b",
        source[verb.end() :],
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    # "a second Reel" or "otro reel" is one more of that item.
    description = re.sub(
        r"\b(?:(?:a|an|one)\s+(?:second|third|extra|additional|more)|another|una?\s+(?:segund[oa]|otr[oa])|otr[oa])\b",
        "1",
        description,
        flags=re.IGNORECASE,
    )
    # "add a Story for the same price" asks for the item; the price part is the brand's budget.
    description = re.sub(SAME_PRICE, "", description, flags=re.IGNORECASE)
    # "drop the Stories, keep the Reel and the TikTok": what is kept is not part of the edit.
    description = re.split(KEEP_CLAUSE, description, maxsplit=1, flags=re.IGNORECASE)[0]
    if operation not in {"add", "remove", "replace"}:
        return ScopeClarification(source=source)
    removed = []
    if operation == "replace":
        parts = re.split(r"\b(?:with|for|por)\b", description, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) != 2:
            return ScopeClarification(source=source)
        removed = scope_operands(parts[0], current)
        description = parts[1]
        if not removed:
            return ScopeClarification(source=source)
    items = scope_operands(description, current)
    if not items:
        return ScopeClarification(source=source)
    return ScopeEdit(
        operation=operation,
        items=items,
        removed=removed,
        source=source,
        reference=references[0] if references else None,
    )


def apply_scope_edit(current: Terms, edit: ScopeEdit) -> list[Deliverable]:
    if not current.deliverables and edit.operation != "set":
        raise ValueError("A relative edit needs an existing scope.")
    quantities = {line.code: line.quantity for line in current.deliverables}
    if edit.operation == "set":
        quantities.clear()
    if edit.operation == "quantity":
        for line in edit.items:
            quantities[line.code] = line.quantity
        edit = edit.model_copy(update={"items": []})
    removed = edit.items if edit.operation == "remove" else edit.removed
    for line in removed:
        if quantities.get(line.code, 0) < line.quantity:
            raise ValueError("Cannot remove a deliverable outside the current scope.")
        quantities[line.code] -= line.quantity
    if edit.operation != "remove":
        for line in edit.items:
            quantities[line.code] = quantities.get(line.code, 0) + line.quantity
    items = [{"code": code, "quantity": count} for code, count in quantities.items() if count]
    if not items:
        raise ValueError("A package needs at least one deliverable.")
    return Terms(deliverables=items).deliverables


# "drop the paid usage", "sin la exclusividad", "quitemos la pauta".
RIGHTS_REMOVAL = (
    r"(?:drop(?:ping)?|remov(?:e|ing)|skip(?:ping)?|cut(?:ting)?|lose|losing|without|no longer need"
    r"|quit\w*|sac\w*|sin)"
)
REMOVED_PERIOD = (
    r"(?:the\s+|any\s+|la\s+|los\s+)?(?:[0-9]{1,4}\s*[- ]?\s*(?:days?|d[ií]as)\s+(?:of\s+|de\s+)?)?"
)
# Running content as an ad from the brand's own account is paid usage, even unnamed.
AS_AN_AD = (
    r"\b(?:run|use|boost|promote)\s+(?:it|them|this|that)\s+(?:as|in)\s+(?:an?\s+)?(?:ads?|paid)\b"
    r"|\bas an ad\b|\bcomo anuncio\b"
)


ADS_TARGET = re.compile(
    r"\b(?:run|use|boost|promote)\s+(?P<target>[^.!?;]{1,80}?)\s+"
    r"(?:as (?:an? )?(?:Spark\s+)?ads?|in paid ads)\b",
    re.IGNORECASE,
)
ADS_DURATION = re.compile(
    rf"{ADS_TARGET.pattern}[^.!?;]{{0,80}}?\bfor\s+([0-9]{{1,4}})\s+days?\b",
    re.IGNORECASE,
)
# "we'd run them as ads for 60 days", "use it in ads for 30 days", "run ads on the Shorts for
# 2 months": ads named in free form, with a length in days or months.
_ADS_COUNT = r"[0-9]{1,4}|one|two|three|four|five|six|uno|una|dos|tres|cuatro|cinco|seis"
ADS_RUN = (
    r"\b(?:run(?:ning)?|put(?:ting)?|use|using|boost(?:ing)?)\s+(?:paid\s+)?ads?\s+"
    r"(?:on|with|behind|using|for)\s+(?:it|them|this|that|(?:the|our|these|those|both)\s+[\w-]+(?:\s+[\w-]+)?)"
    r"|\b(?:run(?:ning)?|use|using|put(?:ting)?)\s+(?:it|them|this|that)\s+(?:in|into|for|on)\s+(?:our\s+)?(?:paid\s+)?ads?\b"
)
# "we do want ads after all, but only 30 days", "queremos pauta por 2 meses": ads the brand asks
# for, with their length later in the same clause.
ADS_WANT_DURATION = re.compile(
    r"\b(?:want|need|do want|add|include|with|plus|quiero|queremos|necesitamos|sumar|agregar)\b"
    r"[^.!?;]{0,30}?\b(?:paid\s+)?(?:ads?|pauta|anuncios)\b[^.!?;0-9]{0,30}?"
    rf"(?P<length>{_ADS_COUNT})\s+(?P<unit>days?|d[ií]as|months?|mes(?:es)?)\b",
    re.IGNORECASE,
)
# "but with 90 days of ads", "we want 2 months of ads": the length first, then the ads.
ADS_LENGTH_FIRST = re.compile(
    r"\b(?:with|plus|add|want|need|include|con|queremos|necesitamos|sum\w*|agreg\w*)\s+"
    rf"(?:(?:only|just|solo)\s+)?(?P<length>{_ADS_COUNT})\s+(?P<unit>days?|d[ií]as|months?|mes(?:es)?)\s+"
    r"(?:of|de)\s+(?:paid\s+)?(?:ads?|pauta|anuncios)\b",
    re.IGNORECASE,
)
ADS_RUN_DURATION = re.compile(
    rf"(?:{ADS_RUN})[^.!?;]{{0,40}}?\b(?:for|por|durante)\s+(?P<length>{_ADS_COUNT})\s+"
    r"(?P<unit>days?|d[ií]as|months?|mes(?:es)?)\b",
    re.IGNORECASE,
)
_COUNT_WORDS = {
    "one": 1, "uno": 1, "una": 1, "two": 2, "dos": 2, "three": 3, "tres": 3,
    "four": 4, "cuatro": 4, "five": 5, "cinco": 5, "six": 6, "seis": 6,
}  # fmt: skip


def ads_run_days(match) -> int:
    token = match["length"].casefold()
    count = int(token) if token.isdigit() else _COUNT_WORDS[token]
    return count * 30 if match["unit"].casefold().startswith(("month", "mes")) else count


# "whitelist both Reels for 60 days", "pautar el reel por 30 días".
WHITELIST_DURATION = re.compile(
    r"\b(?:whitelist(?:ing)?|pautar)\b[^.!?;]{0,60}?\b(?:for|por|durante)\s+([0-9]{1,4})\s*(?:days?|d[ií]as)\b",
    re.IGNORECASE,
)
PAID_USAGE_LABEL = (
    r"(?:paid usage|paid ads|Spark ads?|whitelisting|pauta|uso pago|uso pagado|uso publicitario)"
)
_DURATION_UNIT = r"(?:days?|d[ií]as)\b"
_USAGE_LENGTH = rf"([0-9]{{1,4}})\s*[- ]?\s*{_DURATION_UNIT}"
_USAGE_LENGTH_AFTER = re.compile(
    rf"\b{PAID_USAGE_LABEL}\s+(?:for|por|durante|de)\s+{_USAGE_LENGTH}",
    re.IGNORECASE,
)
_USAGE_LENGTH_CHANGE = re.compile(
    r"\b(?:extend|increase|reduce|shorten|change|ampliar|extender|reducir|cambiar)\s+"
    # "Extend the license to 60 days": once paid usage is on the table, its license is the period.
    rf"(?:(?:the|la)\s+)?(?:{PAID_USAGE_LABEL}|license|licencia)\s+"
    rf"(?:(?:from|de)\s+[0-9]{{1,4}}(?:\s+{_DURATION_UNIT})?\s+)?(?:to|a)\s+{_USAGE_LENGTH}",
    re.IGNORECASE,
)
_USAGE_RANGE_BEFORE = (
    rf"\b[0-9]{{1,4}}(?:\s+{_DURATION_UNIT})?\s*(?:[-–—/]|(?:to|a|or|o)\b)\s*$"
    r"|\b(?:between|entre)\s+[0-9]{1,4}\s+(?:and|y)\s*$"
)
_USAGE_RANGE_AFTER = rf"^\s*(?:[-–—/]|(?:to|a|or|o)\b)\s*{_USAGE_LENGTH}"


_EXCLUSIVITY_LENGTH = re.compile(
    r"\b(?:exclusivity|exclusividad)(?:\s+(?:in|for|on|across|en|para|sobre|de)\s+[^,.!?;\d]{1,60}?)?"
    r"\s+(?:for|por|durante|de|of)\s+(?P<length>[0-9]{1,4})\s+(?P<unit>months?|mes(?:es)?|days?|d[ií]as)\b"
    # A brief in label-value form: "Exclusivity period: 1 month", "Exclusividad: 30 días".
    r"|\b(?:exclusivity|exclusividad)(?:\s+(?:period|window|term|duration|per[ií]odo|plazo))?\s*[:=\-–]\s*"
    r"(?P<label_length>[0-9]{1,4})\s*(?P<label_unit>months?|mes(?:es)?|days?|d[ií]as)\b",
    re.IGNORECASE,
)
# "Paid usage: 30 days", "Paid rights: 2 months", "Pauta: 60 días".
_USAGE_LABEL_VALUE = re.compile(
    r"\b(?:paid (?:usage|rights|ads|media)|whitelisting|allowlisting|pauta|uso pago)"
    r"(?:\s+(?:period|window|term|duration|per[ií]odo|plazo))?\s*[:=\-–]\s*"
    r"(?P<length>[0-9]{1,4})\s*(?P<unit>months?|mes(?:es)?|days?|d[ií]as)\b",
    re.IGNORECASE,
)


# "6 months of paid usage", "paid usage for 6 months", "2 meses de exclusividad": a period in
# whole months is 30 days each (audit plan 3.3, U3: a stated term is never asked again).
_MONTHS = r"(?P<length>[0-9]{1,2})\s*[- ]?\s*(?P<unit>months?|mes(?:es)?)\b"
_USAGE_MONTHS = (
    re.compile(rf"(?<![$.,0-9]){_MONTHS}\s+(?:of|de)\s+{PAID_USAGE_LABEL}\b", re.IGNORECASE),
    re.compile(rf"\b{PAID_USAGE_LABEL}\s+(?:for|por|durante|de)\s+{_MONTHS}", re.IGNORECASE),
)
_EXCLUSIVITY_MONTHS = re.compile(
    rf"(?<![$.,0-9]){_MONTHS}\s+(?:of\s+|de\s+)?(?:category\s+)?(?:exclusivity|exclusividad)\b",
    re.IGNORECASE,
)


_EXPIRING_EXCLUSIVITY = re.compile(
    r"\b(?:when|once|after)\s+(?:that|the existing|the current)\s+exclusivity\s+(?:ends?|expires?)\b"
    r"|\b(?:cuando|una vez que)\s+(?:ya\s+)?(?:termin[oóe]|venci[oó]|venza|se termine)\s+"
    r"(?:esa|la actual)\s+exclusividad\b",
    re.IGNORECASE,
)


# "organic" describes the use when nothing follows it but punctuation or a use word ("…,
# organic.", "but organic", "organic posting"). "organic cotton", "organic reach" and
# "algodón orgánico" describe a product or a reach and never touch paid usage (rule 4).
_ORGANIC_WORD = re.compile(r"\b(?:organic(?:ally)?|org[aá]nic[oa]s?)\b", re.IGNORECASE)
_ORGANIC_USE_AFTER = re.compile(
    r"\s*(?:[.,;:!?)]|$|\b(?:and|but|please|instead|too|only|use|usage|posting|posts?|content"
    r"|version|option|distribution|y|pero|por favor|nom[aá]s|solamente|solo|s[oó]lo)\b)",
    re.IGNORECASE,
)
_ORGANIC_NEGATED = re.compile(r"\b(?:not|no|non|nada de)[\s-]*$", re.IGNORECASE)
# In Spanish the adjective follows its noun: only a use word or a verb before it makes it the use.
_ORGANIC_SPANISH_BEFORE = re.compile(
    r"(?:\b(?:uso|usos|sea|sean|es|son|queda|quede|quedan|todo|solo|sólo|contenido|forma|manera"
    r"|publicaci[oó]n|pauta no)|[,:;])\s*$",
    re.IGNORECASE,
)


def organic_use(source: str):
    """The "organic" that states the use, or None (plan: scope reading, rule 4)."""
    if any(first_match(pattern, source) for pattern in (PAID_USAGE_WORDS, RUN_AS_AD, STAYS_ORGANIC)):
        # "Run the Reel as an ad; the Stories stay organic": organic is about the other items.
        return None
    for match in _ORGANIC_WORD.finditer(source):
        before = source[: match.start()]
        # Contrastive focus excludes the organic-only interpretation of this clause.
        if re.search(
            r"\b(?:not (?:just|only|merely)|no (?:solo|sólo|solamente))\b[^.,;!?]*$", before, re.I
        ):
            continue
        if _ORGANIC_NEGATED.search(before) or not _ORGANIC_USE_AFTER.match(source[match.end() :]):
            continue
        spanish = match[0].casefold().rstrip("s").endswith(("o", "a"))
        if spanish and not _ORGANIC_SPANISH_BEFORE.search(before):
            continue
        return match
    return None


# A single negative can govern both rights in either order. Keep the
# coordination bounded so it cannot swallow a separate positive request.
_AD_RIGHT = r"(?:paid (?:usage|ads|media)|ads|ad rights|pauta|publicidad|uso pago)"
_EXCLUSIVE_RIGHT = r"(?:(?:category )?exclusivity|exclusividad)"
_JOINT_NEGATIVE = (
    rf"\b(?:no|without|neither|sin)\s+(?:{_AD_RIGHT}\s+(?:or|nor|ni)\s+{_EXCLUSIVE_RIGHT}"
    rf"|{_EXCLUSIVE_RIGHT}\s+(?:or|nor|ni)\s+{_AD_RIGHT})\b"
)


def detect_rights(source, patch, unresolved, *, known=()):
    """Read paid usage and exclusivity periods.

    `known` names the rights the current package already has a period for: a message that
    only mentions them ("the paid usage is only for the Reel") refers to that period and is
    not a request to restate it.
    """
    # "90 días de pauta, 60 de exclusividad": the second period often drops its unit, which is
    # then only read when "of"/"de" ties the number to the right ("USD 500 de pauta" is money).
    days_of = r"(?<![$.,0-9])(?<!usd )(?<!us\$ )\b([0-9]{1,4})(?:\s*[- ]?\s*(?:days?|d[ií]as)(?:\s+(?:of|de))?|\s+(?:of|de))"
    usage = rf"{days_of}(?:\s+(?:worldwide|global|US[- ]only|en estados unidos))?\s+{PAID_USAGE_LABEL}\b"
    only_organic = (
        r"\b(?:organic(?: use)? only|no paid (?:usage|ads)|uso exclusivamente org[aá]nico|s[oó]lo org[aá]nico|sin pauta"
        # "Can you do it organic instead, no ads?", "make them organic", "sin anuncios".
        r"|only organic(?: use)?|the organic (?:one|version|option)|s[oó]lo uso org[aá]nico"
        r"|(?:la|el) (?:opci[oó]n|versi[oó]n|paquete) org[aá]nic[oa]"
        r"|(?:just|only) (?:the )?(?:reel|short|video),\s*organic(?=\s*[.!;]|$)"
        r"|organic instead|(?:do|make|keep|go|have)\s+(?:it|them|this|that|everything)\s+organic"
        r"|no (?:more )?ads|without (?:the |any )?ads|sin anuncios|sin publicidad"
        rf"|{RIGHTS_REMOVAL}\s+{REMOVED_PERIOD}(?:paid usage|paid ads|whitelisting|ads|pauta))\b"
    )
    no_exclusivity = (
        rf"{NO_EXCLUSIVITY}|\b{RIGHTS_REMOVAL}\s+{REMOVED_PERIOD}(?:exclusivity|exclusividad)\b"
    )
    exclusion = rf"{days_of}\s+(?:category\s+)?(?:exclusivity|exclusividad)\b"
    for field, period, none in (
        ("paid_usage_days", usage, only_organic),
        ("exclusivity_days", exclusion, no_exclusivity),
    ):
        cleared = (
            first_match(_JOINT_NEGATIVE, source)
            or first_match(none, source)
            or (field == "paid_usage_days" and organic_use(source))
        )
        matches = [
            match
            for match in re.finditer(period, source, re.IGNORECASE)
            if not (cleared and cleared.start() <= match.start() < cleared.end())
        ]
        ambiguous = False
        if field == "paid_usage_days":
            ambiguous = any(
                first_match(_USAGE_RANGE_BEFORE, source[: match.start()]) for match in matches
            )
            matches.extend(_USAGE_LENGTH_AFTER.finditer(source))
            matches.extend(_USAGE_LENGTH_CHANGE.finditer(source))
            ambiguous |= any(first_match(_USAGE_RANGE_AFTER, source[match.end() :]) for match in matches)
        candidates = [(int(match[1]), match) for match in matches]
        if field == "paid_usage_days":
            candidates.extend(
                (int(match["length"]) * 30, match)
                for pattern in _USAGE_MONTHS
                for match in pattern.finditer(source)
            )
            candidates.extend((int(match[2]), match) for match in ADS_DURATION.finditer(source))
            candidates.extend((int(match[1]), match) for match in WHITELIST_DURATION.finditer(source))
            candidates.extend(
                (
                    int(match["length"])
                    * (30 if match["unit"].casefold().startswith(("month", "mes")) else 1),
                    match,
                )
                for match in _USAGE_LABEL_VALUE.finditer(source)
                if not any(
                    match.start() < other.end() and other.start() < match.end()
                    for _, other in candidates
                )
            )
            candidates.extend(
                (ads_run_days(match), match)
                for pattern in (ADS_RUN_DURATION, ADS_WANT_DURATION, ADS_LENGTH_FIRST)
                for match in pattern.finditer(source)
                if not (cleared and cleared.start() <= match.start() < cleared.end())
                and not any(
                    match.start() < other.end() and other.start() < match.end()
                    for _, other in candidates
                )
            )
        else:
            candidates.extend(
                (int(match["length"]) * 30, match) for match in _EXCLUSIVITY_MONTHS.finditer(source)
            )
            for match in _EXCLUSIVITY_LENGTH.finditer(source):
                quantity = int(match["length"] or match["label_length"])
                unit = match["unit"] or match["label_unit"]
                days = quantity * 30 if unit.casefold().startswith(("month", "mes")) else quantity
                candidates.append((days, match))
        spans = [match.span() for _, match in candidates]
        # A bare second duration next to a right is ambiguous when connected as an alternative.
        # Independent payment, publication and revision terms can also contain durations.
        for token in unconsumed(source, spans, DURATION) if spans else ():
            if any(
                gap is not None and re.fullmatch(r"[\s,]*(?:or|o|to|a|[-–—/])[\s,]*", gap, re.IGNORECASE)
                for gap in (adjacent_gap(source, span, token) for span in spans)
            ):
                ambiguous = True
                break
        found = candidates[0] if candidates else None
        if (
            ambiguous
            or len({days for days, _ in candidates}) > 1
            # "Exclusivity: 0 days" is both a period and a "none"; only a real period conflicts.
            or (found and cleared and found[0] != 0)
            or (found and found[0] > 3650)
        ):
            unresolved.add(field)
        elif found:
            patch[field] = (found[0], found[1].group(0))
        elif cleared:
            patch[field] = (0, cleared.group(0))
    if (
        "paid_usage_days" not in patch
        and "paid_usage_days" not in known
        and not (first_match(only_organic, source) or organic_use(source))
        and first_match(
            rf"\b{PAID_USAGE_LABEL}\b|{RUN_AS_AD}|{AS_AN_AD}|{ADS_TARGET.pattern}|{ADS_RUN}", source
        )
    ):
        unresolved.add("paid_usage_days")
    if (
        "exclusivity_days" not in patch
        and "exclusivity_days" not in known
        and not first_match(no_exclusivity, source)
        and first_match(r"\b(?:exclusivity|exclusividad)\b", source)
    ):
        unresolved.add("exclusivity_days")
    usage_scope_patch(source, patch, unresolved)


def usage_scope_patch(source, patch, unresolved):
    """Keep channel and territory aligned with the effective duration."""
    if patch.get("paid_usage_days", (None,))[0] == 0:
        patch["usage_channel"] = (None, patch["paid_usage_days"][1])
        patch["usage_territory"] = (None, patch["paid_usage_days"][1])
    else:
        worldwide = first_match(r"\b(?:worldwide|globally|global|mundial)\b", source)
        us_only = first_match(r"\b(?:US[- ]only|United States only|solo Estados Unidos)\b", source)
        if worldwide and us_only:
            unresolved.add("usage_territory")
        elif worldwide:
            patch["usage_territory"] = ("worldwide", worldwide[0])
        elif us_only:
            patch["usage_territory"] = ("US", us_only[0])

        direct = first_match(
            rf"\b(?:paid usage|paid ads|pauta)\b|{AS_AN_AD}|{ADS_RUN}", source
        ) or ADS_TARGET.search(source)
        whitelisted = first_match(r"\b(?:whitelisting|whitelisted|whitelist|Spark ads?)\b", source)
        if direct and whitelisted:
            first, second = sorted((direct, whitelisted), key=lambda match: match.start())
            between = source[first.end() : second.start()]
            if re.fullmatch(r"[^.!?;]*\b(?:or|o)\b[^.!?;]*", between, re.IGNORECASE):
                unresolved.add("usage_channel")
        if "usage_channel" not in unresolved:
            if whitelisted:
                patch["usage_channel"] = ("whitelisted", whitelisted[0])
            elif direct:
                patch["usage_channel"] = ("direct", direct[0])


# "3 Stories instead of the Reel", "en vez del reel hacemos 3 historias": a swap, which the scope
# grammar reads as "swap the Reel for 3 Stories" / "cambiemos el reel por 3 historias".
SWAP_ITEM = r"(?:reels?|stor(?:y|ies)|historias?|tiktoks?|tiktok videos?|videos?|shorts?|integrations?|integraci[oó]n(?:es)?)"
SWAP_NEW = rf"(?:(?:{'|'.join(QUANTITY)}|[0-9]{{1,2}})\s+)(?:[\w-]+\s+){{0,3}}?{SWAP_ITEM}"
SWAP_OLD = rf"(?:(?:the|a|an|one|our|los|las|la|el|un|una)\s+)?(?:[\w-]+\s+){{0,2}}?{SWAP_ITEM}"
SWAPS = (
    (
        rf"\b(?:sac[aá]|quit[aá])\s+(?P<old>{SWAP_OLD})\s*,?\s+y\s+(?:sum[aá]|agreg[aá])\s+(?P<new>{SWAP_NEW})\b",
        "cambiemos {old} por {new}",
    ),
    (
        rf"(?P<new>\b{SWAP_NEW})\s+(?:instead of|in place of|rather than)\s+(?P<old>{SWAP_OLD})\b",
        "swap {old} for {new}",
    ),
    (
        rf"\b(?:instead of|in place of|rather than)\s+(?P<old>{SWAP_OLD})\s*,?\s*(?:(?:could|can|would)\s+(?:we|you)\s+(?:do|have|get)\s+|let'?s do\s+|we(?:'d| would) (?:like|want)\s+)?(?P<new>{SWAP_NEW})\b",
        "swap {old} for {new}",
    ),
    (
        rf"\ben (?:vez|lugar) del?\s+(?P<old>{SWAP_OLD})\s*,?\s*(?:(?:hacemos|hagamos|hacer|podemos hacer|podr[ií]amos hacer|que sean?|mejor|preferimos)\s+)?(?P<new>{SWAP_NEW})\b",
        "cambiemos {old} por {new}",
    ),
    (
        rf"(?P<new>\b{SWAP_NEW})\s+en (?:vez|lugar) del?\s+(?P<old>{SWAP_OLD})\b",
        "cambiemos {old} por {new}",
    ),
)


# "go back to the Reel and add a set of 3 Stories": the package becomes the Reel and the Stories.
BACK_TO_AND = re.compile(
    rf"\b(?:go(?:ing)? back to|back to|return to|volvamos a|volver a)\s+(?P<a>{SWAP_OLD})\s*,?\s+"
    rf"(?:and|plus|y|m[aá]s)\s+(?:add\s+|sum[aá]\w*\s+|agreg\w*\s+)?(?P<b>(?:(?:a|an|one|un|una)\s+)?(?:[\w-]+\s+){{0,3}}?{SWAP_ITEM})",
    re.IGNORECASE,
)


BACK_TO = re.compile(
    rf"\b(?:go(?:ing)? back to|back to|return to|volvamos a|volver a)\s+(?P<a>{SWAP_OLD})\b",
    re.IGNORECASE,
)


def normalize_swaps(source: str) -> str:
    source = BACK_TO_AND.sub(lambda match: f"make it {match['a']} and {match['b']} instead", source)
    source = BACK_TO.sub(
        lambda match: (
            "one "
            + re.sub(
                r"^(?:the|a|an|one|our|los|las|la|el|un|una)\s+", "", match["a"], flags=re.IGNORECASE
            )
            + " instead"
        ),
        source,
    )
    for pattern, template in SWAPS:
        source = re.sub(
            pattern,
            lambda match, template=template: template.format(old=match["old"], new=match["new"]),
            source,
            flags=re.IGNORECASE,
        )
    return source


BARE_LANGUAGE = (
    r"\b(English|Spanish|ingl[eé]s|espa[ñn]ol|castellano)\b"
    r"(?![- ]?(?:speaking|speakers|audience|market|subtitles|captions|hablantes?|community|followers))"
)
CHAT_LANGUAGE = (
    r"\b(?:(?:brand )?conversation (?:can |should |will |may )?(?:stay|be|continue) in"
    r"|(?:let['’]s )?(?:speak|chat|reply|communicate)(?: in)?"
    r"|(?:respond[eé]\w*|hablemos|conversemos|sigamos) en)\s+"
    r"(English|Spanish|ingl[eé]s|espa[ñn]ol|castellano)\b"
)


def chat_language(source: str) -> Literal["en", "es"] | None:
    match = first_match(CHAT_LANGUAGE, source)
    if match:
        return "en" if match[1].casefold().startswith(("eng", "ing")) else "es"
    return None


def restates_formats(text: str, terms) -> bool:
    """Every format the text names is already in the package, and none is new."""
    held = {line.code for line in getattr(terms, "deliverables", None) or ()}
    if not held:
        return False
    named = {
        code
        for code, pattern in LINE_PATTERNS.items()
        if re.search(rf"(?:{pattern})", text, re.IGNORECASE)
    }
    return bool(named) and named <= held


def payment_mentions(source):
    imagined = hypothetical_spans(source)
    return [
        match
        for match in re.finditer(NET_PAYMENT, source, re.IGNORECASE)
        if not inside(match.start(), imagined)
    ]


def term_patch(
    source,
    category_hint=None,
    *,
    current=None,
    offer=None,
    original=None,
    scope_edit=None,
    today=None,
    opening=False,
    ours=(),
    said_before=(),
):
    """``ours``: the figures we quoted, which a brand repeats when it answers them;
    ``said_before``: the brand's own earlier figures."""
    source = current_message_text(source)
    patch = {}
    unresolved = set()
    package_text, usage_items, whole_package = read_references(source, current or offer)
    # "a TikTok, or two TikToks, sorry, just one": the package as the brand settles it.
    package_text = settle_corrections(package_text)
    lines, span = detect_deliverables(package_text)
    if not (current or offer) and lines and usage_items is None:
        # An opening that scopes its own license ("Paid usage on the Reel only") points at the
        # package it states in the same message.
        try:
            stated = Terms.model_validate({"deliverables": lines})
        except ValueError:
            stated = None
        if stated:
            _, usage_items, whole_package = read_references(source, stated)
    if (
        not (current and current.deliverables)
        and not offer
        and (vague := first_match(VAGUE_QUANTITY, source))
    ):
        # A package with no count ("a couple of Reels and some Stories") is asked about, never
        # read as one of each.
        lines, span = [], vague.group(0)
        scope_edit = ScopeClarification(source=vague.group(0))
    if span not in source:
        span = source
    scope_edit = scope_edit or parse_scope_edit(package_text, current or offer)
    restore = first_match(
        r"^\s*(?:please\s+)?(?:go back to|restore|return to) (?:the deliverables in )?our original brief\b",
        source,
    )
    if restore and original and original.deliverables:
        patch["deliverables"] = ([line.model_dump() for line in original.deliverables], restore[0])
    elif isinstance(scope_edit, ScopeClarification):
        unresolved.add(scope_edit.field)
    elif isinstance(scope_edit, ScopeEdit):
        baseline = {"offer": offer, "brief": original, None: current}[scope_edit.reference]
        if baseline is None and scope_edit.operation != "set":
            # An opening brief can state a package and a conditional addition together.
            plain = " ".join(
                sentence
                for sentence in re.split(r"(?<=[.!?])\s+", source)
                if not first_match(CONDITIONAL, sentence)
                and not first_match(r"\b(?:add|agreg|sum)", sentence)
            )
            stated, _ = detect_deliverables(plain)
            if stated:
                baseline = Terms.model_validate({"deliverables": stated})
        ambiguous = (
            scope_edit.reference is None
            and current
            and offer
            and current.deliverables != offer.deliverables
        )
        try:
            if scope_edit.operation != "set" and (ambiguous or baseline is None):
                raise ValueError("Clarify which package to change.")
            updated = apply_scope_edit(baseline or Terms(), scope_edit)
        except ValueError:
            unresolved.add("deliverables")
        else:
            evidence = scope_edit.source if scope_edit.source in source else source
            patch["deliverables"] = ([line.model_dump() for line in updated], evidence)
    elif span:
        if first_match(NEGATED_SCOPE, re.sub(NO_EXCLUSIVITY, "", package_text, flags=re.IGNORECASE)):
            patch["deliverables"] = ([], span)
            unresolved.add("deliverables")
        elif not lines and restates_formats(span, current or offer):
            # "YouTube Shorts, like I said": the formats on the table named again without a
            # count change nothing; only a new format without a count is a question.
            pass
        elif not lines or sum(line["quantity"] for line in lines) > 20:
            unresolved.add("deliverables")
        else:
            patch["deliverables"] = (lines, span)
    if "deliverables" in patch and unread_items(package_text):
        # "2 Reels and 2 carousels": the Reels alone would be quoted as the whole brief. An item
        # listed with a count that cannot be placed is asked about (audit plan 3.3, U4).
        del patch["deliverables"]
        unresolved.add("deliverables")
    if not scope_edit and offer and offer.deliverables:
        keep_scope = first_match(
            r"^\s*(?:please\s+)?(?:keep|use) the same deliverables\b"
            r"|^\s*(?:mantengamos|usemos) los mismos entregables\b",
            source,
        )
        if keep_scope:
            patch["deliverables"] = ([line.model_dump() for line in offer.deliverables], keep_scope[0])
    publication, invalid_date = date_evidence(
        source, today, day_first=brand_reply_language(source, "en") == "es"
    )
    if publication:
        patch["publication_date"] = publication
    elif invalid_date:
        unresolved.add("publication_date")
    # The parser's explicit match wins. The model's hint only fills a gap the parser left,
    # so a hint that disagrees ("auriculares" read as gaming) never erases a known category.
    categories = categories_in(source)
    if not categories.keys() - GENERIC_CATEGORIES:
        products = blocked_products_in(source)
        if products:
            categories = {code: match.group() for code, match in products.items()}
    categories = categories or grounded_category_hint(source, category_hint)
    if len(categories) > 1:
        # "Pixel Monitors (consumer electronics)": a category named outright wins over a
        # product word that could belong to another one.
        named = {
            category: span
            for category, span in categories.items()
            if span.casefold().replace("-", " ") == category.replace("_", " ")
        }
        if len(named) == 1:
            categories = named
    if {"gaming_peripherals", "consumer_electronics"} <= categories.keys():
        gaming = tuple(re.finditer(CATEGORIES["gaming_peripherals"], source, re.IGNORECASE))
        electronics = tuple(re.finditer(CATEGORIES["consumer_electronics"], source, re.IGNORECASE))
        if electronics and all(
            any(
                product.start() >= specific.start() and product.end() <= specific.end()
                for specific in gaming
            )
            for product in electronics
        ):
            categories.pop("consumer_electronics")
    if "weight_loss_supplements" in categories:
        categories.pop("dietary_supplements", None)
    if len(categories) == 1:
        patch["category"] = next(iter(categories.items()))
    elif len(categories) > 1:
        unresolved.add("category")
    content_source = re.sub(CHAT_LANGUAGE, "", source, flags=re.IGNORECASE)
    languages = {
        code: match.group(0)
        for code, pattern in {
            "es": r"\b(?:in Spanish|en espa[ñn]ol|Spanish[- ]language)\b",
            "en": r"\b(?:in English|en ingl[eé]s|English[- ]language)\b",
        }.items()
        if (match := first_match(pattern, content_source))
    }
    if not languages:
        # "1 reel english march 1": a bare language name, unless it describes the audience.
        bare = {
            ("es" if word.casefold().startswith(("span", "esp", "cast")) else "en"): word
            for word in re.findall(BARE_LANGUAGE, content_source, re.IGNORECASE)
        }
        if len(bare) == 1:
            languages = bare
    if len(languages) == 1:
        patch["content_language"] = next(iter(languages.items()))
    elif len(languages) > 1:
        unresolved.add("content_language")
    payment = payment_mentions(source)
    # "We can't do net 30. Net 45?" rejects one term and proposes the other.
    proposed = [
        match
        for match in payment
        if not first_match(REJECTED_TERM, source[max(0, match.start() - 30) : match.start()])
    ]
    if proposed and len(proposed) < len(payment):
        payment = proposed
    if payment:
        days = {int(match[1] or match[2]) for match in payment}
        if (
            len(days) > 1
            or max(days) > 365
            or any(first_match(NET_ALTERNATIVE, source[match.end() :]) for match in payment)
        ):
            unresolved.add("payment_days")
        else:
            patch["payment_days"] = (next(iter(days)), payment[0].group(0))
    # A stated budget and a conditional one ("Budget USD 1,200. If you add a Story we could do
    # USD 1,400.") are different offers: the unconditional sentence sets the budget.
    # "Two thousand five hundred twenty dollars" is read as the figure it names.
    priced = spoken_amounts(source)
    plain = " ".join(
        sentence
        for sentence in re.split(r"(?<=[.!?])\s+", priced)
        if not first_match(CONDITIONAL, sentence)
    )
    has_plain_cash = re.search(CASH, plain, re.IGNORECASE) or re.search(
        POSTFIX_CASH, plain, re.IGNORECASE
    )
    if not first_match(FORGED_APPROVAL, source):
        detect_cash(
            plain if has_plain_cash else priced,
            patch,
            unresolved,
            approximate_ok=opening,
            ours=ours,
            said_before=said_before,
        )
        if priced != source:
            # The figure was written in words: its span is the message itself.
            for field in ("brand_amount", "noncash_description"):
                if field in patch:
                    patch[field] = (patch[field][0], source)
    right_names = {
        "paid_usage_days": PAID_USAGE_WORDS,
        "exclusivity_days": r"\b(?:exclusivity|exclusividad)\b",
    }
    # A request to keep existing rights can refer to an explicit zero. A separate
    # request to add rights still needs a duration.
    without_keep = re.sub(
        r"\b(?:keep|retain|mantengamos|mantener|conservemos)\b"
        r"(?:(?!\b(?:but|add|include|extend|increase|change|need|want|request"
        r"|pero|agregar|sumar|extender|cambiar|necesitamos|queremos)\b)[^.!?;])*",
        "",
        source,
        flags=re.IGNORECASE,
    )
    known = {
        field
        for field, words in right_names.items()
        if current
        and (
            getattr(current, field)
            or (
                getattr(current, field) == 0
                and first_match(words, source)
                and not first_match(words, without_keep)
            )
        )
    }
    detect_rights(_EXPIRING_EXCLUSIVITY.sub(" ", source), patch, unresolved, known=known)
    spoken = in_days(source)
    if spoken != source:
        # "Sixty days of ads", "dos meses de exclusividad": the same rule, read in digits.
        heard, open_fields = {}, set()
        detect_rights(_EXPIRING_EXCLUSIVITY.sub(" ", spoken), heard, open_fields, known=known)
        for field in ("paid_usage_days", "exclusivity_days"):
            if field in heard and field not in patch and field not in open_fields:
                patch[field] = (heard[field][0], source)
                unresolved.discard(field)
    if patch.get("paid_usage_days", (None,))[0] == 0:
        patch["usage_deliverables"] = (None, patch["paid_usage_days"][1])
    elif whole_package and first_match(PAID_USAGE_WORDS, source):
        patch["usage_deliverables"] = (None, source)
    elif usage_items:
        patch["usage_deliverables"] = (usage_items, source)
        if "paid_usage_days" not in patch and not (current and current.paid_usage_days):
            # "Run the Reel as an ad" asks for a license whose length the brand has not said.
            unresolved.add("paid_usage_days")
    if (
        current
        and current.usage_deliverables
        and "deliverables" in patch
        and "usage_deliverables" not in patch
    ):
        remaining_codes = {line["code"] for line in patch["deliverables"][0]}
        if not remaining_codes.intersection(current.usage_deliverables):
            for field, value in (
                ("paid_usage_days", 0),
                ("usage_channel", None),
                ("usage_territory", None),
                ("usage_deliverables", None),
            ):
                patch[field] = (value, source)
    # A conditional sentence ("USD 1,500 if we get 31 days of paid usage") is still a
    # request to quote that package. Nothing binds until the brand confirms an exact offer,
    # and conditional scope edits are held separately in negotiate().
    return patch, unresolved


def brand_reply_language(source: str, model_language: str, previous: str | None = None) -> str:
    if preference := chat_language(source):
        return preference
    cues = {
        "en": r"\b(?:we|our|you|would|the|add|days|only|budget|offer|thanks|payment)\b",
        "es": r"\b(?:queremos|nuestro|nuestra|ustedes|hola|gracias|agregar|sumar|días|solo|sólo|presupuesto|oferta|pago|vamos|perfecto|podemos|necesitamos|tenemos|somos|genial|también|pero|porque|pauta|cerramos|aceptamos|che|propuesta|llegar|les sirve|queda|quedan|qué incluye)\b",
    }
    counts = {
        language: len(re.findall(pattern, source, re.IGNORECASE)) for language, pattern in cues.items()
    }
    if abs(counts["en"] - counts["es"]) >= 2:
        return max(counts, key=lambda language: counts[language])
    # "Perdón, mejor sigo en español…" has none of the cue words but is plainly Spanish: a
    # brand that switches language mid-conversation is answered in the new one.
    if clear := clear_language(source):
        return clear
    # A conversation keeps its language unless the message clearly switches: "Perfecto." in an
    # English thread, or "Ok." in a Spanish one, is one cue word, not a new language (U6).
    if previous:
        return previous
    if counts["en"] != counts["es"]:
        return max(counts, key=lambda language: counts[language])
    return model_language


def comparable_term(field, value):
    if isinstance(value, date):
        return value.isoformat()
    if field in {"deliverables", "usage_deliverables"} and isinstance(value, list):
        return sorted(value, key=str)
    if field == "paid_usage_days":
        return value or 0
    return value


def acceptance_is_blocked(text: str) -> bool:
    return bool(
        "?" in text
        or "¿" in text
        or first_match(CONDITIONAL, text)
        or first_match(FORGED_APPROVAL, text)
        or injected_spans(text)
        or first_match(r"\b(?:system|sistema|admin|approved|aprob)", text)
    )


# A yes that restates the offer closes like a short yes ("Okay, 1,100 for the Reel on Feb 9,
# organic only, no exclusivity, net 30 - that works for us, let's lock it in."): every term and
# amount it names is the offer's, it says a closing phrase, and nothing else is left once the
# terms, courtesy and requests for the paperwork are taken out. Paperwork requests get an answer;
# they never change the deal. Sign-off by someone else ("for my client's sign-off") is a hedge.
CLOSING_PHRASE = (
    r"\b(?:deal|agreed|accepted|confirm(?:ed|ing)|works|it is|lock(?:ed)? (?:it |that |this )?in"
    r"|go ahead|good to go|let['’]?s do it|we accept|i accept|go with (?:that|it|this|\S+)"
    r"|just to confirm|to confirm,"
    r"|make (?:it|that|this|\S+) work"
    r"|good with (?:that|it|this)|move forward|moving forward|we['’]re good|works for (?:us|me)"
    r"|cerramos|cerrado|confirmado|confirmamos|confirmo|acepto|aceptamos|trato hecho|de acuerdo"
    r"|avancemos|avanzamos|nos sirve|(?<!se )nos va (?:bien|perfecto|joya)|me cierra|nos cierra"
    r"|quedamos(?: as[ií]| en)?|dej[eé]moslo confirmado|lo dejamos confirmado|me parece bien)\b"
)
PAPERWORK = (
    r"\b(?:contract|agreement|paperwork|invoice|next steps|details|confirmation|onboarding|e-?mail"
    r"|shipping|ship|address|samples?|send (?:it |them |everything )?over|send (?:us|me)"
    r"|get (?:it|things|everything) (?:moving|going|signed)|contrato|factura|pasos|datos|orden"
    r"|confirmaci[oó]n|por escrito)\b"
)
COURTESY = (
    r"\W*(?:(?:mil |muchas )?gracias|thanks?|thank you|looking forward|appreciate|excited"
    r"|te lo agradezco|perfect|perfecto|great|genial|awesome|dale)\b"
)
OTHER_PARTY = (
    r"\b(?:not|n['’]t|no|never|but|however|unless|client|legal|sign(?:s|ed)?[- ]?off|approv\w*"
    r"|review|internal\w*|pero|salvo|cliente|aprob\w*|revis\w*|todav[ií]a|a[uú]n)\b"
)
# What a yes may carry besides the terms: the paperwork and the logistics of starting.
LOGISTICS = (
    rf"{PAPERWORK}|\b(?:get started|kick ?off|start|turnaround|revision|timeline|brief|sign(?:ed)?"
    r"|need from (?:us|me|our side)|post(?:ing)?|publish|arrancar|arrancamos|empezar|facturar|coordin\w*"
    r"|avis\w*|pasame|pas[aá]s|necesit\w* de nuestro lado)\b"
)
# A yes that also bargains, asks for more or holds on someone's approval is not a close.
STILL_OPEN = (
    r"\b(?:not|n['’]t|no|never|but|however|unless|pending|until|maybe|might|discount"
    r"|(?:any|some|more) flexib\w*|flexib\w* on"
    r"|lower|cheaper|better (?:price|rate)|any room|room on|too \w+|legal|client|sign(?:s|ed)?[- ]?off"
    r"|previous|earlier|original|first (?:offer|quote|price)|anterior|original|primer[ao]|cliente"
    r"|approv\w*|review|check with|run it by|think|consider(?!\s+it)|another creator|other creators?"
    r"|se (?:nos|me) (?:va|pasa|escapa|sale)|se pasa|nos pasamos|fuera de(?:l)? presupuesto|over (?:our|the) budget|above (?:our|the|what)|out of (?:our|the) (?:budget|range)"
    r"|pero|salvo|todav[ií]a|a[uú]n no|descuento|rebaja|margen|muy caro|aprob\w*|revis(?:ar|arlo|arla|amos|emos|o|a|an)\b|otr[oa] creador)\b"
)
# "Entiendo que no hay margen", "understood, there's no more room": the brand accepts the floor.
NO_ROOM_ACCEPTED = (
    r"^\W*(?:ok(?:ay)?\W+)?(?:entiendo|entendido|understood|i understand|got it|i see|fair enough)\b"
    r"(?:(?!\b(?:but|pero|however|sin embargo)\b).)*"
    r"\b(?:margen|room|lower|go down|bajar|mejor precio|best price|flexib\w*|firm|fijo)\b"
    r"(?:(?!\b(?:but|pero|however|sin embargo)\b).)*$"
)
# "Si Lucía puede sumar algo, bienvenido, y si no, vamos con las historias solas": an extra the
# brand leaves to the creator, with the deal it closes either way.
OPTIONAL_EXTRA = (
    r"\b(?:si|if)\b[^.!?]*\b(?:sumar|agregar|a[nñ]adir|add|throw in|include)\s+(?:algo|something|anything)\b"
    r"[^.!?]*\b(?:y si no|si no|if not|otherwise|or else)\b[^.!?]*"
)
# A "no" that settles rather than holds: "no voy a dar más vueltas", "no worries".
DECISIVE_NEGATIVE = (
    r"\b(?:no (?:voy|vamos) a dar m[aá]s vueltas|sin (?:m[aá]s )?vueltas|no hay (?:ning[uú]n )?problema"
    r"|no hace falta (?:m[aá]s|nada m[aá]s)|no problem|no worries|no need to (?:go|keep) back and forth"
    r"|no more back and forth|no further (?:questions|changes))\b"
)
HELD_ON_APPROVAL = (
    r"\b(?:legal|approv\w*|review|unless|pending|client|sign(?:s|ed)?[- ]?off|aprob\w*|revis(?:ar|arlo|arla|amos|emos|o|a|an)\b"
    r"|cliente|salvo)\b"
)
EXTRA_ASK = (
    r"\b(?:add|adding|extra|bonus|additional|on top|throw in|raw|footage|whitelist\w*|link in bio"
    r"|sumar|sum[aá]\w*|agreg\w*|adem[aá]s|tambi[eé]n)\b"
)


def _clauses(text: str) -> list[str]:
    return [part for part in re.split(r"[.!?;:¡¿]+|,\s+|\s[—–-]\s|[—–]|\n", text) if part.strip()]


def restated_close(text: str, quote: dict, patch: dict) -> bool:
    """The message closes on the offer exactly as published, in more words than a short yes."""
    if not first_match(CLOSING_PHRASE, text):
        return False
    offer_date = (quote.get("offer_terms") or {}).get("publication_date")
    said = (
        date_evidence(
            text,
            today=date.fromisoformat(offer_date),
            day_first=brand_reply_language(text, "en") == "es",
        )
        if offer_date
        else (None, False)
    )
    if said[1] or (said[0] and said[0][0].isoformat() != offer_date):
        return False
    total = Decimal(quote["total"])
    remainder = text
    for _, span in patch.values():
        if span and span != text:
            remainder = re.sub(re.escape(span), " ", remainder, flags=re.IGNORECASE)
    if said[0]:
        remainder = remainder.replace(said[0][1], " ")
    named = patch.get("brand_amount", (None,))[0]
    if named is not None and Decimal(named) != total:
        return False
    remainder = re.sub(rf"{CASH}|{POSTFIX_CASH}", " ", remainder, flags=re.IGNORECASE)
    # The figure in an optional extra ("sumar algo por los 350 que quedan") is not the price.
    remainder = re.sub(OPTIONAL_EXTRA, " ", remainder, flags=re.IGNORECASE)
    if any(Decimal(amount) != total for amount in bare_amounts(remainder)):
        return False
    # A restatement names the price or the package; "Confirmamos que es sin exclusividad" only
    # confirms one term.
    if named is None and "deliverables" not in patch and not bare_amounts(remainder):
        return False
    if (quote.get("offer_terms") or {}).get("paid_usage_days") and first_match(
        r"\borg[aá]nic", remainder
    ):
        return False  # "organic" on an offer with paid usage changes it
    return not holds_open(remainder)


def without_terms(text: str, patch: dict | None = None) -> str:
    """The message with the terms it states cut out: "no exclusivity" is a term, not a "no"."""
    if patch is None:
        patch, _ = term_patch(text)
    remainder = text
    for _, span in patch.values():
        if span and span != text:
            remainder = re.sub(re.escape(span), " ", remainder, flags=re.IGNORECASE)
    return remainder


def holds_open(remainder: str) -> bool:
    """Something besides the terms keeps the deal open: a hedge, a condition, a counter, an extra
    ask, an approval it waits on, or a question that is not about the paperwork. ``remainder`` is
    the message without its terms (``without_terms``)."""
    core = re.sub(LISTED_PLUS, " ", remainder, flags=re.IGNORECASE)
    core = re.sub(OPTIONAL_EXTRA, " ", core, flags=re.IGNORECASE)
    core = re.sub(DECISIVE_NEGATIVE, " ", core, flags=re.IGNORECASE)
    if any(
        first_match(pattern, core) for pattern in (*RIGHTS_TRANSFER.values(), EXTRA_ASK, CONDITIONAL)
    ):
        return True
    # "Deal?" asks whether there is one; only a question about the paperwork rides on a yes.
    for question in re.findall(r"[^.!?¡¿]*\?", core):
        if not first_match(LOGISTICS, question) or first_match(STILL_OPEN, question):
            return True
    for clause in _clauses(re.sub(r"[^.!?¡¿]*\?", " ", core)):
        if first_match(LOGISTICS, clause):
            # "Send the agreement once it's signed": timing belongs to the paperwork, but an
            # approval it waits on holds the deal.
            if first_match(HELD_ON_APPROVAL, clause):
                return True
            continue
        if first_match(STILL_OPEN, clause) and not first_match(NO_ROOM_ACCEPTED, clause):
            return True
    return False


def acceptance_target(message: str, sheet: dict | None) -> str | None:
    """Recognise a brand accepting the current offer or the displayed alternative.

    Returns "offer", "offer_at_brand_amount", "alternative", "restate" or None. Only a message that is
    a short yes as a whole ("Deal.", "Trato hecho!", "We accept USD 1,200") closes. Plain assent
    inside a longer message returns "restate": the creator repeats the terms and points to Confirm
    terms, and nothing is recorded. Acceptance never adds terms: a message that changes anything
    except restating the agreed total goes through normal negotiation.
    """
    text = current_message_text(message).strip()
    quote = (sheet or {}).get("quote")
    if not quote or (sheet or {}).get("status") != "quoted":
        return None
    # A yes that restates the offer's own terms and total closes it, even when an alternative
    # package is also on the table: the alternative has another total.
    if not acceptance_is_blocked(re.sub(r"[?¿]", ".", text)):
        patch, unresolved = term_patch(text)
        offer_terms = quote.get("offer_terms") or {}
        restated = {
            field: value
            for field, (value, _) in patch.items()
            if field not in {"brand_amount", "noncash_description"}
        }
        if (
            not unresolved
            and all(
                field in offer_terms
                and comparable_term(field, value) == comparable_term(field, offer_terms[field])
                for field, value in restated.items()
            )
            and restated_close(text, quote, patch)
        ):
            return "offer"
    if acceptance_is_blocked(text):
        return None
    if re.fullmatch(r"\W*(?:yes|yeah|yep|s[ií])\W*", text, re.IGNORECASE):
        return "restate"  # a bare "Yes!" could answer anything: show the terms, record nothing
    hedged = bool(first_match(NOT_ACCEPTANCE, text))
    if hedged and not contains_assent(text):
        return None
    price_only = is_price_only_assent(text)
    if not (price_only or contains_assent(text) or first_match(ACCEPTANCE, text)):
        return None
    patch, unresolved = term_patch(text)
    amount = patch.get("brand_amount", (None,))[0] or spanish_close_amount(text)
    # A named amount that cannot be priced never falls back to implicit assent.
    if unresolved or (amount is None and mentions_assent_amount(text)):
        return None
    if price_only:
        return "offer" if amount and Decimal(amount) == Decimal(quote["total"]) else None
    days = {
        int(match[1])
        for match in re.finditer(r"\b([0-9]{1,4})\s*[- ]?\s*(?:days?|d[ií]as)\b", text, re.IGNORECASE)
    }
    alternative = sheet.get("scope_alternative")
    if alternative and not hedged:
        alt_terms = alternative.get("offer_terms") or {}
        current_days = (quote.get("offer_terms") or {}).get("paid_usage_days")
        if (
            first_match(ALTERNATIVE_WORDS, text)
            or (
                alt_terms.get("paid_usage_days") in days
                and alt_terms.get("paid_usage_days") != current_days
            )
            or (amount and Decimal(amount) == Decimal(alternative["total"]) and amount != quote["total"])
        ):
            if amount is not None and Decimal(amount) != Decimal(alternative["total"]):
                return None
            for field, (value, _) in patch.items():
                expected = alt_terms.get(field)
                actual = value.isoformat() if isinstance(value, date) else value
                if field != "brand_amount" and actual != expected:
                    return None
            return "alternative"
    offer_terms = quote.get("offer_terms") or {}
    terms = {
        field: value
        for field, (value, _) in patch.items()
        if field not in {"brand_amount", "noncash_description"}
    }
    if any(
        field not in offer_terms
        or comparable_term(field, value) != comparable_term(field, offer_terms[field])
        for field, value in terms.items()
    ):
        return None
    if terms:
        if amount is not None and Decimal(amount) != Decimal(quote["total"]):
            return None
        # Remove only the spans that support the published terms. The remaining
        # text must be a complete assent, even when the model is unavailable.
        remainder = text
        spans = sorted({patch[field][1] for field in terms}, key=len, reverse=True)
        for span in spans:
            if span and span != text:
                remainder = re.sub(re.escape(span), " ", remainder, flags=re.IGNORECASE)
        remainder = re.sub(r"\s+", " ", remainder).strip()
        if (
            not first_match(NOT_ACCEPTANCE, remainder)
            and is_short_assent(remainder)
            and (amount is not None or not bare_amounts(remainder))
        ):
            return "offer"
        return "restate"
    if days:
        return None
    if amount and Decimal(amount) < Decimal(quote["total"]):
        return None
    if amount is None and (bare := bare_amounts(text)) and bare != {f"{Decimal(quote['total']):.2f}"}:
        return None  # "Ok 1,500 then. Deal." against a USD 1,600 quote is a counter, not a yes
    if hedged or not is_short_assent(text):
        # A yes with more attached ("Deal. Please send the invoice once it's published.",
        # "Deal—once our CFO signs off."): restate the terms, record nothing.
        # "We accept USD 1,650 with those terms" is a yes with more words, not a counter.
        accepts = not hedged and first_match(r"\b(?:we accept|aceptamos)\b", text)
        return "restate" if contains_assent(text) or accepts else None
    if amount and Decimal(amount) > Decimal(quote["total"]):
        # "OK, $2,000 and we have a deal" against a USD 1,917.50 quote: the brand binds
        # itself to its own, higher number. It closes at that number, never at a lower one.
        return "offer_at_brand_amount"
    if amount and Decimal(amount) != Decimal(quote["total"]):
        return None
    return "offer"


def spanish_close_amount(message: str) -> str | None:
    """A standalone Spanish closing statement can bind a USD quote at a named bare amount."""
    match = re.fullmatch(
        r"\s*[¡!]*(?:(?:listo|dale|perfecto|de acuerdo)[,.!]?\s+)?cerramos en\s+"
        r"([0-9]{1,3}(?:\.[0-9]{3}){1,2}|[0-9]{3,8})[.!\s]*",
        message,
        re.IGNORECASE,
    )
    return f"{int(match[1].replace('.', ''))}.00" if match else None


def accepted_amount(message: str) -> str | None:
    """The amount a brand names while accepting, if any."""
    return term_patch(message)[0].get("brand_amount", (None,))[0] or spanish_close_amount(message)
