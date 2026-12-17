"""Conversation tests that go through the store.

Each brand message is queued, read, answered and published by the real turn graph
(negotiation, reply guard, publication), and the next turn starts from what the database
holds. Only the model is scripted: a turn runs on the code's own reading unless the test
passes a reading for it. Creator decisions are steps of the script.

A test that feeds one turn's sheet into the next in memory cannot see what the store drops
between turns. These can.
"""

import asyncio
from uuid import uuid4

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.challenge.store import ChatStore
from app.challenge.workflow import build_graph, fallback_language, process_one


def key():
    return {"Idempotency-Key": str(uuid4())}


class Conversation:
    def __init__(self, client, url, creator="lucia", brand="Northwind"):
        self.client, self.url, self.creator, self.brand = client, url, creator, brand
        self.id = None

    # The brand's side.

    def say(self, text, *, reading=None, interpretation=None, answerer=None):
        """Send one brand message, run its turn and return the agent's reply.

        ``reading`` is what the model would return for this message; without it the turn runs
        on the grammar alone. ``interpretation`` adds to the model's first read (its intent label,
        say), which otherwise gives only the language.
        """
        if self.id is None:
            response = self.client.post(
                "/conversations",
                json={"creator_id": self.creator, "brand_name": self.brand, "message": text},
                headers=key(),
            )
        else:
            response = self.client.post(
                f"/conversations/{self.id}/messages", json={"message": text}, headers=key()
            )
        assert response.status_code == 202, response.text
        self.id = self.id or response.json()["conversation_id"]
        sent = len(self.agent_messages)
        self.work(reading, interpretation, answerer)
        answers = self.agent_messages[sent:]
        return answers[-1]["text"] if answers else None

    def confirm(self):
        """The brand presses Confirm on the current offer."""
        response = self.client.post(
            f"/conversations/{self.id}/confirm",
            json={"offer_id": self.snapshot["deal"]["offer_id"]},
            headers=key() | {"X-Dealroom-Actor": "brand"},
        )
        self.work()
        return response

    # The creator's side.

    @property
    def approval(self):
        response = self.client.get(
            f"/creators/{self.creator}/approvals", headers={"X-Dealroom-Actor": self.creator}
        )
        assert response.status_code == 200, response.text
        waiting = [item for item in response.json() if item["conversation_id"] == self.id]
        assert len(waiting) == 1, f"expected one approval waiting, found {waiting}"
        return waiting[0]

    def decide(self, action, instruction=None):
        """The creator answers the approval that is waiting; the held turn then finishes."""
        approval = self.approval
        payload = {"action": action, "revision": approval["revision"]}
        if instruction is not None:
            payload["instruction"] = instruction
        response = self.client.post(
            f"/creators/{self.creator}/approvals/{approval['id']}/decision",
            json=payload,
            headers=key() | {"X-Dealroom-Actor": self.creator},
        )
        assert response.status_code == 202, response.text
        sent = len(self.agent_messages)
        self.work()
        answers = self.agent_messages[sent:]
        return answers[-1]["text"] if answers else None

    def approve(self):
        return self.decide("approve")

    def reject(self):
        return self.decide("reject")

    def instruct(self, instruction):
        return self.decide("instruct", instruction)

    # What the database holds.

    @property
    def snapshot(self):
        response = self.client.get(f"/conversations/{self.id}")
        assert response.status_code == 200, response.text
        return response.json()

    @property
    def agent_messages(self):
        if self.id is None:
            return []
        return [message for message in self.snapshot["messages"] if message["role"] == "agent"]

    @property
    def reply(self):
        return self.agent_messages[-1]["text"]

    @property
    def agreement(self):
        return self.snapshot["agreement"]

    @property
    def waiting_for_creator(self):
        return self.snapshot["waiting_for_creator"]

    @property
    def state(self):
        """The deal the next brand turn will start from, internal fields included."""

        async def read():
            store = ChatStore(self.url)
            async with store.connection() as connection:
                return await store.previous_deal(connection, self.id)

        return asyncio.run(read())

    @property
    def notes(self):
        """What the creator's activity shows as noted for them from this conversation."""
        response = self.client.get(
            f"/creators/{self.creator}/activity", headers={"X-Dealroom-Actor": self.creator}
        )
        assert response.status_code == 200, response.text
        return [
            item["note"]
            for item in response.json()
            if item["conversation_id"] == str(self.id) and item["type"] == "question"
        ]

    def query(self, statement, *parameters):
        """Rows straight from the conversation's database, for what no view exposes."""

        async def read():
            async with ChatStore(self.url).connection() as connection:
                return await (await connection.execute(statement, parameters)).fetchall()

        return asyncio.run(read())

    @property
    def turns(self):
        """The turn log, oldest first: what each turn read, decided and why."""

        async def read():
            return await ChatStore(self.url).turn_log(self.id)

        return asyncio.run(read())

    # The worker.

    def work(self, reading=None, interpretation=None, answerer=None):
        """Run every queued turn the way the worker does, with the model scripted."""

        async def interpret(state):
            return {"language": fallback_language(state)} | (interpretation or {})

        reader = None
        if reading is not None:

            async def reader(_context):
                if isinstance(reading, Exception):
                    raise reading
                return reading

            reader.mode = "always"
            if answerer is not None:
                reader.answerer = answerer

        async def run():
            async with AsyncPostgresSaver.from_conn_string(self.url) as saver:
                store = ChatStore(self.url)
                graph = build_graph(interpret, saver, store.approvals, None, reader)
                while await process_one(store, graph):
                    pass

        asyncio.run(run())
