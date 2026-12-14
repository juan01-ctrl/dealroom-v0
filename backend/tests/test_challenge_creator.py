from datetime import UTC, datetime, timedelta

from test_challenge_approval import run
from test_challenge_close import INTERPRET, confirm, headers, open_offer, snapshot


def actor(creator="lucia"):
    return {"X-Dealroom-Actor": creator}


def test_uplift_and_scope_differences_use_only_the_current_lineage(approval_chat):
    from app.challenge.outcomes import compare_offer, summarize

    terms = {
        "deliverables": [{"code": "instagram_reel", "quantity": 1}],
        "publication_date": "2027-02-15",
        "category": "fitness_apparel",
        "content_language": "es",
        "paid_usage_days": 0,
        "exclusivity_days": 0,
        "payment_days": 30,
    }
    baseline = {"amount": "800.00", "terms": terms}
    same = compare_offer(baseline, terms, "2000.00")
    assert (same["status"], same["delta"], same["ratio"]) == ("comparable", "1200.00", "2.50")
    changed = compare_offer(
        baseline,
        terms | {"paid_usage_days": 30, "usage_territory": "worldwide", "usage_channel": "direct"},
        "2000.00",
    )
    assert changed["status"] == "changed_scope"
    assert any(diff["field"] == "paid_usage_days" for diff in changed["changes"])
    assert summarize([same, changed]) == {
        "contracted_cash": "4000.00",
        "comparable_count": 1,
        "excluded_count": 1,
        "weighted_ratio": "2.50",
        "cash_uplift": "2.50",
        "cash_uplift_count": 2,
    }
    assert (
        compare_offer({"amount": "800.00", "terms": {}}, terms, "2000.00")["status"] == "unknown_scope"
    )

    client, _, worker, _ = approval_chat
    path = "/creators/lucia/outcomes"
    chat = open_offer(client, worker, budget=800)
    assert confirm(client, chat).status_code == 202
    initial = client.get(path, headers=actor()).json()
    assert initial["summary"]["weighted_ratio"] == "1.50"
    assert initial["deals"][0]["comparison"]["first_amount"] == "800.00"
    amendment = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Add 31 days of worldwide paid usage."},
        headers=headers(),
    ).json()["conversation_id"]
    run(worker, INTERPRET)
    assert confirm(client, amendment).status_code == 202
    current = client.get(path, headers=actor()).json()
    assert len(current["deals"]) == 1
    assert current["deals"][0]["conversation_id"] == amendment
    assert current["deals"][0]["comparison"]["status"] == "changed_scope"
    assert current["summary"] == {
        "contracted_cash": "1920.00",
        "comparable_count": 0,
        "excluded_count": 1,
        "weighted_ratio": None,
        "cash_uplift": "2.40",
        "cash_uplift_count": 1,
    }
    assert client.get(path, headers=actor("tomas")).status_code == 404


def test_versioned_policy_edits_change_new_replies_and_survive_restart(approval_chat):
    import asyncio

    from psycopg import connect

    from app.challenge.store import ChatStore

    client, _, worker, url = approval_chat
    path = "/creators/lucia/settings"
    original = client.get(path, headers=actor()).json()
    invalid = original["settings"] | {
        "rates": original["settings"]["rates"] | {"instagram_reel": ["950.00", "2000.00"]}
    }
    assert (
        client.put(
            path, json={"version": original["version"], "settings": invalid}, headers=actor()
        ).status_code
        == 422
    )
    oversized = original["settings"] | {
        "rates": original["settings"]["rates"] | {"instagram_reel": ["99999999.99", "1000.00"]},
    }
    assert (
        client.put(
            path,
            json={"version": original["version"], "settings": oversized},
            headers=actor(),
        ).status_code
        == 422
    )
    chat = open_offer(client, worker, budget=800)
    settings = original["settings"] | {
        "rates": original["settings"]["rates"] | {"instagram_reel": ["1600.00", "1000.00"]}
    }
    settings["voice"] = {
        "tone": "direct",
        "length": "concise",
        "emoji": False,
        "note": "Keep delivery context brief.",
    }
    edit = {"version": original["version"], "settings": settings}
    updated = client.put(path, json=edit, headers=actor())
    assert updated.status_code == 200
    assert updated.json()["version"] == original["version"] + 1
    assert client.put(path, json=edit, headers=actor()).status_code == 409
    assert client.put(path, json=edit, headers=actor("tomas")).status_code == 404
    assert confirm(client, chat).status_code == 409
    asyncio.run(ChatStore(url).migrate())
    assert client.get(path, headers=actor()).json()["settings"] == settings

    with connect(url) as connection:
        versions = connection.execute(
            "SELECT version,settings FROM challenge_creator_policy_version WHERE creator_id='lucia' ORDER BY version"
        ).fetchall()
        assert versions[0][1]["rates"]["instagram_reel"] == ["1200.00", "950.00"]
        assert versions[-1][1]["rates"]["instagram_reel"] == ["1600.00", "1000.00"]

    new_chat = open_offer(client, worker, budget=800)
    state = snapshot(client, new_chat)
    assert state["deal"]["quote"]["total"] == "1600.00"
    agent = [row["text"] for row in state["messages"] if row["role"] == "agent"]
    assert any(text.startswith("Thanks for the brief.") for text in agent)
    assert not any("😊" in text for text in agent)


