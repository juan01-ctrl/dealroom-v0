"""Dialog state: the question the last reply asked, and what the brand's message does to it.

A brand message is read as an answer to the pending question first, and only then as anything
else (audit M1). This module owns that step for the package question: the brand named a package
and a figure with an "if", and the reply asked whether that is its offer.

Every answer has a way out (audit A4):

- yes: the package and the figure become the brand's counter;
- no: the question is dropped and the offer from before it stands;
- other: another figure or another package is read as it stands;
- anything else: the question goes out once more, and then lapses.

The last one is what makes the state converge. The word lists below only need to cover common
phrasings: whatever they miss lapses after two turns, so no brand reply can hold the deal in the
question.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .deal_sheet import DealSheet, PendingQuestion
from .grammar.common import current_message_text, first_match
from .grammar.intent import CONDITIONAL, is_refusal
from .grammar.money import detect_cash
from .reader import EXCLUSIVE
from .terms import ScopeEdit, Terms, apply_scope_edit

# How many times a question goes out before it lapses.
MAX_ASKS = 2

# How an answer to a yes/no question opens, and how a "no" or a change of mind opens.
YES_OPENER = (
    r"^\W*(?:yes|yeah|yep|yup|correct|right|exactly|confirm(?:ed|ing)?|that['’]?s (?:right|correct|it)"
    r"|sure|absolutely|definitely|s[ií]|correcto|exacto|as[ií] es|eso es|confirm(?:o|ado|amos)|claro"
    r"|dale|perfecto|ok(?:ay)?|deal|agreed|sounds good|trato(?: hecho)?|de acuerdo)\b"
)
NO_OPENER = r"^\W*(?:no|nope|nah|not (?:quite|exactly|really)|actually|wait|en realidad|mejor no)\b"
# A change of mind that is not yet a no: the rest of the message says what it is.
HEDGE = r"^\W*(?:not (?:quite|exactly|really)|actually|wait|en realidad)\b"
# A no to the question itself. "No problem" and "no exclusivity" are not one.
DECLINE = (
    r"^\W*(?:(?:no|nope|nah)\b(?! (?:problem|worries|rush|hurry|exclusiv|hay problema|te preocupes))"
    r"|mejor no\b|never ?mind\b|forget (?:it|that|about)\b|scrap (?:it|that)\b|olv[ií]d\w+|dej[aáe]\w* (?:eso|as[ií])\b)"
)
# The offer from before the question, named in so many words.
STANDING_OFFER = (
    r"\b(?:(?:original|first|initial|earlier|previous|standing) (?:quote|offer|price|proposal|package|terms)"
    r"|as (?:quoted|offered)|(?:oferta|propuesta|cotizaci[oó]n|precio) (?:original|inicial|anterior))\b"
)
# The package the question asked about, named as a whole.
WHOLE_PACKAGE = (
    r"\b(?:both|everything|all of (?:it|that|them)|the (?:whole|full|entire) (?:package|thing|lot)"
    r"|todo|ambos|ambas|las dos cosas|el paquete completo)\b"
)
# A format named loosely ("the Stories"), by the family of its code.
FAMILY = {
    "reel": r"reels?",
    "stor": r"stor(?:y|ies)|historias?",
    "tiktok": r"tik ?toks?",
    "integration": r"integrations?|integraci[oó]n(?:es)?",
    "dedicated": r"dedicated|dedicados?",
    "short": r"shorts?",
    "twitch": r"twitch",
    "ugc": r"ugc",
}
PackageExit = Literal["yes", "no", "other", "kept", "lapsed"]


@dataclass
class PackageTurn:
    """What one brand message did to the package question."""

    # The question still open after this message: asked now, or asked once more.
    question: PendingQuestion | None = None
    # How the message left the question that was pending; None when none was.
    exit: PackageExit | None = None
    # The question the message closed, for the words that say so.
    left: PendingQuestion | None = None

    @property
    def settled(self) -> set[str]:
        """The fields the question held open, once it is closed without a yes: they were open
        only because of it."""
        return {"deliverables", "brand_amount"} if self.exit in {"no", "other", "lapsed"} else set()


def package_reference(text: str, asked: list) -> bool:
    """A reference to the whole package, including loosely named formats like "the Stories"."""
    if first_match(WHOLE_PACKAGE, text):
        return True
    families = [next((name for name in FAMILY if name in line.code), None) for line in asked]
    return (
        bool(asked)
        and all(name and re.search(rf"\b(?:{FAMILY[name]})\b", text, re.IGNORECASE) for name in families)
        and not first_match(EXCLUSIVE, text)
    )


def resolve_package(text: str, patch: dict, question: PendingQuestion, scope_edit) -> bool | None:
    """Resolve shorthand against the pending items. Return None if no package was named."""
    asked = question.items or []
    reference = package_reference(text, asked)
    items = patch.get("deliverables", (None,))[0]
    if not items or not asked:
        return True if reference else None
    if reference and isinstance(scope_edit, ScopeEdit) and not scope_edit.reference:
        if scope_edit.operation == "add" and first_match(WHOLE_PACKAGE, text):
            # "Both plus a TikTok" adds to the held package, not just the standing Reel.
            items = apply_scope_edit(Terms(deliverables=asked), scope_edit)
        elif scope_edit.operation == "set":
            # "Two Reels and the Stories": fill in the loosely named Stories without
            # overriding any quantity or new format the brand explicitly supplied.
            stated = {line["code"] for line in items}
            items = [*items, *(line for line in asked if line.code not in stated)]
    resolved = Terms(deliverables=items)
    patch["deliverables"] = (resolved.model_dump()["deliverables"], patch["deliverables"][1])
    return {item.code: item.quantity for item in resolved.deliverables} == {
        item.code: item.quantity for item in asked
    }


def package_answer(
    text: str, question: PendingQuestion, named: Decimal | None, package: bool | None, standing
) -> PackageExit:
    """How the message answers the pending package question.

    A yes is an affirmative opening, or the same figure again, for no other package. Another
    figure or another package is another offer, whatever word opens it. A no, the earlier offer
    named in so many words, or its price, declines. "Actually" and "wait" are not a yes; the rest
    of the message says what they are.
    """
    if named is not None and named != Decimal(question.amount):
        # The standing price alone declines. "1,200 for both" explicitly bids on both.
        if package is None and standing and named == Decimal(standing):
            return "no"
        return "other"
    if first_match(DECLINE, text) or first_match(STANDING_OFFER, text) or is_refusal(text):
        return "no"
    if package is False:
        return "other"
    if hedge := first_match(HEDGE, text):
        # "Actually, yes." is a yes; "Actually…" alone is not.
        return "yes" if first_match(YES_OPENER, text[hedge.end() :]) else "kept"
    return "yes" if (first_match(YES_OPENER, text) or named is not None) else "kept"


PACKAGE_TERMS = (
    "paid_usage_days",
    "usage_channel",
    "usage_territory",
    "usage_deliverables",
    "exclusivity_days",
    "payment_days",
    "publication_date",
    "content_language",
)


def proposed_package(source: str, patch: dict, scope_edit) -> PendingQuestion | None:
    """A package and a figure named with an "if": held for confirmation, never applied alone."""
    if not (isinstance(scope_edit, ScopeEdit) and first_match(CONDITIONAL, source)):
        return None
    cash = {}
    conditional = " ".join(
        sentence for sentence in re.split(r"(?<=[.!?])\s+", source) if first_match(CONDITIONAL, sentence)
    )
    detect_cash(conditional or source, cash, set())
    if cash.get("brand_amount", (None,))[0] in (None, "0.00"):
        return None
    return PendingQuestion(
        kind="confirm_package",
        amount=cash["brand_amount"][0],
        items=patch.get("deliverables", (None,))[0] or None,
        proposed_terms={key: patch[key][0] for key in PACKAGE_TERMS if key in patch} or None,
    )


def package_question(
    source: str, previous: DealSheet, patch: dict, unresolved: set, scope_edit
) -> PackageTurn:
    """What this message does to the package question, with ``patch`` settled for it.

    While the question is open the package is restated for confirmation, never applied on its
    own. A yes applies it as the brand's counter: asking again would loop, since the answer can
    carry the same "if" as the question it answers.
    """
    pending = previous.pending("confirm_package")
    pending = pending if pending and pending.amount else None
    text = current_message_text(source)
    standing = (previous.published_price.quote if previous.published_price else {}).get("total")
    if not pending:
        return PackageTurn(question=proposed_package(source, patch, scope_edit))
    # An ambiguous scope or amount is never a yes, even when the message opens with "Deal".
    if unresolved & {"deliverables", "brand_amount"}:
        return PackageTurn(exit="other", left=pending)
    try:
        package = resolve_package(text, patch, pending, scope_edit)
    except ValueError:
        patch.pop("deliverables", None)
        unresolved.add("deliverables")
        return PackageTurn(exit="other", left=pending)
    amount = patch.get("brand_amount", (None,))[0]
    named = Decimal(amount) if amount is not None else None
    left = package_answer(text, pending, named, package, standing)
    if left == "yes":
        items = [line.model_dump(mode="json") for line in pending.items or ()]
        if items or patch.get("deliverables", (None,))[0]:
            patch["deliverables"] = (items or patch["deliverables"][0], source)
        patch.update({key: (value, source) for key, value in (pending.proposed_terms or {}).items()})
        patch["brand_amount"] = (pending.amount, source)
        unresolved -= {"deliverables", "brand_amount"}
        return PackageTurn(exit="yes", left=pending)
    if proposal := proposed_package(source, patch, scope_edit):
        return PackageTurn(proposal, exit="other", left=pending)
    if left == "other":
        # A figure is for the asked package when the message names it, or when it is above the
        # price on the table: nobody counters an offer upwards.
        asked_package = package or (
            "deliverables" not in patch and standing and named and named > Decimal(standing)
        )
        if named is not None and asked_package and pending.items:
            patch["deliverables"] = ([line.model_dump(mode="json") for line in pending.items], source)
            unresolved.discard("deliverables")
        return PackageTurn(exit="other", left=pending)
    if left == "no" or pending.asked >= MAX_ASKS:
        return PackageTurn(exit="no" if left == "no" else "lapsed", left=pending)
    return PackageTurn(pending.model_copy(update={"asked": pending.asked + 1}), "kept", pending)
