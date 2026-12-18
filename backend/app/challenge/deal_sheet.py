"""The deal sheet: what the agent knows about one negotiation, saved after every brand turn.

The sheet is stored as JSON in ``challenge_deal_sheet.payload`` and read back as the
previous sheet on the next turn. These models give that JSON one typed shape, so the
negotiation code reads named fields instead of probing a dict for optional keys.
"""

import hashlib
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .fields import FieldIssue
from .scope_coverage import ScopeCoverage
from .term_changes import TermChange
from .terms import Deliverable, Terms

RequirementKind = Literal["raw_assets", "newsletter", "performance", "in_person", "other"]
DealStatus = Literal["clarifying", "quoted", "awaiting_review", "declined", "withdrawn", "filtered"]

# What a reply told the brand without changing the offer: the language it answered in, the
# fields it asked for, an offer restated and waiting for a yes, the notice about who approves,
# the questions it said were noted. A turn that keeps the offer writes no sheet, so the store
# saves these on their own and lays them over the sheet for the next turn. A flag that only
# lives on the sheet is lost on exactly those turns: add new ones here.
TURN_FLAGS = (
    "paused",
    "scope_gap",
    "pending_term_changes",
    "pending_conditions",
    "reply_language",
    "last_asked",
    "pending_question",
    "reply_acts",
    "authority_noted",
    "noted_questions",
)


def turn_flags(sheet: dict[str, Any]) -> dict[str, Any]:
    """This turn's flags as the sheet holds them. An absent flag is saved as cleared."""
    return {key: sheet.get(key) for key in TURN_FLAGS}


def with_turn_flags(sheet: dict[str, Any], flags: dict[str, Any]) -> dict[str, Any]:
    """The sheet the next turn reads: every saved flag replaces the sheet's own, set or cleared."""
    saved = {key: flags[key] for key in TURN_FLAGS if key in flags}
    kept = {key: value for key, value in sheet.items() if key not in saved}
    return kept | {key: value for key, value in saved.items() if value is not None}


# Keys that are written only when they hold a value, so the stored JSON (and the
# deal.updated frame the browser reads) keeps the shape it had before typing.
OPTIONAL_KEYS = (
    "paused",
    "scope_gap",
    "pending_term_changes",
    "status",
    "brief_notes",
    "pending_format",
    "tier",
    "original_deliverables",
    "last_published_terms",
    "last_published_price",
    "scope_alternative",
    "revision_id",
    "rights_not_offered",
    "highest_brand_amount",
    "budget_terms",
    "concession_anchor",
    "final_countered",
    "firm_counter_key",
    "pushed_back",
    "best_offers",
    "payment_countered",
    "mandatory_payment",
    "noted_questions",
    "pending_question",
    "reply_acts",
    "authority_noted",
    "review_reasons",
    "first_counter",
    "counter_budget_blocked",
    "agreed_amount",
    "cancel_requested",
    "reschedule_after",
    "rejected_product",
    "rejected_offer",
    "creator_condition",
)


class BrandBudget(BaseModel):
    """The brand's budget over the negotiation: the first figure it named and the latest one."""

    first_amount: str | None = None
    latest_amount: str | None = None
    product_only: bool = False


class Evidence(BaseModel):
    """The brand's own words behind one term: the message and the exact span it came from."""

    message_id: int
    text: str


def requirement_id(kind: str, text: str) -> str:
    """A stable ID from the kind and the brand's words: two different extras never merge."""
    words = re.sub(r"[^\w]+", " ", text.casefold()).strip()
    return f"{kind}:{hashlib.sha1(words.encode()).hexdigest()[:10]}"


class PendingRequirement(BaseModel):
    kind: RequirementKind
    evidence: Evidence
    id: str = ""
    # The brand insisted and the request was passed to the creator: it is not passed again.
    escalated: bool = False
    # An in-person request: the event's own date (ISO) and city or venue, from the brand's words.
    # Kept apart from the content's publication date. Sheets saved before these read as None.
    event_date: str | None = None
    event_location: str | None = None

    @model_validator(mode="after")
    def stable_id(self):
        # Sheets saved before IDs existed get theirs from the stored evidence.
        if not self.id:
            self.id = requirement_id(self.kind, self.evidence.text)
        return self


class FirstOffer(BaseModel):
    """The brand's opening budget and the terms it covered, the baseline for uplift."""

    amount: str
    terms: dict[str, Any] = Field(default_factory=dict)


# Where the conversation stands, derived from the sheet (audit M1). Every turn starts from it:
# a brand message is read as an answer to the pending question first, and only then as anything
# else. The phase is computed, never stored, so it cannot disagree with the fields it comes from.
Phase = Literal["intake", "quoted", "awaiting_brand", "awaiting_creator", "closed"]
PendingKind = Literal["close_offer", "confirm_package", "choose_usage"]
# What a reply did that the next turn needs to know. Written from the code-built reply when it
# is made, so a drafted rewording of the reply cannot lose it (audit RC4).
ReplyAct = Literal["review_pending", "asked_go_ahead_without", "invited_confirm", "invited_deal"]