def test_first_offer_with_unknown_scope_does_not_become_comparable(approval_chat):
    client, _, worker, _ = approval_chat
    first = client.post(
        "/conversations",
        json={
            "creator_id": "lucia",
            "brand_name": "Incomplete opening",
            "message": "Our budget is USD 800.",
        },
        headers=headers(),
    ).json()["conversation_id"]
    run(worker, INTERPRET)
    follow_up = client.post(
        f"/conversations/{first}/messages",
        json={
            "message": "Fitness apparel brand. A Reel in Spanish on 2027-03-15, organic only, no exclusivity, net 30."
        },
        headers=headers(),
    )
    assert follow_up.status_code == 202
    run(worker, INTERPRET)
    assert snapshot(client, first)["deal"]["comparison"]["status"] == "unknown_scope"


def test_policy_revision_does_not_revive_approval_when_settings_are_restored(approval_chat):
    from test_challenge_approval import create_case, current_approval, decide

    client, source, worker, _ = approval_chat
    owner = actor("tomas")
    path = "/creators/tomas/settings"
    chat = create_case(client, source)
    run(worker)
    old_approval = current_approval(client)
    assert old_approval["created_at"]

    initial = client.get(path, headers=owner).json()
    edit = initial["settings"] | {"maximum_net_days": 28}
    changed = client.put(path, json={"version": initial["version"], "settings": edit}, headers=owner)
    assert changed.status_code == 200
    restored = client.put(
        path,
        json={"version": changed.json()["version"], "settings": initial["settings"]},
        headers=owner,
    )
    assert restored.status_code == 200
    assert client.get("/creators/tomas/approvals", headers=owner).json() == []
    assert decide(client, old_approval).status_code == 409
    stale = snapshot(client, chat)
    assert stale["deal"]["policy_stale"]
    assert not stale["waiting_for_creator"]
    assert not stale["firm_offer_available"]
    activity = client.get("/creators/tomas/activity", headers=owner).json()
    assert activity[0]["type"] == "escalated"
    assert activity[0]["conversation_id"] == chat
    assert activity[0]["created_at"]


def test_every_creator_scoped_route_checks_the_actor(approval_chat):
    """Every read under /creators/{creator_id} answers only to that creator.

    The list comes from the app itself, so a new creator route without the check fails here.
    Writes are covered with valid bodies in their own tests; here a wrong actor must at least
    never succeed.
    """
    from uuid import uuid4

    from fastapi.routing import APIRoute

    client, _, _, _ = approval_chat
    routes = [
        (method, route.path)
        for route in client.app.routes
        if isinstance(route, APIRoute) and "{creator_id}" in route.path
        for method in route.methods
    ]
    assert ("GET", "/creators/{creator_id}/inbox") in routes
    for method, template in routes:
        path = template.replace("{creator_id}", "lucia").replace("{approval_id}", str(uuid4()))
        body = {} if method in {"POST", "PUT"} else None
        stranger = {404} if method == "GET" else {404, 422}
        for request_headers, allowed in (
            ({"X-Dealroom-Actor": "tomas", "Idempotency-Key": str(uuid4())}, stranger),
            ({"X-Dealroom-Actor": "brand", "Idempotency-Key": str(uuid4())}, stranger),
            ({"Idempotency-Key": str(uuid4())}, {422}),
        ):
            response = client.request(method, path, json=body, headers=request_headers)
            assert response.status_code in allowed, (method, template, request_headers)
        if method == "GET":
            owner = client.get(path, headers={"X-Dealroom-Actor": "lucia"})
            assert owner.status_code == 200, (template, owner.status_code)


