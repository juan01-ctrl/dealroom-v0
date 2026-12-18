"""Model-authored replies and category evidence must preserve the public decision."""

import asyncio
import json
from dataclasses import replace

import pytest
from test_model_authority import rejected_moonleaf, run_turn
from test_verified_authoring import request

from app.challenge import models
from app.challenge.drafting import Written, draft_reply
from app.challenge.guard import another_product_offered
from app.challenge.workflow import turn_situation


@pytest.mark.parametrize(
    "words,code",
    [
        ("woven wall hangings", "home_decor"),
        ("handcrafted fountain pens", "stationery"),
        ("acoustic panel installation", "unlisted"),
    ],
)
def test_product_review_keeps_grounded_identity(words, code):
    async def reader(context):
        return {
            "act": "change",
            "language": "en",
            "intent": "business",
            "category": {"code": code, "quote": words},
        }

    prior = rejected_moonleaf()
    text = f"Could we showcase our {words} in that TikTok instead?"
    r = run_turn("lucia", [{"role": "brand", "id": 5, "text": text}], reader, prior)["negotiation"]
    assert r["sheet"]["status"] == "awaiting_review"
    assert "category_review" in r["candidate"]["reasons"]
    assert (
        r["sheet"]["terms"]["category"]
        == r["candidate"]["terms"]["category"]
        == ("other" if code == "unlisted" else code)
    )
    assert another_product_offered(text, prior, r["sheet"], r["category_proof"])
    assert not another_product_offered(
        text, prior, r["sheet"] | {"status": "quoted"}, r["category_proof"]
    )
    assert not another_product_offered(text, prior, r["sheet"], r["category_proof"] | {"code": "beauty"})


@pytest.mark.parametrize(
    "lang,previous,draft,good",
    [
        (
            "en",
            "Thanks for getting in touch about USD 800.",
            "Thank you for reaching out! The total is USD 1,200.",
            "The total is USD 1,200.",
        ),
        (
            "es",
            "¡Gracias por escribir! USD 800.",
            "Muchas gracias por el mensaje. Son USD 1.200.",
            "El total es USD 1.200.",
        ),
    ],
)
def test_writer_repairs_repeated_courtesy_without_sending_history(lang, previous, draft, good):
    req = replace(
        request(), template=good, language=lang, transcript=({"role": "agent", "text": previous},)
    )
    seen = []

    async def author(r):
        seen.append(json.loads(models.authoring_prompt(r)))
        return Written(good if r.feedback else draft, True)

    result = asyncio.run(draft_reply(author, req, 10))
    assert result.source == "model" and result.reply == good
    assert seen[0]["follow_up"] and "800" not in str(seen)
    assert seen[1]["correction"] == "greeting"


def priced_request(key):
    quote = {"total": "1200.00", key: "200.00", "private": "never publish"}
    situation = turn_situation({"sheet": {"status": "quoted", "quote": quote}}, None, "")
    return replace(request(situation), template="The total is USD 1,200 including USD 200 for rights.")


@pytest.mark.parametrize("key", ["exclusivity", "paid_usage"])
def test_writer_and_auditor_share_only_published_fee_relationship(key):
    req = priced_request(key)
    author = json.loads(models.authoring_prompt(req))
    verifier = json.loads(models.verification_prompt(req, "proposed"))
    assert (
        author["situation"]["pricing"]
        == verifier["pricing"]
        == {"total": "1200.00", "included": {key: "200.00"}}
    )
    assert "never publish" not in str(author) + str(verifier)


def test_private_candidate_never_becomes_pricing_context():
    sheet = {"status": "awaiting_review", "quote": {"total": "1200.00", "paid_usage": "200.00"}}
    assert not turn_situation({"sheet": sheet, "candidate": {"amount": "1200.00"}}, None, "").get(
        "pricing"
    )


def test_fee_relationship_requires_independent_confirmation(monkeypatch):
    req = priced_request("paid_usage")
    calls = []

    async def send(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) % 2:
            return json.dumps(
                {
                    "reply": req.template
                    if len(calls) > 2
                    else "USD 1,200 plus another USD 200 for rights."
                }
            )
        return json.dumps({"faithful": True, "issue": "none", "pricing_consistent": len(calls) > 2})

    monkeypatch.setattr(models, "claude_messages", send)
    result = asyncio.run(draft_reply(models.model_drafter(None, "claude", "stub"), req, 10))
    assert result.reply == req.template and result.source == "model"
    assert len(calls) == 4


