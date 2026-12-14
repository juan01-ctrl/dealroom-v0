"""Audit plan 4.3: the brand sees each step of a running turn; the reply only once verified."""

import asyncio

from psycopg import connect
from test_challenge_worker_concurrency import start

from app.challenge.store import ChatStore
from app.challenge.workflow import process_one


def frames(url, action_id):
    with connect(url) as connection:
        return connection.execute(
            "SELECT type, data FROM challenge_event WHERE action_id=%s ORDER BY id", (action_id,)
        ).fetchall()


def test_a_turn_shows_each_phase_before_its_verified_reply(approval_chat):
    client, _, worker, url = approval_chat
    chat = start(client, "Brand A")
    worker({"language": "en", "missing": ["date", "category"]})

    kinds = [kind for kind, _ in frames(url, chat["action_id"])]
    phases = [data["phase"] for kind, data in frames(url, chat["action_id"]) if kind == "phase"]
    assert phases == ["reading", "pricing", "writing", "checking"]
    # Thinking first, every phase next, and the reply only after the check.
    assert kinds[0] == "thinking"
    assert kinds.index("reply.delta") > max(i for i, kind in enumerate(kinds) if kind == "phase")
    assert kinds[-1] == "reply.done"


class SteppedGraph:
    """A stand-in graph that stops after its first step until the test has looked."""

    checkpointer = None

    def __init__(self, url, action_id):
        self.url, self.action_id, self.seen = url, action_id, None

    async def astream(self, state, config, **_):
        yield "tasks", {"id": "1", "name": "extract", "input": state, "triggers": ()}
        # Another connection already sees the phase: it was committed on its own.
        self.seen = await asyncio.to_thread(frames, self.url, self.action_id)
        yield "values", {"reply": "Thanks, which date works for you?"}


def test_a_phase_is_committed_while_the_turn_still_runs(approval_chat):
    client, _, _, url = approval_chat
    chat = start(client, "Brand A")
    graph = SteppedGraph(url, chat["action_id"])

    assert asyncio.run(process_one(ChatStore(url), graph))
    assert [kind for kind, _ in graph.seen] == ["thinking", "phase"]
    assert graph.seen[1][1] == {"phase": "reading"}
    assert [kind for kind, _ in frames(url, chat["action_id"])][-1] == "reply.done"


def test_a_turn_that_lost_its_lease_records_no_phase(approval_chat):
    client, _, _, url = approval_chat
    chat = start(client, "Brand A")
    store = ChatStore(url)

    async def scenario():
        action = await store.claim()
        with connect(url) as connection:
            connection.execute(
                "UPDATE challenge_job SET lease_token=gen_random_uuid() WHERE id=%s", (action["id"],)
            )
        await store.record_phase(action, "reading")

    asyncio.run(scenario())
    assert "phase" not in [kind for kind, _ in frames(url, chat["action_id"])]
