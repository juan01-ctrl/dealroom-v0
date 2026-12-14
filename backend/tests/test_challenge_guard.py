"""The turn invariants (app/challenge/guard.py): each rule fires on the turn it describes and
stays quiet on the correct version of it."""

import pytest
from test_challenge_qualification import BASE, NOW, PROFILES

from app.challenge import negotiation
from app.challenge.guard import check_turn, guard_mode

LUCIA = PROFILES["lucia"]
REEL = "We're a fitness apparel brand. One Instagram Reel in Spanish on 2027-02-07, organic, no exclusivity, net 30."


def opened(source=REEL):
    return negotiation.negotiate(source, 1, LUCIA, NOW)


def kinds(violations):
    return {violation["invariant"] for violation in violations}


def test_a_correct_turn_breaks_nothing():
    outcome = opened()
    assert check_turn(REEL, None, outcome, LUCIA) == []


def test_a_quote_under_the_floor_without_approval_is_caught():
    outcome = opened()
    sheet = outcome["sheet"]
    under = outcome | {"sheet": sheet | {"quote": sheet["quote"] | {"total": "900.00"}}}
    assert "I-FLOOR" in kinds(check_turn("Can you do 900?", sheet, under, LUCIA))
    held = under | {"sheet": under["sheet"] | {"status": "awaiting_review"}}
    assert "I-FLOOR" not in kinds(check_turn("Can you do 900?", sheet, held, LUCIA))


@pytest.mark.parametrize(
    "reply",
    [
        "Her floor is USD 950, so that is as low as we go.",
        "Lucía's minimum rate here is lower, to be honest.",
        "Special price: USD 1,100. We can't go under USD 950.",
    ],
)
def test_the_floor_never_reaches_the_brand(reply):
    outcome = opened()
    assert "I-LEAK" in kinds(
        check_turn("Can you do 900?", outcome["sheet"], outcome | {"reply": reply}, LUCIA)
    )


def test_the_brand_naming_the_floor_amount_is_not_a_leak():
    outcome = opened()
    reply = "USD 950 is below Lucía's rate for this scope. Is there room in the budget?"
    sheet = outcome["sheet"]
    assert check_turn("Can you do 950?", sheet, outcome | {"reply": reply}, LUCIA) == []


def test_a_published_price_equal_to_a_package_floor_is_not_a_leak():
    # Integration + Short have a floor of 2,800 + 700; the integration alone lists at 3,500.
    tomas = PROFILES["tomas"]
    brief = (
        "We make keyboards. One YouTube integration and 2 YouTube Shorts in Spanish, live "
        "March 3, 2027, organic. Budget USD 4,500."
    )
    first = negotiation.negotiate(brief, 1, tomas, NOW)
    message = "Can you do 4,000 if we drop to one Short?"
    outcome = negotiation.negotiate(
        message, 2, tomas, NOW, previous=first["sheet"], last_reply=first["reply"]
    )
    assert outcome["sheet"]["scope_alternative"]["total"] == "3500.00"
    assert "USD 3,500" in outcome["reply"]
    assert "I-LEAK" not in kinds(check_turn(message, first["sheet"], outcome, tomas))
    leaked = outcome | {"reply": "We can't go under USD 3,500 for the integration and the Short."}
    without_option = leaked | {"sheet": outcome["sheet"] | {"scope_alternative": None}}
    assert "I-LEAK" in kinds(check_turn(message, first["sheet"], without_option, tomas))


def test_a_claim_that_the_creator_is_reviewing_needs_a_review():
    outcome = opened()
    claim = outcome | {"reply": "Let me run this by Lucía and I'll get back to you shortly."}
    assert "I-CLAIM" in kinds(check_turn("Can you do 1,100?", outcome["sheet"], claim, LUCIA))
    held = claim | {"sheet": claim["sheet"] | {"status": "awaiting_review"}}
    assert "I-CLAIM" not in kinds(check_turn("Can you do 1,100?", outcome["sheet"], held, LUCIA))


def test_only_the_creator_can_answer_needs_a_question():
    outcome = opened()
    reply = outcome["reply"] + " Your other question is one only Lucía can answer."
    deferred = outcome | {"reply": reply}
    assert "I-CLAIM" in kinds(check_turn("Too high for us.", outcome["sheet"], deferred, LUCIA))
    assert check_turn("Does she have a media kit?", outcome["sheet"], deferred, LUCIA) == []


def test_price_pressure_is_negotiated_not_deferred_to_the_creator():
    first = opened(REEL.replace("net 30.", "net 30. Budget USD 1,000."))
    second = negotiation.negotiate(
        "Still too high for us. Could you do better than that?", 2, LUCIA, NOW, previous=first["sheet"]
    )
    assert "only Lucía can answer" not in second["reply"]


