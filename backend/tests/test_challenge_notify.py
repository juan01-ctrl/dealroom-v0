"""Audit plan 4.2: the database wakes the worker and the event streams; polling is the fallback."""

import asyncio
import json
from time import monotonic

import httpx
from psycopg import connect
from test_challenge_worker_concurrency import finish, queue_another, start

from app.challenge import api, notify, worker
from app.challenge.api import create_app
from app.challenge.notify import JOBS, POLLING
from app.challenge.store import ChatStore


async def listening(store):
    store.bell.start()
    deadline = monotonic() + 5
    while not store.bell.listening:
        assert monotonic() < deadline, "the listener never connected"
        await asyncio.sleep(0.02)


def add_event(url, conversation, action, kind="test.frame"):
    with connect(url) as connection:
        connection.execute(
            "INSERT INTO challenge_event (conversation_id, action_id, type, data) VALUES (%s, %s, %s, '{}')",
            (conversation, action, kind),
        )


def two_idle_conversations(client, url):
    chats = [start(client, "Brand A"), start(client, "Brand B")]
    for chat in chats:
        finish(url, chat["action_id"])
    return chats


def test_an_event_rings_its_own_conversation_and_only_once_committed(approval_chat):
    client, _, _, url = approval_chat
    first, second = two_idle_conversations(client, url)

    async def scenario():
        store = ChatStore(url, listen=True)
        try:
            await listening(store)
            with (
                store.watch(first["conversation_id"]) as mine,
                store.watch(second["conversation_id"]) as other,
            ):
                async with store.connection() as connection:
                    await store.record_frame(
                        connection, first["conversation_id"], first["action_id"], "test.frame", {}
                    )
                    await asyncio.sleep(0.3)
                    # Not committed yet: a reader woken now would not see the row.
                    assert not mine.rung.is_set()
                assert await mine.wait(5)
                assert not other.rung.is_set()
        finally:
            await store.close()

    asyncio.run(scenario())


def test_a_queued_job_rings_the_worker(approval_chat):
    client, _, _, url = approval_chat
    first, _ = two_idle_conversations(client, url)

    async def scenario():
        store = ChatStore(url, listen=True)
        try:
            await listening(store)
            with store.watch(JOBS) as ring:
                await asyncio.to_thread(queue_another, url, first["conversation_id"])
                assert await ring.wait(5)
        finally:
            await store.close()

    asyncio.run(scenario())


def test_a_lost_listener_wakes_everyone_and_comes_back(approval_chat, monkeypatch):
    client, _, _, url = approval_chat
    first, _ = two_idle_conversations(client, url)
    monkeypatch.setattr(notify, "RECONNECT_SECONDS", 0.05)

    async def scenario():
        store = ChatStore(url, listen=True)
        try:
            await listening(store)
            with store.watch(first["conversation_id"]) as ring:
                await asyncio.to_thread(terminate_listener, url)
                # Whatever happened while it was down rang nothing: every waiter reads again.
                assert await ring.wait(5)
            await listening(store)
            with store.watch(first["conversation_id"]) as ring:
                await asyncio.to_thread(add_event, url, first["conversation_id"], first["action_id"])
                assert await ring.wait(5)
        finally:
            await store.close()

    asyncio.run(scenario())


def terminate_listener(url):
    with connect(url, autocommit=True) as connection:
        stopped = connection.execute(
            """
            SELECT pg_terminate_backend(pid) FROM pg_stat_activity
            WHERE datname = current_database() AND pid <> pg_backend_pid()
              AND query IN ('LISTEN challenge_event', 'SELECT 1')
            """
        ).fetchall()
    assert stopped and all(row[0] for row in stopped)


def test_without_listen_a_store_polls_as_before(approval_chat):
    _, _, _, url = approval_chat

    async def scenario():
        store = ChatStore(url)
        with store.watch(JOBS) as ticket:
            assert ticket is POLLING
            began = monotonic()
            assert not await ticket.wait(30)
            assert monotonic() - began < 1

    asyncio.run(scenario())


def test_an_idle_worker_loop_picks_up_a_job_without_waiting_for_its_poll(approval_chat, monkeypatch):
    client, _, _, url = approval_chat
    first, _ = two_idle_conversations(client, url)
    monkeypatch.setattr(worker, "IDLE_POLL_SECONDS", 30.0)
    claimed: asyncio.Queue = asyncio.Queue()

    async def claim_only(store, graph, runtime):
        job = await store.claim()
        if job:
            claimed.put_nowait(monotonic())
        return job is not None

    monkeypatch.setattr(worker, "process_one", claim_only)

    async def scenario():
        store = ChatStore(url, pool_size=2, listen=True)
        loop = asyncio.create_task(worker.run_loop(store, None, None))
        try:
            await listening(store)
            await asyncio.sleep(0.3)  # the loop found nothing and is waiting
            queued = monotonic()
            await asyncio.to_thread(queue_another, url, first["conversation_id"])
            picked = await asyncio.wait_for(claimed.get(), 5)
            assert picked - queued < 2
        finally:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
            await store.close()

    asyncio.run(scenario())


def test_an_event_stream_delivers_without_waiting_for_its_poll(approval_chat, monkeypatch):
    client, _, _, url = approval_chat
    first, _ = two_idle_conversations(client, url)
    monkeypatch.setattr(api, "HEARTBEAT_SECONDS", 30.0)
    with connect(url) as connection:
        last = connection.execute(
            "SELECT coalesce(max(id), 0) FROM challenge_event WHERE conversation_id=%s",
            (first["conversation_id"],),
        ).fetchone()[0]

    async def scenario():
        store = ChatStore(url, pool_size=2, listen=True)
        transport = httpx.ASGITransport(app=create_app(store))
        try:
            await listening(store)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                request = asyncio.create_task(
                    http.get(
                        f"/conversations/{first['conversation_id']}/events",
                        params={"action_id": first["action_id"], "after": last},
                    )
                )
                await asyncio.sleep(0.5)  # the stream read nothing and is waiting
                sent = monotonic()
                await asyncio.to_thread(
                    add_event, url, first["conversation_id"], first["action_id"], "reply.done"
                )
                response = await asyncio.wait_for(request, 5)
                assert monotonic() - sent < 2
        finally:
            await store.close()
        payloads = [
            json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
        ]
        assert [event["type"] for event in payloads] == ["reply.done"]

    asyncio.run(scenario())