def test_activity_inbox_and_messages_carry_what_the_creator_reads(approval_chat):
    """The creator's views show amounts, declines and times, not only verbs and names."""
    client, _, worker, _ = approval_chat
    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    declined = open_offer(
        client,
        worker,
        source=f"We are a sports betting brand. One Instagram Reel on {day}. Our budget is USD 900.",
    )
    chat = open_offer(client, worker, budget=800)
    assert confirm(client, chat).status_code == 202

    activity = client.get("/creators/lucia/activity", headers=actor()).json()
    by_type = {}
    for row in activity:
        by_type.setdefault(row["type"], row)
    assert by_type["closed"]["conversation_id"] == chat
    assert by_type["closed"]["amount"] == "1200.00"
    assert by_type["countered"]["amount"] == "1200.00"
    assert by_type["declined"]["conversation_id"] == declined
    assert by_type["declined"]["category"] == "betting_casinos"
    assert by_type["declined"]["amount"] is None

    inbox = client.get("/creators/lucia/inbox", headers=actor()).json()
    assert all(row["last_activity_at"] for row in inbox)

    messages = snapshot(client, chat)["messages"]
    assert messages and all(message["created_at"] for message in messages)


def test_settings_show_the_voice_the_agent_writes_in_and_saving_keeps_it(approval_chat):
    from app.challenge.voice import default_voice

    client, *_ = approval_chat
    for creator in ("lucia", "tomas"):
        path = f"/creators/{creator}/settings"
        shown = client.get(path, headers=actor(creator)).json()
        assert shown["settings"]["voice"] == default_voice(creator)
        # Saving the form unchanged must not change how the agent writes.
        saved = client.put(
            path,
            json={"version": shown["version"], "settings": shown["settings"]},
            headers=actor(creator),
        ).json()
        assert saved["settings"]["voice"] == default_voice(creator)
    assert default_voice("lucia") == {"tone": "warm", "length": "concise", "emoji": True, "note": ""}


def test_settings_show_the_exclusives_the_agent_protects(approval_chat):
    client, _, _, _ = approval_chat
    lucia = client.get("/creators/lucia/settings", headers=actor()).json()
    assert {"category": "sports_drinks", "brand": "Hidra"}.items() <= lucia["active_deals"][0].items()
    assert lucia["active_deals"][0]["end_date"]
    tomas = client.get("/creators/tomas/settings", headers=actor("tomas")).json()
    assert [deal["brand"] for deal in tomas["active_deals"]] == ["NovaGear"]
    saved = client.put(
        "/creators/tomas/settings",
        json={"version": tomas["version"], "settings": tomas["settings"]},
        headers=actor("tomas"),
    ).json()
    assert saved["active_deals"] == tomas["active_deals"]


def test_a_question_the_agent_cannot_answer_is_noted_in_the_creators_activity(approval_chat):
    """Audit plan 3.5: "I've noted your question for Lucía" is true: her activity shows it."""
    client, _, worker, _ = approval_chat
    chat = open_offer(client, worker)
    asked = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Is Lucía open to a long-term ambassador role?"},
        headers=headers(),
    )
    assert asked.status_code == 202
    run(worker, INTERPRET)

    reply = snapshot(client, chat)["messages"][-1]["text"]
    assert "noted your question for Lucía" in reply
    assert "only Lucía can answer" not in reply
    activity = client.get("/creators/lucia/activity", headers=actor()).json()
    [noted] = [row for row in activity if row["type"] == "question"]
    assert noted["conversation_id"] == chat
    assert noted["note"] == "Is Lucía open to a long-term ambassador role?"
