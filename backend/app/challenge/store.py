import asyncio
import json
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from .agreements import Agreements, agreement_view, firm_terms
from .approval_policy import creator_fingerprint, policy_matches
from .approvals import ApprovalStore, Conflict, Missing
from .conditions import assent_after_clearance, close_blocker, same_offer, usage_option
from .creator_workspace import CreatorWorkspace
from .deal_sheet import DealSheet, turn_flags, with_turn_flags
from .grammar.common import current_message_text
from .grammar.dates import date_evidence, publication_date_supported
from .negotiation import (
    ScopedOffer,
    accepts_standing_usage_offer,
    brand_sheet,
    policy_result,
)
from .notify import POLLING, Doorbell
from .outcomes import comparison_for_sheet
from .terms import Terms, acceptance_target

MIGRATIONS = Path(__file__).resolve().parents[2] / "challenge_migrations"
CREATORS = Path(__file__).with_name("creators.json")


# Seeded working-term answers that were reworded, by creator and topic, in their old English
# wording. The tag answer named Stories and Shorts on deals without them.
SUPERSEDED_WORKING_TERMS = {
    "lucia": {
        "tag_link": "Yes: she tags your account and puts your link in the caption "
        "(on Stories, as a link sticker).",
    },
    "tomas": {
        "tag_link": "Yes: he mentions your brand and puts your link in the description "
        "(on Shorts, in the comments pinned at the top).",
    },
}


