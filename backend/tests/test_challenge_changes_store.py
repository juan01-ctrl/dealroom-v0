"""Changing conditions end to end through the store (Qwen run on PR 52, Dec 9)."""

from uuid import uuid4

from test_challenge_approval import run
from test_challenge_close import INTERPRET, headers, open_offer, snapshot


def test_your_price_closes_a_special_price_published_after_changes(approval_chat):
    client, _, worker, _ = approval_chat
    chat = open_offer(
        client,
        worker,
        creator="tomas",
        source=(
            "We sell headphones. One YouTube Short in Spanish, live 2027-02-10, organic, "
            "no exclusivity, net 30. Budget USD 800."
        ),
    )
    for message in [
        "Change of plans: one YouTube integration instead.",
        "Too expensive. Back to the Short, but with 90 days of ads. We can pay 600.",
        "Deal at 600.",
    ]:
        client.post(
            f"/conversations/{chat}/messages", json={"message": message}, headers=headers(str(uuid4()))
        )
        run(worker, INTERPRET)
        assert snapshot(client, chat)["agreement"] is None
    offer = snapshot(client, chat)["deal"]["quote"]["total"]
    client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Ok, your price then. Deal."},
        headers=headers(str(uuid4())),
    )
    run(worker, INTERPRET)
    state = snapshot(client, chat)
    assert state["agreement"]["amount"] == offer
    assert state["agreement"]["terms"]["paid_usage_days"] == 90
