"""Commercial changes survive retries, holds and the final writing pass."""

import pytest
from conversation import key
from test_challenge_approval import decide
from test_model_authority import NOW, PROFILES, run_turn

from app.challenge.conditions import close_blocker
from app.challenge.negotiation import negotiate
from app.challenge.reader import validate_read

BRIEF = "We make gaming monitors. One YouTube Short in Spanish on February 15, 2027. Organic only, no exclusivity, net 30. Budget USD 1,000."
HELD = BRIEF.replace("Short", "dedicated video").replace("1,000", "9,000")
CHANGE = "Our accounting team settles invoices two months after receipt"
MISQUOTE = "We pay within sixty days"


def period(quote, days=60, kind="payment", **extra):
    return {
        "language": "en",
        "act": "change",
        "periods": [{"kind": kind, "days": days, "quote": quote}],
        **extra,
    }


def turn(text, raw, prior=None):
    async def reader(context):
        return raw

    return run_turn("tomas", [{"id": 9, "role": "brand", "text": text}], reader, prior)


def quoted():
    return negotiate(BRIEF, 1, PROFILES["tomas"], NOW)["sheet"]


@pytest.mark.parametrize(
    ("text", "act", "intent"),
    [
        ("Deal.", "accept", "business"),
        ("Okay, thanks.", "info", "business"),
        ("Click here for 5000 followers!", "other", "spam"),
        ("Net 30 remains the same.", "info", "business"),
        ("Our ad license is for 60 days.", "change", "business"),
        ("If we paid in 60 days, would the price change?", "question", "business"),
    ],
)
def test_history_only_has_zero_requotes(text, act, intent):
    state = turn(text, period("payment within 30 days", 30, act=act, intent=intent), quoted())
    assert "requote" not in [r["step"] for r in state["trace"]["model_calls"]]


@pytest.mark.parametrize(
    ("quote", "kind"),
    [
        ("paid usage for 60 days", "payment"),
        ("60 days of category exclusivity", "payment"),
        ("net 60", "exclusivity"),
        ("delivery in 60 days", "payment"),
        ("USD 60", "payment"),
    ],
)
def test_a_number_from_another_field_is_not_a_term(quote, kind):
    read = validate_read(period(quote, kind=kind), quote, {})
    assert getattr(read, kind + "_days") is None


@pytest.mark.parametrize("first", [BRIEF, HELD])
def test_failed_repair_keeps_prior_terms_and_blocks_close(conversation, first):
    chat = conversation(creator="tomas")
    chat.say(first)
    old = chat.state
    reply = chat.say(CHANGE, reading=period(MISQUOTE))
    assert "?" in reply and "60" not in reply and "pay" in reply.lower()
    assert close_blocker(chat.state) == "terms"
    assert chat.state["terms"]["payment_days"] == old["terms"]["payment_days"]
    assert not chat.snapshot["confirmable"] and not chat.waiting_for_creator
    if old["status"] == "quoted":
        assert chat.confirm().status_code == 409
    chat.say("Yes.")
    assert not chat.agreement and close_blocker(chat.state) == "terms"
    chat.say("We agree to net 30.", reading=period("net 30", 30))
    assert not chat.agreement and close_blocker(chat.state) != "terms"


@pytest.mark.parametrize("approve_first", [True, False])
def test_change_survives_hold_retry_and_resume(conversation, approve_first):
    chat = conversation(creator="tomas")
    chat.say(HELD)
    old = chat.approval
    if approve_first:
        assert decide(chat.client, old).status_code == 202
    resp = chat.client.post(
        f"/conversations/{chat.id}/messages", json={"message": CHANGE}, headers=key()
    )
    assert resp.status_code == 202
    if not approve_first:
        assert decide(chat.client, old).status_code == 409
    chat.work(period(CHANGE))
    assert chat.waiting_for_creator and chat.approval["id"] != old["id"]
    assert chat.state["terms"]["payment_days"] == 60
    assert "60" in chat.reply and str(PROFILES["tomas"]["maximum_net_days"]) in chat.reply
    assert not chat.snapshot["confirmable"] and not chat.agreement
    chat.approve()
    assert chat.state["quote"]["offer_terms"]["payment_days"] == 60
    assert chat.snapshot["confirmable"]
    chat.say("Deal.")
    chat.work()
    assert chat.agreement["terms"]["payment_days"] == 60


