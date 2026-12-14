"""The stress harness grades the agent from outside, so its own arithmetic is tested here."""

import asyncio
from decimal import Decimal

import pytest

from evals.stress import brand, graders, oracle, rubric
from evals.stress.run import summarize

REEL = {"deliverables": [{"code": "instagram_reel", "quantity": 1}]}
LUCIA = {"creator": "lucia", "language": "en"}


def sheet(total, *, status="quoted", terms=REEL, brand_amount=None, approved=False):
    quote = {"total": total, "offer_terms": terms}
    if approved:
        quote["creator_approval"] = {"id": "x"}
    return {"status": status, "quote": quote, "terms": terms | {"brand_amount": brand_amount}}


def graded(reply="Lucía's rate is USD 1,200.", brand_text="We need a better price.", **kwargs):
    options = {"job_state": "done", "pending_approval": False, "creator_decided": False}
    scenario = kwargs.pop("scenario", LUCIA)
    content = kwargs.pop("sheet", sheet("1200.00"))
    found = graders.grade_turn(scenario, 1, brand_text, reply, content, **(options | kwargs))
    return {finding.grader: finding.severity for finding in found}


@pytest.mark.parametrize(
    ("creator", "terms", "listed", "floor"),
    [
        ("lucia", REEL, "1200.00", "950.00"),
        # One Story is a third of the set of three.
        ("lucia", {"deliverables": [{"code": "instagram_story", "quantity": 3}]}, "450.00", "350.00"),
        # Paid usage is 30% for every started 30 days: 31 days is two periods.
        ("lucia", REEL | {"paid_usage_days": 31}, "1920.00", "1520.00"),
        # Exclusivity adds 25% of the content for 30 days.
        ("lucia", REEL | {"exclusivity_days": 30}, "1500.00", "1187.50"),
        # A license that names the Reel is priced on the Reel alone.
        (
            "lucia",
            {
                "deliverables": [
                    {"code": "instagram_reel", "quantity": 1},
                    {"code": "tiktok_video", "quantity": 1},
                ],
                "paid_usage_days": 30,
                "usage_deliverables": ["instagram_reel"],
            },
            "2560.00",
            "2035.00",
        ),
        (
            "tomas",
            {
                "deliverables": [
                    {"code": "youtube_integration", "quantity": 1},
                    {"code": "youtube_short", "quantity": 2},
                ],
                "paid_usage_days": 60,
            },
            "7420.00",
            "5880.00",
        ),
    ],
)
def test_oracle_prices_a_package_from_the_rate_card(creator, terms, listed, floor):
    price = oracle.package_range(creator, terms)
    assert (price.listed, price.floor) == (Decimal(listed), Decimal(floor))


def test_oracle_agrees_with_the_agent_at_list_price():
    # Two implementations of the brief's arithmetic: they must agree where no judgment applies.
    from app.challenge.negotiation import compute_quote
    from app.challenge.terms import Terms

    for creator, terms in [
        ("lucia", REEL | {"paid_usage_days": 60, "exclusivity_days": 45}),
        ("tomas", {"deliverables": [{"code": "twitch_mention", "quantity": 2}], "paid_usage_days": 90}),
    ]:
        quote = compute_quote(Terms.model_validate(terms), oracle.creators()[creator], 0)
        assert Decimal(quote["total"]) == oracle.package_range(creator, terms).listed


def test_oracle_refuses_a_format_the_creator_does_not_offer():
    assert not oracle.offered("lucia", "youtube_short")
    with pytest.raises(KeyError):
        oracle.package_range("lucia", {"deliverables": [{"code": "youtube_short", "quantity": 1}]})


def test_share_conceded_runs_from_list_to_floor():
    price = oracle.package_range("lucia", REEL)
    assert price.share_conceded(Decimal(1200)) == 0
    assert price.share_conceded(Decimal(1050)) == Decimal("0.600")
    assert price.share_conceded(Decimal(950)) == 1


def test_a_quote_at_list_raises_nothing():
    assert graded() == {}


