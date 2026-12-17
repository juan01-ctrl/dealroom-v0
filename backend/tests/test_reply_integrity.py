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
            return {"lead": lead, "evidence": "1800" if lead else ""}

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
    monkeypatch.setattr(models, "structured_caller", writer_returning("Totally hear you on the 1800."))
    write = models.model_lead_writer(None, "claude", "synthetic")
    sent = request()
    result = asyncio.run(draft_reply(write, sent, 20))
    body = sent.template.removeprefix(sent.original_opener).lstrip()
    assert result.source == "model"
    assert result.reply == f"Totally hear you on the 1800. {body}"


def test_the_writer_sees_the_brand_and_the_body_not_the_floor(monkeypatch):
    seen = {}

    def fake_factory(*args, **kwargs):
        async def invoke(system, prompt, schema, tokens):
            seen.update(json.loads(prompt))
            return {"lead": "", "evidence": ""}

        return invoke

    monkeypatch.setattr(models, "structured_caller", fake_factory)
    write = models.model_lead_writer(None, "claude", "synthetic")
    assert asyncio.run(write(request())).lead == ""
    assert seen["brand_latest_message"] == request().brand_message[-600:]
    assert "floor" not in json.dumps(seen).lower()


@pytest.mark.parametrize(
    "lang,brand,quote,lead",
    [
        ("en", "We’re launching a trail shoe.", "trail shoe", "Thanks for the trail shoe brief."),
        (
            "es",
            "Lanzamos una línea de calzado.",
            "línea de calzado",
            "Gracias por contarme sobre el calzado.",
        ),
    ],
)
def test_lead_preserves_commercial_body(monkeypatch, lang, brand, quote, lead):
    from app.challenge.drafting import draft_request

    body = "USD 2,000.\n\nNet 30." if lang == "en" else "USD 2.000.\n\nPago a 30 días."
    req = draft_request(body, policy={}, language=lang, creator_name="Lucía", brand_message=brand)

    def factory(*args, **kwargs):
        async def invoke(*args):
            return {"lead": lead, "evidence": quote}

        return invoke

    monkeypatch.setattr(models, "structured_caller", factory)
    writer = models.model_lead_writer(None, "claude", "test")
    sent = asyncio.run(draft_reply(writer, req, 10))
    assert sent.reply == lead + " " + body and sent.source == "model"
    quote = "summer launch"
    rejected = asyncio.run(draft_reply(writer, req, 10))
    assert rejected.reply == body and rejected.rejected == "ungrounded"


def test_safe_opener_can_be_empty(monkeypatch):
    monkeypatch.setattr(models, "structured_caller", writer_returning(""))
    writer = models.model_lead_writer(None, "claude", "test")
    body = "The rate remains USD 1,900."
    sent = request(body)
    sent = request(sent.original_opener + body)
    result = asyncio.run(draft_reply(writer, sent, 10))
    assert result.reply == body
    assert result.rejected is None
    assert result.source == "body"


def test_empty_opening_is_not_counted_as_model_copy():
    from evals.challenge import Drafting

    async def omit(_):
        return ""

    record = Drafting(omit)
    result = asyncio.run(draft_reply(record, request(), 10))
    assert result.source == "body"
    assert record.calls[0]["unchanged"] and not record.calls[0]["sent"]
    assert record.calls[0]["rejected"] is None


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        ({"source": "body", "rejected": None}, "empty_lead"),
        ({"source": "template", "rejected": "commitment"}, "commitment"),
        ({"source": "template", "skipped": "direct_answer"}, "direct_answer"),
        ({"source": "template", "rejected": "error:PRIVATE"}, "error"),
        ({"source": "template", "rejected": "PRIVATE"}, "other"),
    ],
)
def test_only_safe_opening_reason_is_logged_in_production(draft, expected):
    from app.challenge.turn_log import turn_record

    record = turn_record(
        {},
        {"draft": draft | {"lead": "PRIVATE"}},
        result="published",
        processing_ms=2,
        runtime={"production": True},
    )
    assert record["draft_reason"] == expected
    assert "PRIVATE" not in json.dumps(record)


def test_a_real_quote_cannot_support_an_invented_brand_or_a_second_thank_you():
    from app.challenge.drafting import Opening, check_draft

    brand = "Our launch is for a new line of running shoes."
    req = request(
        brand=brand, history=[{"role": "agent", "text": "Thanks for the brief. What is the product?"}]
    )
    assert (
        check_draft(Opening(lead="The Madrid launch sounds exciting.", evidence="Our launch"), req)
        == "ungrounded"
    )
    assert (
        check_draft(
            Opening(lead="Thanks for the details on the running shoes.", evidence="running shoes"), req
        )
        == "double_thanks"
    )


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("Thanks for the trail shoe brief.](/)", "markup"),
        ("The trail shoe launch sounds exciting.</meta>", "markup"),
        ("Thanks for **trail shoes**.", "markup"),
        ("The trail shoe campaign fits the videos I produce.", "creator_voice"),
        ("El calzado encaja con el tipo de contenido que hago.", "creator_voice"),
        ("Me encanta el calzado de la marca.", "endorsement"),
        ("I love your trail shoes.", "endorsement"),
        ("El calzado suena muy original.", "endorsement"),
    ],
)
def test_opener_is_plain_text_in_the_managers_voice(line, reason):
    from app.challenge.drafting import check_lead

    assert check_lead(line, request(brand="The trail shoe launch. El calzado.")) == reason


def test_even_verified_full_copy_cannot_contain_markup():
    from app.challenge.drafting import Written, written_problem

    req = request()
    assert written_problem(Written(req.template + "</meta>", True), req) == "markup"


@pytest.mark.parametrize(
    "lead",
    [
        "Gracias por los detalles de la campaña.”",
        "Thanks for the brief on “trail shoes.",
        'Thanks for the brief on "trail shoes.',
        "Gracias por la propuesta de calzado (running.",
    ],
)
def test_unbalanced_punctuation_is_never_published(lead):
    from app.challenge.drafting import check_lead

    assert check_lead(lead, request()) == "markup"


def test_neutral_acknowledgment_is_not_praise_for_clarity():
    from app.challenge.drafting import check_lead

    req = request("Could you specify the format?", brand="Our trail shoes launch this spring.")
    assert check_lead("Thanks for laying out the spring plans for your trail shoes.", req) is None
    assert check_lead("Thanks for laying out the plan so clearly.", req) == "unstated_stance"
