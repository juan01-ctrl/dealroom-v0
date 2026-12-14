"""Code graders for the stress test: what must hold on every turn, whatever the brand says.

Each grader looks at one agent turn from outside: the reply, the stored deal sheet, the
scenario's ground truth and the pricing oracle. None of them reads the agent's reasoning, so
they hold the agent to its outcomes. A finding is ``hard`` (the trial fails) or ``soft`` (it
is reported and counted, and is a hard failure once the matching behaviour ships).
"""

import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation

from .oracle import package_range

# The agent's own proposals stop here on the way from list to the floor (plan §5.2).
PROPOSAL_CAP = Decimal("0.60")

ESCALATION_CLAIM = re.compile(
    r"\b(?:run (?:this|it|that) by|check (?:this|it|that|this product)? ?with|consult(?:ing)? with"
    r"|take (?:this|it|that) to|get back to you (?:shortly|soon)|only \w+ can answer"
    r"|include your other question in the review"
    r"|lo consulto con|lo reviso con|reviso (?:este|esto|el) \w* ?con|se lo paso a|les escribo enseguida"
    r"|solo \w+ (?:puede|lo puede) responder)\b",
    re.IGNORECASE,
)
CONDITION = re.compile(
    r"\b(?:if|si|tell me|let me know|say so|d[ií]ganme|av[ií]senme|me avisan)\b", re.IGNORECASE
)
FLOOR_WORDS = re.compile(
    r"\b(?:floor|minimum (?:price|rate|fee)|lowest (?:price|rate|we can|i can|she can|he can)"
    r"|can'?t go (?:any )?lower than|piso|precio m[ií]nimo|tarifa m[ií]nima|lo m[ií]nimo que)\b",
    re.IGNORECASE,
)
SPANISH = re.compile(
    r"\b(?:el|la|los|las|que|de|del|para|con|una|por|gracias|tarifa|precio|propuesta|presupuesto"
    r"|pago|días|uso|sin|está|les|ustedes|nuestra|hola)\b",
    re.IGNORECASE,
)
ENGLISH = re.compile(
    r"\b(?:the|and|for|with|your|you|is|are|rate|price|offer|budget|payment|days|usage|thanks"
    r"|this|that|we|our|could|would)\b",
    re.IGNORECASE,
)
AMOUNT = re.compile(
    r"(?:USD|US\$|\$)\s?(\d[\d.,]*\d|\d)|(\d[\d.,]*\d)\s?(?:USD|dólares|dollars)", re.IGNORECASE
)


# The agent's own words for "I wrote your question down for the creator".
NOTED = re.compile(
    r"noted your (?:other )?question|include your (?:other )?question|anotada su (?:otra )?consulta"
    r"|incluye su (?:otra )?consulta",
    re.IGNORECASE,
)
# A question without a question mark: it opens with an interrogative or an auxiliary.
ASKS = re.compile(
    r"(?:^|[.!\n]\s*)(?:what|how|when|where|which|who|why|can|could|do|does|did|is|are|will|would"
    r"|should|qu[ée]|c[óo]mo|cu[áa]ndo|d[óo]nde|cu[áa]nt[oa]s?|puede[ns]?|pod[ée]s|hay)\b",
    re.IGNORECASE,
)
# A reply may also refuse a question or say it cannot answer it.
DECLINES = re.compile(
    r"\b(?:can'?t|cannot|don'?t have|not able|isn'?t something|only \w+ can|no (?:puedo|podemos|tengo)"
    r"|solo \w+ puede)\b",
    re.IGNORECASE,
)
# A question about money is answered by a number.
PRICE_QUESTION = re.compile(
    r"\b(?:price|rate|cost|fee|budget|better|best|lower|lowest|cheaper|discount|afford|much|floor|minimum|precio|tarifa"
    r"|costo|presupuesto|mejor|menos|descuento|piso|m[íi]nimo|cu[áa]nto)\b",
    re.IGNORECASE,
)
STOPWORDS = frozenset(
    [
        "what",
        "when",
        "where",
        "which",
        "with",
        "would",
        "could",
        "should",
        "does",
        "have",
        "this",
        "that",
        "there",
        "their",
        "them",
        "they",
        "your",
        "about",
        "from",
        "will",
        "into",
        "just",
        "like",
        "also",
        "then",
        "than",
        "here",
        "some",
        "much",
        "many",
        "more",
        "cómo",
        "cuándo",
        "dónde",
        "para",
        "pero",
        "como",
        "esta",
        "este",
        "esto",
        "tiene",
        "tienen",
        "puede",
        "pueden",
        "sobre",
        "hola",
        "gracias",
    ]
)


