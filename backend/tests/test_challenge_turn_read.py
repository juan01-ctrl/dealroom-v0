"""Audit plan 3.1: with a reader that reads every turn, one model call reads the turn."""

import asyncio
from types import SimpleNamespace

import httpx
from test_challenge_qualification import PROFILES

from app.challenge.workflow import build_graph

OPENING = (
    "Somos una marca de ropa deportiva. Queremos un Reel en español el 7 de febrero de 2027, "
    "solo orgánico, sin exclusividad, pago a 30 días."
)


def turn(text, reader, profile="lucia"):
    interpreted = []

    async def interpret(state):
        interpreted.append(state)
        return {"language": "en", "intent": "business"}

    graph = build_graph(interpret, None, SimpleNamespace(), None, reader, None)
    policy = {key: value for key, value in PROFILES[profile].items() if key != "reservations"}
    state = asyncio.run(
        graph.ainvoke(
            {
                "action_id": "a1",
                "creator_id": profile,
                "brand_name": "Brand",
                "transcript": [{"id": 1, "role": "brand", "text": text}],
                "creator": {"id": profile, "profile": policy},
                "reservations": [],
                "previous_deal": None,
            }
        )
    )
    return state, interpreted


def test_one_read_gives_language_intent_and_terms():
    calls = []

    async def reader(context):
        calls.append(context)
        return {"language": "es", "intent": "business", "act": "change"}

    reader.mode = "always"
    state, interpreted = turn(OPENING, reader)
    assert interpreted == []
    assert len(calls) == 1
    assert state["interpretation"]["language"] == "es"
    assert [call["step"] for call in state["trace"]["model_calls"]] == ["read"]
    assert state["negotiation"]["sheet"]["quote"]["total"] == "1200.00"


def test_the_read_carries_the_spam_label():
    async def reader(context):
        return {"language": "en", "intent": "spam", "act": "other"}

    reader.mode = "always"
    state, _ = turn("Congratulations! Claim your prize at the link to get 10k followers.", reader)
    assert state["trace"]["interpretation"]["intent"] == "spam"


def test_a_failed_read_is_not_retried_and_code_reads_the_turn():
    calls = []

    async def reader(context):
        calls.append(context)
        raise httpx.ConnectError("down")

    reader.mode = "always"
    state, interpreted = turn(OPENING, reader)
    assert interpreted == []
    assert len(calls) == 1
    assert state["interpretation"]["language"] == "es"
    assert state["negotiation"]["sheet"]["quote"]["total"] == "1200.00"


def test_a_gated_reader_keeps_the_separate_interpret_call():
    async def reader(context):
        return {"act": "other"}

    reader.mode = "gated"
    _, interpreted = turn("Hello, we have an idea for you.", reader)
    assert len(interpreted) == 1
