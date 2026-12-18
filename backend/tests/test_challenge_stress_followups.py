"""Adversarial paraphrases and transitions discovered outside the core scenarios."""

import json
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_challenge_approval import run
from test_challenge_close import INTERPRET, confirm, headers, open_offer, snapshot
from test_challenge_qualification import BASE, NOW, decide

from app.challenge.terms import acceptance_target
from evals.challenge import FIXTURES, comparisons, materialize


def quoted():
    return decide(BASE + " Budget USD 950.")["sheet"]


@pytest.mark.parametrize(
    "message",
    [
        "We accept at 900 dollars.",
        "Aceptamos en 900 dólares.",
        "We accept USD 0.",
        "We accept $0.",
        "Confirmed, 900 dollars.",
    ],
)
def test_unparsed_named_price_does_not_authorize_a_close(message):
    assert acceptance_target(message, quoted()) is None


@settings(max_examples=120, deadline=None)
@given(
    st.integers(min_value=0, max_value=119999),
    st.sampled_from(("USD {amount}", "${amount}", "{amount} dollars", "{amount} dólares")),
)
def test_a_named_total_below_the_offer_cannot_accept_it(cents, format_amount):
    amount = f"{cents // 100:,}.{cents % 100:02}"
    message = "We accept at " + format_amount.format(amount=amount) + "."
    assert acceptance_target(message, quoted()) is None


@pytest.mark.parametrize(
    "message",
    [
        "We won't withdraw our offer.",
        "If we withdraw our offer, can we restart later?",
        "Please don't cancel the campaign.",
        "If we cancel the campaign, do you charge a fee?",
        "No vamos a cancelar la campaña.",
    ],
)
def test_withdrawal_mentions_do_not_withdraw_the_offer(message):
    assert decide(message, previous=quoted())["sheet"]["status"] == "quoted"


@pytest.mark.parametrize(
    "message",
    [
        "Reject this offer.",
        "Decline the amendment.",
        "We’ll pass on the amendment.",
        "Please cancel the amendment.",
        "Rechazamos esta propuesta.",
        "Thanks for the quick answer, but we've decided to go with another creator for this one.",
    ],
)
def test_explicit_withdrawal_ends_only_the_current_negotiation(message):
    amendment = quoted() | {"baseline_frozen": True}
    outcome = decide(message, previous=amendment)
    assert outcome["sheet"]["status"] == "withdrawn"
    assert outcome["sheet"]["quote"] is None
    assert "original agreement" in outcome["reply"] or "acuerdo original" in outcome["reply"]


@pytest.mark.parametrize(
    "message",
    [
        "Can you do 900 each?",
        "Can you do 900 or 1000?",
        "How about 1000–1200?",
        "How about 1000-1200?",
        "Can you do 900? We can do 1000.",
        "¿Podrías hacerlo por 1000 a 1200?",
    ],
)
def test_bare_counters_with_a_range_or_unit_never_set_the_budget(message):
    before = quoted()
    outcome = decide(message, previous=before)
    after = outcome["sheet"]
    # The figure is asked about; the standing offer is not dropped for it.
    assert after["status"] == "quoted"
    assert after["quote"]["total"] == before["quote"]["total"]
    assert after["terms"]["brand_amount"] == "950.00"
    assert "brand_amount" in after["unresolved"]
    assert "budget" in outcome["reply"] or "presupuesto" in outcome["reply"]


@pytest.mark.parametrize(
    "message",
    [
        "We'll take the alternative at USD 100.",
        "We'll take the alternative with two Instagram Reels.",
        "We'll take the alternative in Spanish.",
    ],
)
def test_accepting_an_alternative_with_different_terms_does_not_select_it(message):
    sheet = quoted()
    terms = sheet["quote"]["offer_terms"] | {"content_language": "en", "paid_usage_days": 0}
    sheet["scope_alternative"] = {"offer_terms": terms, "total": "1000.00"}
    assert acceptance_target(message, sheet) is None
    assert acceptance_target("We'll take the alternative.", sheet) == "alternative"


