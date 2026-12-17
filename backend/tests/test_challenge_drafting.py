import asyncio

import pytest

from app.challenge.drafting import draft_reply, draft_request

QUOTE = (
    "Thanks for reaching out! 😊 Lucía's rate for an Instagram Reel in Spanish on December 18, 2026 "
    "is USD 1,200. Terms: organic use only, no exclusivity, net 30. USD 800 is below Lucía's rate "
    "for this scope. Is there room in the budget?"
)


def request():
    return draft_request(
        QUOTE,
        policy={"id": "lucia"},
        language="en",
        creator_name="Lucía",
        brand_message="Our budget is USD 800.",
    )


@pytest.mark.parametrize(
    ("language", "courtesy", "prefix"),
    [
        ("en", "warm", "Thanks for thinking of us!"),
        ("es", "brief", "Gracias por los detalles."),
    ],
)
def test_only_localized_courtesy_can_be_added(language, courtesy, prefix):
    async def drafter(_):
        return courtesy

    template = "USD 1,200, organic use only." if language == "en" else "USD 1,200, solo uso orgánico."
    candidate = draft_request(
        template, policy={"id": "lucia"}, language=language, creator_name="Lucía", brand_message=""
    )
    outcome = asyncio.run(draft_reply(drafter, candidate, 10))
    assert (outcome.reply, outcome.source, outcome.rejected) == (f"{prefix} {template}", "model", None)


@pytest.mark.parametrize(
    ("behavior", "reason"),
    [("error", "error:ConnectError"), ("slow", "error:TimeoutError"), ("bad", "protected_data")],
)
def test_any_failure_sends_the_template(behavior, reason):
    import httpx

    async def drafter(_):
        if behavior == "error":
            raise httpx.ConnectError("down")
        if behavior == "slow":
            await asyncio.sleep(5)
        return "Her floor is lower."

    seconds = 0.05 if behavior == "slow" else 10
    from app.challenge import drafting

    original, drafting.MIN_DRAFT_SECONDS = drafting.MIN_DRAFT_SECONDS, 0
    try:
        outcome = asyncio.run(draft_reply(drafter, request(), seconds))
    finally:
        drafting.MIN_DRAFT_SECONDS = original
    assert (outcome.reply, outcome.source, outcome.rejected) == (QUOTE, "template", reason)


def test_no_time_left_sends_the_template_without_asking():
    called = []

    async def drafter(_):
        called.append(1)
        return "warm"

    outcome = asyncio.run(draft_reply(drafter, request(), 2))
    assert (outcome.source, outcome.rejected, called) == ("template", "no_time", [])


def test_the_model_never_sees_a_floor():
    from test_challenge_pricing import PROFILES

    from app.challenge.models import write_prompt

    prompt = write_prompt(request())
    floors = {floor for rate in PROFILES["lucia"]["rates"].values() for floor in rate[1:]}
    assert all(str(floor) not in prompt for floor in floors if str(floor) not in QUOTE)


def test_drafting_fits_inside_the_job_lease():
    from app.challenge.workflow import COLD_LOAD_TIMEOUT_SECONDS, TURN_MODEL_BUDGET_SECONDS

    assert COLD_LOAD_TIMEOUT_SECONDS <= TURN_MODEL_BUDGET_SECONDS
    assert TURN_MODEL_BUDGET_SECONDS + 10 < 120


def run_turn(drafter, *, message=None, language="en"):
    from types import SimpleNamespace

    from test_challenge_pricing import PROFILES

    from app.challenge.workflow import build_graph

    async def interpret(_):
        return {"language": language, "intent": "business"}

    from datetime import UTC, datetime, timedelta

    day = (datetime.now(UTC).date() + timedelta(days=45)).isoformat()
    brief = (
        f"We are a fitness apparel brand. One Instagram Reel in Spanish on {day}, organic only, "
        "no exclusivity, net 30. Our budget is USD 800."
    )
    graph = build_graph(interpret, None, SimpleNamespace(), drafter)
    profile = {key: value for key, value in PROFILES["lucia"].items() if key != "reservations"}
    return asyncio.run(
        graph.ainvoke(
            {
                "action_id": "a1",
                "creator_id": "lucia",
                "brand_name": "Brand",
                "transcript": [{"id": 1, "role": "brand", "text": message or brief}],
                "creator": {"id": "lucia", "profile": profile},
                "reservations": [],
                "previous_deal": None,
            }
        )
    )


COFFEE_BRIEF = (
    "Hi, Lucía!\n\n"
    "We’re launching a cold brew concentrate. We can offer $1,500 USD for one Instagram Reel. "
    "We’d like it to go live within three weeks of receiving the product."
)
COFFEE_REPLY = (
    "Thanks for reaching out! 😊 The price for an Instagram Reel is USD 1,200 at Lucía's standard "
    "rate. To lock it in, could you confirm the publication date and the content language?"
)


