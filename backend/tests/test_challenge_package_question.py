"""The package question ("Just to confirm: the package would be … for USD … in total?").

The brand names a package and a figure with an "if"; the reply asks whether that is its offer.
Every answer has a way out: a yes makes it the brand's counter, a no leaves the standing offer,
another offer is read as it stands, and anything else gets the question once more before it
lapses. The question lives in one place on the sheet, ``pending_question``.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation
from app.challenge.contract import ContractAct
from app.challenge.deal_sheet import DealSheet

LUCIA = PROFILES["lucia"]
BRIEF = (
    "Hi! We sell running leggings and want one Instagram Reel in English from Lucía on "
    "Feb 9, 2027, organic only, no exclusivity, net 30."
)
PROPOSAL = "We can do USD 1,500 if you can add a set of Stories."
OFF_TOPIC = [
    "What is her audience like?",
    "Hmm, let me think.",
    "Does she post on weekends?",
    "Is the Reel 30 or 60 seconds?",
    "Hello?",
    "Our team is still discussing.",
    "Can we move the date to Feb 16?",
    "¿Cómo viene su agenda en febrero?",
    "Who would be our contact?",
    "Thanks, I'll come back to you.",
]


def run(*messages, previous=None, start=1):
    sheet, outcome, last = previous, None, None
    for turn, message in enumerate(messages, start):
        outcome = negotiation.negotiate(message, turn, LUCIA, NOW, previous=sheet, last_reply=last)
        sheet, last = outcome["sheet"], outcome["reply"] or last
    return outcome


def codes(sheet):
    return sorted(line["code"] for line in sheet["terms"]["deliverables"])


def package_pending(sheet):
    question = sheet.get("pending_question") or {}
    return question if question.get("kind") == "confirm_package" else None


@pytest.fixture(scope="module")
def asked():
    quoted = run(BRIEF)
    assert quoted["sheet"]["quote"]["total"] == "1200.00"
    outcome = run(PROPOSAL, previous=quoted["sheet"], start=2)
    question = package_pending(outcome["sheet"])
    assert question and question["amount"] == "1500.00", outcome["reply"]
    assert "Instagram Reel and a set of 3 Instagram Stories" in outcome["reply"]
    return outcome["sheet"]


def answer(asked, *messages):
    return run(*messages, previous=asked, start=3)


def stands(outcome):
    """The offer from before the question is on the table again, untouched and not closed."""
    sheet = outcome["sheet"]
    assert not package_pending(sheet), outcome["reply"]
    assert sheet["status"] == "quoted", outcome["reply"]
    assert sheet["quote"]["total"] == "1200.00", outcome["reply"]
    assert codes(sheet) == ["instagram_reel"]
    assert "1,500" not in outcome["reply"]
    assert not outcome.get("accept")


@pytest.mark.parametrize(
    "message",
    [
        "Yes.",
        "Correct.",
        "Sí, eso.",
        "Yes, the Reel and the Stories for 1,500.",
        "Exactly, 1,500 for both.",
        "No problem, yes, 1,500 works.",
        "Actually, yes.",
        "Deal.",
    ],
)
def test_a_yes_makes_the_package_the_brands_counter(asked, message):
    outcome = answer(asked, message)
    sheet = outcome["sheet"]
    assert not package_pending(sheet), outcome["reply"]
    assert sheet["status"] != "clarifying", outcome["reply"]
    assert sheet["terms"]["brand_amount"] == "1500.00"
    assert codes(sheet) == ["instagram_reel", "stories_set_of_three"]
    assert not outcome.get("accept")


@pytest.mark.parametrize(
    "message",
    [
        "No.",
        "No, forget the Stories.",
        "Never mind, let's keep just the Reel.",
        "Nope, just the Reel as quoted.",
        "Forget it, the original offer is fine.",
        "No, mejor dejamos solo el Reel.",
        "Never mind, let's keep just the Reel. Deal.",
        "Ok, let's just go with your original quote. Deal.",
    ],
)
def test_a_no_drops_the_question_and_the_offer_stands(asked, message):
    stands(answer(asked, message))


def test_another_figure_for_the_same_package_is_a_counter_for_it(asked):
    for message, amount in (
        ("No, 1,400 for both.", "1400.00"),
        ("We can do 1,300 for the Reel and the Stories.", "1300.00"),
    ):
        outcome = answer(asked, message)
        sheet = outcome["sheet"]
        assert not package_pending(sheet), outcome["reply"]
        assert sheet["terms"]["brand_amount"] == amount, outcome["reply"]
        assert codes(sheet) == ["instagram_reel", "stories_set_of_three"]


def test_another_figure_alone_is_a_counter_for_the_standing_package(asked):
    outcome = answer(asked, "No, 1,100 is our max.")
    sheet = outcome["sheet"]
    assert not package_pending(sheet), outcome["reply"]
    assert sheet["terms"]["brand_amount"] == "1100.00"
    assert codes(sheet) == ["instagram_reel"]


def test_a_figure_above_the_price_on_the_table_is_for_the_asked_package(asked):
    # Nobody counters USD 1,200 with 1,400: the figure is for the Reel and the Stories.
    outcome = answer(asked, "No, 1,400.")
    assert outcome["sheet"]["terms"]["brand_amount"] == "1400.00"
    assert codes(outcome["sheet"]) == ["instagram_reel", "stories_set_of_three"]


@pytest.mark.parametrize(
    "message",
    [
        "Can we move it to February 2027?",
        "Our order number is 48213, can you check?",
        "Can you check the status for order 48213?",
        "Can you check order 48213 for me?",
        "Sorry, 1,500 was a typo.",
    ],
)
def test_a_number_that_is_not_a_figure_is_not_an_answer(asked, message):
    outcome = answer(asked, message)
    assert package_pending(outcome["sheet"])["asked"] == 2, outcome["reply"]
    assert outcome["sheet"]["terms"].get("brand_amount") is None


def test_model_repeating_the_old_reel_count_cannot_undo_a_quantity_change(asked):
    message = "Deal, $1,650 for two Reels and a set of Stories."
    reading = negotiation.ModelReading(
        deliverables=[{"code": "instagram_reel", "quantity": 1}],
        deliverables_quote=message,
        full_package=True,
    )
    outcome = negotiation.negotiate(message, 3, LUCIA, NOW, previous=asked, model_reading=reading)
    assert not outcome.get("accept")
    assert outcome["sheet"]["quote"]["total"] == "2850.00"


def test_order_id_does_not_replace_an_existing_budget():
    asked = run(BRIEF, "We can offer $900.", PROPOSAL)["sheet"]
    sheet = answer(asked, "Can you check the status for order 48213?")["sheet"]
    assert sheet["terms"]["brand_amount"] == "900.00"
    assert package_pending(sheet)["asked"] == 2


@pytest.mark.parametrize(
    "message",
    [
        "Deal, EUR 1,650 for both.",
        "Deal, 1,650 euros for both.",
        "Deal, 1,650 pounds for both.",
        "Deal, 1,650 per post for both.",
        "No, 100,000,000 for both.",
    ],
)
def test_invalid_package_total_cannot_confirm_or_close(asked, message):
    outcome = answer(asked, message)
    assert not outcome.get("accept")
    assert outcome["sheet"]["terms"].get("brand_amount") is None
    assert outcome["sheet"]["status"] == "clarifying"


@pytest.mark.parametrize(
    ("message", "amount"),
    [
        ("Deal, 1,650 per post for both.", "1650.00"),
        ("Can you check the status for order 48213?", "48213.00"),
    ],
)
def test_model_cannot_turn_an_unpriced_number_into_a_package_counter(asked, message, amount):
    reading = negotiation.ModelReading(
        brand_amount=amount, brand_amount_quote=message, brand_amount_kind="offer"
    )
    outcome = negotiation.negotiate(message, 3, LUCIA, NOW, previous=asked, model_reading=reading)
    assert not outcome.get("accept")
    assert outcome["sheet"]["terms"].get("brand_amount") is None
    assert outcome["sheet"]["status"] == "clarifying"


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        ("two Reels and a set of Stories", {"instagram_reel": 2, "stories_set_of_three": 1}),
        ("two Reels and the Stories", {"instagram_reel": 2, "stories_set_of_three": 1}),
        (
            "one Reel, one TikTok and a set of Stories",
            {"instagram_reel": 1, "stories_set_of_three": 1, "tiktok_video": 1},
        ),
        ("both plus a TikTok", {"instagram_reel": 1, "stories_set_of_three": 1, "tiktok_video": 1}),
    ],
)
def test_revised_package_cannot_close_at_the_old_scope_price(asked, package, expected):
    outcome = answer(asked, f"Deal, $1,650 for {package}.")
    assert not outcome.get("accept")
    items = outcome["sheet"]["quote"]["offer_terms"]["deliverables"]
    assert {line["code"]: line["quantity"] for line in items} == expected


@pytest.mark.parametrize(
    "proposal, reply",
    [
        (PROPOSAL.replace("1,500", "1,200"), "Yes, $1,200 for both."),
        (PROPOSAL, "No, $1,200 for both."),
    ],
)
def test_explicit_package_at_the_standing_price_is_still_a_package(proposal, reply):
    outcome = run(BRIEF, proposal, reply)
    assert not outcome.get("accept")
    assert outcome["sheet"]["terms"]["brand_amount"] == "1200.00"
    assert codes(outcome["sheet"]) == ["instagram_reel", "stories_set_of_three"]


def test_the_same_figure_for_another_package_is_another_offer(asked):
    outcome = answer(asked, "Yes, but only the Reel for 1,500")
    sheet = outcome["sheet"]
    assert not package_pending(sheet), outcome["reply"]
    assert codes(sheet) == ["instagram_reel"]
    assert sheet["quote"]["total"] == "1200.00"
    assert not outcome.get("accept")


def test_a_no_with_a_change_prices_the_change(asked):
    outcome = answer(asked, "No, make it two Reels.")
    sheet = outcome["sheet"]
    assert not package_pending(sheet), outcome["reply"]
    assert sheet["terms"]["deliverables"] == [{"code": "instagram_reel", "quantity": 2}]
    assert sheet["quote"]["total"] == "2400.00"
    assert outcome["reply"].startswith("No problem, we'll leave that aside.")
    assert not outcome.get("accept")


def test_a_no_says_the_offer_stands_in_full(asked):
    reply = answer(asked, "No, forget the Stories.")["reply"]
    assert reply.startswith("No problem, we'll leave that aside. The offer stands as it was: ")
    assert "an Instagram Reel in English on February 9, 2027" in reply
    assert "USD 1,200" in reply


@pytest.mark.parametrize("contract", [False, True])
def test_a_no_that_also_says_deal_closes_nothing_until_a_plain_yes(asked, contract):
    message = "Never mind, let's keep just the Reel. Deal."
    acts = [ContractAct(type="accept", quote="Deal.", offer_id="current")] if contract else None
    declined = negotiation.negotiate(message, 3, LUCIA, NOW, previous=asked, contract_acts=acts)
    assert not declined.get("accept")
    assert 'reply "yes" to close on exactly these terms' in declined["reply"]
    assert declined["sheet"]["pending_question"]["kind"] == "close_offer"
    closed = negotiation.negotiate(
        "Yes.", 4, LUCIA, NOW, previous=declined["sheet"], last_reply=declined["reply"]
    )
    assert closed.get("accept"), closed["reply"]
    assert closed["sheet"]["quote"]["total"] == "1200.00"


def test_walking_away_still_ends_the_request(asked):
    outcome = answer(asked, "No thanks, we'll go with another creator.")
    assert outcome["sheet"]["status"] == "withdrawn"


def test_the_second_ask_is_worded_anew(asked):
    first = run(BRIEF, PROPOSAL)["reply"]
    second = answer(asked, "Hmm, let me think.")["reply"]
    assert first.startswith("Just to confirm:")
    assert second.startswith("Coming back to your proposal:")
    assert "A yes or a no is enough." in second


def test_the_question_and_its_answers_follow_the_brands_language():
    quoted = run(
        "¡Hola! Vendemos calzas para correr y queremos un Reel de Instagram en español de Lucía "
        "para el 9 de febrero de 2027, solo orgánico, sin exclusividad, pago a 30 días."
    )
    assert quoted["sheet"]["status"] == "quoted", quoted["reply"]
    proposal = run(
        "Podemos hacer USD 1.500 si agregan un set de historias.",
        previous=quoted["sheet"],
        start=2,
    )
    assert package_pending(proposal["sheet"]), proposal["reply"]
    assert proposal["reply"].startswith("Para confirmar:")
    outcome = run("No, dejémoslo así.", previous=proposal["sheet"], start=3)
    assert not package_pending(outcome["sheet"]), outcome["reply"]
    assert outcome["reply"].startswith("Sin problema, lo dejamos de lado.")
    assert outcome["sheet"]["quote"]["total"] == quoted["sheet"]["quote"]["total"]


def test_anything_else_gets_the_question_once_more_with_its_own_package(asked):
    outcome = answer(asked, "What is her audience like?")
    question = package_pending(outcome["sheet"])
    assert question and question["asked"] == 2, outcome["reply"]
    assert "Instagram Reel and a set of 3 Instagram Stories" in outcome["reply"]
    assert "1,500" in outcome["reply"]


@pytest.mark.parametrize("first", OFF_TOPIC)
def test_the_question_lapses_after_two_turns_whatever_the_brand_says(asked, first):
    second = OFF_TOPIC[(OFF_TOPIC.index(first) + 1) % len(OFF_TOPIC)]
    outcome = answer(asked, first, second)
    assert not package_pending(outcome["sheet"]), outcome["reply"]
    assert outcome["sheet"]["status"] == "quoted", outcome["reply"]
    assert codes(outcome["sheet"]) == ["instagram_reel"]
    assert not outcome.get("accept")


def test_a_lapsed_question_says_the_brand_can_still_propose_the_package(asked):
    outcome = answer(asked, "Hmm, let me think.", "Does she post on weekends?")
    assert "If you'd still like to propose USD 1,500" in outcome["reply"], outcome["reply"]
    assert "an Instagram Reel and a set of 3 Instagram Stories" in outcome["reply"]


def test_a_change_named_while_the_question_is_open_is_kept(asked):
    outcome = answer(asked, "Can we move the date to Feb 16?")
    assert outcome["sheet"]["terms"]["publication_date"] == "2027-02-16"
    assert package_pending(outcome["sheet"])["asked"] == 2


def test_a_yes_after_the_question_was_cleared_is_read_fresh(asked):
    # The loop breaker clears ``pending_question`` in the turn flags and keeps the sheet.
    cleared = {key: value for key, value in asked.items() if key != "pending_question"}
    outcome = negotiation.negotiate(
        "Yes.", 3, LUCIA, NOW, previous=cleared, last_reply="We seem to be going in circles."
    )
    assert not package_pending(outcome["sheet"]), outcome["reply"]
    assert "Just to confirm" not in outcome["reply"]
    assert "full package" not in outcome["reply"]
    assert outcome["sheet"]["terms"].get("brand_amount") != "1500.00"


def test_a_declined_question_keeps_the_price_last_published():
    quoted = run(
        BRIEF,
        "That's a lot for one Reel. Final offer from our side: $950, and we can lock it in today.",
    )
    special = quoted["sheet"]["quote"]["total"]
    assert special == "1075.00", quoted["reply"]
    proposal = run(
        "If you can come down a bit more, say $850 for just the Reel, I can push this through.",
        previous=quoted["sheet"],
        start=3,
    )
    assert package_pending(proposal["sheet"])["amount"] == "850.00", proposal["reply"]
    outcome = run("No, never mind.", previous=proposal["sheet"], start=4)
    sheet = outcome["sheet"]
    assert not package_pending(sheet), outcome["reply"]
    assert sheet["status"] == "quoted", outcome["reply"]
    assert sheet["quote"]["total"] == special
    assert sheet["stage"] == quoted["sheet"]["stage"]
    assert not outcome.get("accept")


def test_the_question_is_stored_once():
    asked = run(BRIEF, PROPOSAL)["sheet"]
    assert "pending_scope" not in asked
    assert package_pending(asked)["asked"] == 1
    assert "pending_scope" not in DealSheet.model_validate(asked).dump()


@pytest.mark.parametrize(
    ("stored", "kept"),
    [
        # A sheet from before: the question in both places.
        pytest.param(
            {
                "pending_scope": {"amount": "1500.00", "edit": {}, "message_id": 2},
                "pending_question": {"kind": "confirm_package", "amount": "1500.00"},
            },
            True,
        ),
        # The question was cleared and its copy stayed behind: it is not pending.
        pytest.param(
            {"pending_scope": {"amount": "1500.00", "edit": {}, "message_id": 2}},
            False,
        ),
        ({}, False),
    ],
)
def test_sheets_stored_with_the_old_field_are_read(stored, kept):
    sheet = DealSheet.model_validate(stored)
    assert bool(sheet.pending("confirm_package")) is kept
    assert "pending_scope" not in sheet.dump()