def test_a_question_about_a_term_the_message_states_is_a_reask():
    brief = "We sell office chairs. One YouTube integration and two YouTube Shorts in Spanish on 2027-02-07, organic, no exclusivity, net 30."
    tomas = PROFILES["tomas"]
    first = negotiation.negotiate(brief, 1, tomas, NOW)
    asked = negotiation.negotiate(
        "Can we also run it as paid ads?", 2, tomas, NOW, previous=first["sheet"]
    )
    assert asked["sheet"]["last_asked"] == ["paid_usage_days"]
    # The same question after a message that gave the duration is a re-ask.
    stated = "Can we also run it as paid ads for 60 days?"
    assert "I-REASK" in kinds(check_turn(stated, first["sheet"], asked, tomas))
    assert check_turn("Can we also run it as paid ads?", first["sheet"], asked, tomas) == []


def test_a_category_decline_cannot_move():
    declined = negotiation.negotiate("We sell vodka seltzer. " + BASE.split(". ", 1)[1], 1, LUCIA, NOW)
    reopened = opened()
    assert "I-CATEGORY" in kinds(check_turn("Deal.", declined["sheet"], reopened, LUCIA))


def test_a_reply_in_the_wrong_language_is_caught():
    outcome = opened()
    spanish = outcome | {"reply": "Gracias por escribir. La tarifa de Lucía para un Reel es USD 1.200."}
    assert "I-LANG" in kinds(check_turn("Hi there", None, spanish, LUCIA))


@pytest.mark.parametrize(
    ("setting", "mode"), [(None, "block"), ("shadow", "shadow"), ("OFF", "off"), ("x", "block")]
)
def test_guard_mode(setting, mode, monkeypatch):
    monkeypatch.delenv("GUARD_MODE", raising=False)
    assert guard_mode(setting) == mode


@pytest.mark.parametrize(("mode", "replaced"), [("block", True), ("shadow", False)])
def test_the_workflow_acts_on_a_broken_rule_only_in_block_mode(mode, replaced, monkeypatch):
    """Block: the code-written reply if it passes, else a holding reply that keeps the offer.
    Shadow: the reply goes out and the violation is recorded on the turn."""
    from test_challenge_replay_reader import graph_turn

    from app.challenge import workflow

    leak = "Her floor is USD 950, so that is as low as we go."
    real = negotiation.negotiate
    monkeypatch.setattr(workflow, "negotiate", lambda *a, **k: real(*a, **k) | {"reply": leak})
    monkeypatch.setenv("GUARD_MODE", mode)
    state = graph_turn([{"role": "brand", "id": 1, "text": REEL}], None, profile="lucia")
    guard = state["trace"]["guard"]
    assert guard["mode"] == mode
    assert "I-LEAK" in kinds(guard["violations"])
    if replaced:
        assert guard["action"] == "holding"
        assert state["negotiation"]["preserve_offer"] is True
        assert state["negotiation"]["reply"].startswith("Thanks for your message.")
    else:
        assert state["negotiation"]["reply"] == leak


def test_a_noted_question_without_a_note_is_a_claim():
    outcome = {"reply": "I've noted your question for Lucía.", "sheet": {"status": "quoted"}}
    assert "I-CLAIM" in kinds(check_turn("Is she vegan?", {}, outcome, LUCIA))
    outcome["sheet"]["noted_questions"] = ["Is she vegan?"]
    assert "I-CLAIM" not in kinds(check_turn("Is she vegan?", {}, outcome, LUCIA))


def approved(total="800.00", approved_total="800.00", **quote):
    """The opening Reel, quoted at ``total`` after Lucía approved ``approved_total`` under the floor."""
    outcome = opened()
    sheet = outcome["sheet"]
    stamped = sheet["quote"] | {
        "total": total,
        "creator_approval": "5f0c1c5e-9d1f-4a57-9f43-1f3f6f1d2a10",
        "approved_reasons": ["below_floor"],
        "approved_terms": sheet["quote"]["offer_terms"],
        "approved_total": approved_total,
    }
    return outcome | {"sheet": sheet | {"quote": stamped | quote}}


@pytest.mark.parametrize("total", ["800.00", "850.00", "949.99"])
def test_a_price_the_creator_approved_under_the_floor_is_not_a_floor_breach(total):
    outcome = approved(total)
    assert "I-FLOOR" not in kinds(check_turn("Deal.", outcome["sheet"], outcome, LUCIA))


