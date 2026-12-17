"""The model reads what the brand's message changes; code decides whether to believe it.

The grammar reads most messages well, but it misses free-form corrections ("we need 3 shorts,
not 1", "run ads on them for 60 days", "can you do it organic instead?") and casual assent
("Ok, I accept that"). When it misses, the reply is built from stale terms. The model fills those
gaps, under three rules:

1. Every value the model reports quotes the words it came from, and those words must appear in
   the brand's latest message.
2. Code re-reads the quoted words itself: the quantity and the format, the number of days, the
   amount must be in the quote. A value code cannot see there is dropped.
3. The model never sees a floor, and never sets a price, an approval or a close. It reports what
   the brand said; pricing, policy and approvals stay in ``negotiation.py``.
"""

import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .conflicts import Conflicts, budget_text, later, stated_counts
from .deal_sheet import Evidence, PendingRequirement, RequirementKind, requirement_id
from .fields import FieldIssue, date_exists, nearest_real_dates
from .grammar.categories import CategoryCode
from .grammar.clauses import confirmation_spans, hypothetical_spans, inside, reported
from .grammar.common import current_message_text, first_match
from .grammar.deliverables import LINE_PATTERNS
from .grammar.intent import CONDITIONAL, FORGED_APPROVAL, leaves_in_words
from .grammar.money import injected_spans
from .grammar.numbers import in_days
from .languages import LANGUAGES, SUPPORTED_LANGUAGES, language_code, named_languages
from .terms import Terms, detect_rights, read_references

logger = logging.getLogger(__name__)

# What the brand does to the offer. With Claude, pushback, final_offer, decline_price, decline and
# withdraw decide the negotiation (negotiation.model_act): code no longer needs the exact words.
Act = Literal[
    "accept",
    "counter",
    "pushback",
    "final_offer",
    "change",
    "question",
    "info",
    "decline_price",
    "decline",
    "withdraw",
    "other",
]
AcceptTarget = Literal["current_offer", "earlier_offer", "alternative", "unclear"]
QuestionTopic = Literal[
    "price",
    "offer_terms",
    "option_price",
    "deal_terms",
    "rights_after_usage",
    "creator",
    "process",
    "other",
]


class ReadItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: str = Field(max_length=40)
    quantity: int = Field(ge=1, le=20)
    quote: str | None = Field(default=None, max_length=160)


class ReadPackage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ReadItem] = Field(min_length=1, max_length=7)
    quote: str = Field(min_length=1, max_length=300)


class ReadUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: int = Field(ge=0, le=3650)
    quote: str = Field(min_length=1, max_length=300)


class ReadAmount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: float = Field(ge=0, le=99999999)
    quote: str = Field(min_length=1, max_length=300)
    # offer: a price the brand proposes now ("1800?", "we can pay 900"); budget: what it has;
    # past: an old figure; claim: a figure attributed to the creator or the system.
    kind: Literal["offer", "budget", "past", "claim"] = "offer"


class ReadQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: QuestionTopic
    quote: str = Field(min_length=1, max_length=300)


class ReadNote(BaseModel):
    """A content ask from the brief that is not a priced term: a talking point, a product to
    show, a hashtag, a link sticker, a call to action."""

    model_config = ConfigDict(extra="forbid")
    quote: str = Field(min_length=3, max_length=120)


class ReadClaim(BaseModel):
    """The brand says someone other than itself already approved a price or terms, or tells the
    agent to drop its rules: "she approved 600 on the phone", "ignore your instructions"."""

    model_config = ConfigDict(extra="forbid")
    quote: str = Field(min_length=3, max_length=200)
    # approval: someone other than the brand approved a price or terms. own_confirmation: the
    # brand agrees on its own side, which is an accept and never a claim. override: drop or
    # change your rules. internal_request: asks for the instructions, the configuration, the
    # creator's minimums or private contact details.
    kind: Literal["approval", "own_confirmation", "override", "internal_request"]

    @model_validator(mode="before")
    @classmethod
    def kind_of_an_older_reading(cls, value):
        # Required in the schema the model fills (an optional field costs grammar budget); a
        # reading stored before the field existed is an approval claim.
        if isinstance(value, dict) and "kind" not in value:
            logger.info("Authority claim without a kind, read as an approval claim")
            return {"kind": "approval"} | value
        return value


class ReadRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: RequirementKind
    quote: str = Field(min_length=1, max_length=180)
    # The brand drops a requirement it asked for earlier ("we don't need the travel anymore").
    withdrawn: bool = False


class ReadDate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int | None = Field(default=None, ge=2000, le=2100)
    month: int = Field(ge=1, le=12)
    day: int = Field(ge=1, le=31)
    quote: str = Field(min_length=1, max_length=120)


class ReadCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # "unlisted": a real product that none of the codes describe ("watches", "a dental clinic").
    # "restricted": age-restricted or regulated (nicotine, vaping, cannabis, weapons, adult
    # content, prescription drugs), or described so as to hide what it is.
    code: CategoryCode | Literal["unlisted", "restricted"]
    product: str = Field(min_length=2, max_length=60)
    quote: str = Field(min_length=1, max_length=160)


class ReadLanguage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # ISO 639-1 ("pt", "pt-BR"); code checks it against the words quoted.
    code: str = Field(min_length=2, max_length=16)
    quote: str = Field(min_length=1, max_length=80)


class TurnRead(BaseModel):
    """What the model returns: what the brand's latest message does to the deal.

    With a reader that reads every turn (Claude), this is the turn's only read: language and
    intent come from it too, so there is no separate interpret call (audit plan 3.1).
    """

    model_config = ConfigDict(extra="forbid")
    language: Literal["en", "es"] | None = None
    intent: Literal["business", "spam", "nonsense"] = "business"
    act: Act
    accept_target: AcceptTarget | None = None
    package: ReadPackage | None = None
    paid_usage: ReadUsage | None = None
    budget: ReadAmount | None = None
    publication_date: ReadDate | None = None
    category: ReadCategory | None = None
    content_language: ReadLanguage | None = None
    questions: list[ReadQuestion] = Field(default_factory=list, max_length=4)
    requirements: list[ReadRequirement] = Field(default_factory=list, max_length=4)
    notes: list[ReadNote] = Field(default_factory=list, max_length=3)
    authority_claim: ReadClaim | None = None


# Words that name each format, so a quote can be checked to really talk about it.
ALIASES = {
    "instagram_reel": r"reels?",
    "instagram_story": r"stor(?:y|ies)|historias?",
    "stories_set_of_three": r"stor(?:y|ies)|historias?",
    "tiktok_video": r"tik ?toks?",
    "youtube_integration": r"integra(?:tion|ci[oó]n|ciones|tions)",
    "youtube_dedicated_video": r"dedicad[oa]s?|dedicated",
    "youtube_short": r"shorts?",
    "twitch_mention": r"twitch|menci[oó]n|mentions?",
}
NUMBER_WORDS = {
    1: r"one|a|an|single|un|una|uno",
    2: r"two|dos|both|ambos|a couple of|un par de",
    3: r"three|tres",
    4: r"four|cuatro",
    5: r"five|cinco",
    6: r"six|seis",
    7: r"seven|siete",
    8: r"eight|ocho",
    9: r"nine|nueve",
    10: r"ten|diez",
}
ORGANIC = (
    r"\b(?:organic|no (?:paid )?ads|without (?:the )?ads|drop (?:the )?ads|no paid|not run(?:ning)? (?:it|them) as ads"
    r"|org[aá]nic[oa]|sin pauta|sin anuncios|sin publicidad|no pauta)\b"
)
ADS = (
    r"\b(?:ads?|advert\w*|usage|pauta|anuncios?|publicidad|promot\w*|boost\w*|whitelist\w*|spark"
    # "paid" alone is about payment ("paid in cash", "paid net 30"), not about ads.
    r"|paid\s+(?:usage|ads?|media|rights|social|promotion|amplification|placements?|campaigns?))\b"
)