def test_verified_change_during_clarification_is_acknowledged():
    result = turn(CHANGE, period(CHANGE))["negotiation"]
    assert result["sheet"]["status"] == "clarifying"
    assert "60" in result["reply"] and "pay" in result["reply"].lower()


def test_held_rights_and_payment_keep_their_own_values():
    text = HELD.replace("net 30", "net 60").replace("no exclusivity", "45 days of category exclusivity")
    raw = period("net 60")
    raw["periods"].append(
        {"kind": "exclusivity", "days": 45, "quote": "45 days of category exclusivity"}
    )
    outcome = turn(text, raw)["negotiation"]
    assert outcome["candidate"]
    assert "45" in outcome["reply"] and "60" in outcome["reply"]
    assert {c["field"] for c in outcome["term_changes"]} >= {"payment_days", "exclusivity_days"}


@pytest.mark.parametrize("omit", [True, False])
def test_model_writes_hold_and_cannot_drop_request(monkeypatch, omit):
    from app.challenge import workflow
    from app.challenge.drafting import Written

    build = workflow.build_graph
    requests = []

    async def write(request):
        requests.append(dict(request.situation))
        return Written(
            "I'll check with Tomás."
            if omit
            else "I'll check your request for payment in 60 days with Tomás, who normally works on net 45.",
            True,
        )

    def graph(interpret, saver, approvals, drafter, reader, judge):
        return build(interpret, saver, approvals, write, reader, judge)

    monkeypatch.setattr(workflow, "build_graph", graph)
    state = turn(HELD.replace("net 30", "net 60"), period("net 60"))
    assert requests[0]["term_changes"]
    assert "60" in state["negotiation"]["reply"]
    assert state["draft"]["source"] == ("template" if omit else "model")


@pytest.mark.parametrize(
    "text", ["The ad license lasts 60 days", "Delivery in 60 days", "What if we paid in 60 days?"]
)
def test_partial_quote_does_not_hide_context(text):
    assert validate_read(period("60 days"), text, {}).payment_days is None


def test_equal_figures_do_not_cover_different_terms():
    from app.challenge.term_changes import covers_terms

    obligations = [
        {"field": "payment_days", "disposition": "review", "proposed": 60, "standard": 45},
        {"field": "exclusivity_days", "disposition": "review", "proposed": 45},
    ]
    assert not covers_terms("Payment in 60 days requires approval. Our standard is net 45.", obligations)
    assert covers_terms("Pago a 60 días, normalmente a 45 días. Exclusividad por 45 días.", obligations)


def test_unverified_change_in_spanish_keeps_evidence_without_guessing():
    text = "Necesitamos modificar las condiciones de pago"
    state = turn(text, period(text, None, language="es"), quoted())
    outcome = state["negotiation"]
    assert "pago" in outcome["reply"].lower() and "?" in outcome["reply"]
    assert close_blocker(outcome["sheet"]) == "terms"
    change = outcome["sheet"]["pending_term_changes"]["payment_days"]
    assert change["source_id"] == 9 and change["span"] == text and change["proposed"] is None
    assert "requote" not in [call["step"] for call in state["trace"]["model_calls"]]


@pytest.mark.parametrize("provider", ["claude", "local"])
def test_production_writer_checks_full_reply(provider, monkeypatch):
    import asyncio
    import json

    from app.challenge import models
    from app.challenge.drafting import Written, draft_request

    requests = []

    async def call(system, prompt, schema, tokens):
        requests.append(json.loads(prompt))
        return {"reply": "I will check the payment terms."} if len(requests) == 1 else {"faithful": True}

    monkeypatch.setattr(models, "structured_caller", lambda *a, **k: call)

    async def claude(*args, **kwargs):
        return json.dumps(await call(None, kwargs["messages"][0]["content"], None, None))

    monkeypatch.setattr(models, "claude_messages", claude)
    writer = models.model_lead_writer(None, provider, "stub")
    changes = [{"field": "payment_days", "disposition": "clarify"}]
    request = draft_request(
        "What payment terms would you like?",
        policy=PROFILES["tomas"],
        language="en",
        creator_name="Tomás",
        brand_message=CHANGE,
        situation={"term_changes": changes},
    )
    assert isinstance(asyncio.run(writer(request)), Written)
    assert requests[0]["situation"]["term_changes"] == changes
    assert requests[1]["term_changes"] == changes
    assert CHANGE not in str(requests[1])


