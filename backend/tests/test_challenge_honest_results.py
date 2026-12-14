"""The turn log reports what happened, not what was attempted (release audit, finding D).

An unreadable model answer is a failed read, not a successful one, and a read that never ran is
neither. A worker that lost its lease wrote nothing, so its pass is not published.
"""

import asyncio
from types import SimpleNamespace

from test_challenge_replay_reader import graph_turn
from test_challenge_turn_log import FakeStore, follow_up

from app.challenge.turn_log import LOST_LEASE, PUBLISHED
from app.challenge.workflow import process_one, read_ok


def read_calls(reader):
    trace = graph_turn(*follow_up("Can you tell me more?"), reader=reader)["trace"]
    return [call for call in trace["model_calls"] if call["step"] == "read"], trace


def test_an_unreadable_answer_is_logged_as_a_failed_read():
    async def unreadable(_):
        return {}

    unreadable.mode = "always"
    [call], trace = read_calls(unreadable)
    assert call["ok"] is False
    assert call["error"] == "InvalidRead"
    assert trace["interpretation"]["source"] == "fallback"


def test_a_valid_answer_is_logged_as_a_read():
    async def reader(_):
        return {"act": "other"}

    reader.mode = "always"
    [call], _ = read_calls(reader)
    assert call["ok"] is True and "error" not in call


def test_a_skipped_read_is_neither_a_read_nor_a_failure():
    trace = graph_turn(*follow_up("Can you tell me more?"))["trace"]
    assert not [call for call in trace["model_calls"] if call["step"] == "read"]
    assert not read_ok({"skipped": "no_time"})
    assert not read_ok({"error": "TimeoutError"})
    assert not read_ok({"raw": {}, "error": "InvalidRead"})
    assert read_ok({"raw": {"act": "other"}})


class LostLeaseStore(FakeStore):
    """The worker's lease was taken over before it could write."""

    async def publish(self, action, reply):
        return False

    async def publish_negotiation(self, action, outcome, policy_fingerprint):
        return False


class OwnedStore(LostLeaseStore):
    async def publish(self, action, reply):
        return True

    async def publish_negotiation(self, action, outcome, policy_fingerprint):
        return True


def replying_graph():
    async def astream(*_, **__):
        yield "values", {"reply": "Thanks, noted.", "trace": {}}

    return SimpleNamespace(checkpointer=None, astream=astream)


def test_a_lost_lease_is_not_logged_as_published():
    store = LostLeaseStore()
    asyncio.run(process_one(store, replying_graph()))
    [record] = store.records
    assert record["result"] == LOST_LEASE


def test_an_owned_publish_is_logged_as_published():
    store = OwnedStore()
    asyncio.run(process_one(store, replying_graph()))
    [record] = store.records
    assert record["result"] == PUBLISHED