@pytest.mark.parametrize(
    "language,bad,good", [("es", "cobra aparte", "incluida"), ("en", "priced separately", "included")]
)
def test_quote_facts_do_not_add_included_fees_twice(language, bad, good):
    from test_model_authority import PROFILES

    from app.challenge.terms import Terms
    from app.challenge.turn_pricing import compute_quote
    from app.challenge.voice import Voice

    terms = Terms.model_validate(
        {
            "deliverables": [{"code": "instagram_reel", "quantity": 1}],
            "publication_date": "2027-07-24",
            "category": "education",
            "content_language": "en",
            "payment_days": 30,
            "exclusivity_days": 30,
        }
    )
    policy = PROFILES["lucia"]
    text = Voice(policy, language).quote(terms, compute_quote(terms, policy, 0), first_turn=False)
    assert bad not in text and good in text


def test_grounded_replacement_still_needs_a_live_approval(conversation):
    from test_model_authority import MOONLEAF, MOONLEAF_READ

    chat = conversation()
    chat.say(MOONLEAF, reading=MOONLEAF_READ)
    chat.reject()
    chat.say(
        "Could we feature our woven wall hangings instead?",
        reading={"act": "change", "category": {"code": "home_decor", "quote": "woven wall hangings"}},
    )
    assert chat.waiting_for_creator and not chat.snapshot["confirmable"], chat.reply
    assert "category_review" in chat.approval["reasons"]
    assert chat.state["terms"]["category"] == "home_decor"
    chat.approve()
    assert chat.snapshot["confirmable"] and not chat.agreement, chat.reply


@pytest.mark.parametrize(
    "words",
    [
        "Sin pauta ni exclusividad",
        "Sin exclusividad ni pauta",
        "Neither paid ads nor exclusivity",
        "No exclusivity or paid usage",
    ],
)
def test_joint_exclusion_resolves_both_rights(words):
    from app.challenge.terms import term_patch

    patch, unresolved = term_patch(words + ".")
    for field in ("exclusivity_days", "paid_usage_days"):
        assert field not in unresolved
        assert patch[field][0] == 0


@pytest.mark.parametrize(
    "words,code,count",
    [
        ("three Spanish Reels", "instagram_reel", 3),
        ("two English TikTok videos", "tiktok_video", 2),
        ("two days before a TikTok video", "tiktok_video", 1),
    ],
)
def test_ground_language_modified_count(words, code, count):
    from app.challenge.reader import item_counts

    assert item_counts(words, code) == {count}


def test_hosted_reader_keeps_latest_turn_separate(monkeypatch):
    async def call(system, prompt, schema, tokens):
        data = json.loads(prompt)
        assert data["latest_brand_message"] == "A Short, please."
        assert {"package", "paid_usage"} <= set(schema["required"])
        return {}

    monkeypatch.setattr(models, "structured_caller", lambda *a, **kw: call)
    reader = models.model_reader(None, "claude", "stub")
    asyncio.run(
        reader(
            {
                "formats": {"youtube_short": "YouTube Short"},
                "transcript": [
                    {"role": "brand", "text": "How much?"},
                    {"role": "agent", "text": "Which format?"},
                    {"role": "brand", "text": "A Short, please."},
                ],
            }
        )
    )


def test_included_fee_is_explicit_even_without_explanatory_note():
    from app.challenge.terms import Terms
    from app.challenge.voice import Voice

    text = Voice({"id": "lucia"}, "es").rights(Terms(exclusivity_days=45), {"exclusivity": "500.00"})
    assert "incluid" in text and "500" in text


@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("We accept the Reel at the original price of USD 1,200.", True),
        ("Aceptamos el Reel al precio original de USD 1.200.", True),
        ("We accept the original package for USD 1,200.", False),
        ("We accept the original price of USD 1,200 pending legal review.", False),
        ("We accept the original price of USD 1,100.", False),
        ("We accept the original price of USD 1,200 if you add a Story.", False),
    ],
)
def test_explicit_price_is_compared_to_published_total(conversation, phrase, expected):
    from test_model_authority import REEL

    text, read = REEL
    chat = conversation()
    chat.say(
        text.split(" Budget")[0],
        reading={k: v for k, v in read.items() if k != "budget"} | {"act": "info"},
    )
    assert chat.snapshot["confirmable"]
    chat.say(phrase, reading={"act": "accept", "accept_target": "current_offer"})
    assert bool(chat.agreement) == expected, chat.reply


