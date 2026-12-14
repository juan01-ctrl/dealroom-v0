"""A stuck worker is noticed (release audit, finding E).

A restart-on-exit sees a dead worker, not one that is alive and taking no job. The worker watches
the age of the oldest job it could take now and logs an error when that keeps growing.
"""

import asyncio
import logging

import pytest
from psycopg import connect
from test_challenge_worker_concurrency import finish, start

from app.challenge.store import ChatStore
from app.challenge.worker import stall_status, watch_progress


@pytest.mark.parametrize(
    ("age", "before", "expected"),
    [
        (None, False, "ok"),
        (10, False, "ok"),
        (400, False, "late"),
        (400, True, "stalled"),
        (10, True, "recovered"),
        (None, True, "recovered"),
    ],
)
def test_stall_status(age, before, expected):
    assert stall_status(age, before, limit=300) == expected


class Ages:
    def __init__(self, *ages):
        self.ages = list(ages)

    async def oldest_due_seconds(self):
        return self.ages.pop(0)


def watched(caplog, *ages):
    caplog.set_level(logging.INFO, logger="app.challenge.worker")
    asyncio.run(watch_progress(Ages(*ages), every=0, limit=300, checks=len(ages)))
    return [(record.levelname, record.getMessage()) for record in caplog.records]


def test_one_late_check_is_not_an_alert(caplog):
    assert watched(caplog, 400, 10) == []


def test_sustained_waiting_is_an_error_and_recovery_is_logged(caplog):
    logs = watched(caplog, 400, 500, 10)
    assert [level for level, _ in logs] == ["ERROR", "WARNING"]
    assert "500 s" in logs[0][1]


def test_the_oldest_due_job_excludes_future_retries_and_finished_work(approval_chat):
    client, _, _, url = approval_chat
    store = ChatStore(url)
    first = start(client, "Brand A")
    with connect(url) as connection:
        connection.execute(
            "UPDATE challenge_job SET available_at = now() - interval '10 minutes' WHERE id=%s",
            (first["action_id"],),
        )
    assert asyncio.run(store.oldest_due_seconds()) >= 600
    with connect(url) as connection:
        connection.execute(
            "UPDATE challenge_job SET available_at = now() + interval '10 minutes' WHERE id=%s",
            (first["action_id"],),
        )
    assert asyncio.run(store.oldest_due_seconds()) is None
    finish(url, first["action_id"])
    assert asyncio.run(store.oldest_due_seconds()) is None


def test_a_lapsed_lease_counts_as_due(approval_chat):
    client, _, _, url = approval_chat
    store = ChatStore(url)
    first = start(client, "Brand A")
    asyncio.run(store.claim())
    with connect(url) as connection:
        connection.execute(
            "UPDATE challenge_job SET lease_until = now() - interval '7 minutes' WHERE id=%s",
            (first["action_id"],),
        )
    assert asyncio.run(store.oldest_due_seconds()) >= 420


def test_failed_measurement_does_not_signal_recovery(caplog):
    from unittest.mock import AsyncMock

    store = AsyncMock()
    store.oldest_due_seconds.side_effect = [400, 401, RuntimeError("unavailable"), 402, None]
    asyncio.run(watch_progress(store, every=0, limit=300, checks=5))
    assert [record.getMessage().split(":")[0] for record in caplog.records] == [
        "Worker stalled",
        "Progress check failed",
        "Worker stalled",
        "Worker recovered",
    ]
