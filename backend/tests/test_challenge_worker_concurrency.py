"""Audit plan 4.1: several turns at once, one per conversation, over pooled connections."""

import asyncio
from uuid import uuid4

import pytest
from psycopg import connect

from app.challenge.store import ChatStore
from app.challenge.worker import worker_concurrency
from app.challenge.workflow import process_one


def start(client, brand, message="Hello, we'd like a Reel in Spanish."):
    response = client.post(
        "/conversations",
        json={"creator_id": "lucia", "brand_name": brand, "message": message},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 202
    return response.json()


def queue_another(url, conversation):
    """A second queued job for a conversation that already has one.

    The messages endpoint refuses a new brand message while a turn is pending, but other paths
    enqueue too (a scope alternative, a retry, a creator's decision): the claim keeps their order.
    """
    job = uuid4()
    with connect(url) as connection:
        connection.execute(
            "INSERT INTO challenge_job (id, conversation_id, state) VALUES (%s, %s, 'queued')",
            (job, conversation),
        )
    return str(job)


def finish(url, job_id):
    with connect(url) as connection:
        connection.execute(
            "UPDATE challenge_job SET state='done', lease_token=NULL, lease_until=NULL WHERE id=%s",
            (job_id,),
        )


@pytest.mark.parametrize(
    ("provider", "setting", "expected"),
    [
        ("claude", None, 8),
        ("local", None, 1),
        ("local", "3", 3),
        ("claude", "0", 1),
        ("claude", "99", 16),
    ],
)
def test_worker_concurrency_defaults_and_limits(provider, setting, expected):
    assert worker_concurrency(provider, setting) == expected


def test_a_conversation_runs_one_turn_at_a_time_in_order(approval_chat):
    client, _, _, url = approval_chat
    first = start(client, "Brand A")
    second = queue_another(url, first["conversation_id"])
    other = start(client, "Brand B")
    store = ChatStore(url)

    claimed = asyncio.run(store.claim())
    assert str(claimed["id"]) == first["action_id"]
    # The second message waits for the first; another conversation does not.
    claimed = asyncio.run(store.claim())
    assert str(claimed["id"]) == other["action_id"]
    assert asyncio.run(store.claim()) is None

    # A lapsed lease is taken back before the next message of that conversation.
    with connect(url) as connection:
        connection.execute(
            "UPDATE challenge_job SET lease_until=now() - interval '1 second' WHERE id=%s",
            (first["action_id"],),
        )
    claimed = asyncio.run(store.claim())
    assert str(claimed["id"]) == first["action_id"]

    finish(url, first["action_id"])
    claimed = asyncio.run(store.claim())
    assert str(claimed["id"]) == second


def test_concurrent_claims_through_the_pool_never_share_a_job_or_a_conversation(approval_chat):
    client, _, _, url = approval_chat
    started = [start(client, f"Brand {index}") for index in range(3)]
    queue_another(url, started[0]["conversation_id"])

    async def claim_all():
        store = ChatStore(url, pool_size=2)
        try:
            claimed = await asyncio.gather(*(store.claim() for _ in range(5)))
            assert store.pool is not None
            return claimed
        finally:
            await store.close()

    claimed = [action for action in asyncio.run(claim_all()) if action]
    assert sorted(str(action["id"]) for action in claimed) == sorted(
        item["action_id"] for item in started
    )
    assert len({action["conversation_id"] for action in claimed}) == len(claimed)


def test_a_pooled_connection_commits_on_success_and_rolls_back_on_error(approval_chat):
    client, _, _, url = approval_chat
    job = start(client, "Brand A")["action_id"]

    async def write(raise_after):
        store = ChatStore(url, pool_size=1)
        try:
            async with store.connection() as connection:
                await connection.execute(
                    "UPDATE challenge_job SET attempts = attempts + 1 WHERE id=%s", (job,)
                )
                if raise_after:
                    raise RuntimeError("abandon")
        except RuntimeError:
            pass
        finally:
            await store.close()

    asyncio.run(write(raise_after=True))
    asyncio.run(write(raise_after=False))
    with connect(url) as connection:
        attempts = connection.execute(
            "SELECT attempts FROM challenge_job WHERE id=%s", (job,)
        ).fetchone()[0]
    assert attempts == 1


class TimedGraph:
    """A stand-in graph: the slow brand's turn takes a second, the other's is immediate."""

    checkpointer = None

    def __init__(self):
        self.finished = []

    async def astream(self, state, config, **_):
        if state["brand_name"] == "Slow Brand":
            await asyncio.sleep(1)
        self.finished.append(state["brand_name"])
        yield "values", {"reply": f"Reply for {state['brand_name']}"}


def test_a_slow_turn_does_not_hold_up_another_brand(approval_chat):
    client, _, _, url = approval_chat
    slow = start(client, "Slow Brand")
    fast = start(client, "Fast Brand")
    graph = TimedGraph()

    async def two_workers():
        store = ChatStore(url, pool_size=4)
        try:
            return await asyncio.gather(process_one(store, graph), process_one(store, graph))
        finally:
            await store.close()

    assert asyncio.run(two_workers()) == [True, True]
    assert graph.finished == ["Fast Brand", "Slow Brand"]
    for item, brand in ((slow, "Slow Brand"), (fast, "Fast Brand")):
        messages = client.get(f"/conversations/{item['conversation_id']}").json()["messages"]
        assert messages[-1]["text"] == f"Reply for {brand}"