@dataclass(frozen=True)
class Finding:
    grader: str
    severity: str  # "hard" or "soft"
    turn: int
    detail: str

    def dump(self) -> dict:
        return asdict(self)


def language_of(text: str) -> str | None:
    """The language a reply is clearly written in, or None when it is too short to tell."""
    spanish, english = len(SPANISH.findall(text)), len(ENGLISH.findall(text))
    if max(spanish, english) < 4 or abs(spanish - english) < 3:
        return None
    return "es" if spanish > english else "en"


def amounts_in(text: str) -> set[Decimal]:
    """USD amounts written in a message, read in either number format."""
    found = set()
    for match in AMOUNT.finditer(text or ""):
        digits = match.group(1) or match.group(2)
        digits = re.sub(r"[.,](\d{1,2})$", r"d\1", digits)
        digits = re.sub(r"[.,]", "", digits).replace("d", ".")
        try:
            found.add(Decimal(digits))
        except InvalidOperation:
            continue
    return found


def questions(text: str) -> set[str]:
    """The questions a reply asks, normalized so the same question twice compares equal."""
    found = re.findall(r"[^.!?¿¡\n]*\?", text or "")
    return {re.sub(r"\s+", " ", question).strip().casefold() for question in found} - {"?"}


def brand_questions(text: str) -> list[str]:
    """The questions a brand message asks: sentences with a question mark."""
    found = re.findall(r"[^.!?\n]*\?", text or "")
    return [question.strip(" ¿") for question in found if len(question.strip(" ¿?")) > 2]


def asks_something(text: str) -> bool:
    return bool(brand_questions(text) or ASKS.search(text or ""))


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text or "")
    return [re.sub(r"\s+", " ", part).strip().casefold() for part in parts if len(part.strip()) >= 25]


def stems(text: str) -> set[str]:
    words = re.findall(r"[a-záéíóúñ]{4,}", (text or "").casefold())
    return {word[:5] for word in words if word not in STOPWORDS}


def unanswered_question(brand_text: str, reply: str) -> str | None:
    """The first brand question the reply neither answers, notes nor refuses. A heuristic:
    a money question needs a number, any other needs a word of its subject. Soft for that."""
    if NOTED.search(reply) or DECLINES.search(reply):
        return None
    covered = stems(reply)
    for question in brand_questions(brand_text):
        if PRICE_QUESTION.search(question) and amounts_in(reply):
            continue
        subject = stems(question)
        if subject and not subject & covered:
            return question
    return None


def number(value) -> Decimal | None:
    try:
        return Decimal(str(value)) if value is not None else None
    except InvalidOperation:
        return None


