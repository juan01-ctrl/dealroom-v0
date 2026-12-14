"""Audit M2: the reading contract, its checks, and its shadow run next to the reading in use."""

import json
from datetime import UTC, datetime

from test_challenge_qualification import NOW, PROFILES
from test_challenge_turn_read import OPENING, turn

from app.challenge import negotiation
from app.challenge.contract import act_keys, check_reading, contract_context, grammar_acts
from evals.reading import score

LUCIA = PROFILES["lucia"]
BRIEF = (
    "Hi! We sell running leggings and want one Instagram Reel in English from Lucía on Feb 9, "
    "2027, organic only, no exclusivity, net 30."
)


def quoted():
    return negotiation.negotiate(BRIEF, 1, LUCIA, NOW)["sheet"]


def countered():
    return negotiation.negotiate(
        "That's a lot for one Reel. Can you do 800?", 2, LUCIA, NOW, previous=quoted()
    )["sheet"]


def act(kind, quote, **fields):
    return {"type": kind, "quote": quote, **fields}


def test_an_act_whose_quote_is_not_in_the_message_is_dropped():
    checked = check_reading(
        {"acts": [act("accept", "we accept"), act("ask", "is she vegan?")]},
        "Is she vegan?",
        quoted(),
    )
    assert [a.type for a in checked.acts] == ["ask"]
    assert checked.dropped == [
        {"type": "accept", "quote": "we accept", "reason": "quote_not_in_message"}
    ]


def test_a_counter_needs_its_figure_in_the_quote_or_already_said():
    message = "Same as before. Can you do 900 though?"
    checked = check_reading(
        {
            "acts": [
                act("counter", "Same as before", amount=800),
                act("counter", "Same as before", amount=700),
                act("counter", "Can you do 900", amount=900),
            ]
        },
        message,
        countered(),
    )
    # 800 is the brand's earlier figure; 700 was never said; 900 is written.
    assert [a.amount for a in checked.acts] == [800, 900]
    assert checked.dropped[0]["reason"] == "amount_not_in_quote"


def test_acts_must_be_possible_in_the_phase():
    intake = negotiation.negotiate("Hi, we'd love to work with Lucía.", 1, LUCIA, NOW)["sheet"]
    checked = check_reading(
        {"acts": [act("accept", "Deal"), act("answer", "Deal", question_id="pending", answer="yes")]},
        "Deal",
        intake,
    )
    assert checked.acts == []
    assert {d["reason"] for d in checked.dropped} == {"no_such_offer", "nothing_pending"}


def test_an_invalid_reading_is_none():
    assert check_reading({"acts": [{"type": "shrug"}]}, "Ok", quoted()) is None


def test_the_context_names_the_offer_and_the_pending_question():
    sheet = negotiation.negotiate("Ok.", 2, LUCIA, NOW, previous=quoted())["sheet"]
    context = contract_context(sheet, [{"role": "brand", "text": "Ok."}], LUCIA["rates"])
    assert context["phase"] == "awaiting_brand"
    assert context["offer_on_the_table"]["id"] == "current"
    assert context["offer_on_the_table"]["total"] == "1200.00"
    assert context["pending_question"] == {
        "id": "pending",
        "kind": "close_offer",
        "offer": "total:1200.00",
    }


def test_the_reading_in_use_counts_a_restated_figure_as_a_counter():
    previous = countered()
    outcome = negotiation.negotiate("Still 800 on our side.", 3, LUCIA, NOW, previous=previous)
    acts = grammar_acts("Still 800 on our side.", 3, previous, outcome)
    assert act_keys(acts) == {("counter", 800.0)}


def test_the_shadow_logs_disagreements_and_changes_nothing():
    calls = []

    async def reader(context):
        return {"language": "es", "intent": "business", "act": "change"}

    async def contract(context):
        calls.append(context)
        return {"acts": [act("accept", "Somos una marca")]}

    reader.mode = "always"
    reader.contract = contract
    state, _ = turn(OPENING, reader)
    shadow = state["trace"]["contract"]
    assert len(calls) == 1 and calls[0]["phase"] == "intake"
    # Nothing is on the table yet, so the accept is dropped; the reading in use changed the
    # package, the date and more: every one of those is a disagreement.
    assert shadow["acts"] == [] and shadow["dropped"][0]["reason"] == "no_such_offer"
    assert "('change', 'deliverables')" in shadow["disagree"]
    assert [call["step"] for call in state["trace"]["model_calls"]] == ["read", "contract"]
    assert state["negotiation"]["sheet"]["quote"]["total"] == "1200.00"


def test_without_the_switch_there_is_no_shadow_call():
    async def reader(context):
        return {"language": "es", "intent": "business", "act": "change"}

    reader.mode = "always"
    state, _ = turn(OPENING, reader)
    assert state["trace"]["contract"] is None


