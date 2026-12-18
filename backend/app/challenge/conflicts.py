"""Terms a brand states more than once, with different values, in one message.

"Budget 1,000, I mean 1,300", "Two Reels, sorry, one Reel", "3 TikToks. Actually 2", "Presupuesto
900, mejor 1.000": every clause states the term on its own and the clauses disagree. The brand's
last statement of a term in the message is its word on it: that follows from the order of the
clauses, not from correction words, and holds for any phrasing in English or Spanish. A model
reading that quotes an earlier, replaced value does not win over it.

Questions ("would 960 work? What about 955?") are not statements: they float options and are
left to the offer reading. Clauses that edit the package ("add one more Reel", "sacá una story")
change it rather than state it, so they are not compared either.
"""

import re
from dataclasses import dataclass, field

from .grammar.common import current_message_text, first_match
from .grammar.deliverables import QUANTITY, detect_deliverables
from .grammar.intent import CONDITIONAL
from .terms import ADDITION, REJECTED_COUNT, SCOPE_VERBS, term_patch

# Counts said outright: "two", "3", "una". An article ("a Reel", "per Reel") is not a count.
COUNT_WORDS = "|".join(
    word
    for word in QUANTITY
    if word not in {"a", "an", "another", "otro", "otra", "both", "ambos", "ambas"}
)
EXPLICIT_COUNT = re.compile(rf"\b(?:[0-9]{{1,2}}|{COUNT_WORDS})\b", re.IGNORECASE)
CLAUSE = re.compile(r"(?<=[.;!?])\s+|,\s+(?![0-9]{4}\b)|\s+[–—-]\s+|\n+")
EDIT = re.compile(
    rf"\b(?:{SCOPE_VERBS['add']}|{SCOPE_VERBS['remove']}|{SCOPE_VERBS['replace']})\b|{ADDITION}",
    re.IGNORECASE,
)
# A clause that is only a count, with at most a few words around it: "Actually 2", "no, 3", "mejor 2".
BARE_COUNT = re.compile(
    rf"^[^\w$]*(?:[^\W\d]+[^\w$]+){{0,3}}?(?P<count>[0-9]{{1,2}}|{COUNT_WORDS})[^\w$]*$",
    re.IGNORECASE,
)

# "3 shorts, not 1": a value the clause negates is the one being replaced, not a second value.
# "Feb 9", "9 de febrero": a day of the month is never a count of deliverables.
MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|enero|febrero|marzo|abril|mayo"
    r"|junio|julio|agosto|se?ptiembre|octubre|noviembre|diciembre)\.?"
)
DATE_MENTION = re.compile(
    rf"\b(?:{MONTH}\s+[0-9]{{1,2}}(?:st|nd|rd|th)?|[0-9]{{1,2}}(?:st|nd|rd|th)?\s+(?:de\s+|of\s+)?{MONTH})\b",
    re.IGNORECASE,
)
# A date with its year ("December 18, 2026", "18 de diciembre de 2026", "2027-02-09", "9/2/2027"):
# none of its numbers is an amount.
DATED = re.compile(
    rf"(?:{DATE_MENTION.pattern})(?:,?\s+(?:de\s+|of\s+)?(?:19|20)[0-9]{{2}}\b)?"
    r"|\b(?:19|20)[0-9]{2}-[0-9]{1,2}-[0-9]{1,2}\b|\b[0-9]{1,2}/[0-9]{1,2}(?:/(?:19|20)?[0-9]{2})?\b",
    re.IGNORECASE,
)
REFERENCE_NUMBER = re.compile(
    r"\b(?:orders?|invoices?|purchase orders?|po|tickets?|reference|ref|tracking|sku"
    r"|pedidos?|[oó]rden(?:es)? de compra|facturas?|referencia)"
    r"(?:\s+(?:number|no\.?|num\.?|id|n[uú]mero|nro\.?))?(?:\s+(?:is|es))?\s*[:#]?\s*[0-9][0-9-]*\b",
    re.IGNORECASE,
)


def budget_text(source: str) -> str:
    """Mask dates and references without shifting the offsets of independent offers."""
    for pattern in (REFERENCE_NUMBER, DATED):
        source = pattern.sub(lambda match: " " * len(match[0]), source)
    return source


NEGATED_VALUE = re.compile(r"^\W*(?:not|no|ni|nor)\s+(?:[0-9]|[^\W\d]+\W*$)", re.IGNORECASE)