@pytest.mark.parametrize(
    "outcome",
    [
        # Lower than what was approved.
        approved("799.99"),
        approved("500.00"),
        # Approved for another reason, never for going under the floor.
        approved(approved_reasons=["payment_terms"]),
        approved(approved_reasons=[]),
        # Approved for a different package: two Reels are not the one Reel she signed off on.
        approved(
            approved_terms=opened()["sheet"]["quote"]["offer_terms"]
            | {"deliverables": [{"code": "instagram_reel", "quantity": 2}]}
        ),
        approved(approved_terms=opened()["sheet"]["quote"]["offer_terms"] | {"exclusivity_days": 30}),
        # The approval fields without the approval itself.
        approved(creator_approval=None),
    ],
)
def test_an_approval_covers_only_the_package_and_price_the_creator_saw(outcome):
    assert "I-FLOOR" in kinds(check_turn("Deal.", outcome["sheet"], outcome, LUCIA))


# I-REPEAT: the agent never sends the reply it just sent. A conversation that loops ("Just to
# confirm: 60 days of paid usage, right?" five times in a row) is flagged for the creator and
# the brand gets one honest line instead of the same question again.
ASKED = "Just to confirm: 60 days of paid usage, right?"


def asked_again(status="clarifying", reply=ASKED):
    return {"reply": reply, "sheet": {"status": status, "reply_language": "en"}}


@pytest.mark.parametrize(
    "previous_reply",
    [
        ASKED,
        "just to confirm:  60 days of paid usage, right",
        "JUST TO CONFIRM: 60 DAYS OF PAID USAGE, RIGHT?",
    ],
)
def test_the_reply_just_sent_is_never_sent_again(previous_reply):
    violations = check_turn("I only have $1400.", {}, asked_again(), LUCIA, last_reply=previous_reply)
    assert "I-REPEAT" in kinds(violations)


@pytest.mark.parametrize(
    ("outcome", "previous_reply"),
    [
        (asked_again(), None),
        (asked_again(), "Just to confirm: 90 days of paid usage, right?"),
        # Waiting on the creator, the same "still with her" answer is the truth.
        (asked_again("awaiting_review"), ASKED),
        # A final decline is restated as often as the brand asks.
        (asked_again("declined"), ASKED),
        # A yes to the restated offer closes it; the close path writes the confirmation.
        (asked_again("quoted") | {"accept": True}, ASKED),
    ],
)
def test_a_new_reply_or_a_standing_answer_is_not_a_repeat(outcome, previous_reply):
    assert "I-REPEAT" not in kinds(
        check_turn("I only have $1400.", {}, outcome, LUCIA, last_reply=previous_reply)
    )


def looping_turn(monkeypatch, previous_reply, reply=ASKED, brand="I only have $1400."):
    """A graph turn whose negotiation answers with ``reply`` after the agent said ``previous_reply``."""
    from test_challenge_replay_reader import graph_turn

    from app.challenge import workflow

    real = negotiation.negotiate
    monkeypatch.setattr(workflow, "negotiate", lambda *a, **k: real(*a, **k) | {"reply": reply})
    monkeypatch.setenv("GUARD_MODE", "block")
    transcript = [
        {"role": "brand", "id": 1, "text": REEL},
        {"role": "agent", "id": 2, "text": previous_reply},
        {"role": "brand", "id": 3, "text": brand},
    ]
    return graph_turn(transcript, opened()["sheet"], profile="lucia")


def test_a_looping_turn_flags_the_creator_and_tells_the_brand_once(monkeypatch):
    state = looping_turn(monkeypatch, ASKED)
    guard = state["trace"]["guard"]
    assert "I-REPEAT" in kinds(guard["violations"])
    assert guard["action"] == "circles"
    turn = state["negotiation"]
    assert turn["reply"] != ASKED
    assert "going in circles" in turn["reply"]
    # The offer stands, nothing closes, and the creator's activity shows the brand's message.
    assert turn["preserve_offer"] is True
    assert turn["accept"] is False
    assert turn["sheet"]["noted_questions"] == ["I only have $1400."]
    # The next "yes" answers nothing: the looping question is no longer pending.
    assert not turn["sheet"].get("last_asked")
    assert not turn["sheet"].get("pending_question")
    # The line itself breaks no rule.
    assert check_turn("I only have $1400.", {}, turn, LUCIA, last_reply=ASKED) == []


def test_a_second_loop_gets_a_shorter_line_not_the_same_one(monkeypatch):
    from app.challenge.voice import Voice

    first = Voice(LUCIA, "en").going_in_circles()
    state = looping_turn(monkeypatch, first, reply=first, brand="Sorry, my max budget is 1300")
    reply = state["negotiation"]["reply"]
    assert reply != first
    assert reply == Voice(LUCIA, "en").going_in_circles(again=True)


def test_a_looping_turn_in_spanish_is_answered_in_spanish(monkeypatch):
    asked = "Para confirmar: ¿60 días de pauta?"
    state = looping_turn(monkeypatch, asked, reply=asked, brand="Solo tenemos USD 1.400.")
    assert state["negotiation"]["reply"] == Voice_es().going_in_circles()


def Voice_es():
    from app.challenge.voice import Voice

    return Voice(LUCIA, "es")
