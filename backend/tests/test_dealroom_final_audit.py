from test_challenge_qualification import BASE, decide

from app.challenge.grammar.categories import CategoryHint
from app.challenge.terms import acceptance_target, term_patch


def test_whitelist_reference_preserves_the_package_while_waiting_for_duration():
    opening = decide(BASE + " One set of three Instagram Stories. Budget USD 1650.")["sheet"]
    asked = decide("Could we whitelist the Reel only?", previous=opening)["sheet"]
    assert asked["terms"]["deliverables"] == opening["terms"]["deliverables"]
    quoted = decide("60 days.", previous=asked)["sheet"]["quote"]
    assert quoted["offer_terms"]["usage_deliverables"] == ["instagram_reel"]


def test_reply_language_does_not_edit_content_language():
    patch, unresolved = term_patch("The brand conversation can stay in English.")
    assert "content_language" not in patch
    assert not unresolved


def test_category_hint_requires_a_product():
    patch, _ = term_patch(
        "We are Fennel Observatory. One Instagram Reel.",
        CategoryHint(category="other", span="Fennel Observatory"),
    )
    assert "category" not in patch


def test_approximate_cash_does_not_set_a_brand_budget():
    patch, unresolved = term_patch("Our offer is around USD 1,100 or so.")
    assert "brand_amount" not in patch
    assert "brand_amount" in unresolved


def test_opening_brief_keeps_an_approximate_budget_as_its_anchor():
    patch, unresolved = term_patch("Our budget is around $1,000.", opening=True)
    assert patch["brand_amount"][0] == "1000.00"
    assert "brand_amount" not in unresolved
    patch, unresolved = term_patch("Our budget is around $1,000.")
    assert "brand_amount" not in patch
    assert "brand_amount" in unresolved


def test_explicit_argentine_confirmation_closes_current_amount():
    sheet = decide(BASE + " Budget USD 1200.")["sheet"]
    assert acceptance_target("Lo confirmamos en USD 1.200. Cerramos.", sheet) == "offer"


def test_question_about_organic_terms_keeps_the_original_offer_confirmable(approval_chat):
    from test_challenge_approval import run
    from test_challenge_close import INTERPRET, confirm, headers, open_offer, snapshot

    client, _, worker, _ = approval_chat
    chat = open_offer(client, worker)
    offer_id = snapshot(client, chat)["deal"]["offer_id"]
    response = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "¿La pauta está incluida o es solo uso orgánico?"},
        headers=headers(),
    )
    assert response.status_code == 202
    run(worker, INTERPRET)
    state = snapshot(client, chat)
    assert "orgánico" in state["messages"][-1]["text"]
    assert state["deal"]["offer_id"] == offer_id
    assert state["confirmable"]
    assert confirm(client, chat, offer_id).status_code == 202


def test_terms_request_preserves_guided_approval(approval_chat):
    from test_challenge_approval import create_case, current_approval, run
    from test_challenge_approval import decide as creator_decide
    from test_challenge_close import INTERPRET, headers

    client, source, worker, _ = approval_chat
    chat = create_case(client, source)
    run(worker, INTERPRET)
    original = current_approval(client)
    assert creator_decide(client, original, "instruct", instruction="Offer USD 9,500").status_code == 202
    run(worker)
    guided = current_approval(client)
    assert guided["candidate"]["amount"] == "9500.00"
    assert (
        client.post(
            f"/conversations/{chat}/messages",
            json={"message": "Would you resend the terms?"},
            headers=headers(),
        ).status_code
        == 202
    )
    assert current_approval(client) == guided


def test_unverified_product_hint_cannot_publish_a_confirmable_quote(approval_chat):
    from datetime import UTC, datetime, timedelta

    from test_challenge_approval import run
    from test_challenge_close import headers, snapshot

    client, _, worker, _ = approval_chat
    day = (datetime.now(UTC).date() + timedelta(days=60)).isoformat()
    start = client.post(
        "/conversations",
        json={
            "creator_id": "lucia",
            "brand_name": "Unknown product",
            "message": f"One Instagram Reel in English on {day}. Budget USD 1200.",
        },
        headers=headers(),
    )
    assert start.status_code == 202
    run(worker, {"language": "en", "category_hint": {"category": "other", "span": "One Instagram Reel"}})
    state = snapshot(client, start.json()["conversation_id"])
    assert not state["confirmable"]
    assert state["deal"]["terms"]["category"] is None
