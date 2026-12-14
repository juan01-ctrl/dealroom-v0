from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, uuid5

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .agreements import agreement_view
from .approval_policy import creator_fingerprint
from .approvals import Conflict, Missing
from .grammar.categories import CATEGORIES
from .grammar.deliverables import DELIVERABLES
from .grammar.money import MAX_BRAND_AMOUNT
from .negotiation import compute_quote, negotiate
from .outcomes import summarize
from .terms import MAX_PACKAGE_UNITS, MAX_RIGHTS_DAYS, Terms
from .voice import default_voice

# The agreement amount has ten USD digits and two fractional digits in PostgreSQL.
MAX_AGREEMENT_AMOUNT = Decimal("9999999999.99")
Money = Annotated[str, Field(pattern=r"^[0-9]{1,8}(?:\.[0-9]{1,2})?$")]
CATEGORY_CODES = sorted({*CATEGORIES, "betting"})
APPROVAL_CODES = (
    "youtube_dedicated_video",
    "dietary_supplement",
    "product_only",
    "short_lead_time",
    "english_content",
)


class Setting(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Voice(Setting):
    tone: Literal["warm", "direct"]
    length: Literal["concise", "standard"]
    emoji: bool
    note: str = Field(default="", max_length=200)


class RightsPolicy(Setting):
    percentage: int = Field(ge=0, le=100, strict=True)
    maximum_days: int = Field(ge=0, le=MAX_RIGHTS_DAYS, strict=True)


class BundlePolicy(Setting):
    minimum_units: int = Field(ge=2, le=MAX_PACKAGE_UNITS, strict=True)
    maximum_discount_percentage: int = Field(ge=0, le=100, strict=True)


class Settings(Setting):
    rates: dict[str, tuple[Money, Money]]
    paid_usage: RightsPolicy
    exclusivity: RightsPolicy
    bundle: BundlePolicy | None
    maximum_net_days: int = Field(ge=0, le=365, strict=True)
    content_languages: list[Literal["en", "es"]] = Field(min_length=1, max_length=2)
    blocked_categories: list[str] = Field(max_length=len(CATEGORY_CODES))
    needs_approval: list[str] = Field(max_length=len(APPROVAL_CODES))
    minimum_lead_days: int = Field(ge=0, le=365, strict=True)
    # Decision D2: what the brand is told about the content once its license ends. Empty uses
    # the default (it stays on the creator's channel; the brand's paid use stops).
    content_after_license: str = Field(default="", max_length=300)
    voice: Voice

    @model_validator(mode="after")
    def policy_checks(self):
        if not self.rates or not set(self.rates) <= DELIVERABLES.keys():
            raise ValueError("Select supported deliverables.")
        for code, (listed, floor) in self.rates.items():
            if Decimal(listed) <= 0 or Decimal(floor) > Decimal(listed):
                raise ValueError(
                    "Each active deliverable needs a positive list price at or above its floor."
                )
            self.rates[code] = (f"{Decimal(listed):.2f}", f"{Decimal(floor):.2f}")
        for values, allowed in (
            (self.content_languages, ("en", "es")),
            (self.blocked_categories, CATEGORY_CODES),
            (self.needs_approval, APPROVAL_CODES),
        ):
            if len(values) != len(set(values)) or not set(values) <= set(allowed):
                raise ValueError("Use distinct supported policy values.")
        if (
            "dietary_supplements" in self.blocked_categories
            and "dietary_supplement" in self.needs_approval
        ):
            raise ValueError("A blocked category cannot also require approval.")
        highest_rate = max(self.rates, key=lambda code: Decimal(self.rates[code][0]))
        maximum_scope = Terms(
            deliverables=[{"code": highest_rate, "quantity": MAX_PACKAGE_UNITS}],
            paid_usage_days=MAX_RIGHTS_DAYS,
            exclusivity_days=MAX_RIGHTS_DAYS,
        )
        policy = self.model_dump(mode="json")
        policy["bundle"] = None
        total = Decimal(compute_quote(maximum_scope, policy, stage=0)["total"])
        if total + MAX_BRAND_AMOUNT > MAX_AGREEMENT_AMOUNT:
            raise ValueError("These rates and surcharges can exceed the supported quote amount.")
        return self


class SettingsUpdate(Setting):
    version: int = Field(ge=1, strict=True)
    settings: Settings


class ActiveDeal(BaseModel):
    """A category the creator is already committed to, which the agent protects."""

    category: str
    brand: str
    start_date: str | None = None
    end_date: str | None = None


class SettingsView(BaseModel):
    creator_id: str
    version: int
    settings: Settings
    active_deals: list[ActiveDeal] = Field(default_factory=list)
    blocked_category_options: list[str] = Field(default_factory=lambda: CATEGORY_CODES.copy())
    approval_options: list[str] = Field(
        default_factory=lambda: [
            "youtube_dedicated_video",
            "dietary_supplement",
        ]
    )


class ActivityItem(BaseModel):
    id: int
    type: Literal[
        "filtered", "countered", "escalated", "closed", "declined", "cancel_requested", "question"
    ]
    conversation_id: str
    brand_name: str
    created_at: datetime | None
    amount: str | None = None
    category: str | None = None
    # A question the agent noted for the creator instead of answering it.
    note: str | None = None


class InvalidSettings(Exception):
    pass


def settings_from_creator(creator):
    profile = creator["profile"]
    return Settings(
        **{
            name: profile[name]
            for name in (
                "rates",
                "paid_usage",
                "exclusivity",
                "maximum_net_days",
                "content_languages",
                "blocked_categories",
                "needs_approval",
            )
        },
        bundle=profile.get("bundle"),
        minimum_lead_days=profile.get("minimum_lead_days", 0),
        content_after_license=profile.get("content_after_license", ""),
        voice=profile.get("voice_settings", default_voice(creator["id"])),
    )


class CreatorWorkspace:
    def __init__(self, chats):
        self.chats = chats

    async def require(self, connection, creator_id, actor):
        if creator_id != actor:
            raise Missing
        cursor = await connection.execute(
            "SELECT id,profile,voice,policy_version FROM challenge_creator WHERE id=%s", (creator_id,)
        )
        row = await cursor.fetchone()
        if not row:
            raise Missing
        return row

    async def settings(self, creator_id, actor):
        async with self.chats.connection() as connection:
            creator = await self.require(connection, creator_id, actor)
            reservations = await self.chats.reservations(connection, creator_id)
            return SettingsView(
                creator_id=creator_id,
                version=creator["policy_version"],
                settings=settings_from_creator(creator),
                active_deals=[ActiveDeal(**row) for row in reservations],
            )

    async def save(self, creator_id, actor, payload):
        async with self.chats.connection() as connection:
            await self.require(connection, creator_id, actor)
            creator = await self.chats.agreements.lock_creator(connection, creator_id)
            if creator["policy_version"] != payload.version:
                raise Conflict("These settings changed. Reload the saved version before editing.")
            if set(payload.settings.rates) != set(creator["profile"]["rates"]):
                raise InvalidSettings("Edit the rates for this creator’s existing deliverables.")
            version = creator["policy_version"] + 1
            serialized = payload.settings.model_dump(mode="json")
            profile = (
                creator["profile"]
                | {key: value for key, value in serialized.items() if key != "voice"}
                | {"voice_settings": serialized["voice"]}
            )
            # Pending approvals and published offers are stamped with the rules, not the wording.
            # A wording-only save (voice, the after-license answer) keeps the stamp; any other
            # save moves it, even back to old values, so restoring a previous policy never revives
            # an approval made before the change.
            wording = {"voice", "content_after_license"}
            saved = settings_from_creator(creator).model_dump(mode="json")
            if {k: v for k, v in saved.items() if k not in wording} != {
                k: v for k, v in serialized.items() if k not in wording
            }:
                profile["rules_version"] = version
            await connection.execute(
                "INSERT INTO challenge_creator_policy_version (creator_id,version,settings) VALUES (%s,%s,%s)",
                (creator_id, version, Jsonb(serialized)),
            )
            await connection.execute(
                "UPDATE challenge_creator SET profile=%s,policy_version=%s WHERE id=%s",
                (Jsonb(profile), version, creator_id),
            )
            reservations = await self.chats.reservations(connection, creator_id)
            return SettingsView(
                creator_id=creator_id,
                version=version,
                settings=payload.settings,
                active_deals=[ActiveDeal(**row) for row in reservations],
            )

    async def record_initial(self, connection, creator):
        await connection.execute(
            """
            INSERT INTO challenge_creator_policy_version (creator_id,version,settings)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
            """,
            (
                creator["id"],
                creator["policy_version"],
                Jsonb(settings_from_creator(creator).model_dump(mode="json")),
            ),
        )

    async def outcomes(self, creator_id, actor):
        async with self.chats.connection() as connection:
            await self.require(connection, creator_id, actor)
            rows = await connection.execute(
                """
                SELECT a.*, c.brand_name FROM challenge_agreement_head h
                JOIN challenge_agreement a ON a.id=h.agreement_id
                JOIN challenge_conversation c ON c.id=a.conversation_id
                WHERE a.creator_id=%s ORDER BY a.created_at DESC,a.id DESC
                """,
                (creator_id,),
            )
            deals = [
                agreement_view(row) | {"brand_name": row["brand_name"]} for row in await rows.fetchall()
            ]
            return {"deals": deals, "summary": summarize([deal["comparison"] for deal in deals])}

    async def activity(self, creator_id, actor):
        async with self.chats.connection() as connection:
            await self.require(connection, creator_id, actor)
            rows = await connection.execute(
                """
                SELECT e.id, e.conversation_id::text, c.brand_name, e.created_at,
                  CASE e.type WHEN 'agreement.closed' THEN 'closed'
                    WHEN 'cancel.requested' THEN 'cancel_requested'
                    WHEN 'question.noted' THEN 'question'
                    WHEN 'approval.waiting' THEN 'escalated'
                    WHEN 'deal.updated' THEN CASE WHEN e.data->>'cancel_requested' = 'true' THEN 'cancel_requested'
                      WHEN e.data->>'status' = 'quoted' THEN 'countered'
                      WHEN e.data->>'status' = 'declined' THEN 'declined' ELSE 'filtered' END
                    ELSE CASE e.data->>'status' WHEN 'quoted' THEN 'countered'
                      WHEN 'declined' THEN 'declined' ELSE 'filtered' END END AS type,
                  CASE e.type WHEN 'agreement.closed' THEN e.data->'agreement'->>'amount'
                    WHEN 'deal.updated' THEN CASE e.data->>'status'
                      WHEN 'quoted' THEN e.data->'quote'->>'total' END END AS amount,
                  CASE WHEN e.data->>'status' = 'declined' THEN e.data->'terms'->>'category' END AS category,
                  CASE WHEN e.type = 'question.noted'
                    THEN (SELECT string_agg(q, ' ') FROM jsonb_array_elements_text(e.data->'questions') q)
                    END AS note
                FROM challenge_event e JOIN challenge_conversation c ON c.id=e.conversation_id
                WHERE c.creator_id=%s AND (e.type IN
                  ('agreement.closed','approval.waiting','cancel.requested','question.noted') OR
                  (e.type='deal.updated' AND (e.data->>'status' IN ('filtered','declined')
                    OR e.data->>'cancel_requested' = 'true' OR (
                    e.data->>'status' = 'quoted' AND e.data->'brand'->>'latest_amount' IS NOT NULL
                    AND e.data->'quote'->>'total' <> e.data->'brand'->>'latest_amount'
                  ))))
                ORDER BY e.id DESC LIMIT 30
                """,
                (creator_id,),
            )
            return await rows.fetchall()

    async def seed_examples(self, connection):
        now = datetime.now(UTC)
        date = (now.date() + timedelta(days=45)).isoformat()
        examples = (
            (
                "lucia",
                "Sample · Trail Supply",
                f"Fitness apparel brand. One Instagram Reel in Spanish on {date}, organic only, no exclusivity, net 30. Our budget is USD 800.",
            ),
            ("lucia", "Sample · New outreach", "Hi, we'd like to work on something together."),
            ("tomas", "Sample · Filtered", "Click here to claim your marketing prize."),
            # A fresh start shows every part of the creator's side (audit plan 4.4, E6): a decision
            # waiting for her and a closed deal in Outcomes.
            (
                "lucia",
                "Sample · Needs your OK",
                f"Sportswear brand. One Instagram Reel in Spanish on {date}, organic only, 120 days of exclusivity, net 30. Budget USD 2,000.",
            ),
            (
                "lucia",
                "Sample · Closed deal",
                f"Fitness apparel brand. One Instagram Reel in Spanish on {date}, organic only, no exclusivity, net 30. Our budget is USD 1,200.",
            ),
        )
        # These run through the worker, as a brand's message would: the approval needs the turn's
        # checkpoint to resume, and the close needs the close path's policy check.
        by_worker = {"Sample · Needs your OK"}
        confirmed = {"Sample · Closed deal"}
        for creator_id, brand, source in examples:
            conversation = uuid5(NAMESPACE_URL, f"dealroom-demo:{brand}")
            cursor = await connection.execute(
                """
                INSERT INTO challenge_conversation (id,creator_id,brand_name)
                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
                """,
                (conversation, creator_id, brand),
            )
            if not await cursor.fetchone():
                continue
            creator = await self.require(connection, creator_id, creator_id)
            result = await self.chats.enqueue(
                connection, conversation, "demonstration", brand, {"message": source}
            )
            action = {"id": result["action_id"], "conversation_id": conversation}
            if brand in by_worker:
                continue
            message = await (
                await connection.execute(
                    "SELECT id FROM challenge_message WHERE job_id=%s AND role='brand'", (action["id"],)
                )
            ).fetchone()
            outcome = negotiate(source, message["id"], creator["profile"] | {"id": creator_id}, now)
            await self.chats.write_sheet(
                connection, action, outcome["sheet"], policy_fingerprint=creator_fingerprint(creator)
            )
            if outcome["reply"]:
                await self.chats.finish_reply(connection, action, outcome["reply"])
            else:
                await connection.execute(
                    "UPDATE challenge_job SET state='done' WHERE id=%s", (action["id"],)
                )
            if brand in confirmed:
                # The brand confirms the quote; the worker closes it like any confirmation.
                await self.chats.agreements.submit(
                    conversation,
                    action["id"],
                    "confirm",
                    "brand",
                    f"seed:{brand}",
                    existing_connection=connection,
                )