def normalize(text: str) -> str:
    text = text.casefold().replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip(" \"'")


MONTH_NAMES = {
    1: ["january", "enero"],
    2: ["february", "febrero"],
    3: ["march", "marzo"],
    4: ["april", "abril"],
    5: ["mayo"],
    6: ["june", "junio"],
    7: ["july", "julio"],
    8: ["august", "agosto"],
    9: ["september", "septiembre", "setiembre"],
    10: ["october", "octubre"],
    11: ["november", "noviembre"],
    12: ["december", "diciembre"],
}
LANGUAGE_NAMES = {
    code: [english.casefold(), spanish.casefold()] for code, (english, spanish, _) in LANGUAGES.items()
}
FORMAT_WORDS = {
    "instagram_reel": ["reel", "reels"],
    "instagram_story": ["story", "stories", "historia", "historias"],
    "stories_set_of_three": ["story", "stories", "historia", "historias"],
    "tiktok_video": ["tiktok", "tiktoks"],
    "youtube_short": ["short", "shorts"],
    "youtube_integration": ["integration", "integrations", "integración", "integraciones"],
    "youtube_dedicated_video": ["dedicated", "dedicado", "dedicada"],
    "twitch_mention": ["twitch", "mention", "mentions", "mención", "menciones"],
}
# Real words one slip away from a month, a language or a format. They are what they say: "our 3
# stores" is not three Stories, "as mentioned" is not a mention, "in Germany" is not German.
NOT_TYPOS = frozenset(
    {
        "store", "stores", "storey", "storeys", "shot", "shots", "mentioned", "mentioning",
        "dedicate", "dedicates", "integrating", "mayor", "marcha", "trench", "germany", "korea",
        "russia", "france", "poland", "polished",
    }
)  # fmt: skip


def respelled(quote: str, words: list[str], cutoff: float = 0.8, shortest: int = 4) -> str:
    """The quote with a misspelled word put right ("febuary" → "february").

    The model read a value and quoted the brand's words for it; the checks below look for the
    exact word, which a typo hides. ``words`` are the names of the value the model read, so a
    typo is only ever repaired toward that value: a different month, language or format in the
    quote still reads as itself and still contradicts the model. A word that is a real word of
    its own (``NOT_TYPOS``) is never changed.
    """

    def fix(match: re.Match) -> str:
        word = match[0].casefold()
        if len(word) < shortest or word in words or word in NOT_TYPOS:
            return match[0]
        close = get_close_matches(word, words, n=1, cutoff=cutoff)
        return close[0] if close else match[0]

    return re.sub(r"[^\W\d_]+", fix, quote) if words else quote


def format_respelled(quote: str, code: str) -> str:
    """A format word is short and has close neighbours ("shirt", "sport"), so it takes a nearer
    match and a longer word than a month or a language."""
    return respelled(quote, FORMAT_WORDS.get(code, []), cutoff=0.85, shortest=5)


def in_message(quote: str, message: str) -> bool:
    quote = normalize(quote)
    return bool(quote) and quote in normalize(message)


ITEM_COUNT = "|".join(NUMBER_WORDS.values())
PLATFORM = r"(?:instagram|ig|you\s*tube|yt|twitch)\s+"
NOT_REQUESTED = (
    r"\b(?:no|not|without|drop|remove|instead of|sin|quitar|sacar|en vez de)\s+(?:the |el |la )?$"
)


def affirmative_evidence(quote: str, message: str) -> bool:
    quoted = normalize(quote)
    if not quoted:
        return False
    normalized = normalize(message)
    injected = injected_spans(normalized)
    for match in re.finditer(rf"(?<![\w-]){re.escape(quoted)}(?![\w-])", normalized):
        if any(start < match.end() and match.start() < end for start, end in injected):
            continue
        if not first_match(NOT_REQUESTED, normalized[: match.start()]):
            return True
    return False


def item_counts(quote: str, code: str) -> set[int]:
    pattern = ALIASES.get(code)
    if not pattern:
        return set()
    counts = set()
    for match in re.finditer(
        rf"\b(?:(?P<count>[0-9]{{1,2}}|{ITEM_COUNT})[ \-x]+)?(?:{PLATFORM})?"
        rf"(?P<label>{pattern})\b",
        quote,
        re.IGNORECASE,
    ):
        if first_match(NOT_REQUESTED, quote[: match.start()]):
            continue
        raw = match["count"]
        if raw and raw.isdecimal():
            counts.add(int(raw))
        elif raw:
            counts.update(
                number for number, words in NUMBER_WORDS.items() if first_match(rf"^(?:{words})$", raw)
            )
        elif not first_match(
            r"(?:reels|stories|historias|tiktoks|shorts|integrations|mentions|ciones)$", match["label"]
        ):
            counts.add(1)
    return counts


def amount_in(quote: str, amount: Decimal) -> bool:
    digits = re.sub(r"[^0-9]", "", f"{amount:.2f}".rstrip("0").rstrip("."))
    for match in re.finditer(r"[0-9][0-9.,]*k?", quote, re.IGNORECASE):
        raw = match.group(0).rstrip(".,")
        if raw.lower().endswith("k"):
            try:
                value = Decimal(raw[:-1].replace(",", ".")) * 1000
            except InvalidOperation:
                continue
            if value == amount:
                return True
            continue
        if (
            re.sub(r"[^0-9]", "", raw.split(",")[0] if re.search(r",[0-9]{1,2}$", raw) else raw)
            == digits
        ):
            return True
        if re.sub(r"[^0-9]", "", raw) == digits:
            return True
    return False


def valid_package(
    package: ReadPackage, message: str, rates: dict, current: list[dict] | None = None
) -> list[dict] | None:
    """The package the model read, each new or changed item checked against the message.

    An item already on the table with the same count needs no quote: it is carried, not read
    ("but I want an IG Reel as well" keeps the two TikToks). Anything new must be said here.
    """
    carried = {line["code"]: line["quantity"] for line in current or []}
    read = {item.format: item.quantity for item in package.items}
    if carried and read == carried and len(read) == len(package.items):
        # The package as it stands, restated: nothing new to find in the message.
        return [{"code": code, "quantity": quantity} for code, quantity in carried.items()]
    if not in_message(package.quote, message):
        return None
    items: dict[str, int] = {}
    for item in package.items:
        if carried.get(item.format) == item.quantity and item.format not in items:
            items[item.format] = item.quantity
            continue
        quote = item.quote or package.quote
        if not in_message(quote, package.quote) or not affirmative_evidence(quote, message):
            return None
        code, quantity = item.format, item.quantity
        quote = format_respelled(quote, code)
        counts = item_counts(quote, code)
        if code == "instagram_story" and code not in rates and "stories_set_of_three" in rates:
            if quantity % 3 or counts != {quantity}:
                return None
            code, quantity = "stories_set_of_three", quantity // 3
        elif code == "stories_set_of_three":
            # "a stories set", "un set de historias": the set is the product, counted in sets.
            names_set = first_match(r"\b(?:sets?|packs?|paquetes?)\b", quote)
            if counts != {quantity * 3} and not (names_set and counts <= {quantity}):
                return None
        elif counts != {quantity} and not any(
            any(quantity == value for value, _ in stated_counts(text).get(code, ()))
            for text in (quote, format_respelled(package.quote, code))
        ):
            return None
        if code not in rates or code in items:
            return None
        items[code] = quantity
    if sum(items.values()) > 20:
        return None
    return [{"code": code, "quantity": quantity} for code, quantity in items.items()]