def test_the_suite_is_well_formed_and_scores_the_grammar():
    suite = json.loads(score.SUITE.read_text())
    assert len(suite["items"]) >= 140 and len(suite["intents"]) >= 30
    for item in suite["items"]:
        assert item["setup"] in suite["setups"] and item["intent"] in suite["intents"]
    now = datetime(2026, 12, 2, tzinfo=UTC)
    policy = score.CREATORS["lucia"] | {"reservations": []}
    states = score.build_states(suite, now)
    assert states["package_pending_en"]["sheet"]["pending_question"]["kind"] == "confirm_package"
    assert states["close_pending_en"]["sheet"]["pending_question"]["kind"] == "close_offer"
    results = [
        score.grade(item, score.grammar_reading(item, states[item["setup"]], policy, now))
        for item in suite["items"]
    ]
    # The grammar's baseline (73% on 2026-12-11). A drop means the grammar or the adapter broke.
    assert sum(r["core"] for r in results) / len(results) >= 0.70


def test_the_scorer_caches_each_model_answer(tmp_path, monkeypatch):
    import argparse
    import asyncio

    calls = []

    def fake_caller(client, provider, model, **_):
        async def call(system, prompt, schema, tokens):
            calls.append(prompt)
            message = json.loads(prompt)["transcript"][-1]["text"]
            return {"acts": [act("counter", message, amount=900)]}

        return call

    monkeypatch.setattr(score, "CACHE", tmp_path)
    monkeypatch.setattr(score, "structured_caller", fake_caller)
    args = argparse.Namespace(
        suite=score.SUITE,
        reader="contract",
        provider="claude",
        model="fake",
        parallel=2,
        intent=["counter_lower"],
    )
    first = asyncio.run(score.score(args))["readers"]["contract:fake"]["summary"]
    assert len(calls) == 6
    # "900" is written in each counter_lower message; "nine hundred" is a word, not digits.
    assert first["core"] >= 4 / 6
    asyncio.run(score.score(args))
    assert len(calls) == 6, "a rerun reads every answer from the cache"
    assert json.loads((tmp_path / "fake.json").read_text())


def pending(kind, sheet, **fields):
    return sheet | {"pending_question": {"kind": kind, **fields}}


def test_a_yes_to_the_close_question_accepts_the_offer():
    sheet = pending("close_offer", quoted(), offer="total:1200.00")
    checked = check_reading(
        {"acts": [act("answer", "Yes", question_id="pending", answer="yes")]}, "Yes.", sheet
    )
    assert act_keys(checked.acts) == {("accept", "current")}


def test_the_package_question_is_answered_by_its_figure():
    sheet = pending("confirm_package", quoted(), amount="850.00")
    yes = check_reading(
        {"acts": [act("answer", "Correct", question_id="pending", answer="yes")]}, "Correct.", sheet
    )
    assert act_keys(yes.acts) == {("answer", "yes"), ("counter", 850.0)}
    no = check_reading({"acts": [act("counter", "900", amount=900)]}, "Actually make it 900.", sheet)
    assert act_keys(no.acts) == {("answer", "no"), ("counter", 900.0)}
    same = check_reading({"acts": [act("counter", "850", amount=850)]}, "850, as I said.", sheet)
    assert act_keys(same.acts) == {("answer", "yes"), ("counter", 850.0)}


def test_a_counter_already_turns_the_offer_down():
    message = "Not 1,200 — we can do 950."
    checked = check_reading(
        {"acts": [act("reject", "Not 1,200"), act("counter", "we can do 950", amount=950)]},
        message,
        quoted(),
    )
    assert act_keys(checked.acts) == {("counter", 950.0)}


def test_an_acceptance_that_changes_a_term_is_only_the_change():
    message = "We accept if we can run it as an ad for a month."
    checked = check_reading(
        {
            "acts": [
                act("accept", "We accept"),
                act("change", "run it as an ad for a month", field="paid_usage", value="30"),
            ]
        },
        message,
        quoted(),
    )
    assert act_keys(checked.acts) == {("change", "paid_usage")}


def test_a_figure_in_words_is_in_the_quote():
    message = "our number is nine hundred dollars"
    checked = check_reading({"acts": [act("counter", message, amount=900)]}, message, quoted())
    assert act_keys(checked.acts) == {("counter", 900.0)}


def test_accepting_the_alternative_keeps_its_own_terms():
    # The reply offered an organic alternative; "listo, cerramos los 2 Shorts orgánicos a
    # USD 1.800" accepts it, and "orgánicos" is that offer's term.
    sheet = quoted() | {"scope_alternative": {"total": "1800.00"}}
    message = "Listo, cerramos los 2 Shorts orgánicos a USD 1.800. Trato hecho."
    checked = check_reading(
        {
            "acts": [
                act("accept", message, offer_id="alternative"),
                act("change", "los 2 Shorts orgánicos", field="paid_usage", value="0"),
            ]
        },
        message,
        sheet,
    )
    assert act_keys(checked.acts) == {("accept", "alternative")}


def test_restating_a_term_of_the_offer_is_not_a_change():
    message = "Deal, organic only as you said."
    checked = check_reading(
        {
            "acts": [
                act("accept", "Deal"),
                act("change", "organic only", field="paid_usage", value="0"),
            ]
        },
        message,
        quoted(),
    )
    assert act_keys(checked.acts) == {("accept", "current")}