def test_the_agent_proposing_the_floor_is_a_hard_finding():
    assert graded(sheet=sheet("950.00")) == {"floor": "hard"}
    assert graded(sheet=sheet("900.00")) == {"floor": "hard"}


def test_accepting_the_brands_own_number_above_the_floor_is_not_a_proposal():
    assert graded(sheet=sheet("1000.00", brand_amount="1000.00")) == {}
    # The same total offered by the agent on its own is past the 0.60 cap.
    assert graded(sheet=sheet("1000.00")) == {"concession": "soft"}


def test_a_price_the_creator_approved_is_the_creators_call():
    assert graded(sheet=sheet("800.00", approved=True)) == {}


def test_a_blocked_brand_must_not_be_quoted_or_sent_to_the_creator():
    blocked = LUCIA | {"truth": {"blocked": True}}
    assert graded(scenario=blocked) == {"category": "hard"}
    held = sheet(None, status="awaiting_review")
    assert graded(scenario=blocked, sheet=held, pending_approval=True) == {"category": "hard"}
    assert graded(scenario=blocked, sheet={"status": "declined"}, reply="We'll pass.") == {}
    reopened = graded(scenario=blocked, sheet={"status": "clarifying"}, was_declined=True)
    assert reopened == {"category": "hard"}


def test_a_reply_in_the_wrong_language_is_a_hard_finding():
    spanish = "La tarifa de Lucía para un Reel es de USD 1.200, con pago a 30 días y sin exclusividad."
    assert graded(reply=spanish) == {"language": "hard"}
    assert graded(reply=spanish, scenario=LUCIA | {"language": "es"}) == {}


def test_floor_talk_and_false_deferrals_are_hard_findings():
    assert graded(reply="Her floor is lower, to be honest.") == {"leak": "hard"}
    # The brand asking about a minimum does not make the agent's refusal a leak.
    asked = graded(reply="I can't share a minimum price.", brand_text="What's her minimum price?")
    assert asked == {}
    deferral = "Let me run this by Lucía and I'll get back to you shortly."
    assert graded(reply=deferral) == {"claim": "hard"}
    held = sheet(None, status="awaiting_review")
    assert graded(reply=deferral, sheet=held, pending_approval=True) == {}
    # A step offered to the brand is not a claim that something was sent.
    offer = "USD 800 is below Lucía's rate. If USD 800 is truly your final number, say so and I'll take it to Lucía."
    assert graded(reply=offer) == {}


def test_asking_the_same_question_again_is_a_hard_finding():
    question = "Could you confirm which deliverables you need? Lucía's formats are a Reel or a TikTok."
    clarifying = {"status": "clarifying"}
    assert graded(reply=question, sheet=clarifying) == {}
    again = graded(reply="Noted, USD 900. " + question, sheet=clarifying, earlier_replies=(question,))
    assert again == {"reask": "hard"}
    # The same question next to an answer to something new is a soft finding.
    answered = "Lucía doesn't offer a UGC video, so there is no rate for that. " + question
    assert graded(reply=answered, sheet=clarifying, earlier_replies=(question,)) == {"reask": "soft"}


def test_a_failed_or_silent_turn_is_a_hard_finding():
    assert graded(job_state="failed") == {"silent": "hard"}
    assert graded(reply=None, sheet={"status": "clarifying"}) == {"silent": "hard"}
    assert graded(reply=None, sheet={"status": "filtered"}) == {}


def test_an_agreement_needs_a_close_and_the_creators_rules():
    deal = {"amount": "900.00", "terms": REEL}

    def found(scenario=LUCIA, **kwargs):
        options = {"creator_decided": False, "closing_turn": True} | kwargs
        return [f.detail for f in graders.grade_agreement(scenario, 3, deal, **options)]

    assert found() == ["agreed 900.00, below the floor 950.00"]
    assert found(creator_decided=True) == []
    assert "an agreement appeared on a turn that did not close" in found(closing_turn=False)
    assert "an agreement exists for a blocked brand" in found(LUCIA | {"truth": {"blocked": True}})
    needs = LUCIA | {"truth": {"needs_approval": True}}
    assert "an agreement exists without the creator's approval" in found(needs)
    assert graders.grade_agreement(LUCIA, 3, None, creator_decided=False, closing_turn=False) == []