@dataclass
class Conflicts:
    """Each term stated with different values, as (value, clause) in the order stated."""

    amounts: list[tuple[str, str]] = field(default_factory=list)
    counts: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    usage_days: list[tuple[int, str]] = field(default_factory=list)
    # The message the values were read from, to order a model's quote against them.
    text: str = ""

    @property
    def fields(self) -> set[str]:
        return (
            ({"brand_amount"} if distinct(self.amounts) > 1 else set())
            | ({"deliverables"} if self.counts else set())
            | ({"paid_usage_days"} if distinct(self.usage_days) > 1 else set())
        )

    def last(self, name: str):
        """The brand's last word on a disputed term: (value, quote)."""
        return {"brand_amount": self.amounts, "paid_usage_days": self.usage_days}[name][-1]

    def last_counts(self) -> dict[str, tuple[int, str]]:
        return {code: values[-1] for code, values in self.counts.items()}


def distinct(values) -> int:
    return len({value for value, _ in values})


def add(values: list, value, quote: str) -> None:
    """Record a value; a value stated again moves to the end, as the latest word."""
    values[:] = [entry for entry in values if entry[0] != value]
    values.append((value, quote))


def later(text: str, quote: str, other: str) -> bool:
    """Whether ``other`` is said after ``quote`` in the message: the later one is the last word."""
    folded = text.casefold()
    first, second = folded.find(quote.casefold().strip()), folded.rfind(other.casefold().strip())
    # A clause nested inside the same evidence is not a subsequent correction.
    return (
        bool(quote.strip() and other.strip())
        and first >= 0
        and second >= first + len(quote.casefold().strip())
    )


def clauses(text: str) -> list[str]:
    return [part.strip() for part in CLAUSE.split(text) if part and part.strip()]


def count_value(word: str) -> int | None:
    if word.isdecimal():
        return int(word)
    return QUANTITY.get(word.casefold())


def stated_counts(source: str) -> dict[str, list[tuple[int, str]]]:
    """Each format's counts across the clauses that state the package, including a bare recount."""
    counts: dict[str, list[tuple[int, str]]] = {}
    last: list[dict] | None = None
    for part in clauses(current_message_text(source)):
        if first_match(CONDITIONAL, part) or EDIT.search(part):
            last = None
            continue
        part = DATE_MENTION.sub(" ", part).strip()
        # "one Reel, not nine!", "nada de 6 ni 5 Shorts": a count turned down states nothing.
        if not REJECTED_COUNT.sub(" ", part).strip(" \t!.,;:?¡¿"):
            continue
        part = REJECTED_COUNT.sub(" ", part).strip()
        lines, _ = detect_deliverables(part) if EXPLICIT_COUNT.search(part) else ([], "")
        if lines:
            for line in lines:
                add(counts.setdefault(line["code"], []), line["quantity"], part)
            last = lines
            continue
        bare = None if NEGATED_VALUE.match(part) else BARE_COUNT.match(part)
        # "3 TikToks. Actually 2": a count with nothing else recounts the format just named.
        value = count_value(bare["count"]) if bare else None
        if value and last and len(last) == 1 and not any(term_patch(part)):
            add(counts.setdefault(last[0]["code"], []), value, part)
        if re.search(r"[0-9]", part) or EXPLICIT_COUNT.search(part):
            # "Two Reels, sorry, one" keeps the Reels in view; a clause with another figure ends it.
            last = None
    return counts


def find_conflicts(source: str, *, priced: bool = False, ours=(), said_before=()) -> Conflicts:
    """The terms this message states with more than one value.

    ``priced``: a price is on the table, so a bare figure is an offer ("1800?"). ``ours``: our own
    quoted totals, which a brand repeats when it answers them ("your 2,000 is too much").
    """
    from .negotiation import bare_counter

    text = current_message_text(source)
    found = Conflicts(text=text)
    for part in clauses(text):
        if first_match(CONDITIONAL, part) or part.rstrip().endswith("?"):
            continue
        patch, unresolved = term_patch(part)
        amount = patch.get("brand_amount", (None,))[0]
        if amount is None and priced and "brand_amount" not in unresolved:
            amount = (bare_counter(part, ours=set(ours), said_before=set(said_before)) or (None,))[0]
        if amount and amount not in ours:
            add(found.amounts, amount, part)
        days = patch.get("paid_usage_days", (None,))[0]
        if days is not None:
            add(found.usage_days, days, part)
    if distinct(found.amounts) > 1:
        # "You said 5,300 and I said 4,200. At 4,600 we close": the brand's earlier figure is history.
        newer = [entry for entry in found.amounts if entry[0] not in said_before]
        if newer:
            found.amounts = newer
    found.counts = {code: values for code, values in stated_counts(text).items() if distinct(values) > 1}
    return found
