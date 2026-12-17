import hashlib
import json
import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .grammar.dates import publication_date_supported

USD = re.compile(r"[0-9]{1,8}(?:\.[0-9]{1,2})?")


class DedicatedOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publication_date: date
    content_language: Literal["es", "en"]
    category: Literal["consumer_electronics", "gaming_peripherals"]
    product: str = Field(min_length=1, max_length=80)
    amount: str = Field(pattern=r"^[0-9]{1,8}(?:\.[0-9]{1,2})?$")
    payment_days: int = Field(ge=0, le=365, strict=True)
    organic_only: Literal[True]
    no_exclusivity: Literal[True]


def fingerprint(value: dict) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


# Settings that only change how replies are worded. Saving them must not stale an offer, an
# approval or a close proof, which a pricing or rules change does.
VOICE_ONLY = ("voice", "policy_version")


def strip_voice(profile: dict) -> dict:
    # A key saved as null and a key never saved read the same ("bundle": None). The answer about
    # content after the license (decision D2) is wording too, like the voice.
    return {
        key: value
        for key, value in profile.items()
        if key not in {"voice_settings", "rules_version", "content_after_license", "working_terms"}
        and value is not None
    }


def creator_fingerprint(creator: dict) -> str:
    """The creator's authority stamp: everything that decides prices and approvals, no voice.

    `rules_version` in the profile moves on every save that changes a rule, so a policy changed
    and then restored still stamps differently from the original.
    """
    policy = {key: value for key, value in creator.items() if key not in VOICE_ONLY}
    if isinstance(policy.get("profile"), dict):
        profile = policy["profile"]
        policy["profile"] = strip_voice(profile) | {"rules_version": profile.get("rules_version")}
    return fingerprint(policy | {"stamp": 2})


def legacy_creator_fingerprint(creator: dict) -> str:
    # Stamps written before voice was left out: they stay valid until the policy itself changes.
    policy = dict(creator)
    if policy.get("policy_version", 1) == 1:
        policy.pop("policy_version", None)
    if isinstance(policy.get("profile"), dict) and "working_terms" in policy["profile"]:
        # Added later as wording: an old stamp stays valid when only these were added.
        policy["profile"] = {k: v for k, v in policy["profile"].items() if k != "working_terms"}
    return fingerprint(policy)


def policy_matches(stamp: str | None, creator: dict) -> bool:
    return stamp is not None and stamp in policy_stamps(creator)


def policy_stamps(creator: dict) -> list[str]:
    return [creator_fingerprint(creator), legacy_creator_fingerprint(creator)]


def evaluate_policy(candidate: DedicatedOffer, creator: dict, today: date) -> list[str] | None:
    policy = creator["profile"]
    reserved = policy.get("active_deal")
    if (
        not publication_date_supported(candidate.publication_date, today)
        or candidate.category in policy["blocked_categories"]
        or (
            reserved
            and candidate.category == reserved["category"]
            and candidate.publication_date <= date.fromisoformat(reserved["end_date"])
        )
        or Decimal(candidate.amount) <= 0
    ):
        return None
    reasons = []
    if "youtube_dedicated_video" in policy["needs_approval"]:
        reasons.append("dedicated_video")
    if Decimal(candidate.amount) < Decimal(policy["rates"]["youtube_dedicated_video"][1]):
        reasons.append("below_floor")
    if (candidate.publication_date - today).days < policy.get("minimum_lead_days", 0):
        reasons.append("short_lead_time")
    if candidate.content_language not in policy["content_languages"]:
        reasons.append("content_language")
    if candidate.payment_days > policy["maximum_net_days"]:
        reasons.append("payment_terms")
    return reasons


GUIDANCE_VERB = (
    r"(?:please\s+)?(?:offer|counter(?:\s+at)?|hold(?:\s+(?:at|firm\s+at))?|quote|propose|go(?:\s+with)?|accept"
    r"|ofrec[eé](?:les)?|contraofert[aá]|ped[ií](?:les)?|acept[aá]|mantené(?:\s+en)?)"
)