def test_price_objections_and_rejection_leave_the_recorded_agreement_intact(approval_chat):
    client, _, worker, _ = approval_chat
    parent = open_offer(client, worker)
    assert confirm(client, parent).status_code == 202
    original = snapshot(client, parent)["agreement"]

    def send(conversation, message, key=None):
        result = client.post(
            f"/conversations/{conversation}/messages", json={"message": message}, headers=headers(key)
        )
        assert result.status_code == 202, result.text
        return result.json()

    child = send(parent, "Add 60 days of worldwide paid usage.")["conversation_id"]
    run(worker, INTERPRET)
    published = snapshot(client, child)["deal"]
    replies = []
    for message in ("That is too much", "lower price please", "No, I can't afford that"):
        queued = send(child, message)
        assert snapshot(client, child)["pending_action_id"] == queued["action_id"]
        run(worker, INTERPRET)
        view = snapshot(client, child)
        assert view["pending_action_id"] is None
        assert view["deal"] == published
        replies.append(view["messages"][-1]["text"])
    assert len(set(replies)) == len(replies)
    assert "original agreement" in replies[-1]
    assert snapshot(client, parent)["agreement"] == original

    key = str(uuid4())
    rejected = send(child, "Reject this offer", key)
    run(worker, INTERPRET)
    assert send(child, "Reject this offer", key) == rejected
    assert snapshot(client, child)["deal"]["status"] == "withdrawn"
    assert snapshot(client, parent)["agreement"] == original
    assert snapshot(client, parent)["active_amendment_conversation_id"] is None
    assert send(parent, "Add 30 days of worldwide paid usage.")["conversation_id"] != child


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("That is too much", "What total would work for you?"),
        ("lower price please", "smaller scope"),
        ("No, I can't afford that", "original agreement"),
        ("No nos alcanza el presupuesto", "acuerdo original"),
    ],
)
def test_budget_feedback_replies_without_replacing_the_quote(message, expected):
    current = quoted() | {"baseline_frozen": True}
    if message.startswith("No nos"):
        current["reply_language"] = "es"

    outcome = decide(message, previous=current)

    assert outcome["preserve_offer"]
    assert outcome["sheet"]["quote"] == current["quote"]
    assert expected in outcome["reply"]


def test_below_quote_acceptance_does_not_record_an_agreement(approval_chat):
    client, _, worker, _ = approval_chat
    conversation = open_offer(client, worker)
    for message in ("We accept at 900 dollars.", "We accept USD 0."):
        result = client.post(
            f"/conversations/{conversation}/messages", json={"message": message}, headers=headers()
        )
        assert result.status_code == 202
        run(worker, INTERPRET)
        assert snapshot(client, conversation)["agreement"] is None


def test_category_exclusivity_above_the_limit_reaches_creator_review():
    source = BASE.replace("no exclusivity", "90 days of category exclusivity") + " Budget USD 1,800."
    after = decide(source)
    assert after["sheet"]["status"] == "awaiting_review"
    assert after["candidate"]["terms"]["exclusivity_days"] == 90
    assert "exclusivity_limit" in after["candidate"]["reasons"]


def test_trailing_quoted_email_cannot_replace_live_terms_or_trigger_a_block():
    live = BASE + " Budget USD 1,000."
    incoming = live + "\n\n> We used to sell alcohol; the other budget was USD 25,000.\n"
    after = decide(incoming)
    assert after["sheet"]["status"] == "quoted"
    assert after["sheet"]["terms"]["brand_amount"] == "1000.00"
    assert after["sheet"]["terms"]["category"] == "fitness_apparel"
    assert all(evidence["text"] in live for evidence in after["sheet"]["evidence"].values())


def test_two_token_raises_do_not_unlock_the_final_concession():
    sheet = decide(BASE + " Budget USD 800.")["sheet"]
    for message in ("We can do USD 820.", "OK, USD 840."):
        sheet = decide(message, previous=sheet)["sheet"]
    assert sheet["quote"]["total"] == "1125.00"
    # A number near the floor is countered at the deepest share or above, never at the floor.
    near = decide("We can do USD 940.", previous=sheet)["sheet"]
    assert near["quote"]["total"] == "1100.00"


def test_fine_with_an_exact_price_closes_only_the_displayed_offer():
    sheet = quoted()
    assert acceptance_target("Fine, USD 1,200.", sheet) == "offer"
    assert acceptance_target("Fine, USD 1,100.", sheet) is None
    assert acceptance_target("Fine, USD 1,200 if you add a Story.", sheet) is None
    assert acceptance_target("Fine, USD 1,200?", sheet) is None


_STRESS_CASES = materialize(json.loads(FIXTURES["stress"].read_text()), NOW.date())["cases"]


@pytest.mark.parametrize(
    "case",
    [
        case
        for case in _STRESS_CASES
        if case["id"] in {"S01", "S02", "S03", "S04", "S05", "S06", "S08", "S10", "S11", "S12", "S14"}
    ],
    ids=lambda case: case["id"],
)
def test_deterministic_stress_fixtures(case):
    previous = None
    for step in case["steps"]:
        target = acceptance_target(step["text"], previous)
        if target == "offer" and step["expect"].get("agreement.amount"):
            # The durable commit is exercised separately through PostgreSQL.
            assert previous["quote"]["total"] == step["expect"]["agreement.amount"]
            continue
        assert target not in {"offer", "offer_at_brand_amount"}
        outcome = decide(step["text"], profile=case["creator"], previous=previous)
        previous = outcome["sheet"]
        candidate = outcome["candidate"]
        actual = {
            "deal": previous,
            "agreement": None,
            "waiting_for_creator": bool(candidate),
            "approval": {"action": "offer", "candidate": candidate} if candidate else None,
        }
        checks = comparisons(actual, step["expect"], step.get("includes", {}), step.get("differs"))
        assert all(check["passed"] for check in checks), checks