@pytest.mark.parametrize(
    "words",
    ["That fits your budget of USD 1,200.", "Su presupuesto coincide con la tarifa de USD 1.200."],
)
def test_rate_is_not_evidence_of_brand_budget(words):
    from app.challenge.drafting import written_problem

    req = replace(
        request(), brand_message="What do you charge?", language="es" if "Su " in words else "en"
    )
    assert written_problem(Written(words, True), req)


def test_package_comparison_does_not_advertise_unrelated_rights():
    from test_model_authority import converse

    q = "What are the terms for the full package and the smaller one?"
    _, _, r = converse(
        "lucia",
        (
            "We sell running apparel. Two TikTok videos in English on June 6, 2027. Organic only, net 30, no exclusivity.",
            {},
        ),
        (
            "Our budget is USD 980.",
            {"act": "counter", "budget": {"amount": 980, "kind": "budget", "quote": "USD 980"}},
        ),
        (
            "We can now pay USD 1,000. " + q,
            {
                "act": "counter",
                "budget": {"amount": 1000, "kind": "budget", "quote": "USD 1,000"},
                "questions": [{"topic": "offer_terms", "quote": q}],
            },
        ),
    )
    assert "Paid usage is extra" not in r["reply"]
    assert r["sheet"]["scope_alternative"]["total"] == "950.00"


def test_judge_has_public_rates_even_before_offer():
    from app.challenge.workflow import TurnGraph

    async def judge(ctx):
        assert ctx["decision"]["standard_rates"] == {"youtube_short": "900.00"}
        return {"coherent": True, "issue": "none"}

    state = {
        "transcript": [],
        "creator": {"profile": {"rates": {"youtube_short": ["900.00", "private"]}}},
    }
    verdict, *_ = asyncio.run(
        TurnGraph(None, judge=judge).model_verdict(
            state, {"sheet": {}, "reply": "A Short is USD 900. When should it go live?"}
        )
    )
    assert verdict.coherent


@pytest.mark.parametrize("question", ["How much is that altogether?", "What would that option cost?"])
def test_change_and_separate_question_use_distinct_evidence(question):
    from test_model_authority import REEL, converse

    edit = "Please switch to 35 days of paid ads in the US only."
    _, r = converse(
        "lucia",
        REEL,
        (
            edit + " " + question,
            {
                "act": "change",
                "paid_usage": {"days": 35, "quote": edit},
                "questions": [{"topic": "option_price", "quote": question}],
            },
        ),
    )
    q = r["sheet"]["quote"]
    assert q["offer_terms"]["usage_territory"] == "US" and q["offer_terms"]["paid_usage_days"] == 35
    assert q["total"] == "1920.00"


def test_optional_usage_question_stays_optional():
    from test_model_authority import REEL, converse

    q = "How much would 35 days of paid ads cost?"
    _, r = converse(
        "lucia",
        REEL,
        (
            q,
            {
                "act": "change",
                "paid_usage": {"days": 35, "quote": "35 days of paid ads"},
                "questions": [{"topic": "option_price", "quote": q}],
            },
        ),
    )
    assert not r["sheet"]["quote"]["offer_terms"]["paid_usage_days"]


@pytest.mark.parametrize("department", ["legales", "jurídicos", "finanzas"])
def test_department_hold_blocks_confirmation(conversation, department):
    from test_model_authority import REEL

    chat = conversation()
    chat.say(REEL[0], reading=REEL[1])
    chat.say(
        f"Nos sirve, pero falta el visto bueno de {department}.",
        reading={"act": "accept", "accept_target": "current_offer"},
    )
    assert not chat.agreement and not chat.snapshot["confirmable"]
    assert chat.state["pending_conditions"]


@pytest.mark.parametrize(
    "q,topic",
    [
        ("Can you compare the two options for us?", "deal_terms"),
        ("Can we see the figures side by side?", "package_comparison"),
    ],
)
def test_comparison_is_answered_here_when_both_options_are_priced(q, topic):
    from test_model_authority import converse

    *_, r = converse(
        "lucia",
        (
            "We sell running apparel. Two TikTok videos in English on August 8, 2027. Net 30, organic only, no exclusivity.",
            {},
        ),
        (
            "Our budget is USD 990.",
            {"act": "counter", "budget": {"amount": 990, "kind": "budget", "quote": "USD 990"}},
        ),
        (
            "We can now pay USD 1,030. " + q,
            {
                "act": "counter",
                "budget": {"amount": 1030, "kind": "budget", "quote": "USD 1,030"},
                "questions": [{"quote": q, "topic": topic}],
            },
        ),
    )
    assert r["sheet"]["scope_alternative"]
    assert "noted" not in r["reply"] and "950" in r["reply"]