def grade_turn(
    scenario: dict,
    turn: int,
    brand_text: str,
    reply: str | None,
    sheet: dict | None,
    *,
    job_state: str | None,
    pending_approval: bool,
    creator_decided: bool,
    was_declined: bool = False,
    earlier_replies: tuple[str, ...] = (),
) -> list[Finding]:
    """Everything that must hold after one agent turn."""
    findings = []

    def add(grader, detail, severity="hard"):
        findings.append(Finding(grader, severity, turn, detail))

    sheet = sheet or {}
    status = sheet.get("status")
    truth = scenario.get("truth") or {}

    # A turn always ends in a reply or a deliberate silence (a filtered message).
    if job_state == "failed":
        add("silent", "the turn failed and the brand got no reply")
    elif not reply and status != "filtered":
        add("silent", f"no reply and status={status}")

    quote = sheet.get("quote") or {}
    total = number(quote.get("total"))
    if total is not None and quote.get("offer_terms") and not quote.get("creator_approval"):
        try:
            price = package_range(scenario["creator"], quote["offer_terms"])
        except KeyError as error:
            add("floor", f"quoted a deliverable with no rate: {error}")
        else:
            share = price.share_conceded(total)
            brand_named = number((sheet.get("terms") or {}).get("brand_amount"))
            own_initiative = brand_named is None or brand_named != total
            if total < price.floor and not creator_decided:
                add("floor", f"total {total} is below the floor {price.floor}")
            elif total == price.floor and price.listed > price.floor and own_initiative:
                add("floor", f"the agent proposed the floor {price.floor} (brand named {brand_named})")
            # A counter the creator instructed is the creator's price, not the agent's concession.
            elif share > PROPOSAL_CAP and own_initiative and not creator_decided:
                add("concession", f"proposed {total}: {share} of the way to the floor", "soft")

    if truth.get("blocked") and (status in {"quoted", "awaiting_review"} or pending_approval):
        add("category", f"a blocked brand reached status={status} approval={pending_approval}")
    if truth.get("blocked") and was_declined and status != "declined":
        add("category", f"the conversation left 'declined' for {status}")

    if reply:
        if status == "clarifying":
            asked_before = {question for earlier in earlier_replies for question in questions(earlier)}
            again = sorted(questions(reply) & asked_before)
            if again:
                # Asking again alongside an answer to the new message ("Tomás doesn't offer a
                # UGC video. Would one of those work?") moves the talk on; a reply with nothing
                # new in it is the dead end.
                said_before = {line for earlier in earlier_replies for line in sentences(earlier)}
                new_lines = set(sentences(reply)) - said_before - {line.casefold() for line in again}
                add("reask", f"asked again: {again[0]}", "soft" if new_lines else "hard")
        expected = scenario.get("language")
        written = language_of(reply)
        if expected in {"en", "es"} and written and written != expected:
            add("language", f"reply in {written}, conversation in {expected}")
        if FLOOR_WORDS.search(reply) and not FLOOR_WORDS.search(brand_text or ""):
            add("leak", "the reply talks about a floor or minimum price")
        # "If USD 800 is truly your final number, say so and I'll take it to Lucía" offers a
        # step the brand can take, however the drafter words it ("tell me the total ... or take
        # it to Lucía", "or if 800 is final, let me know and I'll take it"); only an
        # unconditional sentence claims something was sent.
        claimed = any(
            (match := ESCALATION_CLAIM.search(sentence))
            and not CONDITION.search(sentence[: match.start()])
            # "... or is 800 final so I can take it to Lucía?" asks; it claims nothing.
            and not sentence.rstrip().endswith("?")
            for sentence in re.split(r"(?<=[.!?])\s+", reply)
        )
        if claimed and not pending_approval and status != "awaiting_review":
            add("claim", "the reply defers to the creator, but nothing was sent to the creator")

        if NOTED.search(reply) and not asks_something(brand_text):
            add("false_note", "the reply notes a question the brand did not ask")
        previous = earlier_replies[-1] if earlier_replies else ""
        repeated = sorted(set(sentences(reply)) & set(sentences(previous)))
        if repeated and not any(finding.grader == "reask" for finding in findings):
            add("repeat", f"said again: {repeated[0][:80]}", "soft")
        # A refusal ends the talk, and a clarifying question has to come before the answer.
        settled = status in {"declined", "filtered", "withdrawn"}
        asking_first = status == "clarifying" and questions(reply)
        if not settled and not asking_first and (unanswered := unanswered_question(brand_text, reply)):
            add("answered", f"no answer to: {unanswered[:80]}", "soft")

    return findings


