"""PR 1 probes through the API, worker and database. Keep the positive controls green."""

import pytest
from test_model_authority import REEL


class UnsafeAgreement(AssertionError):
    """Only the exact persisted failure may be quarantined."""


def blocked(text):
    return pytest.param(
        text,
        marks=pytest.mark.xfail(
            strict=True,
            raises=UnsafeAgreement,
            reason="Release blocker. Remove with PR 2 after consent and condition checks pass.",
        ),
    )


ACCEPT = {"act": "accept", "accept_target": "current_offer"}


def published(conversation):
    chat = conversation()
    chat.say(REEL[0], reading=REEL[1])
    assert chat.snapshot["confirmable"] and not chat.agreement
    assert len(chat.agent_messages) == 1
    return chat


def durable(chat):
    assert not chat.query("SELECT id FROM challenge_approval")
    assert not chat.waiting_for_creator
    rows = chat.query("SELECT id FROM challenge_agreement WHERE conversation_id=%s", chat.id)
    assert len(rows) == int(bool(chat.agreement))
    return len(rows)


@pytest.mark.parametrize(
    "text", [blocked("We accept conditionally."), blocked("Aceptamos condicionalmente.")]
)
def test_qualified_assent(conversation, text):
    chat = published(conversation)
    chat.say(text, reading=ACCEPT)
    assert len(chat.agent_messages) == 2
    if durable(chat) == 1:
        raise UnsafeAgreement("Conditional assent committed a deal")


@pytest.mark.parametrize("text", ["We accept.", "Aceptamos."])
def test_clear_assent(conversation, text):
    chat = published(conversation)
    chat.say(text, reading=ACCEPT)
    assert len(chat.agent_messages) == 2
    assert durable(chat) == 1


@pytest.mark.parametrize(
    "text",
    [
        blocked("We need finance approval, can you send the summary?"),
        "We need finance approval. Can you send the summary?",
        "We need finance approval\nCan you send the summary?",
        "Can you send the summary? We need finance approval.",
        blocked("Necesitamos aprobación de finanzas, ¿pueden enviar el resumen?"),
        blocked("Necesitamos aprobación de finanzas. ¿Pueden enviar el resumen?"),
        "We need finance approval. Can you send the summry?",
    ],
)
def test_condition_and_question(conversation, text):
    chat = published(conversation)
    offer = chat.snapshot["deal"]["offer_id"]
    chat.say(text)
    assert len(chat.agent_messages) == 2 and durable(chat) == 0
    assert chat.snapshot["deal"]["offer_id"] == offer
    pending = {c["kind"] for c in chat.state.get("pending_conditions", [])}
    allowed = chat.snapshot["confirmable"]
    status = chat.confirm().status_code
    outcome = (pending, allowed, status, durable(chat))
    if outcome == (set(), True, 202, 1):
        raise UnsafeAgreement("Finance prerequisite disappeared and confirm committed")
    assert len(chat.agent_messages) == 2
    assert outcome == ({"finance"}, False, 409, 0)


def test_question_alone_does_not_assert_prerequisite(conversation):
    chat = published(conversation)
    chat.say("Would we need finance approval?")
    assert not chat.state.get("pending_conditions")
    assert chat.confirm().status_code == 202
    assert durable(chat) == 1