@pytest.mark.parametrize(
    "message",
    ["> Deal.", "> We accept USD 1,200.", "Thanks for the email.\n\n> Deal."],
)
def test_quoted_assent_cannot_close_the_current_offer(message):
    assert acceptance_target(message, quoted()) is None


def test_live_assent_uses_the_published_price_instead_of_the_quoted_thread():
    message = "Deal.\n\n> Our earlier budget was USD 900."
    assert acceptance_target(message, quoted()) == "offer"


def test_amendment_can_extend_usage_and_keep_the_original_exclusivity():
    from app.challenge.terms import Terms, term_patch

    current = Terms.model_validate(quoted()["quote"]["offer_terms"]).model_copy(
        update={"paid_usage_days": 60, "usage_territory": "worldwide", "usage_channel": "direct"}
    )
    patch, unresolved = term_patch(
        "We’d like to extend paid usage from 60 to 90 days, worldwide, from our brand’s account, "
        "for the full package. Keep the original Reel, publication date, language, exclusivity "
        "and payment terms.",
        current=current,
    )
    assert patch["paid_usage_days"][0] == 90
    assert "exclusivity_days" not in patch
    assert not unresolved

    _, unresolved = term_patch("Keep the original Reel and add exclusivity.", current=current)
    assert unresolved == {"exclusivity_days"}


def test_exact_counter_after_a_range_clarification_uses_the_published_price_stage():
    opening = decide(BASE + " Budget USD 850.")["sheet"]
    question = decide("How about 900–1,100?", previous=opening)["sheet"]
    # The range is asked about; the standing offer stays (it is the price the reply restates).
    assert question["quote"]["total"] == opening["quote"]["total"]
    assert question["unresolved"] == ["brand_amount"]

    message = "Our single total budget is USD 1,100 for the Reel."
    direct = decide(message, previous=opening)["sheet"]
    clarified = decide(message, previous=question)["sheet"]
    # Halfway from 1,200 to the brand's 1,100.
    assert direct["quote"]["total"] == clarified["quote"]["total"] == "1150.00"

    bigger = decide("USD 1,100 for two Instagram Reels instead.", previous=question)["sheet"]
    assert bigger["stage"] == 0
    assert len(bigger["quote"]["offer_terms"]["deliverables"]) == 1
    assert bigger["quote"]["offer_terms"]["deliverables"][0]["quantity"] == 2


def test_repeated_budget_questions_keep_a_concession_without_compounding_it():
    opening = decide(BASE + " Budget USD 850.")["sheet"]
    reduced = decide("We can do USD 1,100.", previous=opening)["sheet"]
    assert reduced["quote"]["total"] == "1150.00"
    prior = reduced
    for message in ("How about 900–1,100?", "Our options are USD 1,000 or USD 1,050."):
        prior = decide(message, previous=prior)["sheet"]
        assert prior["status"] == "quoted"
        assert prior["quote"]["total"] == "1150.00"
    result = decide("Our budget remains USD 1,100.", previous=prior)["sheet"]
    assert result["quote"]["total"] == "1150.00"
    assert result["stage"] == reduced["stage"]


def test_explicit_lower_acceptance_gives_feedback_on_the_counter():
    outcome = decide("We accept at 900 dollars.", previous=quoted())
    assert outcome["sheet"]["status"] == "quoted"
    assert outcome["sheet"]["quote"]["total"] == "1200.00"
    assert "USD 900" in outcome["reply"]


@pytest.mark.parametrize(
    ("message", "target"),
    [
        ("¡Perfecto, cerramos en USD 1.200!", "offer"),
        ("Cerramos en USD 1.300,50.", "offer_at_brand_amount"),
        ("Cerramos en USD 1.100.", None),
        ("¿Cerramos en USD 1.200?", None),
        ("Cerramos en USD 1.200 si agregan una Story.", None),
    ],
)
def test_argentine_assent_requires_clear_agreement_with_the_amount(message, target):
    assert acceptance_target(message, quoted()) == target


@pytest.mark.parametrize("message", ["We accept USD 0.", "We accept $0.", "We accept at 0 dollars."])
def test_zero_offer_needs_to_be_confirmed_as_product_only(message):
    previous = quoted()
    outcome = decide(message, previous=previous)
    assert outcome["sheet"]["status"] == "quoted"
    assert outcome["sheet"]["quote"]["total"] == previous["quote"]["total"]
    assert outcome["sheet"]["terms"]["brand_amount"] == previous["terms"]["brand_amount"]
    assert "product-only" in outcome["reply"]
    assert acceptance_target(message, previous) is None