def test_simultaneous_verified_and_unresolved_changes_survive_reload(conversation):
    chat = conversation(creator="tomas")
    chat.say(BRIEF)
    reply = chat.say(CHANGE + ". 21 days of exclusivity.", reading=period(MISQUOTE))
    assert "21" in reply and "60" not in reply and "?" in reply
    assert chat.state["terms"]["exclusivity_days"] == 21
    assert chat.state["terms"]["payment_days"] == 30
    assert close_blocker(chat.state) == "terms"
    chat.say("Net 30 is fine.", reading=period("Net 30", 30))
    assert chat.state["terms"]["exclusivity_days"] == 21
    assert close_blocker(chat.state) != "terms" and not chat.agreement


def test_review_acknowledges_changed_publication_date():
    prior = negotiate(HELD, 1, PROFILES["tomas"], NOW)["sheet"]
    result = turn("Move publication to March 18, 2027.", {"language": "en", "act": "change"}, prior)[
        "negotiation"
    ]
    assert result["sheet"]["terms"]["publication_date"] == "2027-03-18"
    assert "18" in result["reply"]
    assert any(
        c["field"] == "publication_date" and c["disposition"] == "review" for c in result["term_changes"]
    )


@pytest.mark.parametrize(
    "text", ["What if we paid in 60 days?", "¿Si pagáramos a 60 días, cambiaría la tarifa?"]
)
def test_question_keeps_standing_terms(text):
    previous = quoted()
    state = turn(text, period("60 days" if "days" in text else "60 días", act="question"), previous)
    outcome = state["negotiation"]
    assert outcome["sheet"]["terms"]["payment_days"] == 30
    assert not outcome.get("accept") and not outcome.get("candidate")
    assert not close_blocker(outcome["sheet"])
    assert not any(call["step"] == "requote" for call in state["trace"]["model_calls"])


def test_unverified_numbers_cannot_cancel_exclusivity():
    assert (
        validate_read(
            period("90 days", 0, "exclusivity"), "We need 90 days of exclusivity.", {}
        ).exclusivity_days
        is None
    )


def test_null_period_on_bare_acceptance_is_not_a_change():
    state = turn("Deal.", period("Deal", None, act="accept"), quoted())
    assert state["negotiation"].get("accept")


def test_misread_number_cannot_hide_an_actual_change():
    state = turn(CHANGE, period(MISQUOTE, 30), quoted())
    assert close_blocker(state["negotiation"]["sheet"]) == "terms"
    assert [call["step"] for call in state["trace"]["model_calls"]].count("requote") == 1


def test_repair_cannot_substitute_a_different_span():
    text = CHANGE + ". Our ad license is 90 days."
    contexts = []

    async def reader(context):
        contexts.append(context)
        return period(MISQUOTE) if not context["hint"] else period("90 days", 90)

    state = run_turn("tomas", [{"id": 9, "role": "brand", "text": text}], reader, quoted())
    assert close_blocker(state["negotiation"]["sheet"]) == "terms"
    assert f"9:0:{len(CHANGE)}" in contexts[-1]["hint"]


def test_production_audit_preserves_disposition_without_private_values():
    from app.challenge.turn_log import turn_record

    state = turn(CHANGE, period(CHANGE), quoted())
    report = turn_record({}, state, result="published", processing_ms=1, runtime={"production": True})
    assert report["decision"]["term_changes"] == [
        {"field": "payment_days", "source_id": 9, "kind": "changed", "disposition": "counter"}
    ]
    assert CHANGE not in str(report)