class ChatStore:
    def __init__(self, url, *, pool_size: int | None = None, listen: bool = False):
        """``pool_size`` turns on a connection pool, opened on first use in the running event
        loop (audit plan 4.1, R3). Without it every operation opens its own connection, which
        tests and one-shot scripts that run several event loops rely on. ``listen`` wakes
        waiters on database notifications instead of polling (4.2); it too starts on first use."""
        self.url = url
        self.pool_size = pool_size
        self.bell = Doorbell(url) if listen else None
        self.pool: AsyncConnectionPool | None = None
        self._opening = asyncio.Lock()
        self.approvals = ApprovalStore(self)
        self.agreements = Agreements(self)
        self.workspace = CreatorWorkspace(self)

    async def open_pool(self) -> AsyncConnectionPool | None:
        if not self.pool_size:
            return None
        async with self._opening:
            if self.pool is None:
                pool = AsyncConnectionPool(
                    self.url,
                    min_size=1,
                    max_size=self.pool_size,
                    kwargs={"row_factory": dict_row},
                    check=AsyncConnectionPool.check_connection,
                    open=False,
                )
                await pool.open()
                self.pool = pool
        return self.pool

    @contextmanager
    def watch(self, key: str):
        """A ticket to wait on after reading: rung by ``notify.JOBS`` or a conversation's id."""
        if self.bell is None:
            yield POLLING
            return
        with self.bell.watch(key) as ticket:
            yield ticket

    async def close(self) -> None:
        if self.bell is not None:
            await self.bell.close()
        if self.pool is not None:
            pool, self.pool = self.pool, None
            await pool.close()

    @asynccontextmanager
    async def connection(self):
        # Same transaction rule either way: committed when the block ends normally, rolled
        # back when it raises.
        if self.pool_size and (pool := self.pool or await self.open_pool()):
            async with pool.connection() as connection:
                yield connection
            return
        async with await AsyncConnection.connect(self.url, row_factory=dict_row) as connection:
            yield connection

    async def migrate(self, *, seed_examples=False):
        async with self.connection() as connection:
            await connection.execute("SELECT pg_advisory_xact_lock(hashtext('challenge-migration'))")
            await connection.execute(
                "CREATE TABLE IF NOT EXISTS challenge_schema_version (name text PRIMARY KEY)"
            )
            for migration in sorted(MIGRATIONS.glob("*.sql")):
                applied = await (
                    await connection.execute(
                        "SELECT 1 FROM challenge_schema_version WHERE name=%s", (migration.name,)
                    )
                ).fetchone()
                if not applied:
                    await connection.execute(migration.read_text())
                    await connection.execute(
                        "INSERT INTO challenge_schema_version VALUES (%s)", (migration.name,)
                    )
            for profile in json.loads(CREATORS.read_text()):
                creator_id, name, voice = (profile.pop(field) for field in ("id", "name", "voice"))
                await connection.execute(
                    "INSERT INTO challenge_creator (id,name,voice,profile) VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                    (creator_id, name, voice, Jsonb(profile)),
                )
                if working := profile.get("working_terms"):
                    # Answers about production (tags, drafts, music): wording, not price, so a
                    # creator seeded before they existed gets them without a new policy stamp.
                    await connection.execute(
                        "UPDATE challenge_creator SET profile = profile || %s "
                        "WHERE id=%s AND NOT (profile ? 'working_terms')",
                        (Jsonb({"working_terms": working}), creator_id),
                    )
                    # A seeded answer whose wording was replaced gets the new one; an answer
                    # the creator wrote herself is never touched.
                    for topic, old in SUPERSEDED_WORKING_TERMS.get(creator_id, {}).items():
                        await connection.execute(
                            "UPDATE challenge_creator SET profile = jsonb_set(profile, "
                            "ARRAY['working_terms', %s], %s) "
                            "WHERE id=%s AND profile->'working_terms'->%s->>'en' = %s",
                            (topic, Jsonb(working[topic]), creator_id, topic, old),
                        )
                if deal := profile.get("active_deal"):
                    await connection.execute(
                        """
                        INSERT INTO challenge_category_reservation (creator_id,category,brand,end_date)
                        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING
                        """,
                        (creator_id, deal["category"], deal["brand"], deal["end_date"]),
                    )
                current = await self.workspace.require(connection, creator_id, creator_id)
                await self.workspace.record_initial(connection, current)
            if seed_examples:
                await self.workspace.seed_examples(connection)
        async with AsyncPostgresSaver.from_conn_string(self.url) as saver:
            await saver.setup()

    async def creators(self):
        async with self.connection() as connection:
            cursor = await connection.execute("SELECT id, name FROM challenge_creator ORDER BY id")
            return await cursor.fetchall()

    async def inbox(self, creator_id, *, filtered=False):
        async with self.connection() as connection:
            if not await (
                await connection.execute("SELECT id FROM challenge_creator WHERE id = %s", (creator_id,))
            ).fetchone():
                raise Missing
            # The amount is the deal's value as it stands: the agreed amount once closed,
            # otherwise the creator's published offer, and only then the brand's number.
            # Work that needs the creator sorts first, then open negotiations, then closed ones.
            cursor = await connection.execute(
                """
                SELECT id, brand_name, state, amount, amount_kind, product_only, score, last_activity_at,
                       retry_action_id FROM (
                SELECT c.id, c.brand_name,
                       CASE WHEN a.amount IS NOT NULL THEN 'closed'
                            WHEN j.state IN ('queued','running','waiting','failed') THEN j.state
                            ELSE coalesce(s.payload->>'status', j.state) END AS state,
                       coalesce(a.amount::text, s.payload->'quote'->>'total',
                                s.payload->'brand'->>'latest_amount') AS amount,
                       CASE WHEN a.amount IS NOT NULL THEN 'agreed'
                            WHEN s.payload->'quote'->>'total' IS NOT NULL THEN 'offer'
                            WHEN s.payload->'brand'->>'latest_amount' IS NOT NULL THEN 'brand'
                       END AS amount_kind,
                       coalesce((s.payload->'brand'->>'product_only')::boolean,false) AS product_only,
                       coalesce((s.payload->>'score')::integer,0) AS score,
                       coalesce((s.payload->>'tier')::integer,1) AS tier,
                       coalesce(
                           (SELECT max(e.created_at) FROM challenge_event e WHERE e.conversation_id = c.id),
                           c.created_at
                       ) AS last_activity_at,
                       CASE WHEN a.amount IS NULL AND j.state = 'failed' THEN j.id END AS retry_action_id,
                       j.sequence
                FROM challenge_conversation c
                JOIN LATERAL (
                    SELECT id, sequence, state FROM challenge_negotiation_job
                    WHERE conversation_id = c.id ORDER BY sequence DESC LIMIT 1
                ) j ON true
                LEFT JOIN LATERAL (
                    SELECT payload FROM challenge_deal_sheet WHERE conversation_id=c.id ORDER BY id DESC LIMIT 1
                ) s ON true
                LEFT JOIN challenge_agreement a ON a.conversation_id = c.id
                WHERE c.creator_id = %s
                  AND coalesce(s.payload->>'status' = 'filtered' AND j.state='done',false) = %s
                ) rows
                ORDER BY CASE WHEN state = 'waiting' THEN 0
                              WHEN state = 'closed' THEN 2
                              WHEN state IN ('declined','withdrawn','filtered') THEN 3
                              ELSE 1 END,
                         tier DESC, score DESC, sequence DESC, id
                """,
                (creator_id, filtered),
            )
            return await cursor.fetchall()

    async def start(self, creator_id, brand_name, message, key, *, brand_principal_id=None):
        payload = {"creator_id": creator_id, "brand_name": brand_name, "message": message}
        scope = f"start:{brand_principal_id}" if brand_principal_id else "start"
        async with self.connection() as connection:
            replay = await self.replay(connection, scope, key, payload)
            if replay:
                return replay
            if not await (
                await connection.execute("SELECT id FROM challenge_creator WHERE id = %s", (creator_id,))
            ).fetchone():
                raise Missing
            conversation = uuid4()
            await connection.execute(
                """
                INSERT INTO challenge_conversation (id, creator_id, brand_name, brand_principal_id)
                VALUES (%s, %s, %s, %s)
                """,
                (conversation, creator_id, brand_name, brand_principal_id),
            )
            return await self.enqueue(connection, conversation, scope, key, payload)

    async def add_message(self, conversation_id, message, key):
        scope, payload = str(conversation_id), {"message": message}
        async with self.connection() as connection:
            replay = await self.replay(connection, scope, key, payload)
            if replay:
                return replay
            conversation = await self.get_conversation(connection, conversation_id)
            await self.agreements.lock_creator(connection, conversation["creator_id"])
            await self.get_conversation(connection, conversation_id, lock=True)
            if agreement := await self.agreements.get(connection, conversation_id=conversation_id):
                return await self.agreements.open_amendment(
                    connection, conversation, agreement, scope, key, payload
                )
            current = await self.latest_sheet(connection, conversation_id)
            if current and current["status"] == "declined" and current.get("reschedule_after"):
                today = datetime.now(UTC).date()
                proposed, invalid = date_evidence(current_message_text(message), today)
                if (
                    invalid
                    or not proposed
                    or proposed[0] <= date.fromisoformat(current["reschedule_after"])
                    or not publication_date_supported(proposed[0], today)
                ):
                    raise Conflict("Send a new publication date after the exclusivity ends.")
            elif current and current["status"] == "declined" and current.get("rejected_product"):
                # The creator passed on a product, not on the brand: another product is welcome.
                pass
            elif current and current["status"] in {"declined", "withdrawn"}:
                raise Conflict(
                    "This negotiation has ended. Start a new conversation to discuss a different offer."
                )
            active = await (
                await connection.execute(
                    """
                    SELECT j.id,
                      (EXISTS (SELECT 1 FROM challenge_deal_revision d WHERE d.job_id=j.id) OR
                       EXISTS (SELECT 1 FROM challenge_close_proof p WHERE p.id=j.id)) AS reviewed
                    FROM challenge_job j
                    WHERE conversation_id=%s AND state IN ('queued','running')
                    LIMIT 1 FOR UPDATE
                    """,
                    (conversation_id,),
                )
            ).fetchone()
            if active:
                if not active["reviewed"]:
                    raise Conflict("Wait for the current reply before sending another message.")
                await self.supersede_review(connection, conversation_id, active["id"])
            return await self.enqueue(connection, conversation_id, scope, key, payload)

    async def supersede_waiting(self, connection, action):
        old = await connection.execute(
            """
            SELECT id FROM challenge_job
            WHERE conversation_id=%s AND id<>%s AND state='waiting' FOR UPDATE
            """,
            (action["conversation_id"], action["id"]),
        )
        for row in await old.fetchall():
            await self.supersede_review(connection, action["conversation_id"], row["id"])

    async def supersede_review(self, connection, conversation_id, job_id):
        await connection.execute(
            "UPDATE challenge_job SET state='superseded', lease_token=NULL, lease_until=NULL WHERE id=%s",
            (job_id,),
        )
        await connection.execute(
            """
            UPDATE challenge_approval a SET state='superseded' FROM challenge_deal_revision d
            WHERE a.id=d.id AND d.job_id=%s AND a.state IN ('pending','decided')
            """,
            (job_id,),
        )
        await self.record_frame(connection, conversation_id, job_id, "reply.done", {})

    async def request_scope_alternative(self, conversation_id, offer_id, actor, key, *, brand_text=None):
        if actor != "brand":
            raise Missing
        scope, payload = f"scope-alternative:{conversation_id}", {"offer_id": str(offer_id)}
        async with self.connection() as connection:
            replay = await self.replay(connection, scope, key, payload)
            if replay:
                return replay
            conversation = await self.get_conversation(connection, conversation_id)
            creator = await self.agreements.lock_creator(connection, conversation["creator_id"])
            await self.get_conversation(connection, conversation_id, lock=True)
            context = await self.agreements.context(connection, conversation_id)
            row = await (
                await connection.execute(
                    """
                    SELECT j.id, j.state, d.payload, d.policy_fingerprint
                    FROM challenge_negotiation_job j
                    LEFT JOIN LATERAL (
                        SELECT payload, policy_fingerprint FROM challenge_deal_sheet
                        WHERE job_id = j.id ORDER BY id DESC LIMIT 1
                    ) d ON true
                    WHERE j.conversation_id = %s ORDER BY j.sequence DESC LIMIT 1
                    """,
                    (conversation_id,),
                )
            ).fetchone()
            sheet = (row["payload"] if row else None) or {}
            alternative = sheet.get("scope_alternative") or {}
            valid_until = sheet.get("valid_until")
            if (
                not row
                or row["id"] != offer_id
                or row["state"] != "done"
                or not policy_matches(row["policy_fingerprint"], creator)
                or context["own_id"]
                or context["current_agreement_id"] != context["parent_agreement_id"]
                or sheet.get("offer_id") != str(offer_id)
                or sheet.get("status") != "quoted"
                or not valid_until
                or datetime.fromisoformat(valid_until) <= datetime.now(UTC)
                or not alternative.get("offer_terms")
            ):
                raise Conflict("This alternative is no longer available. Refresh the conversation.")
            message = (
                "La marca solicitó el alcance alternativo."
                if sheet.get("reply_language") == "es"
                else "Brand requested the alternative scope."
            )
            action = await self.enqueue(
                connection,
                conversation_id,
                scope,
                key,
                {"message": brand_text or message},
                replay_payload=payload,
                message_kind="message" if brand_text else "activity",
            )
            await connection.execute(
                """
                INSERT INTO challenge_scope_request (job_id,source_offer_id,terms,displayed_total)
                VALUES (%s,%s,%s,%s)
                """,
                (action["action_id"], offer_id, Jsonb(alternative["offer_terms"]), alternative["total"]),
            )
            return action

    async def replay(self, connection, scope, key, payload):
        await connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"challenge:{scope}:{key}",)
        )
        cursor = await connection.execute(
            """
            SELECT j.conversation_id, j.id AS action_id, i.payload
            FROM challenge_idempotency i JOIN challenge_job j ON j.id = i.action_id
            WHERE i.scope = %s AND i.key = %s
            """,
            (scope, key),
        )
        result = await cursor.fetchone()
        if result and result.pop("payload") != payload:
            raise Conflict("This idempotency key was used with a different request.")
        return result

    async def enqueue(
        self,
        connection,
        conversation_id,
        scope,
        key,
        payload,
        *,
        replay_payload=None,
        message_kind="message",
        acknowledgment=False,
        record_message=True,
    ):
        action_id = uuid4()
        await connection.execute(
            "INSERT INTO challenge_job (id, conversation_id, state, acknowledgment) VALUES (%s, %s, %s, %s)",
            (action_id, conversation_id, "done" if acknowledgment else "queued", acknowledgment),
        )
        await connection.execute(
            "INSERT INTO challenge_idempotency VALUES (%s, %s, %s, %s)",
            (scope, key, Jsonb(replay_payload if replay_payload is not None else payload), action_id),
        )
        if record_message:
            await connection.execute(
                """
                INSERT INTO challenge_message (conversation_id, job_id, role, text, kind)
                VALUES (%s, %s, 'brand', %s, %s)
                """,
                (conversation_id, action_id, payload["message"], message_kind),
            )
        if not acknowledgment:
            await self.record_frame(connection, conversation_id, action_id, "thinking", {})
        return {"conversation_id": conversation_id, "action_id": action_id}

    async def get_conversation(self, connection, conversation_id, *, lock=False):
        query = "SELECT id, creator_id, brand_name, brand_principal_id FROM challenge_conversation WHERE id = %s"
        cursor = await connection.execute(query + (" FOR UPDATE" if lock else ""), (conversation_id,))
        result = await cursor.fetchone()
        if result is None:
            raise Missing
        return result

    async def snapshot(self, conversation_id):
        async with self.connection() as connection:
            await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            state = await self.get_conversation(connection, conversation_id)
            messages = await connection.execute(
                "SELECT id, role, text, kind, created_at FROM challenge_message WHERE conversation_id = %s ORDER BY id",
                (conversation_id,),
            )
            state["messages"] = await messages.fetchall()
            effective = await self.previous_deal(connection, conversation_id)
            state["deal"] = brand_sheet(effective)
            if state["deal"] is not None:
                state["deal"]["comparison"] = comparison_for_sheet(state["deal"])
            events = await connection.execute(
                "SELECT coalesce(max(id), 0) AS cursor FROM challenge_event WHERE conversation_id = %s",
                (conversation_id,),
            )
            state["last_event_id"] = (await events.fetchone())["cursor"]
            latest = await connection.execute(
                "SELECT id, state FROM challenge_negotiation_job WHERE conversation_id = %s ORDER BY sequence DESC LIMIT 1",
                (conversation_id,),
            )
            action = await latest.fetchone()
            state["pending_action_id"] = (
                action["id"] if action and action["state"] in ("queued", "running") else None
            )
            state["failed_action_id"] = action["id"] if action and action["state"] == "failed" else None
            state["waiting_for_creator"] = False
            lineage = await self.agreements.context(connection, conversation_id)
            owned = await self.agreements.get(connection, conversation_id=conversation_id)
            parent = await self.agreements.get(connection, agreement_id=lineage["parent_agreement_id"])
            current = await self.agreements.get(connection, agreement_id=lineage["current_agreement_id"])
            state["agreement"] = agreement_view(owned)
            state["parent_agreement"] = agreement_view(parent)
            state["current_agreement_id"] = lineage["current_agreement_id"]
            state["active_amendment_conversation_id"] = (
                await self.agreements.active_amendment(connection, owned["id"])
                if owned and owned["id"] == lineage["current_agreement_id"]
                else None
            )
            state["current_agreement_conversation_id"] = current["conversation_id"] if current else None
            state["confirmable"] = False
            state["firm_offer_available"] = False
            if action and action["state"] in {"done", "waiting"} and not owned:
                latest = await (
                    await connection.execute(
                        "SELECT payload, policy_fingerprint FROM challenge_deal_sheet WHERE conversation_id=%s AND job_id=%s ORDER BY id DESC LIMIT 1",
                        (conversation_id, action["id"]),
                    )
                ).fetchone()
                owner = await self.workspace.require(
                    connection, state["creator_id"], state["creator_id"]
                )
                current_policy = lambda stamp: policy_matches(stamp, owner)
                now = datetime.now(UTC)
                if action["state"] == "waiting":
                    review = await (
                        await connection.execute(
                            """
                            SELECT a.expires_at, a.policy_fingerprint, a.action
                            FROM challenge_approval a JOIN challenge_deal_revision d ON d.id=a.id
                            WHERE d.job_id=%s AND a.state='pending'
                            ORDER BY a.created_at DESC LIMIT 1
                            """,
                            (action["id"],),
                        )
                    ).fetchone()
                    if review and current_policy(review["policy_fingerprint"]):
                        state["approval_expires_at"] = review["expires_at"]
                        state["approval_expired"] = review["expires_at"] <= now
                        state["waiting_for_creator"] = not state["approval_expired"]
                        state["firm_offer_available"] = bool(
                            state["waiting_for_creator"]
                            and review["action"] == "offer"
                            and latest
                            and current_policy(latest["policy_fingerprint"])
                            and latest["payload"]["status"] == "awaiting_review"
                            and firm_terms(latest["payload"])
                        )
                    elif review and state["deal"]:
                        state["deal"]["policy_stale"] = True
                elif latest and not current_policy(latest["policy_fingerprint"]):
                    if state["deal"] and state["deal"]["status"] in {"quoted", "awaiting_review"}:
                        state["deal"]["policy_stale"] = True
                elif latest:
                    payload = latest["payload"]
                    validity = payload.get("valid_until")
                    state["confirmable"] = bool(
                        payload.get("quote") and validity and datetime.fromisoformat(validity) > now
                    )
                    state["firm_offer_available"] = bool(state["confirmable"] and firm_terms(payload))
            if effective and close_blocker(effective):
                state["confirmable"] = state["firm_offer_available"] = False
            return state

    async def events(self, conversation_id, after):
        async with self.connection() as connection:
            await self.get_conversation(connection, conversation_id)
            events = await connection.execute(
                """
                SELECT id, action_id, type, data
                FROM challenge_event WHERE conversation_id = %s AND id > %s ORDER BY id LIMIT 100
                """,
                (conversation_id, after),
            )
            return await events.fetchall()

    async def oldest_due_seconds(self) -> float | None:
        """How long the oldest job a worker could take now has waited, or None when there is none.

        Due means queued and available, or running with a lapsed lease. Jobs waiting on a person
        and retries scheduled for later are not due, so they never look like a stalled worker.
        """
        async with self.connection() as connection:
            row = await (
                await connection.execute(
                    """
                    SELECT extract(epoch FROM now() - min(
                        CASE WHEN state = 'queued' THEN available_at ELSE lease_until END
                    )) AS age
                    FROM challenge_job
                    WHERE (state = 'queued' AND available_at <= now())
                       OR (state = 'running' AND lease_until < now())
                    """
                )
            ).fetchone()
        return float(row["age"]) if row and row["age"] is not None else None

    async def claim(self, *, authenticated: bool = False):
        lease = uuid4()
        async with self.connection() as connection:
            cursor = await connection.execute(
                """
                WITH picked AS (
                    SELECT j.id FROM challenge_job j
                    JOIN challenge_conversation conversation ON conversation.id = j.conversation_id
                    WHERE (conversation.brand_principal_id IS NOT NULL) = %s
                      AND ((j.state = 'queued' AND j.available_at <= now())
                        OR (j.state = 'running' AND j.lease_until < now()))
                      -- One turn per conversation at a time, in order: with several workers,
                      -- a second message waits for the first (audit plan 4.1).
                      AND NOT EXISTS (
                          SELECT 1 FROM challenge_job other
                          WHERE other.conversation_id = j.conversation_id AND other.id <> j.id
                            AND (other.state = 'running'
                                 OR (other.state = 'queued' AND other.sequence < j.sequence))
                      )
                    ORDER BY j.sequence LIMIT 1 FOR UPDATE OF j SKIP LOCKED
                )
                UPDATE challenge_job j SET state='running', attempts=j.attempts + 1,
                    lease_token=%s, lease_until=now() + interval '120 seconds'
                FROM picked, challenge_conversation c
                WHERE j.id=picked.id AND c.id=j.conversation_id
                RETURNING j.id, j.conversation_id, j.attempts, j.lease_token, c.creator_id, c.brand_name,
                          round(extract(epoch FROM (now() - j.available_at)) * 1000) AS queue_ms
                """,
                (authenticated, lease),
            )
            action = await cursor.fetchone()
            if action:
                history = await connection.execute(
                    """
                    SELECT id, role, text FROM (
                        SELECT m.role, m.text, m.id FROM challenge_message m
                        JOIN challenge_job j ON j.id = m.job_id
                        WHERE m.conversation_id = %s ORDER BY m.id DESC LIMIT 6
                    ) recent ORDER BY id
                    """,
                    (action["conversation_id"],),
                )
                action["transcript"] = await history.fetchall()
                action["previous_deal"] = await self.previous_deal(
                    connection, action["conversation_id"], exclude_job=action["id"]
                )
                action["reservations"] = await self.reservations(
                    connection,
                    action["creator_id"],
                    conversation_id=action["conversation_id"],
                )
                action["creator"] = await (
                    await connection.execute(
                        "SELECT id, profile, voice, policy_version FROM challenge_creator WHERE id=%s",
                        (action["creator_id"],),
                    )
                ).fetchone()
                action["close_proof"] = await self.agreements.proof(connection, action["id"])
                action["scope_request"] = await (
                    await connection.execute(
                        "SELECT source_offer_id, terms, displayed_total::text FROM challenge_scope_request WHERE job_id=%s",
                        (action["id"],),
                    )
                ).fetchone()
                if not action["previous_deal"]:
                    action["previous_deal"] = await self.agreements.amendment_seed(
                        connection,
                        action["conversation_id"],
                        action["creator"],
                    )
            return action

    async def latest_sheet(self, connection, conversation_id, *, exclude_job=None):
        result = await (
            await connection.execute(
                """
            SELECT payload FROM challenge_deal_sheet WHERE conversation_id=%s
              AND (%s::uuid IS NULL OR job_id<>%s::uuid) ORDER BY id DESC LIMIT 1
            """,
                (conversation_id, exclude_job, exclude_job),
            )
        ).fetchone()
        return result["payload"] if result else None

    async def previous_deal(self, connection, conversation_id, *, exclude_job=None):
        """The deal a brand turn starts from: the latest sheet, plus what the turns that kept
        its offer since then told the brand (``save_turn_flags``)."""
        sheet = await (
            await connection.execute(
                """
            SELECT id, payload FROM challenge_deal_sheet WHERE conversation_id=%s
              AND (%s::uuid IS NULL OR job_id<>%s::uuid) ORDER BY id DESC LIMIT 1
            """,
                (conversation_id, exclude_job, exclude_job),
            )
        ).fetchone()
        if not sheet:
            return None
        latest = await (
            await connection.execute(
                """
            SELECT turn_flags FROM challenge_job WHERE conversation_id=%s AND turn_flags IS NOT NULL
              AND (%s::uuid IS NULL OR id<>%s::uuid) ORDER BY sequence DESC LIMIT 1
            """,
                (conversation_id, exclude_job, exclude_job),
            )
        ).fetchone()
        # Flags describe one sheet. A newer sheet (a new quote, a creator decision) starts clean.
        if latest and latest["turn_flags"].get("sheet_id") == sheet["id"]:
            return with_turn_flags(sheet["payload"], latest["turn_flags"].get("flags") or {})
        return sheet["payload"]

    async def save_turn_flags(self, connection, action, sheet):
        """Keep what a turn that kept the offer told the brand.

        No sheet is written on such a turn: a new row would stamp a new offer and stop being
        the one the brand can confirm. The flags are saved against the sheet they extend."""
        current = await (
            await connection.execute(
                "SELECT id FROM challenge_deal_sheet WHERE conversation_id=%s ORDER BY id DESC LIMIT 1",
                (action["conversation_id"],),
            )
        ).fetchone()
        if current:
            await connection.execute(
                "UPDATE challenge_job SET turn_flags=%s WHERE id=%s",
                (Jsonb({"sheet_id": current["id"], "flags": turn_flags(sheet)}), action["id"]),
            )

    async def reservations(self, connection, creator_id, *, conversation_id=None):
        excluded = None
        if conversation_id:
            context = await self.agreements.context(connection, conversation_id)
            if (
                context["parent_agreement_id"]
                and context["current_agreement_id"] == context["parent_agreement_id"]
            ):
                excluded = context["lineage_id"]
        cursor = await connection.execute(
            """
            SELECT category,brand,start_date::text,end_date::text
            FROM challenge_category_reservation WHERE creator_id=%s
            UNION ALL
            SELECT r.category,c.brand_name,r.start_date::text,r.end_date::text
            FROM challenge_agreement_reservation r JOIN challenge_agreement a ON a.id=r.agreement_id
            JOIN challenge_conversation c ON c.id=a.conversation_id
            WHERE r.creator_id=%s AND (%s::uuid IS NULL OR r.lineage_id<>%s::uuid)
            ORDER BY category,brand
            """,
            (creator_id, creator_id, excluded, excluded),
        )
        return await cursor.fetchall()

    async def write_sheet(self, connection, action, sheet, *, kind="result", policy_fingerprint=None):
        sheet = sheet | {"revision_id": str(action["id"]), "comparison": comparison_for_sheet(sheet)}
        if sheet.get("quote"):
            question = sheet.get("pending_question") or {}
            if question.get("kind") == "close_offer" and question.get("offer") in (
                sheet.get("offer_id"),
                f"total:{sheet['quote']['total']}",
            ):
                sheet["pending_question"] = question | {"offer": str(action["id"])}
            sheet["offer_id"] = str(action["id"])
        await connection.execute(
            """
            INSERT INTO challenge_deal_sheet (conversation_id,job_id,kind,payload,policy_fingerprint) VALUES (%s,%s,%s,%s,%s)
            """,
            (action["conversation_id"], action["id"], kind, Jsonb(sheet), policy_fingerprint),
        )
        await self.record_deal_frame(connection, action, sheet)

    async def record_deal_frame(self, connection, action, sheet):
        await self.record_frame(
            connection,
            action["conversation_id"],
            action["id"],
            "deal.updated",
            {
                key: value
                for key, value in brand_sheet(sheet).items()
                if key
                not in {
                    "first_offer",
                    "baseline_frozen",
                    "original_deliverables",
                    "last_published_terms",
                    "category_asked",
                    "asked",
                    "field_issues",
                    "last_asked",
                    "noted_questions",
                    "pending_question",
                    "reply_acts",
                    "authority_noted",
                }
            },
        )

    async def publish_negotiation(self, action, outcome, policy_fingerprint) -> bool:
        """Publish the turn. True once the transaction committed; False when the lease was lost
        and nothing was written."""
        async with self.connection() as connection:
            written = await self.write_negotiation(connection, action, outcome, policy_fingerprint)
        return written

    async def write_negotiation(self, connection, action, outcome, policy_fingerprint) -> bool:
        creator = await self.agreements.lock_creator(connection, action["creator_id"])
        if not await self.owns_lease(connection, action):
            return False
        sheet, reply = outcome["sheet"], outcome["reply"]
        if sheet.get("noted_questions"):
            # The reply says these were noted for the creator; her activity shows them.
            await self.record_frame(
                connection,
                action["conversation_id"],
                action["id"],
                "question.noted",
                {"questions": sheet["noted_questions"]},
            )
        # An acknowledgement can change close eligibility without replacing the offer.
        if outcome.get("preserve_offer") and not outcome.get("accept"):
            await self.save_turn_flags(connection, action, sheet)
            prior = action.get("previous_deal") or {}
            if close_blocker(prior) != close_blocker(sheet):
                effective = await self.previous_deal(connection, action["conversation_id"])
                if effective:
                    await self.record_deal_frame(connection, action, effective)
            await self.finish_reply(connection, action, reply)
            await connection.execute(
                "UPDATE challenge_job SET acknowledgment=true WHERE id=%s", (action["id"],)
            )
            return True
        source_offer = outcome.get("source_offer")
        if outcome.get("accept"):
            current = await self.previous_deal(
                connection, action["conversation_id"], exclude_job=action["id"]
            )
            if current and self.cleared_on_current_turn(action, current, sheet):
                current = dict(current)
                current.pop("pending_conditions", None)
            # Only an explicit acceptance naming the standing price can resolve a
            # usage choice and close it in one turn. Recheck the live choice under lock.
            question = (current or {}).get("pending_question") or {}
            if question.get("kind") == "choose_usage" and question == (
                action.get("previous_deal") or {}
            ).get("pending_question"):
                text = next(
                    (
                        row["text"]
                        for row in reversed(action.get("transcript", []))
                        if row["role"] == "brand"
                    ),
                    "",
                )
                if (
                    accepts_standing_usage_offer(text, DealSheet.model_validate(current))
                    and same_offer(sheet.get("quote"), current.get("quote"))
                ) or same_offer(sheet.get("quote"), usage_option(current)):
                    # The standing price, or the paid option the last reply priced in full.
                    current = current | {"pending_question": None, "usage_option": usage_option(current)}
            if (
                not source_offer
                or not current
                or current.get("status") != "quoted"
                or not current.get("valid_until")
                or close_blocker(current, revision_id=source_offer, now=datetime.now(UTC))
                or not any(
                    same_offer(sheet.get("quote"), current.get(key))
                    for key in ("quote", "scope_alternative", "usage_option")
                )
            ):
                await self.finish_reply(
                    connection, action, "Please review the current offer and confirm its terms."
                )
                await connection.execute(
                    "UPDATE challenge_job SET acknowledgment=true WHERE id=%s", (action["id"],)
                )
                return True
        await self.supersede_waiting(connection, action)

        if source_offer:
            previous = await (
                await connection.execute(
                    """SELECT policy_fingerprint FROM challenge_deal_sheet
                       WHERE conversation_id=%s AND job_id=%s ORDER BY id DESC LIMIT 1""",
                    (action["conversation_id"], source_offer),
                )
            ).fetchone()
            if not previous or not policy_matches(previous["policy_fingerprint"], creator):
                sheet = sheet | {
                    "quote": None,
                    "status": "clarifying",
                    "tier": 1,
                    "valid_until": None,
                }
                reply = "The creator’s terms changed. We’ll need to review this proposal again."
        quote = sheet.get("quote")
        blocked = reasons = None
        if quote:
            reservations = await self.reservations(
                connection, creator["id"], conversation_id=action["conversation_id"]
            )
            blocked, reasons = policy_result(
                Terms.model_validate(quote["offer_terms"]),
                creator["profile"] | {"reservations": reservations},
                datetime.now(UTC).date(),
                quote["total"],
            )
        if reasons and not blocked:
            # A quote with exceptions is published only on the creator's standing approval
            # of this exact package at this price or less, verified against the database.
            held = ScopedOffer(
                terms=Terms.model_validate(quote["offer_terms"]),
                amount=quote["total"],
                reasons=reasons,
            )
            if await self.agreements.standing_approval(
                connection, action["conversation_id"], creator, held, quote
            ):
                reasons = []
        if quote and (not policy_matches(policy_fingerprint, creator) or blocked or reasons):
            sheet = sheet | {"status": "clarifying", "tier": 1, "quote": None, "valid_until": None}
            reply = "The creator’s terms changed. We’ll need to review this proposal again."
        await self.write_sheet(
            connection, action, sheet, policy_fingerprint=creator_fingerprint(creator)
        )
        if not await self.close_on_workflow_assent(connection, action, sheet, reply, outcome):
            await self.finish_reply(connection, action, reply)
        return True

    @staticmethod
    def cleared_on_current_turn(action, current, sheet):
        previous = action.get("previous_deal") or {}
        if (
            not current
            or not current.get("pending_conditions")
            or current.get("pending_conditions") != previous.get("pending_conditions")
        ):
            return False
        if current.get("offer_id") != previous.get("offer_id") or not same_offer(
            current.get("quote"), sheet.get("quote")
        ):
            return False
        text = next(
            (row["text"] for row in reversed(action.get("transcript", [])) if row["role"] == "brand"), ""
        )
        return bool(
            assent_after_clearance(DealSheet.model_validate(current), current_message_text(text))
        )

    async def close_on_workflow_assent(self, connection, action, sheet, reply, outcome):
        """Complete the brand turn and submit its exact quote in one transaction."""
        if sheet.get("status") != "quoted" or not sheet.get("quote") or close_blocker(sheet):
            return False

        brand_text = None
        model_assent = bool(outcome.get("accept"))
        if model_assent:
            previous = action.get("previous_deal") or {}
            if previous.get("pending_conditions") and not self.cleared_on_current_turn(
                action, previous, sheet
            ):
                return False
            option = usage_option(previous)
            paid_option = same_offer(sheet["quote"], option) and outcome.get(
                "source_offer"
            ) == previous.get("offer_id")
            if (
                previous.get("quote")
                and not paid_option
                and not any(
                    same_offer(sheet["quote"], previous.get(key))
                    for key in ("quote", "scope_alternative")
                )
            ):
                return False
            if (previous.get("pending_question") or {}).get(
                "kind"
            ) == "choose_usage" and not paid_option:
                text = next(
                    (row["text"] for row in reversed(action["transcript"]) if row["role"] == "brand"), ""
                )
                if (
                    not accepts_standing_usage_offer(text, DealSheet.model_validate(previous))
                    or outcome.get("source_offer") != previous.get("offer_id")
                    or sheet["quote"] != previous.get("quote")
                ):
                    return False
            key = f"model-assent:{action['id']}"
        elif (action.get("previous_deal") or {}).get("status") == "awaiting_review":
            brand_text = next(
                (row["text"] for row in reversed(action["transcript"]) if row["role"] == "brand"),
                None,
            )
            if not brand_text or acceptance_target(brand_text, sheet) != "offer":
                return False
            # A review can leave a previously published offer standing. A new
            # quote written above is never itself evidence of prior publication.
            previous = action["previous_deal"]
            if close_blocker(previous):
                return False
            published = await (
                await connection.execute(
                    """SELECT payload, policy_fingerprint FROM challenge_deal_sheet
                   WHERE conversation_id=%s AND job_id<>%s AND payload->>'status'='quoted'
                   ORDER BY id DESC LIMIT 1""",
                    (action["conversation_id"], action["id"]),
                )
            ).fetchone()
            if not published:
                return False
            prior = published["payload"]
            if (
                not prior.get("offer_id")
                or not prior.get("valid_until")
                or close_blocker(prior, now=datetime.now(UTC))
                or not same_offer(prior.get("quote"), sheet["quote"])
                or not policy_matches(
                    published["policy_fingerprint"],
                    await self.agreements.lock_creator(connection, action["creator_id"]),
                )
            ):
                return False
            key = f"held-assent:{action['id']}"
        else:
            return False

        try:
            # Confirm terms requires a completed quote job. Keep that state
            # change and the close proof under the same commit. A rejected
            # submission rolls back to this savepoint so the reply goes out once.
            async with connection.transaction():
                await self.finish_reply(connection, action, None if model_assent else reply)
                await self.agreements.submit(
                    action["conversation_id"],
                    action["id"],
                    "confirm",
                    "brand",
                    key,
                    brand_amount=outcome.get("accept_amount"),
                    existing_connection=connection,
                    record_message=False,
                )
        except Conflict:
            return False
        return True

    async def owns_lease(self, connection, action):
        await self.get_conversation(connection, action["conversation_id"], lock=True)
        cursor = await connection.execute(
            """
            SELECT 1 FROM challenge_job
            WHERE id=%s AND state='running' AND lease_token=%s AND lease_until > clock_timestamp()
            FOR UPDATE
            """,
            (action["id"], action["lease_token"]),
        )
        return await cursor.fetchone() is not None

    async def publish(self, action, reply) -> bool:
        """True once the reply committed; False when the lease was lost and nothing was written."""
        async with self.connection() as connection:
            owned = await self.owns_lease(connection, action)
            if owned:
                await self.finish_reply(connection, action, reply)
        return owned

    async def finish_reply(self, connection, action, reply, *, kind="message"):
        if reply:
            await self.write_reply(connection, action, reply, kind=kind)
        else:
            await self.record_frame(
                connection, action["conversation_id"], action["id"], "reply.done", {}
            )
        await connection.execute(
            "UPDATE challenge_job SET state='done', lease_token=NULL, lease_until=NULL WHERE id=%s",
            (action["id"],),
        )

    async def write_reply(self, connection, action, reply, *, kind="message"):
        conversation_id, action_id = action["conversation_id"], action["id"]
        cursor = await connection.execute(
            """
            INSERT INTO challenge_message (conversation_id, job_id, role, text, kind)
            VALUES (%s, %s, 'agent', %s, %s) RETURNING id
            """,
            (conversation_id, action_id, reply, kind),
        )
        message_id = (await cursor.fetchone())["id"]
        await self.stream_text(connection, action, message_id, reply, kind=kind)
        await self.record_frame(
            connection, conversation_id, action_id, "reply.done", {"message_id": message_id}
        )

    async def stream_text(self, connection, action, message_id, text, *, kind):
        for offset in range(0, len(text), 32):
            await self.record_frame(
                connection,
                action["conversation_id"],
                action["id"],
                "reply.delta",
                {
                    "message_id": message_id,
                    "offset": offset,
                    "text": text[offset : offset + 32],
                    "kind": kind,
                },
            )

    async def fail(self, action, *, terminal=False, holding=None):
        """Requeue a failed turn, or end it. An ended turn sends ``holding`` to the brand first,
        so the brand is never left without a reply, and shows as failed in the creator's inbox."""
        action_id, conversation_id = action["id"], action["conversation_id"]
        async with self.connection() as connection:
            if not await self.owns_lease(connection, action):
                return
            exhausted = terminal or action["attempts"] >= 3
            await connection.execute(
                """
                UPDATE challenge_job SET state=%s, lease_token=NULL, lease_until=NULL,
                  available_at=now() + interval '2 seconds' * attempts WHERE id=%s
                """,
                ("failed" if exhausted else "queued", action_id),
            )
            if exhausted:
                if holding:
                    await self.write_holding(connection, action, holding)
                await self.record_frame(connection, conversation_id, action_id, "failed", {})

    async def write_holding(self, connection, action, text):
        """One holding reply per job: a retried job that fails again does not repeat it, and a
        job that already sent one while waiting for the creator keeps that one."""
        cursor = await connection.execute(
            """
            INSERT INTO challenge_message (conversation_id, job_id, role, text, kind)
            VALUES (%s, %s, 'agent', %s, 'holding')
            ON CONFLICT (job_id, role, kind) DO NOTHING RETURNING id
            """,
            (action["conversation_id"], action["id"], text),
        )
        row = await cursor.fetchone()
        if row is not None:
            await self.stream_text(connection, action, row["id"], text, kind="holding")

    async def record_turn(self, action, record):
        """Append one worker pass to the turn log (turn_log.py)."""
        async with self.connection() as connection:
            await connection.execute(
                """
                INSERT INTO challenge_turn_log (job_id, conversation_id, attempt, result, record)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    action["id"],
                    action["conversation_id"],
                    action.get("attempts") or 0,
                    record["result"],
                    Jsonb(record, dumps=lambda value: json.dumps(value, default=str)),
                ),
            )

    async def turn_log(self, conversation_id):
        """Every logged worker pass of a conversation, oldest first. Internal: never brand-facing."""
        async with self.connection() as connection:
            rows = await connection.execute(
                """
                SELECT job_id, attempt, result, record, created_at FROM challenge_turn_log
                WHERE conversation_id=%s ORDER BY id
                """,
                (conversation_id,),
            )
            return await rows.fetchall()

    async def retry(self, conversation_id, action_id, key):
        scope = f"retry:{conversation_id}"
        payload = {"action_id": str(action_id)}
        async with self.connection() as connection:
            replay = await self.replay(connection, scope, key, payload)
            if replay:
                return replay
            await self.get_conversation(connection, conversation_id, lock=True)
            cursor = await connection.execute(
                "SELECT id, state FROM challenge_negotiation_job WHERE conversation_id=%s ORDER BY sequence DESC LIMIT 1",
                (conversation_id,),
            )
            job = await cursor.fetchone()
            if not job or job["id"] != action_id or job["state"] != "failed":
                raise Conflict("Only the latest failed reply can be retried.")
            await connection.execute(
                "UPDATE challenge_job SET state='queued', attempts=0, available_at=now() WHERE id=%s",
                (action_id,),
            )
            await connection.execute(
                "INSERT INTO challenge_idempotency VALUES (%s, %s, %s, %s)",
                (scope, key, Jsonb(payload), action_id),
            )
            await self.record_frame(connection, conversation_id, action_id, "thinking", {})
            return {"conversation_id": conversation_id, "action_id": action_id}

    async def record_phase(self, action, phase):
        """A step of the running turn, committed on its own so the brand sees it at once."""
        async with self.connection() as connection:
            if await self.owns_lease(connection, action):
                await self.record_frame(
                    connection, action["conversation_id"], action["id"], "phase", {"phase": phase}
                )

    async def record_frame(self, connection, conversation, action, kind, payload):
        await connection.execute(
            "INSERT INTO challenge_event (conversation_id, action_id, type, data) VALUES (%s, %s, %s, %s)",
            (conversation, action, kind, Jsonb(payload)),
        )