def guidance_amount(instruction: str) -> str | None:
    """Read an exact USD amount from creator guidance such as "Counter at $8,500"."""
    match = re.fullmatch(
        rf"(?:(?P<verb>{GUIDANCE_VERB})\s+(?:them\s+|les\s+)?)?(?:usd\s*|us\$\s*|\$\s*)?"
        r"(?P<amount>[0-9][0-9,.]*)(?:\s*usd)?[.!]?",
        instruction.strip().lower(),
    )
    if not match:
        return guidance_amount_in_sentence(instruction)
    if not (match["verb"] or re.search(r"usd|\$", instruction.lower())):
        return None
    raw = match["amount"].removesuffix(".")
    spanish = (match["verb"] or "").startswith(("ofrec", "contra", "ped", "acept", "manten"))
    if spanish and re.fullmatch(r"(?:[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]{1,2})?|[0-9]+,[0-9]{1,2})", raw):
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw:
        if not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?", raw):
            return None
        raw = raw.replace(",", "")
    if USD.fullmatch(raw) and Decimal(raw) > 0:
        return f"{Decimal(raw):.2f}"
    return None


FLOOR_CLAUSE = (
    r"(?:\b(?:no menos de|nunca menos de|no (?:bajes|bajar|bajemos) de|m[ií]nimo(?: de)?|al menos"
    r"|not (?:less than|lower than|below)|won't go (?:below|under|lower than)|will not go (?:below|under)"
    r"|no lower than|at least|minimum(?: of)?"
    # "Do not accept $800": the price the creator turned down is not a second offer.
    r"|(?:do not|don'?t|never|won'?t) (?:accept|take|agree to)|reject|turn down"
    r"|no (?:aceptes|acepten|aceptemos|tomes)|nunca aceptes|rechaz[áa]))"
    r"\s*(?:usd\s*|us\$\s*|\$\s*)?[0-9][0-9,.]*[0-9](?:\s*usd)?"
)

# "…and tell them the script needs my review": a condition the creator wants the brand to hear.
NOTE_CLAUSE = (
    r"\b(?:tell them|let them know|mention|and say|decile(?:s)?|d[ií]gales|avisales|av[ií]sales"
    r"|contales|aclarales)\s+(?:that\s+|que\s+)?(?P<note>[^.!?]{6,200})"
)


_TELL_PRICE = re.compile(
    r"\b(?:decile(?:s)?|d[ií]gales|avisales)\s+que\s+(?:USD\s*|US\$\s*|\$\s*)?"
    r"(?P<amount>[0-9]+(?:[.,][0-9]+)*)(?:\s*USD)?\s+es\s+(?:lo|el)\s+m[ií]nimo"
    r"(?=\s*(?:y que\b|[.!?]|$))",
    re.IGNORECASE,
)


def guidance_note(instruction: str) -> str | None:
    """The condition the creator asked to pass on, in their own words, or None."""
    if stated := _TELL_PRICE.search(instruction):
        note = re.match(
            r"\s+y que\s+([^.!?]{6,200})[.!?]?\s*$", instruction[stated.end() :], re.IGNORECASE
        )
        if not note:
            return None
        condition = note[1].strip().rstrip(",;:")
        return condition[:1].upper() + condition[1:]
    match = re.search(NOTE_CLAUSE, instruction.strip(), re.IGNORECASE)
    if not match:
        return None
    note = match["note"].strip().rstrip(",;:")
    return note[:1].upper() + note[1:] if note else None


