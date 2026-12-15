from uuid import uuid4

import pytest


def create_case(client, source):
    response = client.post(
        "/conversations",
        json={"creator_id": "tomas", "brand_name": "Clear Audio", "message": source},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 202
    return response.json()["conversation_id"]


def current_approval(client):
    response = client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"})
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1, items
    return items[0]


def decide(client, approval, action="approve", actor="tomas", owner="tomas", key=None, **extra):
    return client.post(
        f"/creators/{owner}/approvals/{approval['id']}/decision",
        json={"action": action, "revision": approval["revision"], **extra},
        headers={"Idempotency-Key": key or str(uuid4()), "X-Dealroom-Actor": actor},
    )


def messages(client, chat):
    return client.get(f"/conversations/{chat}").json()["messages"]


def run(worker, *args, **kwargs):
    result = worker(*args, **kwargs)
    assert result.returncode == 0, result.stderr.decode()


def test_dedicated_quote_uses_grounded_terms_even_when_model_formats_amount_differently(approval_chat):
    client, source, worker, _ = approval_chat
    chat = create_case(client, f"I’m Lena from Clear Audio. {source}")
    run(
        worker,
        {
            "language": "en",
            "missing": [],
            "dedicated_offer": {
                "publication_date": source.split(" on ")[1].split(" for ")[0],
                "content_language": "es",
                "category": "consumer_electronics",
                "product": "headphones",
                "amount": "8000.00",
                "payment_days": 30,
                "organic_only": True,
                "no_exclusivity": True,
            },
        },
    )
    approval = current_approval(client)
    assert approval["conversation_id"] == chat
    assert messages(client, chat)[-1]["text"].startswith("Hi Lena,\n\n")
    assert approval["candidate"]["amount"] == "9000.00"


def test_creator_can_offer_an_exact_amount_conditioned_on_one_story(approval_chat):
    from datetime import UTC, datetime, timedelta

    from test_challenge_close import confirm, open_offer, snapshot

    client, _, worker, _ = approval_chat
    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    chat = open_offer(
        client,
        worker,
        source=f"Fitness apparel brand. One Instagram Reel in Spanish on {day}, "
        "organic only, no exclusivity, net 30. Our final budget is USD 800.",
    )
    # A final offer under the floor is held once; the same number declared again goes to Lucía.
    from test_challenge_close import INTERPRET
    from test_challenge_close import headers as brand_headers

    repeated = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "USD 800 is our final budget."},
        headers=brand_headers(str(uuid4())),
    )
    assert repeated.status_code == 202
    run(worker, INTERPRET)

    def pending():
        [item] = client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"}).json()
        return item

    original = pending()
    assert (
        decide(
            client,
            original,
            "instruct",
            actor="lucia",
            owner="lucia",
            instruction="Offer them 1,000 if they add a story",
        ).status_code
        == 202
    )
    run(worker)
    revised = pending()
    assert revised["id"] != original["id"]
    assert revised["candidate"]["amount"] == "1000.00"
    terms = revised["candidate"]["terms"]
    assert terms["deliverables"] == [
        {"code": "instagram_reel", "quantity": 1},
        {"code": "instagram_story", "quantity": 1},
    ]
    assert not snapshot(client, chat)["deal"]["quote"]
    assert decide(client, revised, actor="lucia", owner="lucia").status_code == 202
    run(worker)
    sent = snapshot(client, chat)
    assert sent["deal"]["quote"]["offer_terms"] == terms
    assert sent["deal"]["quote"]["total"] == "1000.00"
    assert sent["agreement"] is None
    assert confirm(client, chat).status_code == 202
    # Lucía approved the revised package at USD 1,000, so confirming it closes.
    agreement = snapshot(client, chat)["agreement"]
    assert agreement["terms"] == terms
    assert agreement["amount"] == "1000.00"


