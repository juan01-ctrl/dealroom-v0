"""Clears the hosted demo's conversations, keeping creators, settings and seeded reservations.

Runs from deploy/render/start.sh when RESET_DEMO_TOKEN is set. Each token resets once, so a
restart with the same token (free services restart when they wake) changes nothing. The next
migration seeds the sample conversations again.
"""

import asyncio
import logging
import os

from psycopg import AsyncConnection

logger = logging.getLogger(__name__)

# Truncating conversations cascades to every table that references them: jobs, messages,
# events, idempotency keys, deal sheets, revisions, approvals, decisions, close proofs,
# agreements and scope requests. Creators, policy versions and category reservations
# do not reference conversations, so they stay.
CONVERSATION_DATA = "challenge_conversation"
WORKFLOW_CHECKPOINTS = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


async def reset(url: str, token: str) -> bool:
    async with await AsyncConnection.connect(url) as connection:
        await connection.execute("SELECT pg_advisory_xact_lock(hashtext('challenge-migration'))")
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS challenge_demo_reset "
            "(token text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        cursor = await connection.execute(
            "INSERT INTO challenge_demo_reset (token) VALUES (%s) ON CONFLICT DO NOTHING RETURNING token",
            (token,),
        )
        if not await cursor.fetchone():
            return False
        await connection.execute(f"TRUNCATE {CONVERSATION_DATA} CASCADE")
        existing = await (
            await connection.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() "
                "AND tablename = ANY(%s)",
                (list(WORKFLOW_CHECKPOINTS),),
            )
        ).fetchall()
        for (table,) in existing:
            await connection.execute(f"TRUNCATE {table}")
        return True


# Deletes the conversations of one test run (brand names starting with a prefix) and every row
# that hangs off them, children first, leaving everyone else's conversations untouched. The
# foreign keys have no ON DELETE CASCADE, so the order follows them; agreements and
# conversations reference each other (amendments), so those links are cut first.
DELETE_BRAND_ROWS = (
    (
        "CREATE TEMP TABLE doomed_conversation ON COMMIT DROP AS "
        "SELECT id FROM challenge_conversation WHERE starts_with(brand_name, %(prefix)s)"
    ),
    (
        "CREATE TEMP TABLE doomed_job ON COMMIT DROP AS "
        "SELECT id FROM challenge_job WHERE conversation_id IN (SELECT id FROM doomed_conversation)"
    ),
    (
        "CREATE TEMP TABLE doomed_agreement ON COMMIT DROP AS SELECT id FROM challenge_agreement "
        "WHERE conversation_id IN (SELECT id FROM doomed_conversation) "
        "OR lineage_id IN (SELECT id FROM doomed_conversation)"
    ),
    (
        "UPDATE challenge_conversation SET parent_agreement_id=NULL "
        "WHERE id IN (SELECT id FROM doomed_conversation)"
    ),
    (
        "DELETE FROM challenge_agreement_reservation WHERE agreement_id IN (SELECT id FROM doomed_agreement) "
        "OR lineage_id IN (SELECT id FROM doomed_conversation)"
    ),
    (
        "DELETE FROM challenge_agreement_head WHERE agreement_id IN (SELECT id FROM doomed_agreement) "
        "OR lineage_id IN (SELECT id FROM doomed_conversation)"
    ),
    "UPDATE challenge_agreement SET parent_agreement_id=NULL WHERE id IN (SELECT id FROM doomed_agreement)",
    "DELETE FROM challenge_agreement WHERE id IN (SELECT id FROM doomed_agreement)",
    (
        "DELETE FROM challenge_close_proof WHERE conversation_id IN (SELECT id FROM doomed_conversation) "
        "OR id IN (SELECT id FROM doomed_job)"
    ),
    (
        "DELETE FROM challenge_creator_decision WHERE approval_id IN (SELECT r.id FROM challenge_deal_revision r "
        "WHERE r.job_id IN (SELECT id FROM doomed_job))"
    ),
    (
        "DELETE FROM challenge_approval WHERE id IN (SELECT r.id FROM challenge_deal_revision r "
        "WHERE r.job_id IN (SELECT id FROM doomed_job))"
    ),
    "DELETE FROM challenge_deal_revision WHERE job_id IN (SELECT id FROM doomed_job)",
    (
        "DELETE FROM challenge_scope_request WHERE job_id IN (SELECT id FROM doomed_job) "
        "OR source_offer_id IN (SELECT id FROM doomed_job)"
    ),
    (
        "DELETE FROM challenge_deal_sheet WHERE conversation_id IN (SELECT id FROM doomed_conversation) "
        "OR job_id IN (SELECT id FROM doomed_job)"
    ),
    "DELETE FROM challenge_idempotency WHERE action_id IN (SELECT id FROM doomed_job)",
    (
        "DELETE FROM challenge_event WHERE conversation_id IN (SELECT id FROM doomed_conversation) "
        "OR action_id IN (SELECT id FROM doomed_job)"
    ),
    (
        "DELETE FROM challenge_message WHERE conversation_id IN (SELECT id FROM doomed_conversation) "
        "OR job_id IN (SELECT id FROM doomed_job)"
    ),
    "DELETE FROM challenge_job WHERE id IN (SELECT id FROM doomed_job)",
    "DELETE FROM challenge_conversation WHERE id IN (SELECT id FROM doomed_conversation)",
)


async def delete_brands(url: str, prefix: str) -> int | None:
    """Delete the conversations whose brand name starts with ``prefix``, once per prefix.

    Returns how many conversations were deleted, or None when this prefix already ran.
    """
    if len(prefix) < 3:
        raise ValueError("Use a prefix of at least 3 characters, such as 'ST-'.")
    async with await AsyncConnection.connect(url) as connection:
        await connection.execute("SELECT pg_advisory_xact_lock(hashtext('challenge-migration'))")
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS challenge_demo_reset "
            "(token text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        cursor = await connection.execute(
            "INSERT INTO challenge_demo_reset (token) VALUES (%s) ON CONFLICT DO NOTHING RETURNING token",
            (f"brands:{prefix}",),
        )
        if not await cursor.fetchone():
            return None
        for statement in DELETE_BRAND_ROWS:
            await connection.execute(statement, {"prefix": prefix})
        count = (
            await (await connection.execute("SELECT count(*) FROM doomed_conversation")).fetchone()
        )[0]
        jobs = [
            str(row[0])
            for row in await (await connection.execute("SELECT id FROM doomed_job")).fetchall()
        ]
        existing = await (
            await connection.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() "
                "AND tablename = ANY(%s)",
                (list(WORKFLOW_CHECKPOINTS),),
            )
        ).fetchall()
        for (table,) in existing:
            await connection.execute(f"DELETE FROM {table} WHERE thread_id = ANY(%s)", (jobs,))
        return count


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if prefix := os.getenv("DELETE_BRAND_PREFIX"):
        deleted = asyncio.run(delete_brands(os.environ["DATABASE_URL"], prefix))
        logger.info(
            "Brand cleanup %s",
            "skipped: prefix already cleaned" if deleted is None else f"deleted {deleted} conversations",
        )
    if token := os.getenv("RESET_DEMO_TOKEN"):
        applied = asyncio.run(reset(os.environ["DATABASE_URL"], token))
        logger.info("Demo data reset %s", "applied" if applied else "skipped: token already used")