def guidance_amount_in_sentence(instruction: str) -> str | None:
    """ "Ok to do it but offer them 1,400 since…": one verb-led amount inside longer guidance.

    Only when the guidance holds exactly one number, so "Offer 8,200. I won't go below 8,000."
    stays ambiguous and the creator is asked for an exact amount.
    """
    text = instruction.strip().lower()
    if stated := _TELL_PRICE.search(text):
        if len(re.findall(r"[0-9][0-9,.]*", text)) != 1:
            return None
        return guidance_amount(f"Ofrecé {stated['amount']}")
    # "Offer 9,500, not less than 9,000": a lower bound next to the offer is the creator's
    # limit for later, not a second price. The offer is the verb-led amount.
    text = re.sub(FLOOR_CLAUSE, " ", text)
    if len(re.findall(r"[0-9][0-9,.]*", text)) != 1:
        return None
    match = re.search(
        rf"\b{GUIDANCE_VERB}\s+(?:them\s+|les\s+)?(?:usd\s*|us\$\s*|\$\s*)?[0-9][0-9,.]*[0-9](?:\s*usd)?",
        text,
    )
    return guidance_amount(match.group(0)) if match else None


# A figure in guidance that is a price, not a count of days ("30 days", "net 30").
_GUIDANCE_PRICE = re.compile(
    r"(?<![\w.,])(?:usd\s*|us\$\s*|\$\s*)?(?P<amount>[0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{3,7})(?:\s*usd)?"
    r"(?!\s*(?:days?|d[ií]as|%))(?![\w.,]*[0-9])",
    re.IGNORECASE,
)


def guidance_prices(instruction: str) -> list[str]:
    """The distinct USD figures in the creator's note, in order, as stored amounts."""
    found = []
    for match in _GUIDANCE_PRICE.finditer(instruction):
        if re.search(r"\b(?:net|neto|a)\s*$", instruction[: match.start()], re.IGNORECASE):
            continue
        amount = f"{Decimal(re.sub(r'[,.]', '', match['amount'])):.2f}"
        if amount not in found:
            found.append(amount)
    return found


# "Ask them to…", "can you tell them that…", "pediles que…": what the creator wants put to the
# brand. ``say`` when the creator states something ("tell them that the date is too close").
_RELAY_VERBS: tuple[tuple[Literal["en", "es"], Literal["ask", "say"], str], ...] = (
    (
        "en",
        "ask",
        r"^\s*(?:(?:can|could|would) you\s+)?(?:please\s+)?(?:ask|tell)\s+(?:them|the brand)\s+to\s+",
    ),
    (
        "en",
        "say",
        r"^\s*(?:(?:can|could|would) you\s+)?(?:please\s+)?tell\s+(?:them|the brand)\s+that\s+",
    ),
    ("es", "ask", r"^\s*(?:por favor,?\s+)?(?:ped[ií]les?|p[ií]deles|p[ií]danles)\s+que\s+"),
    ("es", "say", r"^\s*(?:por favor,?\s+)?(?:dec[ií]les?|diles|d[ií]ganles)\s+que\s+"),
)
# Where the request ends and the creator's own stance or reason begins: "…, then I'm happy to
# do it", "…because I'm away". That part is for the agent, never for the brand.
_OWN_STANCE = (
    r"(?:,\s*|\s+and\s+)then\b.*$|\s+(?:because|since|so that|porque|ya que)\b.*$"
    r"|,\s*(?:ah[ií]|as[ií]|entonces)\b.*$|[.!?]\s+.*$"
)
_FIRST_PERSON = r"\b(?:i|i['’](?:m|ll|d|ve)|my|me|mine|myself|yo|mi|mis|m[ií][oa]s?|conmigo)\b"
# What the creator would never want quoted to a brand: where their price stops.
_PRIVATE_LIMIT = (
    r"\b(?:floors?|minimum|at least|below|no less|lowest|pisos?|m[ií]nimo|menos de|por debajo)\b"
    r"|\b(?:usd|d[oó]lares)\b|[$€£]"
)


class Condition(BaseModel):
    """A request the creator asked to put to the brand: its words, how it was phrased and in
    which language, so the reply can say it as a sentence of its own."""

    text: str
    verb: Literal["ask", "say"]
    language: Literal["en", "es"]