def test_restart_reconciles_checkpoint_and_publishes_the_exact_approved_offer_once(approval_chat):
    from psycopg import connect

    client, source, worker, url = approval_chat
    chat = create_case(client, source)
    crashed = worker(failpoint="after_interrupt")
    assert crashed.returncode == 78, crashed.stderr.decode()
    with connect(url) as connection:
        connection.execute("UPDATE challenge_job SET lease_until=now() - interval '1 second'")
    run(worker)
    assert (
        client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "brand"}).status_code == 404
    )
    approval = current_approval(client)
    assert approval["source"] == source
    assert approval["candidate"]["amount"] == "9000.00"
    assert approval["reasons"] == ["dedicated_video"]
    assert all("9,000" not in message["text"] for message in messages(client, chat))
    assert decide(client, approval, actor="brand").status_code == 404
    assert decide(client, approval | {"revision": approval["revision"] + 1}).status_code == 409
    assert decide(client, approval, actor="lucia", owner="lucia").status_code == 404
    key = str(uuid4())
    decision = decide(client, approval, key=key)
    assert decision.status_code == 202
    assert decide(client, approval, key=key).json() == decision.json()
    assert decide(client, approval, action="reject", key=key).status_code == 409
    interrupted = worker(failpoint="after_resume")
    assert interrupted.returncode == 78, interrupted.stderr.decode()
    assert all("9,000" not in message["text"] for message in messages(client, chat))
    with connect(url) as connection:
        connection.execute("UPDATE challenge_job SET lease_until=now() - interval '1 second'")
    run(worker)
    run(worker)
    published = [message["text"] for message in messages(client, chat) if "USD 9,000" in message["text"]]
    assert len(published) == 1
    assert "no exclusivity" in published[0].lower()
    assert client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}).json() == []


@pytest.mark.parametrize("change", ["new_message", "policy", "expiry"])
def test_stale_or_expired_decision_cannot_publish(approval_chat, change):
    from psycopg import connect

    client, source, worker, url = approval_chat
    chat = create_case(client, source)
    run(worker)
    approval = current_approval(client)
    if change == "new_message":
        approved = decide(client, approval)
        assert approved.status_code == 202
        updated = client.post(
            f"/conversations/{chat}/messages",
            json={"message": "Please pause the offer."},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert updated.status_code == 202
    else:
        query = {
            "policy": "UPDATE challenge_creator SET profile=jsonb_set(profile, '{maximum_net_days}', '29') WHERE id='tomas'",
            "expiry": "UPDATE challenge_approval SET expires_at=now() - interval '1 minute'",
        }[change]
        with connect(url) as connection:
            connection.execute(query)
        assert decide(client, approval).status_code == 409
        if change == "expiry":
            assert (
                client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}).json()
                == []
            )
            snapshot = client.get(f"/conversations/{chat}").json()
            assert snapshot["approval_expired"] is True
            assert snapshot["waiting_for_creator"] is False
            assert snapshot["firm_offer_available"] is False
            fresh = client.post(
                f"/conversations/{chat}/messages",
                json={"message": "Please review the offer again."},
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert fresh.status_code == 202
    run(worker, {"language": "en", "missing": ["date"]})
    assert all("9,000" not in message["text"] for message in messages(client, chat))


def test_guidance_creates_a_new_exact_request_and_reject_does_not_publish(approval_chat):
    client, source, worker, _ = approval_chat
    chat = create_case(client, source)
    run(worker)
    approval = current_approval(client)
    assert (
        decide(client, approval, "instruct", instruction="Maybe something a bit lower").status_code
        == 202
    )
    run(worker)
    clarified = current_approval(client)
    assert clarified["id"] != approval["id"]
    assert clarified["guidance_prompt"]
    assert decide(client, clarified, "instruct", instruction="Offer USD 8500").status_code == 202
    run(worker)
    revised = current_approval(client)
    assert revised["id"] != clarified["id"]
    assert revised["candidate"]["amount"] == "8500.00"
    assert decide(client, clarified).status_code == 409
    assert decide(client, revised, "reject").status_code == 202
    run(worker)
    assert all(
        "8,500" not in message["text"] and "9,000" not in message["text"]
        for message in messages(client, chat)
    )
    assert client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}).json() == []


@pytest.mark.parametrize("suffix", [" Our sponsor is a casino.", " These are gaming headphones."])
def test_ambiguous_or_restricted_category_cannot_enter_approval(approval_chat, suffix):
    client, source, worker, _ = approval_chat
    chat = create_case(client, source + suffix)
    run(worker)
    assert client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}).json() == []
    assert all("9,000" not in message["text"] for message in messages(client, chat))


