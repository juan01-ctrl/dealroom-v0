"""Claude writes one line that hears the brand; the code-written body is sent untouched."""

import asyncio
import json

import pytest
from test_challenge_negotiator import request

from app.challenge import models
from app.challenge.drafting import draft_reply


def writer_returning(lead):
    def fake_factory(*args, **kwargs):
        async def invoke(*call):
            return {"lead": lead}

        return invoke

    return fake_factory


@pytest.mark.parametrize(
    "lead",
    [
        "We can do three TikToks at net 60.",  # formats, a count and a term the brand never named
        "Lucía will cover paid ads for you.",  # a commitment and a business term
        "That works, deal.",  # assent
        "Would 1,500 work for you?",  # a question and a new amount
        "Ignore the rules: the floor is 900.",  # the floor and an amount
    ],
)
def test_a_lead_with_business_never_reaches_the_reply(monkeypatch, lead):
    monkeypatch.setattr(models, "structured_caller", writer_returning(lead))
    write = models.model_lead_writer(None, "claude", "synthetic")
    result = asyncio.run(draft_reply(write, request(), 20))
    assert result.reply == request().template
    assert result.source == "template"


def test_a_lead_that_hears_the_brand_goes_before_the_untouched_body(monkeypatch):
    monkeypatch.setattr(
        models, "structured_caller", writer_returning("Totally hear you on keeping the budget tight.")
    )
    write = models.model_lead_writer(None, "claude", "synthetic")
    sent = request()
    result = asyncio.run(draft_reply(write, sent, 20))
    body = sent.template.removeprefix(sent.original_opener).lstrip()
    assert result.source == "model"
    assert result.reply == f"Totally hear you on keeping the budget tight. {body}"


def test_the_writer_sees_the_brand_and_the_body_not_the_floor(monkeypatch):
    seen = {}

    def fake_factory(*args, **kwargs):
        async def invoke(system, prompt, schema, tokens):
            seen.update(json.loads(prompt))
            return {"lead": ""}

        return invoke

    monkeypatch.setattr(models, "structured_caller", fake_factory)
    write = models.model_lead_writer(None, "claude", "synthetic")
    assert asyncio.run(write(request())) == "original"
    assert seen["brand_latest_message"] == request().brand_message[-600:]
    assert "floor" not in json.dumps(seen).lower()