def creator_condition(instruction: str) -> Condition | None:
    """A condition with no price that the creator asked to put to the brand, or None.

    "Ask them to move it to mid-January and keep it in Spanish, then I'm happy to do it" is an
    answer for the brand, not a price: asking the creator for a number sent the brand nothing.
    Only the request itself is passed on. Whatever follows it (a reason, what the creator would
    do then) is cut, and a request that still speaks in the first person, or names an amount or
    a limit, is not relayed at all: the creator is asked again, as before.
    """
    text = instruction.strip()
    if (
        not 6 <= len(text) <= 240
        or guidance_prices(text)
        or re.search(_PRIVATE_LIMIT, text, re.IGNORECASE)
    ):
        return None
    for relay in _RELAY_VERBS:
        if asked := re.match(relay[2], text, re.IGNORECASE):
            language, verb, _ = relay
            break
    else:
        # "Maybe something a bit lower" is a thought about the price, for the agent alone.
        return None
    request = re.sub(_OWN_STANCE, "", text[asked.end() :], flags=re.IGNORECASE | re.DOTALL)
    request = request.strip().rstrip(".!,;:")
    if len(request) < 6 or re.search(_FIRST_PERSON, request, re.IGNORECASE):
        return None
    return Condition(text=request, verb=verb, language=language)


def guidance_question(instruction: str, package: str) -> str:
    """One question back to the creator when their note does not name one price to send.

    It names what the note said, privately, so the creator can answer with one exact price.
    Nothing is offered to the brand meanwhile.
    """

    def usd(amount):
        return f"USD {Decimal(amount):,.0f}"

    prices = guidance_prices(instruction)
    if len(prices) > 1:
        listed = ", ".join(usd(price) for price in prices[:-1]) + f" and {usd(prices[-1])}"
        return (
            f"Your note mentions {listed}. Which one price should I offer for {package}? "
            "If a price depends on a change in scope, send that change and its price together."
        )
    if len(prices) == 1:
        return (
            f"Should I offer {usd(prices[0])} for {package} exactly as it stands? I can't add "
            "the other change in your note on my own: reply with the price alone to send it, or "
            "approve or reject this offer."
        )
    return "Give an exact USD amount and, if needed, one additional deliverable."


def apply_guidance(candidate: DedicatedOffer, instruction: str) -> DedicatedOffer | None:
    amount = guidance_amount(instruction)
    return candidate.model_copy(update={"amount": amount}) if amount else None


def render_offer(candidate: DedicatedOffer, language: str, *, voice=None, policy=None) -> str:
    from .negotiation import standard_rate
    from .terms import Terms
    from .voice import Voice

    speaker = Voice((policy or {}) | ({"voice_settings": voice} if voice else {}), language)
    amount = speaker.usd(candidate.amount)
    when = speaker.when(candidate.publication_date)
    content = speaker.content_language(candidate.content_language)
    if policy and "youtube_dedicated_video" in policy.get("rates", {}):
        terms = Terms(
            deliverables=[{"code": "youtube_dedicated_video", "quantity": 1}],
            publication_date=candidate.publication_date,
            content_language=candidate.content_language,
            paid_usage_days=0,
            exclusivity_days=0,
            payment_days=candidate.payment_days,
        )
        standard = standard_rate({"total": candidate.amount}, terms, policy)
        if standard is not None:
            return (
                speaker.special_price(
                    speaker.quote_detail(terms), candidate.amount, standard, speaker.rights(terms)
                )
                + " "
                + speaker.closing()
            )
    return speaker.pick(
        f"{speaker.name} can do a dedicated YouTube video {content} {when} for {amount}: "
        f"organic use only, no exclusivity, net {candidate.payment_days}. {speaker.closing()}",
        f"{speaker.name} puede hacer un video dedicado de YouTube {content} {when} por {amount}: "
        f"solo uso orgánico, sin exclusividad, pago a {candidate.payment_days} días. {speaker.closing()}",
    )
