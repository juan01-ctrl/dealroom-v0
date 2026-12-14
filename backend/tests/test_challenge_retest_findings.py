"""Findings from the retest after PR 18: Argentine money formats and packages with no count."""

import pytest
from test_challenge_memory import conversation

from app.challenge.terms import term_patch


@pytest.mark.parametrize(
    ("message", "amount"),
    [
        ("Presupuesto USD 1.200.", "1200.00"),
        ("¿Podrían hacerlo por USD 1.400?", "1400.00"),
        ("Tenemos u$s 1.500 para esto.", "1500.00"),
        ("U$D 2.000", "2000.00"),
        ("USD 1.500,50", "1500.50"),
        ("presupuesto de 1.500 USD", "1500.00"),
        ("1500 dólares", "1500.00"),
        ("We have 2,000 US dollars.", "2000.00"),
        ("Budget $1,200.50", "1200.50"),
        ("$1.5k", "1500.00"),
    ],
)
def test_usd_amounts_in_spanish_and_english_formats(message, amount):
    assert term_patch(message)[0]["brand_amount"][0] == amount


def test_a_per_item_price_is_still_not_a_budget():
    patch, unresolved = term_patch("USD 12.50 per story")
    assert "brand_amount" not in patch
    assert "brand_amount" in unresolved


def test_a_spanish_counter_moves_the_negotiation():
    outcome = conversation(
        "Hola! Somos una marca de zapatillas. Queremos 1 Reel y 3 historias en español para el 15 "
        "de marzo de 2027, solo orgánico, pago a 30 días. Presupuesto USD 1.200.",
        "¿Podrían hacerlo por USD 1.400?",
        language="es",
    )
    assert outcome["sheet"]["terms"]["brand_amount"] == "1400.00"


@pytest.mark.parametrize(
    "opening",
    [
        (
            "Hi! Cold brew coffee brand. A couple of Reels and some Stories in English for March 3, "
            "2027. Budget around $2k."
        ),
        (
            "Hola! Marca de cold brew. Queremos unas historias y un Reel en español para el 3 de marzo "
            "de 2027. USD 2.000."
        ),
    ],
)
def test_a_package_with_no_count_is_asked_about(opening):
    outcome = conversation(opening)
    assert outcome["sheet"]["status"] == "clarifying"
    assert "deliverables" in outcome["sheet"]["unresolved"]


def test_a_refusal_while_the_creator_decides_ends_the_request(approval_chat):
    from test_challenge_close import headers, open_offer, snapshot

    client, source, worker, _ = approval_chat
    chat = open_offer(client, worker, creator="tomas", source=source)
    approvals = lambda: client.get(
        "/creators/tomas/approvals", headers={"X-Dealroom-Actor": "tomas"}
    ).json()
    assert len(approvals()) == 1
    response = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Thanks, but that doesn't work for us. We'll pass this time."},
        headers=headers(),
    )
    assert response.status_code == 202
    from test_challenge_approval import run

    run(worker, {"language": "en", "missing": []})
    assert approvals() == []
    state = snapshot(client, chat)
    assert state["agreement"] is None
    assert "thanks for letting me know" in state["messages"][-1]["text"].casefold()


def test_a_clearly_english_message_is_answered_in_english_whatever_the_model_says():
    import asyncio

    from app.challenge.workflow import build_graph

    async def interpret(state):
        return {"language": "es", "missing": [], "intent": "business"}

    state = asyncio.run(
        build_graph(interpret).ainvoke(
            {
                "action_id": "crypto",
                "creator_id": "tomas",
                "transcript": [
                    {
                        "role": "brand",
                        "text": "Hi Tomás! We are a new startup and we would love to sponsor one "
                        "of your videos. What would you charge for it?",
                    }
                ],
            }
        )
    )
    assert state["interpretation"]["language"] == "en"
    assert not state["reply"].startswith("¡")


@pytest.mark.parametrize(
    "message",
    [
        (
            "Hey Tomás! We are a crypto trading app. 1 YouTube integration in Spanish, publishing "
            "Feb 1, 2027, USD 4,000."
        ),
        "Hello, we want a YouTube Short about our app. Can you do it this month?",
    ],
)
def test_a_short_english_pitch_is_clearly_english(message):
    from app.challenge.grammar.language import clear_language

    assert clear_language(message) == "en"


@pytest.mark.parametrize(
    "message",
    [
        "Hola! Queremos 1 Reel en español para nuestra app, el 20 de junio de 2027.",
        "Hola Tomás, una integración de YouTube para el 1 de febrero, USD 4.000.",
    ],
)
def test_a_spanish_pitch_mentioning_an_app_stays_spanish(message):
    from app.challenge.grammar.language import clear_language

    assert clear_language(message) != "en"


def test_a_spanish_counter_while_a_question_is_open_is_kept():
    outcome = conversation(
        "Hola! Queremos 1 Reel en español, publicando el 20 de junio de 2027, orgánico, sin "
        "exclusividad, pago a 30 días. Presupuesto: 900 USD.",
        "¿Podemos cerrar en 1.000?",
        language="es",
    )
    assert outcome["sheet"]["terms"]["brand_amount"] == "1000.00"


def test_a_bare_number_in_an_opening_is_still_not_a_budget():
    outcome = conversation(
        "Hola! Queremos 1 Reel en español. ¿Podemos cerrar en 2027 la fecha?", language="es"
    )
    assert outcome["sheet"]["terms"]["brand_amount"] is None
