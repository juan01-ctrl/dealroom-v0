"""Audit plan 4.4: the creator can act on a failed turn, and a fresh start shows her whole side."""

import asyncio

from psycopg import connect

from app.challenge.store import ChatStore


def queued(url):
    with connect(url) as connection:
        return connection.execute("SELECT count(*) FROM challenge_job WHERE state='queued'").fetchone()[
            0
        ]


def test_the_seed_leaves_a_pending_approval_and_a_closed_deal(approval_chat):
    client, _, worker, url = approval_chat
    asyncio.run(ChatStore(url).migrate(seed_examples=True))

    # The worker runs the seeded turns as it would any brand's message.
    for _ in range(6):
        if not queued(url):
            break
        worker({"language": "en", "missing": []})
    assert queued(url) == 0

    inbox = {
        row["brand_name"]: row
        for row in client.get("/creators/lucia/inbox", headers={"X-Dealroom-Actor": "lucia"}).json()
    }
    assert inbox["Sample · Needs your OK"]["state"] == "waiting"
    assert inbox["Sample · Closed deal"]["state"] == "closed"
    assert inbox["Sample · Closed deal"]["amount"] == "1200.00"

    # Seeding again changes nothing: every example is keyed by its brand.
    before = client.get("/creators/lucia/inbox", headers={"X-Dealroom-Actor": "lucia"}).json()
    asyncio.run(ChatStore(url).migrate(seed_examples=True))
    assert queued(url) == 0
    assert client.get("/creators/lucia/inbox", headers={"X-Dealroom-Actor": "lucia"}).json() == before


def test_the_creator_can_retry_a_failed_turn_from_the_inbox(approval_chat):
    from test_challenge_worker_concurrency import start

    client, _, _, url = approval_chat
    creator = {"X-Dealroom-Actor": "lucia"}
    chat = start(client, "Stalled Brand")
    with connect(url) as connection:
        connection.execute(
            "UPDATE challenge_job SET state='failed', lease_token=NULL WHERE id=%s",
            (chat["action_id"],),
        )

    def row():
        inbox = client.get("/creators/lucia/inbox", headers=creator).json()
        return next(item for item in inbox if item["brand_name"] == "Stalled Brand")

    assert row()["state"] == "failed"
    assert row()["retry_action_id"] == chat["action_id"]

    response = client.post(
        f"/conversations/{chat['conversation_id']}/actions/{chat['action_id']}/retry",
        headers=creator | {"Idempotency-Key": "inbox-retry"},
    )
    assert response.status_code == 202
    assert row()["state"] == "queued"
    assert row()["retry_action_id"] is None