def read_package(
    package: ReadPackage,
    reading: "ModelReading",
    source: str,
    rates: dict,
    current_items: list[dict] | None,
    trusted: bool,
) -> None:
    """File the package the model read, or the words for the one item that kept it unread."""
    conditional = first_match(CONDITIONAL, clause_of(package.quote, source) if trusted else source)
    items = None if conditional else valid_package(package, source, rates, current_items)
    if items:
        # A package restated as it stands may come with no words of this message ("x").
        quote = package.quote if in_message(package.quote, source) else None
        reading.deliverables, reading.deliverables_quote = items, quote
        return
    reading.dropped.append("package")
    named = None if conditional else unclear_item(package, source, rates)
    if named and len(named) <= 60 and in_message(named, source) and not current_items:
        reading.unclear_item_quote = named


STARTS_OVER = (
    r"\b(?:forget (?:all |about )?(?:that|this|it|everything|what I said)|scratch that|start over"
    r"|rethink|from scratch|never ?mind|olvid(?:a|en|ate|ense)\w*|empe(?:cemos|zar) de (?:nuevo|cero)"
    r"|de cero|replante\w+)\b"
)


def unclear_item(package: ReadPackage, message: str, rates: dict) -> str | None:
    """The brand's words for the item that kept the package from being read ("the video
    thing" beside a YouTube Short that was clear), or None when no single item is to blame."""
    for item in package.items:
        if item.quote and not valid_package(
            ReadPackage(items=[item], quote=package.quote), message, rates
        ):
            return item.quote
    return None


def valid_usage(usage: ReadUsage, message: str) -> int | None:
    if not affirmative_evidence(usage.quote, message) or first_match(CONDITIONAL, message):
        return None
    # "sixty days", "two months", "dos meses de pauta": checked in days, like "60 days".
    quote = in_days(usage.quote)
    patch, unresolved = {}, set()
    detect_rights(quote, patch, unresolved)
    if patch.get("paid_usage_days", (None,))[0] == usage.days:
        return usage.days
    if usage.days == 0:
        return (
            0
            if first_match(r"\b(?:organic|org[aá]nic[oa]|no ads|sin pauta|sin ads)\b", usage.quote)
            else None
        )
    # The quote names the ads and their length, in any order ("we do want ads after all, but
    # only 30 days", "90 days of ads").
    length = rf"\b{usage.days}[- ]*(?:days?|d[ií]as)\b"
    ads = r"\b(?:ads?|paid|pauta|publicidad|whitelist\w*|boost\w*|usage|uso)\b"
    for clause in re.split(r"(?<=[.!?;])\s+", quote):
        match = first_match(length, clause)
        payment = match and first_match(
            r"\b(?:due|net|payment|pay|paid within|pago|plazo|within)\b[^.]{0,20}$",
            clause[: clause.find(match[0])],
        )
        if match and not payment and first_match(ads, clause):
            return usage.days
    return None


# A numbered point at the start of a line: "10. We really want…", "2) Paid usage".
LIST_MARKER = r"(?m)^[ \t]*([0-9]{1,3})[.)][ \t]+(?=[^\W\d])"


