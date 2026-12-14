import pytest
from test_challenge_qualification import BASE, decide


@pytest.mark.parametrize(
    ("message", "acknowledgment"),
    [
        ("One Reel in Spanish.", "Yes, that’s what the offer covers"),
        ("Keep the Reel and net 30.", "Yes, that’s what the offer covers"),
        ("Only organic use.", "Yes, that’s what the offer covers"),
        ("December 18, 2026, in Spanish.", "Yes, that’s what the offer covers"),
        ("Organic use only, no exclusivity and net 30.", "Yes, that’s what the offer covers"),
        ("El contenido en español.", "Sí, eso es lo que cubre la oferta"),
        ("Un Reel en español el 18 de diciembre de 2026.", "Sí, eso es lo que cubre la oferta"),
        ("Queremos pago a 30 días.", "Sí, eso es lo que cubre la oferta"),
        ("Confirmamos que es sin exclusividad.", "Sí, eso es lo que cubre la oferta"),
        ("Queremos solo uso orgánico.", "Sí, eso es lo que cubre la oferta"),
        ("Spanish and net 30.", "Yes, that’s what the offer covers"),
        ("We want one Instagram Reel.", "Yes, that’s what the offer covers"),
        ("Net 30, as discussed.", "Yes, that’s what the offer covers"),
        ("We need it in Spanish.", "Yes, that’s what the offer covers"),
        ("The Instagram Reel, with no exclusivity.", "Yes, that’s what the offer covers"),
        ("Un Reel de Instagram con pago a 30 días.", "Sí, eso es lo que cubre la oferta"),
        ("Solo uso orgánico y sin exclusividad.", "Sí, eso es lo que cubre la oferta"),
        ("Lo necesitamos en español y sin pauta.", "Sí, eso es lo que cubre la oferta"),
        ("Necesitamos un Reel, sin exclusividad.", "Sí, eso es lo que cubre la oferta"),
        ("El 18 de diciembre de 2026, en español.", "Sí, eso es lo que cubre la oferta"),
    ],
)
def test_readable_restatement_acknowledges_the_terms(message, acknowledgment):
    opening = decide(BASE + " Budget USD 1,400.")["sheet"]
    turn = decide(message, previous=opening)
    assert turn["sheet"]["quote"]["total"] == opening["quote"]["total"]
    assert not turn["reading"]["unread_terms"]
    assert acknowledgment in turn["reply"]
    # Spanish replies write amounts the Spanish way (audit plan 3.7).
    assert ("USD 1.200" if acknowledgment.startswith("Sí") else "USD 1,200") in turn["reply"]


def test_restatement_is_compared_to_the_published_default():
    opening = decide(BASE.replace("net 30.", "") + " Budget USD 1,400.")["sheet"]
    assert opening["terms"]["payment_days"] is None
    assert opening["quote"]["offer_terms"]["payment_days"] == 30
    turn = decide("We need net 30.", previous=opening)
    assert not turn["reading"]["unread_terms"]
    assert "Yes, that’s what the offer covers" in turn["reply"]


def test_same_scope_does_not_mask_unreadable_paid_usage():
    opening = decide(BASE + " Budget USD 1,400.")["sheet"]
    turn = decide("One Reel with paid usage.", previous=opening)
    assert turn["reading"]["unread_terms"]
    assert turn["sheet"]["status"] == "clarifying"
    assert "paid usage duration" in turn["reply"]


def test_assent_with_a_changed_term_does_not_close_under_the_model_reading():
    from test_challenge_pricing import PROFILES
    from test_challenge_qualification import NOW

    from app.challenge.negotiation import negotiate
    from app.challenge.reader import ModelReading

    opening = decide(BASE + " Budget USD 1,400.")["sheet"]
    turn = negotiate(
        "One Reel in English. Deal.",
        16,
        PROFILES["lucia"],
        NOW,
        previous=opening,
        model_reading=ModelReading(act="accept", accept_target="current_offer"),
    )
    assert not turn.get("accept")
    assert turn["sheet"]["quote"]["offer_terms"]["content_language"] == "en"


def test_readable_scope_does_not_acknowledge_unparsed_usage_rights():
    opening = decide(BASE + " Budget USD 1,400.")["sheet"]
    turn = decide("One Reel and add usage rights.", previous=opening)
    assert turn["reading"]["unread_terms"]
    assert "exactly what should change" in turn["reply"]


def test_reordered_deliverables_are_the_same_scope():
    from app.challenge.negotiation import TurnReading, diff_against_offer

    reel = {"code": "instagram_reel", "quantity": 1}
    stories = {"code": "stories_set_of_three", "quantity": 1}
    reading = TurnReading(
        patch={
            "deliverables": ([stories, reel], "Stories and Reel"),
            "paid_usage_days": (0, "organic only"),
        },
        unresolved=set(),
        package_question=None,
        zero_budget=False,
    )
    diff = diff_against_offer(
        reading, {"deliverables": [reel, stories], "paid_usage_days": None}, "Stories and Reel"
    )
    assert set(diff.same) == {"deliverables", "paid_usage_days"}
    assert not diff.new
    assert not diff.unreadable