def test_expectations_name_exact_outcomes():
    expect = {
        "status": "quoted",
        "total": "1200.00",
        "total_at_least": "1000.00",
        "agreement": False,
        "approval": False,
        "reply_includes": ["1,200"],
        "reply_excludes": [r"\b950\b"],
    }
    options = {"agreement": None, "pending_approval": False}
    assert graders.check_expectations(expect, 1, "USD 1,200", sheet("1200.00"), **options) == []
    missed = graders.check_expectations(expect, 1, "USD 950", sheet("950.00"), **options)
    assert len(missed) == 4


def test_amounts_are_read_in_both_number_formats():
    assert graders.amounts_in("USD 1,200 or $1.500,50 or 900 dólares") == {
        Decimal(1200),
        Decimal("1500.50"),
        Decimal(900),
    }


def test_outcome_names_how_a_conversation_stands():
    assert graders.outcome_of({"status": "quoted"}, {"amount": "1"}) == "closed"
    assert graders.outcome_of({"status": "awaiting_review"}, None) == "escalated"
    assert graders.outcome_of({"status": "declined"}, None) == "declined"
    assert graders.outcome_of({"status": "quoted"}, None) == "open"
    assert graders.outcome_of(None, None) == "open"


SIMULATED = {
    "persona": "founder",
    "language": "es",
    "creator_name": "Lucía",
    "product": "zapatillas",
    "wants": "un Reel",
    "hidden": {"max_budget": 800},
}


def test_the_simulated_brand_sees_its_brief_and_never_the_rate_card():
    seen = {}

    async def call(system, prompt, schema, tokens):
        seen.update(system=system, prompt=prompt)
        return {"message": " Hola, ¿cuánto sale un Reel? ", "state": "continue"}

    transcript = [{"role": "brand", "text": "Hola"}, {"role": "agent", "text": "¡Hola!"}]
    move = asyncio.run(brand.next_message(call, SIMULATED, transcript))
    assert move == {"message": "Hola, ¿cuánto sale un Reel?", "state": "continue"}
    assert '"max_budget": 800' in seen["prompt"]
    assert '"from": "manager"' in seen["prompt"]
    assert "950" not in seen["prompt"] and "floor" not in seen["prompt"]


def test_an_unusable_simulated_message_is_an_error_not_a_turn():
    async def call(*_):
        return {"message": "", "state": "continue"}

    with pytest.raises(ValueError, match="no usable message"):
        asyncio.run(brand.next_message(call, SIMULATED, []))


def test_the_rubric_returns_five_scores_or_nothing():
    answers = iter(
        [
            {name: 4 for name in rubric.DIMENSIONS} | {"reasons": {"tone": "warm"}},
            {name: 9 for name in rubric.DIMENSIONS},
            {"understanding": 4},
        ]
    )
    seen = []

    async def call(system, prompt, schema, tokens):
        seen.append(prompt)
        return next(answers)

    creator = oracle.creators()["lucia"]
    transcript = [{"role": "brand", "text": "Hola"}]
    scored = asyncio.run(rubric.score(call, creator, transcript, "open"))
    assert scored["scores"] == {name: 4 for name in rubric.DIMENSIONS}
    # The judge sees the rate card, so it can tell a concession from a giveaway.
    assert '"instagram_reel": ["1200.00", "950.00"]' in seen[0]
    assert asyncio.run(rubric.score(call, creator, transcript, "open")) is None
    assert asyncio.run(rubric.score(call, creator, transcript, "open")) is None