class PendingQuestion(BaseModel):
    """The one yes/no question the last reply put to the brand, and what a yes settles.

    - close_offer: the reply restated the offer ``offer`` (an offer key) and asked for a yes; a
      yes closes exactly that offer.
    - confirm_package: the brand named a package and a figure as a condition ("say $850 for just
      the Reel", "1,500 if you add a set of Stories"); the reply asked whether that is the offer.
      A yes, or the same package and figure again, makes it the brand's counter. Until then the
      package is held here and never applied to the terms.

    This is the only place a question is kept (audit A4). The sheet used to hold the package
    question a second time as ``pending_scope``; a turn could clear one copy and leave the other.
    """

    kind: PendingKind
    offer: str | None = None
    amount: str | None = None
    items: list[Deliverable] | None = None
    proposed_terms: dict[str, Any] | None = None
    # choose_usage: the paid usage the brand asked about. ``amount`` is that option's total and
    # ``offer`` the standing offer it would replace; a yes alone closes neither.
    usage_days: int | None = None
    usage_channel: Literal["direct", "whitelisted"] | None = None
    usage_territory: str | None = None
    usage_deliverables: list[str] | None = None
    # How many times the question went out.
    asked: int = 1


class PublishedPrice(BaseModel):
    stage: int
    quote: dict[str, Any]
    first_counter: bool = False


class BrandCondition(BaseModel):
    kind: Literal["legal", "finance", "client", "management", "compliance", "external"]
    source_id: int | str
    offer_id: str | None = None