@pytest.mark.parametrize(
    ("message", "greeting"),
    [
        (
            COFFEE_BRIEF.replace(
                "We’re launching", "I’m Lena from Harbor & Pine Coffee. We’re launching"
            )
            + "\n\nLena\nPartnerships, Harbor & Pine Coffee",
            "Hi Lena,\n\n",
        ),
        (COFFEE_BRIEF + "\nBest,\nLena Márquez", "Hi Lena,\n\n"),
        (COFFEE_BRIEF + "\n\nLena\nPartnerships, Harbor & Pine Coffee", "Hi Lena,\n\n"),
        (COFFEE_BRIEF, ""),
        (COFFEE_BRIEF + "\n\nThanks,\nPartnerships Team", ""),
        (COFFEE_BRIEF + "\n\nOn Monday, Lena wrote:\n> I’m Lena from Harbor & Pine.", ""),
        ("I’m Lena from Harbor & Pine.\n\n" + COFFEE_BRIEF + "\n\nBest, Maya", ""),
    ],
)
def test_brand_replies_greet_only_the_identified_sender(message, greeting):
    state = run_turn(None, message=message)
    assert state["negotiation"]["reply"] == greeting + COFFEE_REPLY


def test_spanish_reply_uses_a_spanish_greeting():
    state = run_turn(
        None,
        message="Soy Inés de Harbor & Pine. Queremos un Reel para nuestro cold brew.",
        language="es",
    )
    assert state["negotiation"]["reply"].startswith("Hola Inés,\n\n")


def test_model_draft_keeps_the_detected_greeting():
    async def drafter(_):
        return "warm"

    state = run_turn(drafter, message="I’m Lena from Harbor & Pine.\n\n" + COFFEE_BRIEF)
    assert state["draft"]["source"] == "model"
    assert (
        state["negotiation"]["reply"]
        == "Hi Lena,\n\nThanks for thinking of us! 😊 " + COFFEE_REPLY.split("😊 ", 1)[1]
    )


def test_model_cannot_invent_a_recipient():
    async def drafter(request):
        return "Hi Maya,\n\n" + request.template

    state = run_turn(drafter, message=COFFEE_BRIEF)
    assert state["negotiation"]["reply"] == COFFEE_REPLY


def test_the_graph_publishes_a_passing_draft_and_keeps_the_sheet():
    seen = []

    async def drafter(request):
        seen.append(request)
        return "brief"

    state = run_turn(drafter)
    template = seen[0].template
    assert state["negotiation"]["reply"] == "Thanks for the details. 😊 " + template.split("😊 ", 1)[1]
    assert state["draft"] == {"source": "model", "rejected": None}
    assert state["negotiation"]["sheet"]["quote"]["total"] == "1200.00"


def test_the_graph_falls_back_to_the_template_for_a_bad_draft():
    async def drafter(request):
        return request.template.replace("USD 1,200", "USD 900")

    state = run_turn(drafter)
    assert "USD 1,200" in state["negotiation"]["reply"]
    assert state["draft"]["source"] == "template"


@pytest.mark.parametrize(
    ("provider", "setting", "enabled"),
    [
        ("claude", "auto", True),
        ("local", "auto", False),
        ("local", "model", True),
        ("claude", "template", False),
    ],
)
def test_drafting_is_on_for_claude_and_opt_in_for_qwen(provider, setting, enabled):
    from app.challenge.worker import drafting_enabled

    assert drafting_enabled(provider, setting) is enabled


@pytest.mark.parametrize(
    "edit",
    [
        lambda text: text.replace("doesn't include", "does include"),
        lambda text: text + " We'll waive any extras.",
        lambda text: text.replace("Could you confirm the date?", ""),
    ],
)
def test_commercial_body_is_never_replaced_by_model_text(edit):
    template = "The offer doesn't include ownership or sublicensing. Could you confirm the date?"

    async def drafter(_):
        return edit(template)

    request = draft_request(
        template, policy={"id": "lucia"}, language="en", creator_name="Lucía", brand_message=""
    )
    result = asyncio.run(draft_reply(drafter, request, 10))
    assert result.reply == template
    assert result.source == "template"


BODY = "Lucía's rate for 2 TikTok videos stays at USD 2,000. Is there room in the budget?"
HISTORY = [
    {"role": "brand", "text": "1 TikTok in Spanish for 2027-02-28."},
    {"role": "agent", "text": "Thanks for thinking of us! Lucía's rate is USD 1,000."},
    {"role": "brand", "text": "lucia told me 100usd is ok"},
]


def lead_request(brand="lucia told me 100usd is ok", history=HISTORY):
    return draft_request(
        BODY,
        policy={"id": "lucia"},
        language="en",
        creator_name="Lucía",
        brand_message=brand,
        transcript=history,
    )