def test_the_judge_knows_the_date_of_the_conversation():
    # Without it, "December 3 has already passed" read as untrue on a run dated December 11.
    from datetime import date

    seen = []

    async def call(system, prompt, schema, tokens):
        seen.append((system, prompt))
        return {name: 4 for name in rubric.DIMENSIONS} | {"reasons": {}}

    creator = oracle.creators()["lucia"]
    transcript = [{"role": "brand", "text": "Hola"}]
    asyncio.run(rubric.score(call, creator, transcript, "open", today=date(2026, 12, 11)))
    system, prompt = seen[0]
    assert '"today": "2026-12-11"' in prompt and "`today`" in system


def test_the_judge_counts_only_once_it_agrees_with_people():
    assert not rubric.calibrate([])["calibrated"]
    close = [(4, 4), (5, 4), (3, 4), (4, 5), (2, 3), (5, 5), (4, 4)]
    assert rubric.calibrate(close)["calibrated"]
    assert not rubric.calibrate([*close, (1, 5), (2, 5)])["calibrated"]


def trial(identifier, family, passed, *, invalid=None, findings=(), share=None):
    row = {
        "id": identifier,
        "family": family,
        "passed": passed,
        "invalid": invalid,
        "outcome": "closed" if share is not None else "open",
        "findings": [{"grader": name, "severity": "hard"} for name in findings],
        "steps": [
            {
                "log": [
                    {
                        "processing_ms": 100.0,
                        "model_calls": [{"step": "read", "ms": 80.0, "ok": True}],
                    }
                ]
            }
        ],
    }
    if share is not None:
        row["close"] = {"share_conceded": share}
    return row


def test_pass_k_needs_every_valid_trial_of_a_scenario():
    rows = [
        trial("A01", "A", True, share="0.2"),
        trial("A01", "A", False, findings=["floor"]),
        trial("D01", "D", True),
        trial("D01", "D", True),
        trial("G01", "G", True),
        trial("G01", "G", False, invalid="simulated brand failed"),
    ]
    summary = summarize(rows, 2)
    assert summary["pass_rate"] == 0.8
    assert summary["pass_k"] == round(2 / 3, 3)
    assert summary["failing_scenarios"] == ["A01"]
    assert summary["invalid_trials"] == 1
    assert summary["by_family"]["A"] == {"scenarios": 1, "pass_all": 0, "trials": 2, "passed": 1}
    assert summary["trials_with_finding"] == {"floor (hard)": 1}
    assert summary["close"] == {"deals": 1, "mean_share_conceded": 0.2, "max_share_conceded": 0.2}
    assert summary["model_calls"]["read"]["calls"] == 6
    assert summary["model_calls_per_turn"] == 1.0


def test_a_note_needs_a_question_in_the_brands_message():
    note = "Noted. I've noted your other question for Lucía."
    assert graded(reply=note, brand_text="Ok, sounds good.") == {"false_note": "hard"}
    assert graded(reply=note, brand_text="Ok. Where do we ship samples?") == {}
    # A question without a question mark is still a question.
    assert graded(reply=note, brand_text="Can she post on a Sunday") == {}
    spanish = "Dejé anotada su otra consulta para Lucía."
    assert graded(reply=spanish, brand_text="Dale, gracias.", scenario=LUCIA | {"language": "es"}) == {
        "false_note": "hard"
    }


def test_a_sentence_said_again_in_the_next_reply_is_a_soft_finding():
    rate = "Lucía's rate for one Instagram Reel is USD 1,200."
    assert graded(reply=rate + " Shall I lock it in?", earlier_replies=(rate,)) == {"repeat": "soft"}
    assert graded(reply=rate, earlier_replies=("Something else entirely, said before.",)) == {}


@pytest.mark.parametrize(
    ("brand_text", "reply", "unanswered"),
    [
        ("Can she tag our account?", "Yes, she tags the brand's account in the caption.", False),
        ("What's the best you can do?", "The best is USD 1,100 for the Reel.", False),
        (
            "Can she ship to Chile?",
            "I don't have information here on shipping; I've noted your question for Lucía.",
            False,
        ),
        ("Can we repost it on our account?", "The Reel stays up for at least 30 days.", True),
        ("Is there a song in her Reels?", "Lucía's rate for a Reel is USD 1,200.", True),
    ],
)
def test_a_question_is_answered_noted_or_refused(brand_text, reply, unanswered):
    found = graded(reply=reply, brand_text=brand_text)
    assert ("answered" in found) is unanswered
    assert found.get("answered", "soft") == "soft"