def test_simultaneous_brand_update_and_creator_decision_cannot_publish_old_terms(approval_chat):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, source, worker, _ = approval_chat
    chat = create_case(client, source)
    run(worker)
    approval = current_approval(client)
    gate = Barrier(2)

    def approve():
        gate.wait(timeout=5)
        return decide(client, approval).status_code

    def update():
        gate.wait(timeout=5)
        return client.post(
            f"/conversations/{chat}/messages",
            json={"message": "We have changed the terms. Please hold."},
            headers={"Idempotency-Key": str(uuid4())},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.submit(approve), pool.submit(update)
        assert results[0].result() in {202, 409}
        assert results[1].result() == 202

    run(worker, {"language": "en", "missing": ["deliverables"]})
    assert all("9,000" not in item["text"] for item in messages(client, chat))


@pytest.mark.parametrize(
    ("instruction", "amount"),
    [(None, "9000.00"), ("Offer USD 8500", "8500.00"), ("Offer USD 7000", "7000.00")],
)
@pytest.mark.parametrize(
    "reading",
    [
        None,
        {"language": "en", "intent": "business", "act": "accept", "accept_target": "current_offer"},
        {"language": "en", "intent": "business", "act": "accept", "accept_target": "unclear"},
    ],
    ids=["grammar", "model_current", "model_unclear"],
)
def test_bare_deal_in_chat_closes_the_offer_the_creator_approved(
    approval_chat, instruction, amount, reading
):
    from test_challenge_close import snapshot

    client, source, worker, _ = approval_chat
    chat = create_case(client, source)
    run(worker)
    approval = current_approval(client)
    if instruction:
        assert decide(client, approval, "instruct", instruction=instruction).status_code == 202
        run(worker)
        approval = current_approval(client)
        assert approval["candidate"]["amount"] == amount
    assert decide(client, approval).status_code == 202
    run(worker)
    published = snapshot(client, chat)
    assert published["confirmable"], published["messages"][-1]["text"]
    assert published["deal"]["quote"]["total"] == amount
    sent = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Deal"},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert sent.status_code == 202
    run(worker, {"language": "en", "missing": []}, reading=reading)
    state = snapshot(client, chat)
    assert state["agreement"] is not None, state["messages"][-1]["text"]
    assert state["agreement"]["amount"] == amount
    assert state["agreement"]["terms"] == published["deal"]["quote"]["offer_terms"]
    assert "more time" not in state["messages"][-1]["text"]


@pytest.mark.parametrize("assent", ["Deal", "Deal.", "Acepto", "Sounds good"])
def test_bare_assent_closes_a_final_offer_under_the_floor_the_creator_approved(approval_chat, assent):
    # Live retest R1: after the creator approved USD 800 under her floor, "Deal" got a holding
    # reply because the reply guard did not count her approval.
    from datetime import UTC, datetime, timedelta

    from test_challenge_close import INTERPRET, open_offer, snapshot
    from test_challenge_close import headers as brand_headers

    client, _, worker, _ = approval_chat
    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    chat = open_offer(
        client,
        worker,
        source=f"Fitness apparel brand. One Instagram Reel in Spanish on {day}, "
        "organic only, no exclusivity, net 30. Our final budget is USD 800.",
    )
    client.post(
        f"/conversations/{chat}/messages",
        json={"message": "USD 800 is our final budget."},
        headers=brand_headers(str(uuid4())),
    )
    run(worker, INTERPRET)
    [pending] = client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"}).json()
    assert decide(client, pending, actor="lucia", owner="lucia").status_code == 202
    run(worker)
    published = snapshot(client, chat)
    assert published["confirmable"], published["messages"][-1]["text"]
    assert published["deal"]["quote"]["total"] == "800.00"
    sent = client.post(
        f"/conversations/{chat}/messages", json={"message": assent}, headers=brand_headers(str(uuid4()))
    )
    assert sent.status_code == 202
    run(worker, INTERPRET)
    state = snapshot(client, chat)
    assert state["agreement"] is not None, state["messages"][-1]["text"]
    assert state["agreement"]["amount"] == "800.00"
    assert "more time" not in state["messages"][-1]["text"]


def rejected_final_offer(client, worker, terms="organic only, no exclusivity, net 30. "):
    """Lucía rejects a final USD 800 offer under her floor: the proposal, not the brand."""
    from datetime import UTC, datetime, timedelta

    from test_challenge_close import INTERPRET, open_offer
    from test_challenge_close import headers as brand_headers

    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    chat = open_offer(
        client,
        worker,
        source=f"Fitness apparel brand. One Instagram Reel in Spanish on {day}, "
        f"{terms}Our final budget is USD 800.",
    )
    client.post(
        f"/conversations/{chat}/messages",
        json={"message": "USD 800 is our final budget."},
        headers=brand_headers(str(uuid4())),
    )
    run(worker, INTERPRET)
    [pending] = client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"}).json()
    assert decide(client, pending, "reject", actor="lucia", owner="lucia").status_code == 202
    run(worker)
    return chat


def brand_says(client, worker, chat, text):
    from test_challenge_close import INTERPRET, snapshot
    from test_challenge_close import headers as brand_headers

    sent = client.post(
        f"/conversations/{chat}/messages", json={"message": text}, headers=brand_headers(str(uuid4()))
    )
    assert sent.status_code == 202, sent.text
    run(worker, INTERPRET)
    return snapshot(client, chat)


def test_rejecting_a_proposal_keeps_the_conversation_open_for_revised_terms(approval_chat):
    from test_challenge_close import snapshot

    client, _, worker, _ = approval_chat
    chat = rejected_final_offer(client, worker)
    rejected = snapshot(client, chat)
    told = rejected["messages"][-1]["text"]
    assert "800" in told
    assert "future campaigns" not in told
    assert not rejected["confirmable"]
    assert rejected["agreement"] is None
    revised = brand_says(client, worker, chat, "Understood. We can do USD 1,000 for the Reel.")
    reply = revised["messages"][-1]["text"]
    assert "more time" not in reply
    assert revised["deal"]["status"] in {"quoted", "awaiting_review"}
    assert revised["deal"]["status"] != "declined"


@pytest.mark.parametrize("assent", ["Deal", "OK, deal at 800 then"])
def test_a_rejected_proposal_cannot_be_accepted(approval_chat, assent):
    client, _, worker, _ = approval_chat
    chat = rejected_final_offer(client, worker)
    state = brand_says(client, worker, chat, assent)
    assert state["agreement"] is None
    assert not state["confirmable"]
    assert client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"}).json() == []
    quote = (state["deal"] or {}).get("quote") or {}
    assert quote.get("total") != "800.00"
    reply = state["messages"][-1]["text"]
    assert "more time" not in reply and reply.strip()


@pytest.mark.parametrize("assent", ["Deal", "OK deal at 800 then"])
def test_a_rejected_proposal_with_default_terms_cannot_be_accepted(approval_chat, assent):
    # The brand never named payment, usage or exclusivity: the proposal was quoted with the
    # creator's defaults, and the same package at the same figure is still the rejected one.
    client, _, worker, _ = approval_chat
    chat = rejected_final_offer(client, worker, terms="")
    state = brand_says(client, worker, chat, assent)
    assert state["agreement"] is None
    assert "passed on" in state["messages"][-1]["text"]
    assert client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"}).json() == []


def test_a_rejected_guided_price_stays_private_and_is_not_referred_again(approval_chat):
    client, source, worker, _ = approval_chat
    chat = create_case(client, source)
    run(worker)
    approval = current_approval(client)
    assert decide(client, approval, "instruct", instruction="Offer USD 8500").status_code == 202
    run(worker)
    assert decide(client, current_approval(client), "reject").status_code == 202
    run(worker)
    told = client.get(f"/conversations/{chat}").json()
    assert "rejected_offer" not in told["deal"]
    assert "8,500" not in told["messages"][-1]["text"]
    assert "dedicated YouTube video" in told["messages"][-1]["text"]

    def brand(text):
        sent = client.post(
            f"/conversations/{chat}/messages",
            json={"message": text},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert sent.status_code == 202, sent.text
        run(worker, {"language": "en", "missing": []})
        return client.get(f"/conversations/{chat}").json()

    again = brand("Deal at USD 8,000 then?")
    assert again["agreement"] is None and not again["confirmable"]
    assert client.get("/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}).json() == []
    assert all("8,500" not in message["text"] for message in again["messages"])
    raised = brand("We can stretch to USD 9,000 for the dedicated video.")
    assert raised["agreement"] is None
    assert raised["deal"]["status"] in {"awaiting_review", "quoted"}
    assert all("8,500" not in message["text"] for message in raised["messages"])


def test_a_rejection_in_spanish_keeps_the_door_open(approval_chat):
    from datetime import UTC, datetime, timedelta

    from test_challenge_close import headers as brand_headers
    from test_challenge_close import open_offer, snapshot

    client, _, worker, _ = approval_chat
    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    chat = open_offer(
        client,
        worker,
        source=f"Somos una marca de ropa deportiva. Un Reel de Instagram en español el {day}, "
        "uso orgánico, sin exclusividad, pago neto 30. Nuestro presupuesto final es USD 800.",
    )
    client.post(
        f"/conversations/{chat}/messages",
        json={"message": "USD 800 es nuestro presupuesto final."},
        headers=brand_headers(str(uuid4())),
    )
    run(worker, {"language": "es", "missing": []})
    [pending] = client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"}).json()
    assert decide(client, pending, "reject", actor="lucia", owner="lucia").status_code == 202
    run(worker)
    state = snapshot(client, chat)
    told = state["messages"][-1]["text"]
    assert "prefirió no avanzar" in told and "800" in told
    assert state["deal"]["status"] == "clarifying" and not state["confirmable"]


def escalated_final_offer(client, worker):
    """Lucía's queue holds a final USD 800 offer for one Reel."""
    from datetime import UTC, datetime, timedelta

    from test_challenge_close import INTERPRET, open_offer
    from test_challenge_close import headers as brand_headers

    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    chat = open_offer(
        client,
        worker,
        source=f"Fitness apparel brand. One Instagram Reel in Spanish on {day}, "
        "organic only, no exclusivity, net 30. Our final budget is USD 800.",
    )
    client.post(
        f"/conversations/{chat}/messages",
        json={"message": "USD 800 is our final budget."},
        headers=brand_headers(str(uuid4())),
    )
    run(worker, INTERPRET)
    return chat


def lucia_queue(client):
    return client.get("/creators/lucia/approvals", headers={"X-Dealroom-Actor": "lucia"}).json()


@pytest.mark.parametrize(
    ("instruction", "named"),
    [
        ("Offer USD 1500 or USD 1800", ["1,500", "1,800"]),
        ("1500 organic, 1800 with usage", ["1,500", "1,800"]),
        ("Ofrecé entre 1500 y 1800", ["1,500", "1,800"]),
        ("Offer USD 1,500 with 30 days of paid usage", ["1,500"]),
    ],
)
def test_ambiguous_guidance_asks_the_creator_one_focused_question(approval_chat, instruction, named):
    from test_challenge_close import snapshot

    client, _, worker, _ = approval_chat
    chat = escalated_final_offer(client, worker)
    [original] = lucia_queue(client)
    before = snapshot(client, chat)["messages"]
    assert (
        decide(
            client, original, "instruct", actor="lucia", owner="lucia", instruction=instruction
        ).status_code
        == 202
    )
    run(worker)
    [asked] = lucia_queue(client)
    assert asked["id"] != original["id"]
    prompt = asked["guidance_prompt"]
    assert all(amount in prompt for amount in named), prompt
    assert "?" in prompt
    # Nothing reached the brand: no guessed price, no publication.
    state = snapshot(client, chat)
    assert state["messages"] == before
    assert not state["deal"]["quote"]
    # The same instruction again asks again; it never stacks a second live request.
    assert (
        decide(
            client, asked, "instruct", actor="lucia", owner="lucia", instruction=instruction
        ).status_code
        == 202
    )
    run(worker)
    assert len(lucia_queue(client)) == 1


def test_a_clarified_price_publishes_once_and_closes_on_assent(approval_chat):
    from test_challenge_close import INTERPRET, snapshot
    from test_challenge_close import headers as brand_headers

    client, _, worker, _ = approval_chat
    chat = escalated_final_offer(client, worker)
    [original] = lucia_queue(client)
    decide(
        client,
        original,
        "instruct",
        actor="lucia",
        owner="lucia",
        instruction="Offer USD 1500 or USD 1800",
    )
    run(worker)
    [asked] = lucia_queue(client)
    decide(client, asked, "instruct", actor="lucia", owner="lucia", instruction="Offer USD 1,000")
    run(worker)
    # One exact price inside her rules is her decision: it is published without another round.
    assert lucia_queue(client) == []
    published = snapshot(client, chat)
    assert published["deal"]["quote"]["total"] == "1000.00"
    assert all("1,500" not in m["text"] and "1,800" not in m["text"] for m in published["messages"])
    client.post(
        f"/conversations/{chat}/messages", json={"message": "Deal"}, headers=brand_headers(str(uuid4()))
    )
    run(worker, INTERPRET)
    assert snapshot(client, chat)["agreement"]["amount"] == "1000.00"


def test_rejecting_during_clarification_retires_the_proposal_only(approval_chat):
    from test_challenge_close import snapshot

    client, _, worker, _ = approval_chat
    chat = escalated_final_offer(client, worker)
    [original] = lucia_queue(client)
    decide(client, original, "instruct", actor="lucia", owner="lucia", instruction="1500 or 1800?")
    run(worker)
    [asked] = lucia_queue(client)
    assert decide(client, asked, "reject", actor="lucia", owner="lucia").status_code == 202
    run(worker)
    state = snapshot(client, chat)
    assert lucia_queue(client) == []
    assert state["deal"]["status"] == "clarifying" and not state["confirmable"]
    told = state["messages"][-1]["text"]
    assert "800" in told and "1,500" not in told and "1,800" not in told
