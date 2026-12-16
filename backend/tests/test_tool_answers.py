"""Claude answers questions about the creator from read-only lookups; code checks every answer."""

import asyncio
import json
import re

import httpx

from app.challenge.store import CREATORS
from app.challenge.tools import MAX_LOOKUPS, Answers, lookups, model_answerer, verified_answers

LUCIA = next(c for c in json.loads(CREATORS.read_text()) if c["id"] == "lucia")
QUESTION = "How many followers does she have on TikTok?"


def answers(*items):
    return Answers.model_validate(
        {"answers": [{"question": question, "fields": list(fields)} for question, fields in items]}
    )


def keep(items, questions=(QUESTION,), language="en"):
    called = lookups(LUCIA, language)
    return verified_answers(
        answers(*items), list(questions), called, first_name="Lucía", language=language
    )


def test_the_lookups_never_hold_a_rate_or_a_floor():
    for language in ("en", "es"):
        dumped = json.dumps(lookups(LUCIA, language))
        numbers = {n.replace(",", "").replace(".", "") for n in re.findall(r"\d[\d.,]*", dumped)}
        for code, (rate, floor) in LUCIA["rates"].items():
            for value in (rate, floor):
                assert value.split(".")[0] not in numbers, (code, value)
        for blocked in LUCIA["blocked_categories"]:
            assert blocked not in dumped
        assert "240000" in dumped


def test_code_writes_the_answer_from_the_cited_fields():
    assert keep([(QUESTION, ["followers.TikTok"])]) == [
        (QUESTION, "Lucía has 240,000 followers on TikTok.")
    ]
    assert keep([(QUESTION, ["followers.TikTok"])], language="es") == [
        (QUESTION, "Lucía tiene 240.000 seguidores en TikTok.")
    ]


def test_a_false_claim_has_no_field_to_come_from():
    # The model writes no text: an approval, a booking or a lower price cannot be said here.
    asked = ["Has Lucía approved our offer?", "Can she go lower?", "Does she do alcohol brands?"]
    cited = [(asked[0], ["approved"]), (asked[1], ["rates.floor"]), (asked[2], ["blocked_categories"])]
    assert keep(cited, questions=asked) == []


def test_a_field_from_a_tool_not_read_this_turn_is_dropped():
    called = {"working_terms": lookups(LUCIA, "en")["working_terms"]}
    kept = verified_answers(
        answers((QUESTION, ["followers.TikTok"])), [QUESTION], called, first_name="Lucía", language="en"
    )
    assert kept == []


def test_an_answer_to_a_question_nobody_asked_is_dropped():
    assert keep([("Does she do YouTube?", ["formats"])]) == []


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
    final = {"answers": [{"question": QUESTION, "fields": ["followers.TikTok"]}]}
    provider, sent = claude(
        [
            {"content": [use], "stop_reason": "tool_use"},
            {"content": [{"type": "text", "text": json.dumps(final)}], "stop_reason": "end_turn"},
        ]
    )
    assert run(provider) == [(QUESTION, "Lucía has 240,000 followers on TikTok.")]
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
    final = {"answers": [{"question": QUESTION, "fields": ["followers.TikTok"]}]}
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


def test_a_question_about_room_on_price_never_gets_a_profile_answer():
    from app.challenge.negotiation import priced

    answers = [("what's the best she can do?", "She offers TikTok video.")]
    assert priced("what's the best she can do?", answers) == ()
    assert priced("any room on the price?", answers) == ()
    assert priced("how big is her audience?", answers) == answers


def test_a_short_quote_never_lends_its_answer_to_another_question():
    from app.challenge.negotiation import tool_answer

    answers = [("her rate", "Lucía has 240,000 followers on TikTok.")]
    assert tool_answer("what is her rate for a Reel with paid usage?", answers) is None
    assert tool_answer("how big is her audience on tiktok?", [(QUESTION, "x")]) is None
    assert tool_answer(QUESTION, [(QUESTION, "x")]) == "x"


def test_a_lookup_that_breaks_never_breaks_the_turn(conversation):
    async def answerer(questions, **_):
        raise KeyError("name")

    from test_live_test_findings import BRIEF

    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    asked = "whats her engagement rate?"
    reply = chat.say(
        asked,
        reading={"act": "question", "questions": [{"topic": "creator", "quote": asked}]},
        answerer=answerer,
    )
    assert "noted your question" in reply, reply


TOMAS = next(c for c in json.loads(CREATORS.read_text()) if c["id"] == "tomas")


def test_a_cited_profile_fact_answers_a_question_in_other_words():
    # "Does Tomás do Twitch mentions?" cites his formats without the word "format" in it; the
    # answer was dropped and the question noted for him instead (live, 2026-12-16).
    asked = "does Tomás do Twitch mentions?"
    called = lookups(TOMAS, "en")
    kept = verified_answers(
        answers((asked, ["formats"])), [asked], called, first_name="Tomás", language="en", subject="he"
    )
    assert len(kept) == 1
    assert kept[0][1].startswith("He offers ") and "Twitch mention" in kept[0][1], kept


def test_a_standing_term_does_not_answer_a_request_to_change_it():
    # "Can you do net 90?" is a negotiation: her payment term is not the answer to it.
    asked = "Can you do net 90 instead?"
    assert keep([(asked, ["terms.payment"])], questions=[asked]) == []


def test_a_follower_count_does_not_answer_an_engagement_question():
    asked = "What's her engagement rate on TikTok?"
    assert keep([(asked, ["followers.TikTok"])], questions=[asked]) == []