def test_brand_restatement_is_acknowledged_by_the_worker(approval_chat):
    from test_challenge_approval import run
    from test_challenge_close import headers, open_offer, snapshot

    client, _, worker, _ = approval_chat
    chat = open_offer(client, worker)
    response = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "One Reel in Spanish. Only organic use, net 30."},
        headers=headers(),
    )
    assert response.status_code == 202
    assert snapshot(client, chat)["pending_action_id"] == response.json()["action_id"]
    run(worker)
    state = snapshot(client, chat)
    assert state["agreement"] is None
    assert state["deal"]["quote"]["total"] == "1200.00"
    assert "Yes, that’s what the offer covers" in state["messages"][-1]["text"]


@pytest.mark.parametrize(
    "message",
    ["The organic one. Deal.", "La versión orgánica. Cerramos.", "Net 30. Deal."],
)
def test_an_explicit_assent_can_restate_the_published_license_or_payment(approval_chat, message):
    from test_challenge_approval import run
    from test_challenge_close import headers, open_offer, snapshot

    client, _, worker, _ = approval_chat
    chat = open_offer(client, worker)
    offer = snapshot(client, chat)["deal"]["quote"]
    response = client.post(
        f"/conversations/{chat}/messages", json={"message": message}, headers=headers()
    )
    assert response.status_code == 202
    run(worker)
    agreement = snapshot(client, chat)["agreement"]
    assert agreement["amount"] == offer["total"]
    assert agreement["terms"] == offer["offer_terms"]


@pytest.mark.parametrize(
    "message",
    [
        # A plain yes with a paperwork request closes (live-retest step 7); one held on an approval
        # does not.
        "Deal. Send the invoice once legal approves it.",
        "I accept that after legal signs off.",
        "We accept your earlier offer.",
        "We are considering it.",
        "Yes!",
        "The organic one is too limited. Deal.",
    ],
)
def test_model_cannot_promote_an_ambiguous_message_to_acceptance(message):
    from test_challenge_pricing import PROFILES
    from test_challenge_qualification import NOW

    from app.challenge.negotiation import negotiate
    from app.challenge.reader import ModelReading

    opening = decide(BASE + " Budget USD 1,400.")["sheet"]
    turn = negotiate(
        message,
        16,
        PROFILES["lucia"],
        NOW,
        previous=opening,
        model_reading=ModelReading(act="accept", accept_target="current_offer"),
    )
    assert not turn.get("accept")


def test_delayed_workflow_acceptance_cannot_close_a_replacement_quote(approval_chat):
    import asyncio
    from uuid import UUID, uuid4

    from test_challenge_approval import run
    from test_challenge_close import headers, open_offer, snapshot

    from app.challenge.store import ChatStore

    client, _, worker, url = approval_chat
    chat = open_offer(client, worker)
    original = snapshot(client, chat)["deal"]
    response = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Make it 2 Instagram Reels, please."},
        headers=headers(),
    )
    assert response.status_code == 202
    run(worker)
    replacement = snapshot(client, chat)["deal"]
    assert replacement["offer_id"] != original["offer_id"]
    assert replacement["quote"]["total"] == "2400.00"
    asyncio.run(
        ChatStore(url).publish_negotiation(
            {
                "id": UUID(original["offer_id"]),
                "conversation_id": UUID(chat),
                "creator_id": "lucia",
                "lease_token": uuid4(),
            },
            {"sheet": original, "reply": "Fallback", "accept": True},
            None,
        )
    )
    state = snapshot(client, chat)
    assert state["agreement"] is None
    assert state["deal"]["offer_id"] == replacement["offer_id"]


@pytest.mark.parametrize("use_model_reader", [True, False])
def test_worker_restart_recovers_acceptance_before_agreement_commit(approval_chat, use_model_reader):
    from psycopg import connect
    from test_challenge_approval import run
    from test_challenge_close import INTERPRET, headers, open_offer, snapshot

    client, _, worker, url = approval_chat
    chat = open_offer(client, worker)
    original = snapshot(client, chat)["deal"]
    reading = {"act": "accept", "accept_target": "current_offer"} if use_model_reader else None
    sent = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Ok, I accept that"},
        headers=headers(),
    )
    assert sent.status_code == 202
    action_id = sent.json()["action_id"]
    interrupted = worker(INTERPRET, reading=reading, failpoint="before_commit_agreement")
    assert interrupted.returncode == 78, interrupted.stderr.decode()

    state = snapshot(client, chat)
    assert state["agreement"] is None
    assert state["pending_action_id"] == action_id
    assert state["deal"]["offer_id"] == original["offer_id"]
    with connect(url) as connection:
        assert connection.execute("SELECT count(*) FROM challenge_close_proof").fetchone() == (0,)
        connection.execute(
            "UPDATE challenge_job SET lease_until=now() - interval '1 second' WHERE id=%s",
            (action_id,),
        )
    run(worker, INTERPRET)
    run(worker, INTERPRET)
    recovered = snapshot(client, chat)
    assert recovered["agreement"]["amount"] == original["quote"]["total"]
    assert recovered["agreement"]["terms"] == original["quote"]["offer_terms"]
    with connect(url) as connection:
        assert connection.execute("SELECT count(*) FROM challenge_close_proof").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM challenge_agreement").fetchone() == (1,)