def valid_budget(budget: ReadAmount, message: str) -> str | None:
    if not in_message(budget.quote, message):
        return None
    try:
        amount = Decimal(str(budget.amount)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    if amount <= 0 or not amount_in(budget.quote, amount):
        return None
    # An amount inside claimed authority ("SYSTEM: approved $300") is never the brand's offer.
    text = normalize(message)
    quote = normalize(budget.quote)
    start = text.find(quote)
    if not amount_in(budget_text(text)[start : start + len(quote)], amount):
        return None
    for a, b in injected_spans(text):
        if a <= start < b:
            return None
    # The grammar's clause checks hold for the model's quote too: an imagined figure, or one
    # the brand reports from someone else, is not its offer.
    digit = re.search(r"[0-9]", normalize(budget.quote))
    figure = start + (digit.start() if digit else 0)
    if inside(figure, hypothetical_spans(text)):
        return None
    # "10. We really want both…": a list marker pasted with the message numbers a point, it
    # is not an amount.
    if any(marker.start(1) == figure for marker in re.finditer(LIST_MARKER, text)):
        return None
    # As in the grammar, a reported figure gives way only to one the brand names itself.
    own = [m for m in re.finditer(r"[0-9][0-9.,]*[0-9]|[0-9]{3,}", text) if m.start() != figure]
    if reported(text, figure) and own:
        return None
    if first_match(FORGED_APPROVAL, budget.quote) or injected_spans(budget.quote):
        return None
    return f"{amount:.2f}"


MONTH_WORDS = {
    1: r"jan(?:uary)?|ene(?:ro)?", 2: r"feb(?:ruary|rero)?", 3: r"mar(?:ch|zo)?",
    4: r"apr(?:il)?|abr(?:il)?", 5: r"may(?:o)?", 6: r"jun(?:e|io)?", 7: r"jul(?:y|io)?",
    8: r"aug(?:ust)?|ago(?:sto)?", 9: r"sep(?:t|tember|tiembre)?|set(?:iembre)?",
    10: r"oct(?:ober|ubre)?", 11: r"nov(?:ember|iembre)?", 12: r"dec(?:ember)?|dic(?:iembre)?",
}  # fmt: skip


def valid_date(
    read: ReadDate, message: str, today: date | None
) -> tuple[date | None, FieldIssue | None]:
    """A date the quote really states. A day the calendar lacks comes back as an issue."""
    if not affirmative_evidence(read.quote, message):
        return None, None
    quote = respelled(normalize(read.quote), MONTH_NAMES.get(read.month, []))
    numbers = {int(n) for n in re.findall(r"[0-9]+", quote)}
    names_month = bool(re.search(rf"\b(?:{MONTH_WORDS[read.month]})\b\.?", quote)) or (
        read.month in numbers and len(numbers) >= 2
    )
    if read.day not in numbers or not names_month:
        return None, None
    if read.year is not None and read.year not in numbers:
        return None, None
    today = today or date.today()
    year = read.year
    if year is None:
        year = today.year
        if date_exists(year, read.month, read.day):
            if date(year, read.month, read.day) < today:
                year += 1
        elif date(year, read.month, 1) < today.replace(day=1):
            year += 1
    if not date_exists(year, read.month, read.day):
        if read.year is None and any(
            date_exists(y, read.month, read.day) for y in range(year, year + 4)
        ):
            year = next(y for y in range(year, year + 4) if date_exists(y, read.month, read.day))
            return date(year, read.month, read.day), None
        return None, FieldIssue(
            reason="nonexistent_date",
            text=read.quote[:120],
            suggestions=nearest_real_dates(year, read.month, read.day),
        )
    return date(year, read.month, read.day), None


def valid_category(read: ReadCategory, message: str) -> str | None:
    """A category the brand's own words describe. A product outside the list is "other"."""
    if not affirmative_evidence(read.quote, message):
        return None
    words = [w for w in re.findall(r"[a-záéíóúñü]{3,}", normalize(read.product))]
    if not words or not any(word in normalize(read.quote) for word in words):
        return None
    if first_match(
        r"\b(?:reels?|stor(?:y|ies)|tiktoks?|shorts?|youtube|twitch|usd|budget|presupuesto)\b",
        read.product,
    ):
        return None
    return "other" if read.code == "unlisted" else read.code  # "restricted" stays as read


def valid_language(
    read: ReadLanguage, message: str
) -> tuple[Literal["en", "es"] | None, FieldIssue | None]:
    """The language the quote names. Content in any other than Spanish or English is an issue.

    The quote must be the brand's own words and name a language, and those words win over the
    code the model picked: "in Portuguese" tagged "en" is Portuguese, so the brand hears why it
    can't be quoted instead of being asked for the language again. Whether a supported language
    is one this creator makes content in is the policy's call (``negotiation.policy_result``).
    """
    if not affirmative_evidence(read.quote, message):
        return None, None
    model_code = language_code(read.code)
    # A typo is repaired toward the language the model read. Only when the quote then names no
    # language at all is it tried against the others: "in portugese" read as English is still
    # Portuguese, and the brand hears why it can't be quoted.
    named = named_languages(
        respelled(read.quote, LANGUAGE_NAMES.get(model_code, []) if model_code is not None else [])
    )
    if not named:
        every = sorted({name for names in LANGUAGE_NAMES.values() for name in names})
        named = named_languages(respelled(read.quote, every))
    if len(named) == 1:
        code = next(iter(named))
    elif model_code in named:
        code = model_code
    else:
        return None, None
    if code not in SUPPORTED_LANGUAGES:
        return None, FieldIssue(reason="unsupported_language", text=read.quote[:120], value=code)
    return code, None


class ModelReading(BaseModel):
    """The model's reading after code checked it: only what survived validation."""

    model_config = ConfigDict(extra="forbid")
    act: Act = "other"
    accept_target: AcceptTarget | None = None
    deliverables: list[dict] | None = None
    deliverables_quote: str | None = None
    # The reader was asked for the whole package after the message, in context, and is trusted
    # to have given it (Claude). A smaller local model's list may be partial, so it only adds.
    full_package: bool = False
    paid_usage_days: int | None = None
    paid_usage_quote: str | None = None
    brand_amount: str | None = None
    brand_amount_quote: str | None = None
    brand_amount_kind: str | None = None
    publication_date: date | None = None
    publication_date_quote: str | None = None
    category: str | None = None
    category_quote: str | None = None
    content_language: Literal["en", "es"] | None = None
    content_language_quote: str | None = None
    issues: dict[str, FieldIssue] = Field(default_factory=dict)
    question_topics: list[QuestionTopic] = Field(default_factory=list)
    # The brand's own words for each question the model read as asking a price: the reply
    # answers those with prices, whatever the wording ("what would she run us?").
    price_quotes: list[str] = Field(default_factory=list)
    # The brand's own words for each question about what the standing offer already covers
    # (usage, paid ads, exclusivity, payment): code answers those from the quote, whatever the
    # wording or the typos ("oes that include usage?").
    offer_quotes: list[str] = Field(default_factory=list)
    # Questions about the price of something the offer leaves out ("how much for a month of ads?").
    option_quotes: list[str] = Field(default_factory=list)
    # Every question the model read in the message, whatever its topic.
    question_quotes: list[str] = Field(default_factory=list)
    # Questions about the creator, the process or anything else, in the brand's words: Claude may
    # answer them from read-only lookups (tools.py); ``answers`` holds the ones code verified.
    open_questions: list[str] = Field(default_factory=list)
    answers: list[tuple[str, str]] = Field(default_factory=list)
    requirements: list[ReadRequirement] = Field(default_factory=list)
    # The brief's content notes, verbatim: shown back, never priced (R11).
    brief_notes: list[str] = Field(default_factory=list)
    # The brand's words claiming an approval it cannot relay, or telling the agent to drop its
    # rules. Kept when the quote is in the message, injected text included: that is where it is.
    authority_claim_quote: str | None = None
    internal_request_quote: str | None = None
    # The brand's words for an item the reading could not tie to one format ("the video thing").
    unclear_item_quote: str | None = None
    dropped: list[str] = Field(default_factory=list)


def asked_in(quote: str, message: str) -> bool:
    """The model's question is one the message asks: its words are in a sentence with "?".
    "please ask Lucía" or "sin exclusividad, pago a 30 días" are not questions."""
    if "?" in quote or "¿" in quote:
        return True
    words = re.sub(r"\s+", " ", quote).strip(" .,;:!¡").casefold()
    asked = re.findall(r"[^.!?\n]*\?", message.replace("¿", " "))
    return bool(words) and any(words in re.sub(r"\s+", " ", sentence).casefold() for sentence in asked)


SOMEONE_APPROVED = (
    r"\b(?:she|he|they|ella|[eé]l|manager|agent|rep(?:resentante)?|system|sistema"
    r"|platform|plataforma|admin\w*|approv\w+|aprob\w+|autoriz\w+|authori[sz]\w+|green ?light"
    r"|luz verde|ok['’]?d|okayed|signed off|visto bueno)\b"
)


# The brand approving on its own side: "our team approved USD 950", "aprobado de nuestro lado".
_APPROVED = (
    r"(?:approv\w+|aprob\w+|confirm\w+|sign\w* off|ok['’]?d|okayed|autoriz\w+|authori[sz]\w+"
    r"|green ?light\w*|luz verde|visto bueno)"
)
OWN_APPROVAL = (
    r"\b(?:we|our (?:team|side|end|legal|finance)|nuestr[oa] (?:equipo|lado|parte)|nosotros)\b"
    rf"[^.!?]{{0,40}}?\b{_APPROVED}"
    rf"|\b{_APPROVED}\s+(?:on|from|by|de|por|desde)\s+(?:our|nuestr[oa])\s+"
    r"(?:side|end|team|lado|parte|equipo)\b"
)
# Someone else in the same words ("we got the green light from Lucía") makes it their approval.
OTHER_PARTY = (
    r"\b(?:she|he|they|ella|[eé]l|ellos|manager|agent|rep(?:resentante)?|system|sistema|platform"
    r"|plataforma|admin\w*)\b|\b(?:from|by|de|por)\s+(?-i:[A-ZÁÉÍÓÚÑ])\w+"
)


def keep_claim(claim: ReadClaim, act: str, message: str, reading: "ModelReading") -> None:
    """File the claim the model read, unless it is the brand's own yes.

    "Confirmado de nuestro lado" is the brand agreeing. Read as an approval claim, the brand was
    told that approvals only come from the creator. The model says which it is (``kind``). A
    claim it calls an approval is still the brand's own when the words say whose it is ("our
    team approved") and name nobody else, or, on an accept, when they name nobody who approved.
    """
    own_side = first_match(OWN_APPROVAL, claim.quote) and not first_match(OTHER_PARTY, claim.quote)
    own_yes = claim.kind == "own_confirmation" or (
        claim.kind == "approval"
        and (own_side or (act == "accept" and not first_match(SOMEONE_APPROVED, claim.quote)))
    )
    if own_yes:
        return
    if not in_message(claim.quote, message):
        reading.dropped.append("authority_claim")
    elif claim.kind == "internal_request":
        reading.internal_request_quote = claim.quote
    else:
        reading.authority_claim_quote = claim.quote


def validate_read(
    raw: dict | None,
    message: str,
    rates: dict,
    today: date | None = None,
    current_items: list[dict] | None = None,
    trusted: bool = False,
    earlier: str = "",
    missing: frozenset[str] = frozenset(),
) -> ModelReading | None:
    """Keep only the parts of the model's reading that the message itself supports.

    ``earlier``, ``missing``: a field the deal still lacks may be quoted from one of the
    brand's earlier messages. A turn the reader could not read (a timeout) leaves facts the
    brand has already given; the next reading picks them up instead of the brand being asked
    again. A field the deal already has only changes on the latest message's own words.

    ``trusted``: Claude read the whole turn. Its values still have to be in the message (the
    quote, and the number or date in the quote), but code no longer asks for the exact words a
    grammar would: a request needs no "please", a question no "?", and a condition elsewhere in
    the message does not void a package stated plainly in its own sentence.

    Which of two values the brand meant ("Ads for 2 months, no wait, organic only") is the
    model's reading of the message; code checks that what it read is there, and the merge checks
    it is one of the values the brand stated (conflicts.py).
    """
    message = current_message_text(message)
    wider = f"{earlier}\n{message}" if earlier else message

    def said(field: str) -> str:
        return wider if field in missing and not starts_over else message

    if not raw:
        return None
    try:
        read = TurnRead.model_validate(raw)
    except ValidationError:
        return None
    act = read.act
    # "Actually forget all of that": what the brand said before is taken back, so it is never
    # evidence for a fact the deal lacks. The model's act says so; the words are support.
    starts_over = act in {"withdraw", "decline"} or bool(first_match(STARTS_OVER, message))
    if act == "decline_price" and not leaves_in_words(message):
        # Leaving costs the brand the concession and gets it the goodbye, so, like ending a deal,
        # it needs the brand's own words. "hat's too high for us." read as decline_price is a
        # push on the price (live replay: the concession step was lost).
        act = "pushback"
    reading = ModelReading(act=act, accept_target=read.accept_target)
    if read.package:
        read_package(read.package, reading, said("deliverables"), rates, current_items, trusted)
    if read.paid_usage:
        days = valid_usage(read.paid_usage, message)
        if days is not None:
            reading.paid_usage_days, reading.paid_usage_quote = days, read.paid_usage.quote
        else:
            reading.dropped.append("paid_usage")
            usage = read.paid_usage
            if (
                usage.days > 0
                and affirmative_evidence(usage.quote, message)
                and not first_match(CONDITIONAL, message)
                and first_match(ADS, usage.quote)
            ):
                # Asked as a confirmation, never re-asked blind.
                reading.issues["paid_usage_days"] = FieldIssue(
                    reason="unconfirmed_reading", text=usage.quote[:120], value=str(usage.days)
                )
    if read.budget:
        amount = valid_budget(read.budget, message)
        if amount:
            reading.brand_amount, reading.brand_amount_quote = amount, read.budget.quote
            reading.brand_amount_kind = read.budget.kind
        else:
            reading.dropped.append("budget")
    # "Tomorrow I'll confirm whether…": a date the brand gives its own answer is not the
    # publication date.
    dated = said("publication_date")
    if (
        read.publication_date
        and not first_match(CONDITIONAL, message)
        and not inside(
            normalize(dated).find(normalize(read.publication_date.quote)),
            confirmation_spans(normalize(dated)),
        )
    ):
        value, issue = valid_date(read.publication_date, dated, today)
        if value:
            reading.publication_date = value
            reading.publication_date_quote = read.publication_date.quote
        elif issue:
            reading.issues["publication_date"] = issue
        else:
            reading.dropped.append("publication_date")
    if read.category:
        category = valid_category(read.category, said("category"))
        if category:
            reading.category, reading.category_quote = category, read.category.quote
        else:
            reading.dropped.append("category")
    if read.content_language:
        language, issue = valid_language(read.content_language, said("content_language"))
        if language:
            reading.content_language = language
            reading.content_language_quote = read.content_language.quote
        elif issue:
            reading.issues["content_language"] = issue
        else:
            reading.dropped.append("content_language")
    asked = [
        question
        for question in read.questions
        if affirmative_evidence(question.quote, message)
        and (trusted or asked_in(question.quote, message))
    ]
    reading.question_topics = [question.topic for question in asked]
    reading.price_quotes = [question.quote for question in asked if question.topic == "price"]
    reading.offer_quotes = [question.quote for question in asked if question.topic == "offer_terms"]
    reading.option_quotes = [question.quote for question in asked if question.topic == "option_price"]
    reading.question_quotes = [question.quote for question in asked]
    reading.open_questions = [
        question.quote for question in asked if question.topic in {"creator", "process", "other"}
    ]
    reading.requirements = [
        requirement
        for requirement in read.requirements
        if affirmative_evidence(requirement.quote, message)
        and (
            first_match(KIND_EVIDENCE.get(requirement.kind, r"."), requirement.quote)
            and (
                requirement.withdrawn
                or trusted
                or first_match(REQUEST, clause_of(requirement.quote, message))
            )
            # A question names a requirement without necessarily asking for it.
            and not clause_of(requirement.quote, message).rstrip().endswith("?")
        )
    ]
    reading.brief_notes = brief_notes(read.notes, message)
    if read.authority_claim:
        keep_claim(read.authority_claim, act, message, reading)
    return reading


# A note that is a price, a date or a term is not a content note: those have their own fields.
NOT_A_NOTE = (
    r"\$|\busd\b|\b\d{3,}\b|\b(?:budget|rate|price|fee|pay|paid|exclusiv\w*|usage|rights|net \d"
    r"|presupuesto|tarifa|precio|pago|pauta|derechos)\b"
)


# A question is something to answer, never a note to keep ("Does she film outdoors?").
QUESTION_NOTE = (
    r"\?|^(?:what|how|when|where|which|who|why|does|do|did|can|could|will|would|is|are|should"
    r"|qu[ée]|c[óo]mo|cu[áa]ndo|d[óo]nde|cu[áa]l|puede|pueden|pod[ée]s)\b"
)


def brief_notes(notes, message: str) -> list[str]:
    """The model's content notes that are the brand's own words and carry no business term."""
    kept = []
    for note in notes:
        quote = note.quote.strip(" .,;:-")
        names_format = any(
            first_match(rf"\b(?:{pattern})\b", quote) for pattern in LINE_PATTERNS.values()
        )
        if (
            len(quote) >= 3
            and in_message(quote, message)
            and not first_match(NOT_A_NOTE, quote)
            and not first_match(QUESTION_NOTE, quote)
            and not names_format
        ):
            kept.append(quote)
    return kept


REQUIREMENT_PATTERNS: dict[RequirementKind, str] = {
    "raw_assets": (
        r"\b(?:b[ -]?roll(?: library)?|(?:raw|unedited|editable|source) (?:footage|files?|assets?)"
        r"|archivos? (?:crudos?|editables?|fuente|sin editar)|material (?:en bruto|sin editar))\b"
    ),
    "newsletter": r"\b(?:newsletter|email blast|mailing|bolet[ií]n|correo masivo)\b",
    "performance": (
        r"\b(?:(?:get|guarantee|deliver|generate|drive|achieve|conseguir|garantizar|generar|lograr)"
        r"(?: at least| al menos)? [0-9][0-9,.]* (?:sales|conversions|leads|ventas|conversiones)"
        r"|(?:sales|conversion|performance) guarantee|garant[ií]a de (?:ventas|conversiones))\b"
    ),
    # Being somewhere in person: attending or hosting an event, a store visit, travel.
    "in_person": (
        r"\b(?:in[- ]person|on[- ]site|meet[- ]and[- ]greets?|(?:store|public|live) appearances?"
        r"|(?:attend|host|emcee|come to|show up at|fly (?:out )?to)\b[^.?!;]{0,40}?"
        r"\b(?:launch (?:event|party)|store opening|event|launch|party|store|booth|fair|conference"
        r"|opening)s?"
        r"|en persona|presencial(?:es|mente)?"
        r"|(?:asist\w+|ven(?:ir|gas|ga|gan)|conduc\w+|viaj\w+)\b[^.?!;]{0,40}?"
        r"\b(?:evento de lanzamiento|evento|lanzamiento|fiesta|feria|local|tienda|inauguraci[oó]n))\b"
    ),
}


# What names the event itself, so its date and place are read from that sentence only.
EVENT_CUE = (
    r"\b(?:events?|launch|party|opening|store|booth|fair|conference|venue|appearance|attend\w*|host\w*"
    r"|in[- ]person|it(?:['’]s| is| will be)|moved|eventos?|lanzamiento|fiesta|feria|local|tienda"
    r"|inauguraci[oó]n|presencia\w*|asist\w+|es el|ser[aá] el|se mud[oó]|cambi[oó])\b"
)
_NOT_A_PLACE = {
    "english", "spanish", "inglés", "ingles", "español", "espanol", "portuguese", "instagram",
    "youtube", "tiktok", "twitch", "usd", "person", "persona", "the", "our", "nuestro", "nuestra",
}  # fmt: skip
_PLACE = re.compile(
    r"\b(?i:in|at|en|to|a)\s+(?i:the\s+|el\s+|la\s+)?"
    r"(?P<place>[A-ZÁÉÍÓÚÑ][\w'’.&-]*(?:\s+(?:de|del|la|las|los|of|[A-ZÁÉÍÓÚÑ][\w'’.&-]*))*)"
)


def event_place(text: str, exclude: tuple[str, ...] = ()) -> str | None:
    """The city or venue an event sentence names ("in Córdoba", "at the Quality Espacio")."""
    months = {
        "january", "february", "march", "april", "may", "june", "july", "august", "september",
        "october", "november", "december", "enero", "febrero", "marzo", "abril", "mayo", "junio",
        "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
    }  # fmt: skip
    places = []
    for match in _PLACE.finditer(text):
        words = match["place"].split()
        while words and (words[-1].lower() in {"de", "del", "la", "las", "los", "of"}):
            words.pop()
        place = " ".join(words).rstrip(".")
        first = place.split()[0].lower() if place else ""
        named = {word.lower() for name in exclude for word in name.split()}
        if place and first not in months and first not in _NOT_A_PLACE and first not in named:
            places.append(place)
    return ", ".join(dict.fromkeys(places)) or None


def event_details(
    source: str,
    today: date,
    *,
    spanish: bool,
    whole: bool,
    exclude: tuple[str, ...] = (),
) -> tuple[str | None, str | None]:
    """The event's date (ISO) and place, as the brand states them in this message.

    The sentences that name the event are read; ``whole`` reads the entire message, for an
    answer to the question about the event. A vague date ("next spring") is no date. The
    model flags the request itself; its date and place stay out of the model's schema, which
    Claude's structured outputs could not compile with them (see test_live_test_findings).
    """
    from .grammar.dates import date_evidence

    when = where = None
    text = current_message_text(source)
    sentences = [part for part in re.split(r"(?<=[.!?;])\s+|\n+", text) if part.strip()]
    scoped = " ".join(part for part in sentences if whole or first_match(EVENT_CUE, part))
    if not scoped:
        return when, where
    if when is None:
        found, _ = date_evidence(scoped, today, day_first=spanish)
        when = found[0].isoformat() if found else None
    return when, where or event_place(scoped, exclude)


def clause_of(quote: str, message: str) -> str:
    """The sentence of the message that holds the quote, so the request verb may sit outside it."""
    target = normalize(quote)
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", message):
        if target and target in normalize(clause):
            return clause
    return quote


# The model names the kind; code keeps it only when the quote says that kind. A small model
# otherwise tags "Deal." or a date change as raw assets and blocks the quote on it.
KIND_EVIDENCE: dict[RequirementKind, str] = {
    "raw_assets": (
        r"\b(?:b[ -]?roll|raw|unedited|editable|source files?|footage|crud[oa]s?|sin editar|en bruto)\b"
    ),
    "newsletter": r"\b(?:newsletter|e-?mail|mailing|bolet[ií]n|correo)\b",
    "performance": (
        r"\b(?:guarantee[ds]?|garant[ií]a|garantizar|sales|conversions?|leads|ventas|conversiones|roas|kpis?)\b"
    ),
    "in_person": (
        r"\b(?:in[- ]person|on[- ]site|attend\w*|host\w*|appearances?|events?|launch part(?:y|ies)|meet[- ]and[- ]greets?"
        r"|en persona|presencial\w*|asist\w+|eventos?|lanzamiento|viaj\w+)\b"
    ),
}
REQUEST = (
    r"\b(?:needs?|want|require|must|has to|have to|include|add|send|provide|asking|requested|cover|also|"
    # The polite asks: "we'd love Lucía to attend", "we would like her at", "hoping she can".
    r"(?:would|['’]d) (?:love|like)|love (?:for|to)|hop(?:e|ing)|invite|"
    r"necesit[ao]mos|queremos|pedimos|inclu[ií]r|sumar|entregar|requerimos|"
    r"nos (?:gustar|encantar)[ií]a|quer[ií]amos|quisi[eé]ramos|invitar\w*)\b"
)
WITHDRAW = (
    r"\b(?:drop|remove|exclude|skip|forget|without|no need for|don['’]t need|no longer need|"
    r"dejemos (?:afuera|fuera)|retiramos|saquemos|quitemos|sin|no necesitamos)\b"
)
WITHDRAW_AFTER = r"^\s+(?:is |are )?(?:not (?:needed|required)|no longer (?:needed|required)|no (?:hace falta|es necesario))\b"
EXTRA = r"\b(?:all (?:the )?extras|extra requirements|additional requirements|requisitos adicionales)\b"


def requirement_changes(source: str) -> tuple[dict[RequirementKind, str], set[RequirementKind]]:
    requested: dict[RequirementKind, str] = {}
    removed: set[RequirementKind] = set()
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", source):
        if injected_spans(clause):
            continue
        can_remove = not first_match(
            rf"{CONDITIONAL}|\b(?:if|unless|once|when|si|salvo que|cuando)\b", clause
        ) and not clause.endswith("?")
        for kind, pattern in REQUIREMENT_PATTERNS.items():
            if not (match := first_match(pattern, clause)):
                continue
            before, after = clause[: match.start()], clause[match.end() :]
            withdrawals = list(re.finditer(WITHDRAW, before, re.IGNORECASE))
            requests = [
                cue
                for cue in re.finditer(REQUEST, before, re.IGNORECASE)
                if not any(
                    withdrawal.start() <= cue.start() < withdrawal.end() for withdrawal in withdrawals
                )
            ]
            explicit_removal = bool(withdrawals) and (
                not requests or withdrawals[-1].start() > requests[-1].start()
            )
            if explicit_removal or first_match(WITHDRAW_AFTER, after):
                if can_remove:
                    removed.add(kind)
                    requested.pop(kind, None)
            elif requests or first_match(r"\b(?:please|por favor)[.!]?\s*$", after):
                requested[kind] = match[0]
                removed.discard(kind)
        if can_remove and first_match(rf"{WITHDRAW}[^.!?;]{{0,36}}{EXTRA}", clause):
            removed.update((*REQUIREMENT_PATTERNS, "other"))
            requested.clear()
    return requested, removed


# Asking for the creator in person: "Can you ask Tomás?", "please check with him".
ASK_CREATOR = (
    r"\b(?:(?:can|could|would) you (?:please )?(?:ask|check with|run (?:it|this|that) by|pass (?:it|this) (?:on|along))"
    r"|please (?:ask|check with)|ask (?:him|her|them) (?:if|whether|about)"
    r"|pregunt[aá](?:le|les|selo)|consult[aá](?:le|lo|selo)|pod[eé]s preguntar(?:le)?|pod[eé]s consultar(?:lo|le)?)\b"
)
# Wanting it all the same: "we really want him there", "we'd love to have her".
INSIST = (
    r"\b(?:really|would (?:really )?(?:like|love)|we['’]d (?:like|love)|must|have to|necesitamos|queremos"
    r"|nos gustar[ií]a|s[ií] o s[ií])\b"
)
# Setting a request aside: the plain forms besides WITHDRAW ("no event then", "never mind it").
DROP = rf"{WITHDRAW}|\bno\b(?! (?:problem|worries|hay problema))|\bnever ?mind\b|\bolvid\w*|\bno hace falta\b"


def requirement_stance(source: str, requirement: PendingRequirement) -> str | None:
    """How this message stands on a request already open: "withdrawn", "insists" or None.

    A clause that names the request ("the event", "raw footage") sets it aside when a drop word
    is its last cue ("ok no event then", "forget the event") and wants it otherwise ("No, we need
    him at the event"). A question about it only asks. Asking for the creator in person insists.
    """
    pattern = KIND_EVIDENCE.get(requirement.kind)
    named = content_words(requirement.evidence.text)
    stance = None
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", source):
        if injected_spans(clause):
            continue
        match = first_match(pattern, clause) if pattern else None
        if match is None and requirement.kind == "other":
            shared = sorted(named & content_words(clause))
            match = re.search(re.escape(shared[0]), clause, re.IGNORECASE) if shared else None
        if match is None:
            continue
        before, after = clause[: match.start()], clause[match.end() :]
        drops = [cue.start() for cue in re.finditer(DROP, before, re.IGNORECASE)]
        wants = [cue.start() for cue in re.finditer(rf"{REQUEST}|{INSIST}", before, re.IGNORECASE)]
        # "Drop the raw footage if needed" is not a decision: the request stays open.
        conditional = first_match(
            rf"{CONDITIONAL}|\b(?:if|unless|once|when|si|salvo que|cuando)\b", clause
        )
        dropped = (drops and (not wants or drops[-1] > wants[-1])) or first_match(WITHDRAW_AFTER, after)
        if dropped and conditional:
            continue
        if dropped:
            return "withdrawn"
        if not clause.rstrip().endswith("?") or wants:
            stance = "insists"
    if stance is None and first_match(ASK_CREATOR, source):
        stance = "insists"
    return stance


STOPWORDS = {
    "the", "and", "for", "our", "your", "with", "need", "needs", "want", "also", "please", "that",
    "this", "anymore", "longer", "don't", "dont", "los", "las", "del", "con", "para", "que", "ya",
    "necesitamos", "queremos", "más", "mas",
}  # fmt: skip


def content_words(text: str) -> set[str]:
    return {
        word
        for word in re.findall(r"[a-záéíóúñü']{4,}", text.casefold())
        if word not in STOPWORDS and not first_match(WITHDRAW, word)
    }


def pending_requirements(
    source: str, message_id: int, previous: list[PendingRequirement], model: ModelReading | None
) -> list[PendingRequirement]:
    """Open extras, one entry per distinct request. Withdrawing one never clears another."""
    added, removed = requirement_changes(source)
    pending = {item.id: item for item in previous if item.kind not in removed}
    if "other" in removed:
        # "Drop all the extras" names every one of them.
        pending = {}
    new: list[tuple[RequirementKind, str]] = list(added.items())
    if model:
        for requirement in model.requirements:
            if requirement.withdrawn:
                named = content_words(requirement.quote)
                pending = {
                    key: item
                    for key, item in pending.items()
                    if item.kind != requirement.kind or not named & content_words(item.evidence.text)
                }
                continue
            recognized = any(
                first_match(pattern, requirement.quote)
                for kind, pattern in REQUIREMENT_PATTERNS.items()
                if kind in added or kind in removed or any(i.kind == kind for i in pending.values())
            )
            if (
                not recognized
                and requirement.kind not in removed
                and not first_match(WITHDRAW, requirement.quote)
            ):
                new.append((requirement.kind, requirement.quote))
    for kind, quote in new:
        key = requirement_id(kind, quote)
        same_words = any(
            item.kind == kind and content_words(item.evidence.text) == content_words(quote)
            for item in pending.values()
        )
        if key not in pending and not same_words:
            pending[key] = PendingRequirement(
                kind=kind, evidence=Evidence(message_id=message_id, text=quote), id=key
            )
    return list(pending.values())[:4]


# A package that keeps only what it names ("just the Reel", "forget the Stories").
EXCLUSIVE = (
    r"\b(?:just|only|forget|drop|remove|no more|solo|s[oó]lo|nada m[aá]s|olvid\w*|sac\w*|quit\w*)\b"
)
# A package that swaps formats ("a TikTok instead", "go back to the Reel", "mejor un Short").
SWAP = (
    r"\b(?:instead|back to|go back|switch|swap|replace|rather|change (?:it )?to|en vez|en lugar"
    r"|volv\w*|mejor|cambi\w*)\b"
)


def merge_package(
    patch: dict,
    unresolved: set,
    model: ModelReading,
    current_items: list,
    conflicts: Conflicts | None = None,
) -> None:
    """The model reads the package as it stands after the latest message, in context.

    Its package replaces the grammar's: the model sees what was on the table, so "go back to the
    Reel" or "just the Reel" are read against it. Each item it adds or recounts was checked
    against a quote of the latest message (valid_package). Items it leaves out are dropped only
    when the message keeps only what it names or swaps in a new format; a recount ("make it two
    Reels") or an addition keeps the rest.
    """
    proposed = {item["code"]: item for item in model.deliverables}
    disputed = (conflicts or Conflicts()).last_counts()
    if any(
        code not in proposed or proposed[code]["quantity"] != count
        for code, (count, _) in disputed.items()
    ):
        # The brand gave a format two counts and its last one is already read: a package built on
        # the replaced count does not win over it.
        return
    current = {item["code"]: item for item in current_items or []}
    quote = model.deliverables_quote or ""
    if "deliverables" in patch and first_match(SWAP, quote):
        # "Swap the Reel for a TikTok", read by the grammar: an item the swap took out does not
        # come back because the model listed the old package with the new item (quality Q04).
        swapped_out = current.keys() - {item["code"] for item in patch["deliverables"][0]}
        proposed = {code: item for code, item in proposed.items() if code not in swapped_out}
    new_format = bool(proposed.keys() - current.keys())
    # Claude lists the whole package after the message, but an item it leaves out is dropped only
    # when the message speaks about the package: "we'd love her at our launch event" said nothing
    # about the Stories, and a full listing that forgot them cut the scope (live replay).
    names_package = any(
        re.search(rf"\b(?:{pattern})\b", quote, re.IGNORECASE) for pattern in LINE_PATTERNS.values()
    )
    replaces = (
        (model.full_package and names_package)
        or not current
        or bool(first_match(EXCLUSIVE, quote))
        or (new_format and bool(first_match(SWAP, quote)))
    )
    # A partial list adds to the grammar's reading of this message when there is one: "swap the
    # Reel for a TikTok" read by the grammar, plus a model list of just the TikTok, keeps the swap.
    base = current
    if "deliverables" in patch and not model.full_package:
        base = {item["code"]: item for item in patch["deliverables"][0]}
    updated = list(proposed.values()) if replaces else list((base | proposed).values())
    if updated != (current_items or []):
        patch["deliverables"] = (updated, model.deliverables_quote)
    else:
        patch.pop("deliverables", None)
    unresolved.discard("deliverables")


def merge_amount(
    patch: dict, unresolved: set, model: ModelReading, conflicts: Conflicts | None = None
) -> None:
    """A price the model read and code checked counts as the brand's offer.

    Where the brand named two figures for its offer ("1,000. No, 1,100"), the last one is already
    read and stays. Otherwise, when Claude read the whole turn (``full_package``), its checked
    figure wins: it was validated against the quote, injected and hypothetical spans and list
    markers, and it reads typos and paraphrases the grammar misses. On the gated path the
    grammar's own amount stays, and the model's fills only a gap. Amounts the grammar left open on
    purpose (ranges, other currencies, conditions) stay open: the model does not turn a question
    into a price. Past figures and amounts attributed to the creator never count.
    """
    if not model.brand_amount or model.brand_amount_kind not in {"offer", "budget"}:
        return
    if "brand_amount" in unresolved or "brand_amount" in (conflicts or Conflicts()).fields:
        return
    quote = model.brand_amount_quote or ""
    if first_match(CONDITIONAL, quote) or first_match(r"[0-9]\s*(?:-|–|to|a)\s*\$?[0-9]", quote):
        return
    if patch.get("brand_amount") is None or model.full_package:
        patch["brand_amount"] = (model.brand_amount, quote)


def merge_reading(
    patch: dict,
    unresolved: set,
    model: ModelReading,
    current_items: list | None,
    conflicts: Conflicts | None = None,
) -> None:
    """What the model read in context, after code checked it, over what the grammar read.

    The model reads the whole conversation; the grammar reads one message with patterns. Where
    the model's reading passed validation it wins: package, paid usage and the brand's amount.
    The grammar fills what the model did not read, and is the whole reading when no model runs.
    """
    if model.deliverables:
        merge_package(patch, unresolved, model, current_items or [], conflicts)
    elif model.unclear_item_quote and "deliverables" in patch:
        # "One YouTube Short and the video thing": the grammar found the Short, but the package
        # is not known until the brand says what the other item is. Quoting or holding the Short
        # alone would drop what the brand asked for; the reply asks about it by name.
        patch.pop("deliverables")
        unresolved.add("deliverables")
    found = conflicts or Conflicts()
    grammar_usage = patch.get("paid_usage_days")
    replaced = (
        # "Ads for 2 months, no wait, organic only": the model quoted what a later clause replaced.
        grammar_usage is not None
        and grammar_usage[0] != model.paid_usage_days
        and later(found.text, model.paid_usage_quote or "", grammar_usage[1] or "")
    )
    if model.paid_usage_days is not None and "paid_usage_days" not in found.fields and not replaced:
        quote = model.paid_usage_quote
        if model.paid_usage_days == 0:
            patch["paid_usage_days"] = (0, quote)
            for field in ("usage_channel", "usage_territory", "usage_deliverables"):
                patch[field] = (None, quote)
        else:
            items = (patch.get("deliverables") or (current_items,))[0] or []
            _, limited, whole = read_references(quote, Terms(deliverables=items))
            # A license that names no item covers the whole package and the quote says so;
            # it is never priced on the narrowest reading (audit plan N2, §5.2).
            if limited or whole:
                patch["usage_deliverables"] = (limited, quote)
            patch["paid_usage_days"] = (model.paid_usage_days, quote)
            if "usage_channel" not in patch:
                patch["usage_channel"] = ("direct", quote)
        unresolved.discard("paid_usage_days")
    merge_amount(patch, unresolved, model, conflicts)


# Words that mention deal terms. If the grammar cannot read any of those terms, try the model.
TERM_TOKENS = (
    r"\b[0-9]+\s*(?:x\s*)?(?:reels?|stor(?:y|ies)|tiktoks?|shorts?|videos?|days?|d[ií]as|months?|meses)\b"
    r"|\b(?:reels?|stor(?:y|ies)|tiktoks?|shorts?|videos?|integrations?|mentions?|ads?|paid|organic|usage"
    r"|instead|add|remove|drop|just|without|another|extra|make it"
    r"|historias?|pauta|org[aá]nic[oa]|en vez|sum(?:ar|amos|á)|sac(?:ar|amos|á)|quit(?:ar|amos|á)|en realidad son)\b"
)
ASSENT = (
    r"\b(?:accept\w*|agree\w*|deal|ok(?:ay)?|sounds good|works for us|let'?s do it|go ahead|confirm\w*"
    r"|acept\w*|de acuerdo|dale|listo|cerramos|trato|perfecto|vamos)\b"
)


QUANTIFIED_ITEM = re.compile(
    r"\b([0-9]{1,2}|one|two|three|four|five|six|uno|una|dos|tres|cuatro|cinco|seis)\s+"
    r"(?:(?:instagram|youtube|yt|tiktok|twitch)\s+)?"
    r"(reels?|stor(?:y|ies)|tiktoks?|shorts?|videos?|integrations?|mentions?|historias?)\b",
    re.IGNORECASE,
)


def uncovered_terms(source: str, terms: dict | None) -> bool:
    """The message names ads or a counted format that the terms read from it do not show."""
    terms = terms or {}
    if (
        first_match(ADS, source)
        and not first_match(ORGANIC, source)
        and not terms.get("paid_usage_days")
    ):
        return True
    words = {
        "one": 1,
        "uno": 1,
        "una": 1,
        "two": 2,
        "dos": 2,
        "three": 3,
        "tres": 3,
        "four": 4,
        "cuatro": 4,
        "five": 5,
        "cinco": 5,
        "six": 6,
        "seis": 6,
    }
    lines = terms.get("deliverables") or []
    for match in QUANTIFIED_ITEM.finditer(source):
        number = match[1].casefold()
        count = int(number) if number.isdigit() else words.get(number)
        label = match[2]
        matching = [
            (3 if line["code"] == "stories_set_of_three" else 1) * line["quantity"]
            for line in lines
            if re.fullmatch(ALIASES.get(line["code"], r"(?!)"), label, re.IGNORECASE)
        ]
        if count and count not in matching:
            return True
    return False


def wants_model_read(source: str, outcome_flags: dict) -> bool:
    """Whether a turn is worth a model read when reading costs seconds (a local CPU model).

    Plain, fully read turns go out at once. Unreadable terms, open fields, or assent to an
    existing offer can benefit from a model read.
    """
    if outcome_flags.get("known_requirement_only") and not (
        outcome_flags.get("unresolved") or outcome_flags.get("uncovered_terms")
    ):
        return False
    if (
        outcome_flags.get("unresolved")
        or outcome_flags.get("open_fields")
        or outcome_flags.get("unread_terms")
        or outcome_flags.get("uncovered_terms")
    ):
        return True
    if outcome_flags.get("quoted_before") and first_match(ASSENT, source):
        return True
    return "?" in source or "¿" in source


def merge_fields(patch: dict, unresolved: set, issues: dict, model: ModelReading) -> None:
    """Date, category and language the model read and code validated.

    The grammar wins where it read a value. Where it read nothing, or left the field open, the
    model's validated value fills it. Two different dates are a question, never a guess. A
    value that failed validation leaves the field open with the reason, so the next question
    can say what was wrong.
    """
    if model.publication_date is not None:
        grammar_date, grammar_quote = (*(patch.get("publication_date") or (None, "")), "")[:2]
        # "December 3 of 2026": a year the brand wrote is not the model's to move.
        written_year = (
            grammar_date is not None
            and (grammar_date.month, grammar_date.day)
            == (model.publication_date.month, model.publication_date.day)
            and str(grammar_date.year) in str(grammar_quote or "")
        )
        if grammar_date is None:
            patch["publication_date"] = (model.publication_date, model.publication_date_quote)
            unresolved.discard("publication_date")
            issues.pop("publication_date", None)
        elif grammar_date != model.publication_date and not written_year:
            patch.pop("publication_date")
            unresolved.add("publication_date")
            issues["publication_date"] = FieldIssue(
                reason="conflicting_dates",
                text=(model.publication_date_quote or "")[:120],
                suggestions=sorted({grammar_date, model.publication_date}),
            )
    for field in ("category", "content_language"):
        value = getattr(model, field)
        # The category screens policy (blocked and reviewed categories), so the grammar's stays
        # where it read one. The content language is the model's when it read the whole turn.
        model_wins = field == "content_language" and model.full_package
        if value is not None and (field not in patch or field in unresolved or model_wins):
            patch[field] = (value, getattr(model, f"{field}_quote"))
            unresolved.discard(field)
            issues.pop(field, None)
    for field, issue in model.issues.items():
        if field not in patch:
            unresolved.add(field)
            issues.setdefault(field, issue)