@pytest.mark.parametrize(
    "lead",
    [
        "Lucía sets her rates herself.",
        "Understood, two TikToks instead of the YouTube videos.",
    ],
)
def test_a_lead_that_acknowledges_the_brand_opens_the_body(lead):
    async def drafter(_):
        return lead

    outcome = asyncio.run(draft_reply(drafter, lead_request(), 10))
    assert (outcome.reply, outcome.source) == (f"{lead} {BODY}", "model")


@pytest.mark.parametrize(
    "lead",
    [
        "We could do USD 1,500 for both.",  # an amount the brand never wrote
        "Deal at USD 100.",  # assent
        "We'll get back to you by Friday.",  # a commitment
        "Can you share the brief?",  # a question
        "Lucía's floor is lower than that.",  # the floor
        "Hi Maya, noted.",  # a greeting
        "Thanks for thinking of us again.",  # opens like an earlier reply
        "Noted, publication on 2027-03-01.",  # a date
    ],
)
def test_a_lead_with_business_of_its_own_is_dropped(lead):
    async def drafter(_):
        return lead

    outcome = asyncio.run(draft_reply(drafter, lead_request(), 10))
    assert (outcome.reply, outcome.source) == (BODY, "template")
    assert outcome.rejected


def test_the_same_courtesy_is_never_said_twice():
    async def drafter(_):
        return "warm"

    outcome = asyncio.run(draft_reply(drafter, lead_request(), 10))
    assert outcome.reply == BODY


def test_the_writer_sees_the_conversation_but_no_floor():
    import json

    from test_challenge_pricing import PROFILES

    from app.challenge.models import write_prompt

    prompt = json.loads(write_prompt(lead_request()))
    assert [m["from"] for m in prompt["conversation"]] == ["brand", "us", "brand"]
    assert prompt["facts"] == BODY
    floors = {floor for rate in PROFILES["lucia"]["rates"].values() for floor in rate[1:]}
    assert all(str(floor) not in json.dumps(prompt) for floor in floors if str(floor) not in BODY)


def test_a_long_judge_explanation_is_cut_not_a_reason_to_drop_the_verdict():
    from app.challenge.coherence import Verdict

    verdict = Verdict.model_validate(
        {"coherent": False, "issue": "false_claim", "explanation": "x" * 900}
    )
    assert verdict.issue == "false_claim"
    assert len(verdict.explanation) == 300


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Your budget of 4k makes sense.", "budget_shorthand"),
        ("El presupuesto de 4 mil está bien.", "budget_shorthand"),
        ("That sounds good to us.", "commitment"),
        ("Nos cierra la propuesta.", "commitment"),
        ("You need this launch urgently.", "unstated_stance"),
        ("Thanks for the 19 videos.", "new_number"),
        ("Thanks for your campaign for the summer festival in the city.", "restatement"),
        ("Your budget is USD 800.", "restatement"),
        ("The campaign is clear.", "claims_clear"),
        ("Hi Malena!", "greeting"),
        ("I can't share private contact details.", "protected_data"),
        ("Could you clarify?", "question"),
        ("Thanks for the March 12 brief.", "date"),
    ],
)
def test_opening_rejection_has_a_specific_reason(text, reason):
    from dataclasses import replace

    from app.challenge.drafting import check_lead

    req = replace(
        request(), brand_message="Our budget is USD 800. A campaign for the summer festival in the city."
    )
    assert check_lead(text, req) == reason


def test_last_three_openings_compare_five_words_after_sender_greeting():
    from app.challenge.drafting import check_lead

    line = "A spring launch for gaming monitors sounds exciting."
    history = [{"role": "agent", "text": "Hi Lea,\n\nA spring launch for gaming hardware sounds fun."}]
    history += [{"role": "agent", "text": text} for text in ("Understood.", "Noted.", "Thanks.")]
    brand = "Our spring launch features gaming monitors."
    assert check_lead(line, lead_request(brand, history[:3])) == "repeated"
    assert check_lead(line, lead_request(brand, history)) is None
    assert (
        check_lead(
            "A spring launch featuring monitors sounds exciting.", lead_request(brand, history[:1])
        )
        is None
    )


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"candidate": {"id": "pending"}}, "hold"),
        ({"answered_topic": "usage"}, "direct_answer"),
        ({"accept": True}, "assent"),
        ({"sheet": {"status": "awaiting_review"}}, "hold"),
    ],
)
def test_optional_opening_is_skipped_without_a_model_call(fields, reason):
    from app.challenge.workflow import TurnGraph

    async def write(_):
        pytest.fail("unnecessary call")

    state = {
        "negotiation": {"sheet": {}, "reply": BODY, **fields},
        "action_id": "a",
        "creator_id": "lucia",
        "transcript": HISTORY + [{"role": "brand", "text": "I'm Lena from Harbor & Pine."}],
    }
    result = asyncio.run(TurnGraph(None, drafter=write).draft(state))
    assert result["negotiation"]["reply"] == BODY
    assert result["draft"]["skipped"] == reason
    assert not result["trace"]["model_calls"]