class DealSheet(BaseModel):
    # The store adds bookkeeping keys of its own (offer_id, revision_id, comparison).
    model_config = ConfigDict(extra="allow")

    status: DealStatus | None = None
    pending_term_changes: dict[str, TermChange] | None = None
    scope_gap: ScopeCoverage | None = None
    tier: int | None = None
    terms: Terms = Field(default_factory=Terms)
    first_offer: FirstOffer | None = None
    # An amendment of a signed agreement keeps the original deal's uplift baseline.
    baseline_frozen: bool = False
    reply_language: Literal["en", "es"] | None = None
    brand: BrandBudget = Field(default_factory=BrandBudget)
    evidence: dict[str, Evidence] = Field(default_factory=dict)
    stage: int = 0
    score: int = 0
    # The priced offer. Its internal keys (floors never among them) are listed in
    # negotiation.INTERNAL_QUOTE_FIELDS and removed before the brand sees it.
    quote: dict[str, Any] | None = None
    # Every price we put in front of the brand. A brand quotes them back next to its own
    # counter ("1,125 is still over, I can do 1,050"), and they are never its offer.
    quoted: list[str] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    defaults: list[str] = Field(default_factory=list)
    valid_until: str | None = None
    offer_id: str | None = None
    revision_id: str | None = None
    category_asked: int = 0
    # How many times each field was asked, and why an open field could not be used.
    asked: dict[str, int] = Field(default_factory=dict)
    field_issues: dict[str, FieldIssue] = Field(default_factory=dict)
    # The fields (or "deliverables_choice") the last clarifying reply asked for.
    last_asked: list[str] | None = None
    pending_conditions: list[BrandCondition] = Field(default_factory=list)
    pending_requirements: list[PendingRequirement] = Field(default_factory=list, max_length=4)
    # Content notes from the brief in the brand's words (R11): shown back, never priced.
    brief_notes: list[str] | None = Field(default=None, max_length=5)
    # A format the brand named without a count ("some YouTube Shorts"), kept until one arrives.
    pending_format: str | None = None
    original_deliverables: list[Deliverable] | None = None
    last_published_terms: dict[str, Any] | None = None
    last_published_price: PublishedPrice | None = None
    scope_alternative: dict[str, Any] | None = None
    # Rights the brand asked for that no quote includes (ownership, buyout, perpetual,
    # sublicensing). Kept so the creator sees the request; the brand is told once.
    rights_not_offered: list[str] | None = None
    # The brand's highest figure for the current package: later, lower numbers never undercut it.
    highest_brand_amount: str | None = None
    # The package the brand's figure was named for. The figure is a budget for that package
    # and smaller ones, never for one that has grown past it since.
    budget_terms: dict[str, Any] | None = None
    # The brand's figure when our price last moved for this package: we move again only
    # when the brand moves from it.
    concession_anchor: str | None = None
    # A final offer at or above the floor was countered once for this package.
    final_countered: bool | None = None
    firm_counter_key: str | None = None
    # The brand's push on our price ("can you do better?") already earned its one step.
    pushed_back: bool | None = None
    # The lowest total we published for each package (by ``offer_key_of``): a brand that comes
    # back to a package never pays more than it was already offered for it.
    best_offers: dict[str, str] | None = None
    # The quote stated the creator's payment term instead of the longer one the brand asked for.
    payment_countered: bool | None = None
    mandatory_payment: Evidence | None = None
    # The question the last reply asked the brand to answer with a yes, and what the yes settles
    # (audit plan 3.2, audit M1). Replaces the old ``awaiting_confirmation`` offer key.
    pending_question: PendingQuestion | None = None
    # What the last reply did (said the review is pending, asked to go ahead without an item...).
    reply_acts: list[ReplyAct] | None = None
    # The authority notice was given once; later claims get the short form.
    authority_noted: bool | None = None
    # Questions this turn's reply said were noted for the creator (audit plan 3.5).
    noted_questions: list[str] | None = None
    # Why the offer under review needs the creator's OK. Held for as long as the review is open,
    # so a later turn that changes nothing can still say what is being decided.
    review_reasons: list[str] | None = None
    first_counter: bool | None = None
    counter_budget_blocked: bool | None = None
    # In an amendment: the amount of the agreement being changed, to compare new totals with.
    agreed_amount: str | None = None
    # In an amendment: the brand asked to cancel the agreement itself, which only the creator can do.
    paused: bool | None = None
    cancel_requested: bool | None = None
    reschedule_after: date | None = None
    # The creator passed on the product itself (a category review rejected). Only this product
    # is over: the brand may still offer another one in the same conversation, which is screened
    # and quoted as usual. {"category": code, "words": the brand's words for it}.
    rejected_product: dict[str, Any] | None = None
    # The proposal the creator rejected (package and amount). That proposal is retired, not the
    # conversation: it cannot be accepted or sent to the creator again, but a different price or
    # scope is negotiated as usual.
    rejected_offer: dict[str, Any] | None = None
    # The proposal the creator answered with a request for the brand ("ask them to move it to
    # mid-January"). Not rejected: the brand is expected to come back with the changed terms.
    creator_condition: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def migrate_awaiting_confirmation(cls, data: Any) -> Any:
        """Sheets stored before audit M1 hold the offer key as ``awaiting_confirmation``."""
        if isinstance(data, dict) and "awaiting_confirmation" in data:
            data = dict(data)
            offer = data.pop("awaiting_confirmation")
            if offer and not data.get("pending_question"):
                data["pending_question"] = {"kind": "close_offer", "offer": offer}
        return data

    @model_validator(mode="before")
    @classmethod
    def migrate_pending_scope(cls, data: Any) -> Any:
        """Sheets stored before audit A4 hold the package question twice. ``pending_question``
        is the one that counts: where it was cleared, the question is no longer pending."""
        if isinstance(data, dict) and "pending_scope" in data:
            data = {key: value for key, value in data.items() if key != "pending_scope"}
        return data

    @property
    def phase(self) -> Phase:
        if self.status in {"declined", "withdrawn", "filtered"}:
            return "closed"
        if self.status == "awaiting_review":
            return "awaiting_creator"
        if self.pending_question:
            return "awaiting_brand"
        if self.status == "quoted" and self.quote:
            return "quoted"
        return "intake"

    def pending(self, kind: PendingKind) -> PendingQuestion | None:
        question = self.pending_question
        return question if question and question.kind == kind else None

    def said(self, act: ReplyAct) -> bool:
        """Whether the last reply did ``act``."""
        return act in (self.reply_acts or ())

    @property
    def published_terms(self) -> dict[str, Any] | None:
        """The package last offered to the brand, even if the current turn holds no quote."""
        return (self.quote or {}).get("offer_terms") or self.last_published_terms

    @property
    def published_price(self) -> PublishedPrice | None:
        if self.status == "quoted" and self.quote:
            return PublishedPrice(
                stage=self.stage, quote=self.quote, first_counter=bool(self.first_counter)
            )
        if self.status in {"clarifying", "awaiting_review"}:
            # While a question or a creator review is open, the last price the brand saw
            # still stands.
            return self.last_published_price
        return None

    @property
    def opening_deliverables(self) -> list[dict[str, Any]] | None:
        """The deliverables of the brand's first brief, the reference for "as in the brief"."""
        if self.original_deliverables:
            return [line.model_dump(mode="json") for line in self.original_deliverables]
        first = (self.first_offer.terms if self.first_offer else {}).get("deliverables")
        return first or (self.terms.model_dump(mode="json")["deliverables"] or None)

    def dump(self) -> dict[str, Any]:
        """The JSON to store. Optional keys are left out rather than written as null."""
        data = self.model_dump(mode="json")
        if not self.pending_conditions:
            data.pop("pending_conditions")
        if not self.pending_requirements:
            data.pop("pending_requirements")
        return {
            key: value for key, value in data.items() if key not in OPTIONAL_KEYS or value is not None
        }
