import asyncio
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app.challenge.api import create_app
from app.challenge.store import ChatStore

# Tests run the guard in blocking mode (audit plan §5.3): a reply that breaks an invariant falls
# back in the workflow, and the fixture below fails the test that produced it.
os.environ.setdefault("GUARD_MODE", "block")


@pytest.fixture
def fixed_workflow_clock(monkeypatch):
    """Run the workflow at the same instant as the deterministic opening quote."""
    from unittest.mock import Mock

    from test_challenge_qualification import NOW

    monkeypatch.setattr("app.challenge.workflow.datetime", Mock(now=Mock(return_value=NOW)))


@pytest.fixture(autouse=True)
def invariants_hold(monkeypatch):
    """Every negotiation a test runs is checked against the turn invariants."""
    from app.challenge import negotiation, workflow
    from app.challenge.guard import check_turn

    real = negotiation.negotiate
    broken = []

    def checked(source, source_id, policy, now, *args, **kwargs):
        outcome = real(source, source_id, policy, now, *args, **kwargs)
        for violation in check_turn(source, kwargs.get("previous"), outcome, policy):
            broken.append(
                violation | {"source": source[:200], "reply": (outcome.get("reply") or "")[:300]}
            )
        return outcome

    monkeypatch.setattr(negotiation, "negotiate", checked)
    monkeypatch.setattr(workflow, "negotiate", checked)
    yield broken
    assert not broken, f"turn invariants broken: {broken}"


WORKER = """
import asyncio
import json
import os
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from app.challenge.approvals import Conflict
from app.challenge.store import ChatStore
from app.challenge.workflow import build_graph, process_one

async def interpret(_):
    return json.loads(os.environ['CHALLENGE_TEST_INTERPRETATION'])

async def run():
    url = os.environ['CHALLENGE_TEST_DATABASE_URL']
    async with AsyncPostgresSaver.from_conn_string(url) as saver:
        store = ChatStore(url)
        phase = os.environ.get('CHALLENGE_APPROVAL_FAILPOINT')
        if phase:
            async def abandon(*_, **__):
                os._exit(78)
            if phase == 'after_interrupt':
                store.approvals.stage = abandon
            elif phase == 'before_commit_agreement':
                store.agreements.commit_agreement = abandon
            elif phase == 'conflict_at_commit_agreement':
                async def conflict(*_, **__):
                    raise Conflict("Simulated close conflict")
                store.agreements.commit_agreement = conflict
            else:
                store.approvals.resolve = abandon
        reader = None
        if os.environ.get('CHALLENGE_TEST_READING'):
            async def reader(_):
                return json.loads(os.environ['CHALLENGE_TEST_READING'])
            reader.mode = 'always'
        await process_one(store, build_graph(interpret, saver, store.approvals, None, reader))

asyncio.run(run())
"""


@contextmanager
def isolated_store(prefix):
    """A migrated store in a schema of its own, dropped afterwards. Yields the store and its URL."""
    from urllib.parse import urlunsplit

    from psycopg import connect

    if not (database_url := os.getenv("CHALLENGE_TEST_DATABASE_URL")):
        pytest.skip("Requires isolated PostgreSQL")
    parts = urlsplit(database_url)
    assert parts.path == "/challenge_test"
    schema = prefix + uuid4().hex
    url = urlunsplit(
        parts._replace(
            query=parts.query
            + ("&" if parts.query else "")
            + "options="
            + quote(f"-c search_path={schema}")
        )
    )
    with connect(database_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            store = ChatStore(url)
            asyncio.run(store.migrate())
            yield store, url
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def conversation():
    """Open conversations that run through the store: ``conversation(creator="lucia")``."""
    from conversation import Conversation

    with isolated_store("conversation_") as (store, url), TestClient(create_app(store)) as client:
        yield lambda creator="lucia", brand="Northwind": Conversation(client, url, creator, brand)


@pytest.fixture
def approval_chat():
    import json

    with isolated_store("approval_") as (store, url):
        publish_date = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()
        source = (
            f"We'd like one dedicated YouTube video in Spanish on {publish_date} for our headphones. "
            "Our budget is USD 8000, organic only, no exclusivity, net 30."
        )
        interpretation = {
            "language": "en",
            "missing": [],
            "dedicated_offer": {
                "publication_date": publish_date,
                "content_language": "es",
                "category": "consumer_electronics",
                "product": "headphones",
                "amount": "8000",
                "payment_days": 30,
                "organic_only": True,
                "no_exclusivity": True,
            },
        }

        def worker(result=None, *, failpoint=None, reading=None):
            environment = os.environ | {
                "CHALLENGE_TEST_DATABASE_URL": url,
                "CHALLENGE_TEST_INTERPRETATION": json.dumps(
                    interpretation if result is None else result
                ),
            }
            if failpoint:
                environment["CHALLENGE_APPROVAL_FAILPOINT"] = failpoint
            environment.pop("CHALLENGE_TEST_READING", None)
            if reading is not None:
                environment["CHALLENGE_TEST_READING"] = json.dumps(reading)
            return subprocess.run(
                [sys.executable, "-c", WORKER],
                env=environment,
                # The worker starts a fresh interpreter and waits for Docker Postgres.
                timeout=60,
                capture_output=True,
                check=False,
            )

        with TestClient(create_app(store)) as client:
            yield client, source, worker, url


@pytest.fixture
def first_counter_on(monkeypatch):
    """A creator who meets a budget close to her rate in the first reply (``first_counter_gap``).

    Off by default since the opening quote carries no discount; these tests cover the opt-in.
    """
    from decimal import Decimal

    from app.challenge import turn_pricing

    monkeypatch.setattr(turn_pricing, "FIRST_COUNTER_GAP", Decimal("0.15"))
