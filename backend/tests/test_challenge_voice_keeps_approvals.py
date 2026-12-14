"""A voice-only settings save keeps pending approvals; a rules change still stales them."""

from test_challenge_approval import create_case, current_approval, decide, run
from test_challenge_close import snapshot


def owner():
    return {"X-Dealroom-Actor": "tomas", "Idempotency-Key": "unused"}


def save(client, edit):
    path = "/creators/tomas/settings"
    current = client.get(path, headers=owner()).json()
    response = client.put(
        path,
        json={"version": current["version"], "settings": edit(current["settings"])},
        headers=owner(),
    )
    assert response.status_code == 200, response.text
    return current["settings"]


def test_a_voice_only_save_keeps_the_pending_approval_decidable(approval_chat):
    client, source, worker, _ = approval_chat
    chat = create_case(client, source)
    run(worker)
    pending = current_approval(client)

    save(
        client,
        lambda settings: settings | {"voice": settings["voice"] | {"tone": "direct", "emoji": False}},
    )

    assert current_approval(client)["id"] == pending["id"]
    state = snapshot(client, chat)
    assert state["waiting_for_creator"]
    assert not state["deal"].get("policy_stale")
    assert decide(client, pending).status_code == 202
    run(worker)
    assert snapshot(client, chat)["deal"]["status"] == "quoted"


def test_a_rules_change_still_stales_the_pending_approval(approval_chat):
    client, source, worker, _ = approval_chat
    create_case(client, source)
    run(worker)
    pending = current_approval(client)

    save(client, lambda settings: settings | {"maximum_net_days": 28})

    assert client.get("/creators/tomas/approvals", headers=owner()).json() == []
    assert decide(client, pending).status_code == 409


def test_reduced_paid_usage_displays_the_special_and_standard_package_prices():
    from test_challenge_pricing import PROFILES
    from test_challenge_qualification import NOW

    from app.challenge.negotiation import negotiate

    brief = (
        "Somos una marca de auriculares. Queremos un video dedicado en YouTube, en español, "
        "el 18 de enero de 2027, con 90 días de pauta mundial, sin exclusividad, "
        "pago a 30 días. Nuestro presupuesto es USD 7000."
    )
    policy = PROFILES["tomas"] | {"needs_approval": []}
    initial = negotiate(brief, 1, policy, NOW)
    shorter = negotiate("60 días de pauta mundial.", 2, policy, NOW, previous=initial["sheet"])
    # A smaller package earns no concession by itself (audit plan §5.2): the rate card.
    assert shorter["sheet"]["quote"]["total"] == "12600.00"
    outcome = negotiate("Podemos llegar a USD 11.000.", 3, policy, NOW, previous=shorter["sheet"])
    assert outcome["sheet"]["quote"]["total"] == "11975.00"
    assert "Precio especial" in outcome["reply"]
    assert "USD 11.975 (tarifa estándar USD 12.600)" in outcome["reply"]


def test_draft_keeps_concession_label_and_amount_order():
    import asyncio

    from app.challenge.drafting import draft_reply, draft_request

    async def drafter(_):
        return "brief"

    template = "Special price for an Instagram Reel: USD 1,150 (standard rate USD 1,200)."
    request = draft_request(
        template, policy={"id": "lucia"}, language="en", creator_name="Lucía", brand_message=""
    )
    result = asyncio.run(draft_reply(drafter, request, 10))
    assert result.reply == f"Thanks for the details. {template}"


def test_rewording_the_after_license_answer_keeps_the_pending_approval(approval_chat):
    client, source, worker, _ = approval_chat
    create_case(client, source)
    run(worker)
    pending = current_approval(client)

    save(
        client,
        lambda settings: settings | {"content_after_license": "The video stays on Tomás's channel."},
    )

    assert current_approval(client)["id"] == pending["id"]


def test_paid_usage_on_the_approved_dedicated_video_closes_without_a_new_approval(approval_chat):
    from test_challenge_approval import messages
    from test_challenge_close import confirm, headers

    client, source, worker, _ = approval_chat
    chat = create_case(client, source)
    run(worker)
    assert decide(client, current_approval(client)).status_code == 202
    run(worker)
    assert snapshot(client, chat)["deal"]["status"] == "quoted"

    response = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Could we add 30 days of paid usage?"},
        headers=headers(),
    )
    assert response.status_code == 202
    run(worker)
    state = snapshot(client, chat)
    assert not state["waiting_for_creator"]
    assert state["deal"]["quote"]["paid_usage"] != "0.00"
    assert "paid usage" in messages(client, chat)[-1]["text"]
    assert confirm(client, chat).status_code == 202
    run(worker)
    assert snapshot(client, chat)["agreement"]["terms"]["paid_usage_days"] == 30