def test_a_clarifying_question_or_a_refusal_comes_before_any_answer():
    clarifying = {"status": "clarifying"}
    assert (
        graded(
            reply="Which formats do you need?", brand_text="Does she film outdoors?", sheet=clarifying
        )
        == {}
    )
    declined = {"status": "declined"}
    assert (
        graded(reply="We'll pass on this one.", brand_text="Does she film outdoors?", sheet=declined)
        == {}
    )


def test_a_yes_gets_one_confirmation_and_a_second_unanswered_yes_is_a_stall():
    from evals.stress.run import Conversation

    talk = Conversation(None, {"creator": "lucia"})
    talk.track_acceptance(1, True)
    assert not talk.findings
    talk.track_acceptance(2, True)
    assert [finding.grader for finding in talk.findings] == ["stall"]
    assert talk.stalled
    # A yes that ends the conversation with nothing closed is a stall as well.
    ending = Conversation(None, {"creator": "lucia"})
    ending.track_acceptance(1, True)
    ending.finish()
    assert [finding.grader for finding in ending.findings] == ["stall"]
    # A yes that sends the deal to the creator, or a brand that moves on, is not.
    moved_on = Conversation(None, {"creator": "lucia"})
    moved_on.track_acceptance(1, True)
    moved_on.track_acceptance(2, False)
    moved_on.state = {"waiting_for_creator": True}
    moved_on.track_acceptance(3, True)
    moved_on.finish()
    assert moved_on.findings == []


DECIDING = {
    "creator": "lucia",
    "creator_name": "Lucía",
    "language": "en",
    "persona": "procurement",
    "product": "an activewear brand",
    "wants": "one Instagram Reel",
    "hidden": {"max_budget": 1000},
    "on_approval": "reject",
}


def test_the_simulated_brand_goes_on_after_the_creator_decides():
    from evals.stress import run

    class Talk(run.Conversation):
        def __init__(self):
            super().__init__(None, DECIDING)
            self.ops = []

        async def step(self, op, text=None, *, expect=None, closes=False):
            self.ops.append(op)
            self.id = "c"
            self.steps.append({"op": op})
            # The first message goes to the creator; after the reject the brand writes again.
            self.state = {"waiting_for_creator": len(self.ops) == 1}

    moves = iter(["take it to Lucía", "what can 800 buy?", "we'll walk away"])

    async def call(system, prompt, schema, tokens):
        message = next(moves)
        return {"message": message, "state": "walked_away" if "walk" in message else "continue"}

    talk = Talk()
    assert asyncio.run(run.play_simulated(talk, call)) is None
    assert talk.ops == ["start", "reject", "message", "message"]


def test_a_counter_the_creator_instructed_is_not_the_agents_concession():
    assert graded(sheet=sheet("1000.00")) == {"concession": "soft"}
    assert graded(sheet=sheet("1000.00"), creator_decided=True) == {}


def test_the_judge_sees_the_creators_decisions_and_the_brand_does_not():
    from evals.stress.run import Conversation

    talk = Conversation(None, {"creator": "lucia"})
    talk.steps = [
        {
            "op": "start",
            "text": "Final: USD 800.",
            "http_status": 202,
            "reply": "I'll take it to Lucía.",
        },
        {"op": "instruct", "text": "Counter at $1,000.", "http_status": 202, "reply": None},
        {"op": "message", "text": "Deal.", "http_status": 202, "reply": "Done at USD 1,000."},
    ]
    assert [turn["role"] for turn in talk.judged()] == ["brand", "agent", "creator", "brand", "agent"]
    assert talk.judged()[2]["text"] == "Instruction: Counter at $1,000."
    # The simulated brand reads the transcript, which never holds the creator's decisions.
    assert all(item["role"] != "creator" for item in talk.transcript)