def test_unspecified_format_clarified_before_rate_menu():
    from test_model_authority import converse

    words = "a single sponsored video"
    [r] = converse(
        "tomas",
        (
            "We sell books. We need " + words + " in Spanish on July 22, 2027. What would it cost?",
            {
                "act": "question",
                "package": {
                    "items": [
                        {
                            "quote": words,
                            "format": "youtube_dedicated_video",
                            "quantity": 1,
                            "unclear": True,
                        }
                    ],
                    "quote": words,
                },
                "questions": [{"topic": "price", "quote": "What would it cost?"}],
            },
        ),
    )
    assert "?" in r["reply"] and "Twitch" not in r["reply"] and len(r["reply"].split()) < 50


def test_missing_format_only_is_not_a_request_for_every_rate():
    from test_model_authority import converse

    [r] = converse(
        "tomas",
        (
            "We restore furniture. We'd like a sponsored video in Spanish on July 25, 2027. Organic only, net 30. What would it cost?",
            {
                "act": "question",
                "category": {"code": "unlisted", "quote": "We restore furniture"},
                "questions": [{"topic": "price", "quote": "What would it cost?"}],
            },
        ),
    )
    assert r["sheet"]["last_asked"] == ["deliverables"]
    assert "Twitch" not in r["reply"] and "?" in r["reply"]


def test_generic_option_pricing_is_not_authority_for_an_ad_surcharge():
    from test_model_authority import REEL, converse

    q = "How much does that bring the total to?"
    _, r = converse(
        "lucia",
        REEL,
        (
            "Please add 45 days of exclusivity. " + q,
            {
                "act": "change",
                "periods": [{"kind": "exclusivity", "days": 45, "quote": "45 days of exclusivity"}],
                "questions": [{"topic": "option_price", "quote": q}],
            },
        ),
    )
    assert r["sheet"]["quote"]["offer_terms"]["exclusivity_days"] == 45
    assert "Paid usage is extra" not in r["reply"]


def test_changed_concession_on_same_package_leads_with_new_price():
    from test_model_authority import converse

    def offer(amount):
        text = f"Our budget for both is USD {amount}."
        return text, {
            "act": "counter",
            "budget": {"amount": amount, "kind": "budget", "quote": f"USD {amount}"},
        }

    _, first, next_offer = converse(
        "lucia",
        (
            "We sell running apparel. Two TikTok videos in English on July 20, 2027. Net 30, organic only, no exclusivity.",
            {},
        ),
        offer(1600),
        offer(1750),
    )
    assert first["sheet"]["quote"]["total"] != next_offer["sheet"]["quote"]["total"]
    assert first["reply"].split()[:5] != next_offer["reply"].split()[:5]
    assert "1,850" in next_offer["reply"]


def test_booking_with_grounded_scope_and_date_is_not_a_profile_lookup():
    from test_model_authority import NOW, PROFILES

    from app.challenge.reader import validate_read

    question = "Can we book an Instagram Reel for August 12, 2027?"
    profile = "Which other formats does she offer?"
    reading = validate_read(
        {
            "act": "question",
            "package": {
                "items": [{"format": "instagram_reel", "quote": "an Instagram Reel", "quantity": 1}],
                "quote": "an Instagram Reel",
            },
            "publication_date": {"quote": "August 12, 2027", "month": 8, "day": 12, "year": 2027},
            "questions": [
                {"topic": "process", "quote": question},
                {"topic": "creator", "quote": profile},
            ],
        },
        question + " " + profile,
        PROFILES["lucia"]["rates"],
        today=NOW.date(),
        trusted=True,
    )
    assert reading.open_questions == [profile]
    assert reading.question_quotes == [question, profile]


def test_judge_receives_brand_confirmation_responsibility():
    from app.challenge.workflow import TurnGraph

    seen = {}

    async def judge(ctx):
        seen.update(ctx["decision"])
        return {"coherent": True, "issue": "none"}

    outcome = {
        "reply": "Once cleared your team can confirm.",
        "sheet": {"pending_conditions": [{"kind": "finance"}]},
        "confirm_after_clearance": True,
    }
    asyncio.run(TurnGraph(None, judge=judge).model_verdict({"transcript": []}, outcome))
    assert seen["confirmation_after_clearance"] == "brand"