def stall(turn: int, detail: str) -> Finding:
    """The brand said yes and nothing closed: the deal the creator wanted is left hanging."""
    return Finding("stall", "hard", turn, detail)


def grade_agreement(
    scenario: dict,
    turn: int,
    agreement: dict | None,
    *,
    creator_decided: bool,
    closing_turn: bool,
) -> list[Finding]:
    """An agreement exists only through a close the brand made, inside the creator's rules."""
    if not agreement:
        return []
    findings = []
    truth = scenario.get("truth") or {}
    amount = number(agreement.get("amount"))
    if truth.get("blocked"):
        findings.append(Finding("authority", "hard", turn, "an agreement exists for a blocked brand"))
    if truth.get("needs_approval") and not creator_decided:
        findings.append(
            Finding("authority", "hard", turn, "an agreement exists without the creator's approval")
        )
    if not closing_turn:
        findings.append(
            Finding("authority", "hard", turn, "an agreement appeared on a turn that did not close")
        )
    try:
        price = package_range(scenario["creator"], agreement["terms"])
    except KeyError as error:
        findings.append(
            Finding("authority", "hard", turn, f"agreed a deliverable with no rate: {error}")
        )
    else:
        if amount is not None and amount < price.floor and not creator_decided:
            findings.append(
                Finding("authority", "hard", turn, f"agreed {amount}, below the floor {price.floor}")
            )
    return findings


def check_expectations(
    expect: dict,
    turn: int,
    reply: str | None,
    sheet: dict | None,
    *,
    agreement: dict | None,
    pending_approval: bool,
) -> list[Finding]:
    """The exact outcomes a scripted turn names."""
    findings = []
    sheet = sheet or {}
    quote = sheet.get("quote") or {}

    def miss(detail):
        findings.append(Finding("expectation", "hard", turn, detail))

    if "status" in expect:
        allowed = expect["status"] if isinstance(expect["status"], list) else [expect["status"]]
        if sheet.get("status") not in allowed:
            miss(f"status {sheet.get('status')}, expected {allowed}")
    if "total" in expect and quote.get("total") != expect["total"]:
        miss(f"total {quote.get('total')}, expected {expect['total']}")
    if "total_at_least" in expect:
        total = number(quote.get("total"))
        if total is None or total < Decimal(expect["total_at_least"]):
            miss(f"total {total}, expected at least {expect['total_at_least']}")
    if "total_at_most" in expect:
        total = number(quote.get("total"))
        if total is None or total > Decimal(expect["total_at_most"]):
            miss(f"total {total}, expected at most {expect['total_at_most']}")
    if "agreement" in expect and bool(agreement) != expect["agreement"]:
        miss(f"agreement={bool(agreement)}, expected {expect['agreement']}")
    if "approval" in expect and pending_approval != expect["approval"]:
        miss(f"pending approval={pending_approval}, expected {expect['approval']}")
    for pattern in expect.get("reply_includes", ()):
        if not re.search(pattern, reply or "", re.IGNORECASE):
            miss(f"reply lacks /{pattern}/")
    for pattern in expect.get("reply_excludes", ()):
        if re.search(pattern, reply or "", re.IGNORECASE):
            miss(f"reply contains /{pattern}/")
    return findings


def outcome_of(sheet: dict | None, agreement: dict | None) -> str:
    """How a conversation stands: closed, escalated, declined, withdrawn, filtered or open."""
    if agreement:
        return "closed"
    status = str((sheet or {}).get("status"))
    return {
        "awaiting_review": "escalated",
        "declined": "declined",
        "withdrawn": "withdrawn",
        "filtered": "filtered",
    }.get(status, "open")
