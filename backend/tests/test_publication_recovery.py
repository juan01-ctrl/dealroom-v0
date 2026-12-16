import asyncio

from conftest import isolated_store


def test_expired_worker_can_never_publish():
    async def exercise(store):
        queued = await store.start("lucia", "Pulso", "Hello", "lease-start")
        first = await store.claim()
        async with store.connection() as db:
            await db.execute(
                "UPDATE challenge_job SET lease_until=now() - interval '1 second' WHERE id=%s",
                (queued["action_id"],),
            )
        assert not await store.publish(first, "stale")
        replacement = await store.claim()
        assert replacement["id"] == first["id"]
        assert replacement["lease_token"] != first["lease_token"]
        assert await store.publish(replacement, "current")
        assert not await store.publish(replacement, "duplicate")
        snapshot = await store.snapshot(queued["conversation_id"])
        assert [m["text"] for m in snapshot["messages"] if m["role"] == "agent"] == ["current"]

    with isolated_store("expired_lease_") as (store, _):
        asyncio.run(exercise(store))
