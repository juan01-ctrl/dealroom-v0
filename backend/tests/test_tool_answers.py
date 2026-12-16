"""Claude answers questions about the creator from read-only lookups; code checks every answer."""

import asyncio
import json

import httpx

from app.challenge.store import CREATORS
from app.challenge.tools import MAX_LOOKUPS, Answers, lookups, model_answerer, verified_answers

LUCIA = next(c for c in json.loads(CREATORS.read_text()) if c["id"] == "lucia")
QUESTION = "How many followers does she have on TikTok?"


def answers(*items):
    return Answers.model_validate(
        {"answers": [dict(zip(("question", "answer", "source"), i)) for i in items]}
    )


def test_the_lookups_never_hold_a_rate_or_a_floor():
    dumped = json.dumps(lookups(LUCIA, None, "en"))
    for code, (rate, floor) in LUCIA["rates"].items():
        assert rate not in dumped and floor not in dumped, code
    for blocked in LUCIA["blocked_categories"]:
        assert blocked not in dumped
    assert "240000" in dumped


def test_an_answer_grounded_in_the_tool_it_called_is_kept():
    called = {"creator_profile": lookups(LUCIA, None, "en")["creator_profile"]}
    kept = verified_answers(
        answers((QUESTION, "She has 240,000 followers on TikTok.", "creator_profile")),
        [QUESTION],
        called,
    )
    assert kept == [(QUESTION, "She has 240,000 followers on TikTok.")]


def test_an_invented_number_a_price_or_an_uncalled_tool_is_dropped():
    called = {"creator_profile": lookups(LUCIA, None, "en")["creator_profile"]}
    for answer, source in [
        ("Her engagement rate is 6.2%.", "creator_profile"),
        ("A TikTok is USD 1,000.", "creator_profile"),
        ("She has 240,000 followers.", "working_terms"),
        ("Her minimum is flexible.", "creator_profile"),
    ]:
        assert verified_answers(answers((QUESTION, answer, source)), [QUESTION], called) == []


def test_an_answer_to_a_question_nobody_asked_is_dropped():
    called = {"creator_profile": lookups(LUCIA, None, "en")["creator_profile"]}
    kept = verified_answers(
        answers(("Does she do YouTube?", "She does not list YouTube.", "creator_profile")),
        [QUESTION],
        called,
    )
    assert kept == []


def claude(replies):
    """A fake Claude that plays the given bodies in turn and records the requests."""
    sent = []

    def provider(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=replies[min(len(sent), len(replies)) - 1])

    return provider, sent


def run(provider, questions=(QUESTION,)):
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            answer = model_answerer(client, "claude-haiku-5-5", api_key="synthetic")
            return await answer(list(questions), policy=LUCIA, quote=None, language="en")

    return asyncio.run(exercise())


def test_claude_reads_a_tool_then_answers_from_it():
    use = {"type": "tool_use", "id": "t1", "name": "creator_profile", "input": {}}
    final = {
        "answers": [{"question": QUESTION, "answer": "240,000 on TikTok.", "source": "creator_profile"}]
    }
    provider, sent = claude(
        [
            {"content": [use], "stop_reason": "tool_use"},
            {"content": [{"type": "text", "text": json.dumps(final)}], "stop_reason": "end_turn"},
        ]
    )
    assert run(provider) == [(QUESTION, "240,000 on TikTok.")]
    assert sent[0]["tools"][0]["strict"] is True
    result = sent[1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and "240000" in result["content"]


def test_the_loop_stops_after_the_lookup_budget():
    use = {"type": "tool_use", "id": "t", "name": "working_terms", "input": {}}
    provider, sent = claude([{"content": [use], "stop_reason": "tool_use"}])
    assert run(provider) == []
    assert len(sent) == MAX_LOOKUPS + 1
    assert "tools" not in sent[-1]
    # Only the last call is held to the answer schema; the reading rounds are free to call tools.
    assert all("format" not in body.get("output_config", {}) for body in sent[:-1])
    assert sent[-1]["output_config"]["format"]["type"] == "json_schema"


def test_an_answer_without_a_lookup_is_never_trusted():
    final = {"answers": [{"question": QUESTION, "answer": "240,000.", "source": "creator_profile"}]}
    provider, sent = claude(
        [{"content": [{"type": "text", "text": json.dumps(final)}], "stop_reason": "end_turn"}]
    )
    assert run(provider) == []
    assert len(sent) == 1


def test_a_question_about_the_creator_gets_her_data_instead_of_a_note(conversation):
    from test_live_test_findings import BRIEF

    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    asked = []

    async def answerer(questions, *, policy, quote, language):
        asked.append(questions)
        return [(questions[0], "She has 240,000 followers on TikTok and 180,000 on Instagram.")]

    reply = chat.say(
        "how big is her audiance on tiktok?",
        reading={
            "act": "question",
            "questions": [{"topic": "creator", "quote": "how big is her audiance on tiktok?"}],
        },
        answerer=answerer,
    )
    assert asked == [["how big is her audiance on tiktok?"]]
    assert "240,000" in reply, reply
    assert "noted" not in reply.lower(), reply


def test_an_unanswered_question_is_still_noted(conversation):
    from test_live_test_findings import BRIEF

    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)

    async def answerer(questions, **_):
        return []

    reply = chat.say(
        "what's her engagement rate?",
        reading={
            "act": "question",
            "questions": [{"topic": "creator", "quote": "what's her engagement rate?"}],
        },
        answerer=answerer,
    )
    assert "noted" in reply.lower(), reply


def test_a_media_question_answered_from_her_data_is_not_noted(conversation):
    from test_live_test_findings import BRIEF

    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)

    async def answerer(questions, **_):
        return [(questions[0], "She has 240,000 followers on TikTok and 180,000 on Instagram.")]

    question = "Can you share her audience numbers?"
    reply = chat.say(
        question,
        reading={"act": "question", "questions": [{"topic": "creator", "quote": question}]},
        answerer=answerer,
    )
    assert reply == "She has 240,000 followers on TikTok and 180,000 on Instagram.", reply
