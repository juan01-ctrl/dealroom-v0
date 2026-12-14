import asyncio
import os
from urllib.parse import quote, urlsplit, urlunsplit
from uuid import uuid4

import pytest
from psycopg import connect, sql

from app.challenge.reset_demo import reset
from app.challenge.store import ChatStore


@pytest.fixture
def seeded_schema():
    if not (database_url := os.getenv("CHALLENGE_TEST_DATABASE_URL")):
        pytest.skip("Requires isolated PostgreSQL")
    parts = urlsplit(database_url)
    assert parts.path == "/challenge_test"
    schema = "reset_" + uuid4().hex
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
            asyncio.run(ChatStore(url).migrate(seed_examples=True))
            yield url
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def counts(url):
    tables = (
        "challenge_conversation",
        "challenge_message",
        "challenge_job",
        "challenge_creator",
        "challenge_creator_policy_version",
        "challenge_category_reservation",
    )
    with connect(url) as connection:
        return {
            table: connection.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone()[0]
            for table in tables
        }


def test_reset_clears_conversations_once_and_keeps_creators(seeded_schema):
    before = counts(seeded_schema)
    assert before["challenge_conversation"] > 0 and before["challenge_message"] > 0

    assert asyncio.run(reset(seeded_schema, "review-1"))
    after = counts(seeded_schema)
    assert after["challenge_conversation"] == after["challenge_message"] == after["challenge_job"] == 0
    for kept in (
        "challenge_creator",
        "challenge_creator_policy_version",
        "challenge_category_reservation",
    ):
        assert after[kept] == before[kept]

    asyncio.run(ChatStore(seeded_schema).migrate(seed_examples=True))
    reseeded = counts(seeded_schema)["challenge_conversation"]
    assert reseeded == before["challenge_conversation"]
    assert not asyncio.run(reset(seeded_schema, "review-1"))
    assert counts(seeded_schema)["challenge_conversation"] == reseeded


def test_delete_brands_removes_only_one_test_run(approval_chat):
    from datetime import UTC, datetime, timedelta

    from test_challenge_approval import decide, run
    from test_challenge_close import INTERPRET, confirm, headers, open_offer, snapshot

    from app.challenge.reset_demo import delete_brands

    client, source, worker, url = approval_chat
    kept = open_offer(client, worker)
    assert confirm(client, kept).status_code == 202

    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    started = client.post(
        "/conversations",
        json={
            "creator_id": "lucia",
            "brand_name": "ST-01 Closed",
            "message": f"We are a fitness apparel brand. One Instagram Reel in Spanish on {day}, "
            "organic only, 30 days of exclusivity, net 30. Our budget is USD 1500.",
        },
        headers=headers(),
    )
    closed = started.json()["conversation_id"]
    run(worker, INTERPRET)
    assert confirm(client, closed).status_code == 202
    amendment = client.post(
        f"/conversations/{closed}/messages",
        json={"message": "Add 31 days of worldwide paid usage."},
        headers=headers(),
    )
    assert amendment.status_code == 202
    run(worker, INTERPRET)
    pending = client.post(
        "/conversations",
        json={"creator_id": "tomas", "brand_name": "ST-02 Pending", "message": source},
        headers=headers(),
    )
    run(worker)
    (approval,) = client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}).json()
    assert decide(client, approval, "instruct", instruction="Maybe a bit lower").status_code == 202
    run(worker)

    with connect(url) as connection:
        before = connection.execute("SELECT count(*) FROM challenge_conversation").fetchone()[0]
    assert asyncio.run(delete_brands(url, "ST-")) == 3
    with connect(url) as connection:
        names = [row[0] for row in connection.execute("SELECT brand_name FROM challenge_conversation")]
        assert connection.execute("SELECT count(*) FROM challenge_agreement").fetchone()[0] == 1
        assert (
            connection.execute("SELECT count(*) FROM challenge_agreement_reservation").fetchone()[0] == 0
        )
    assert len(names) == before - 3 and not any(name.startswith("ST-") for name in names)
    assert snapshot(client, kept)["agreement"]
    assert client.get(f"/conversations/{pending.json()['conversation_id']}").status_code == 404
    assert asyncio.run(delete_brands(url, "ST-")) is None


def tag_answer(url, creator_id):
    with connect(url) as connection:
        return connection.execute(
            "SELECT profile->'working_terms'->'tag_link' FROM challenge_creator WHERE id=%s",
            (creator_id,),
        ).fetchone()[0]


def set_tag_answer(url, creator_id, english):
    with connect(url) as connection:
        connection.execute(
            "UPDATE challenge_creator SET profile = jsonb_set(profile, "
            "'{working_terms,tag_link}', jsonb_build_object('en', %s::text, 'es', 'x')) WHERE id=%s",
            (english, creator_id),
        )


def test_a_reworded_seed_answer_reaches_a_database_seeded_before(seeded_schema):
    from app.challenge.store import SUPERSEDED_WORKING_TERMS

    old = SUPERSEDED_WORKING_TERMS["lucia"]["tag_link"]
    set_tag_answer(seeded_schema, "lucia", old)
    asyncio.run(ChatStore(seeded_schema).migrate())
    upgraded = tag_answer(seeded_schema, "lucia")
    assert upgraded["en"] == "Yes: she tags your account and puts your link in the caption."
    assert "stories_set_of_three" in upgraded["by_format"]


def test_an_answer_the_creator_wrote_is_never_replaced(seeded_schema):
    own = "Yes, and I add a discount code to the caption."
    set_tag_answer(seeded_schema, "lucia", own)
    asyncio.run(ChatStore(seeded_schema).migrate())
    assert tag_answer(seeded_schema, "lucia")["en"] == own