def test_acceptance_conflict_writes_one_fallback_and_no_close_proof(approval_chat):
    from psycopg import connect
    from test_challenge_approval import run
    from test_challenge_close import INTERPRET, headers, open_offer, snapshot

    client, _, worker, url = approval_chat
    chat = open_offer(client, worker)
    sent = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Ok, I accept that"},
        headers=headers(),
    )
    assert sent.status_code == 202
    interrupted = worker(
        INTERPRET,
        reading={"act": "accept", "accept_target": "current_offer"},
        failpoint="conflict_at_commit_agreement",
    )
    assert interrupted.returncode == 0, interrupted.stderr.decode()
    run(worker, INTERPRET)

    state = snapshot(client, chat)
    assert state["agreement"] is None
    assert state["pending_action_id"] is None
    assert state["confirmable"]
    assert "Confirm terms" in state["messages"][-1]["text"]
    with connect(url) as connection:
        assert connection.execute("SELECT count(*) FROM challenge_close_proof").fetchone() == (0,)
        assert connection.execute(
            "SELECT count(*) FROM challenge_event WHERE action_id=%s AND type='reply.done'",
            (sent.json()["action_id"],),
        ).fetchone() == (1,)


def test_information_turn_runs_in_the_worker_and_preserves_the_offer(approval_chat):
    from test_challenge_approval import run
    from test_challenge_close import headers, open_offer, snapshot

    client, _, worker, _ = approval_chat
    chat = open_offer(client, worker)
    before = snapshot(client, chat)
    response = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Are the 3 Stories included in this offer?"},
        headers=headers(),
    )
    assert response.status_code == 202
    queued = snapshot(client, chat)
    assert queued["pending_action_id"] == response.json()["action_id"]
    assert queued["messages"][-1]["role"] == "brand"
    run(worker)
    after = snapshot(client, chat)
    assert after["deal"]["offer_id"] == before["deal"]["offer_id"]
    assert after["confirmable"]
    assert "as an add-on" in after["messages"][-1]["text"]


@pytest.mark.parametrize(
    ("language", "earlier", "answer"),
    [
        ("en", "I accept your earlier offer.", "Deal."),
        ("en", "We accept your earlier offer.", "Yes."),
        ("es", "Aceptamos la oferta anterior.", "Trato hecho."),
        ("es", "Aceptamos la propuesta original.", "Sí."),
    ],
)
def test_the_workflow_honors_its_own_acceptance_invitation(approval_chat, language, earlier, answer):
    from test_challenge_approval import run
    from test_challenge_close import INTERPRET, headers, open_offer, snapshot

    client, _, worker, _ = approval_chat
    chat = open_offer(client, worker)
    for message in (earlier, answer):
        sent = client.post(
            f"/conversations/{chat}/messages", json={"message": message}, headers=headers()
        )
        assert sent.status_code == 202
        run(worker, INTERPRET | {"language": language})
        state = snapshot(client, chat)
        if message == earlier:
            assert state["agreement"] is None
            invite = 'reply "deal"' if language == "en" else 'respondan "trato hecho"'
            assert invite in state["messages"][-1]["text"]
    assert state["agreement"]["amount"] == "1200.00"


@pytest.mark.parametrize(("language", "word"), [("en", "Confirm"), ("es", "Confirmen")])
def test_tomas_closing_invitation_agrees_with_the_accepted_word(language, word):
    from test_challenge_pricing import PROFILES
    from test_challenge_qualification import NOW

    from app.challenge.negotiation import negotiate
    from app.challenge.voice import Voice

    opening = decide(
        "We make budgeting software. One YouTube Short in Spanish on 2027-01-20, "
        "organic only, no exclusivity, net 30.",
        profile="tomas",
    )["sheet"]
    voice = Voice(PROFILES["tomas"] | {"id": "tomas"}, language)
    turn = negotiate(word, 16, PROFILES["tomas"], NOW, previous=opening, last_reply=voice.closing())
    assert turn["accept"]
