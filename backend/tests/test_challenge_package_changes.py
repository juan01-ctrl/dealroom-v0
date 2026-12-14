"""Adding, removing and replacing items work on the package on the table (live chat, Dec 9).

The brand had 2 TikToks at a negotiated USD 1,950 and wrote "but i want an ig reel as well";
the agent quoted the Reel alone and lost the TikToks. Every edit below keeps what it does
not touch: the other items, the date, the language, the usage and the negotiated discount.
"""

import pytest
from test_challenge_replay_reader import decide, read

BRIEF = (
    "Vendemos ropa deportiva. 2 TikToks en español, para el 2027-02-28, orgánico, "
    "sin exclusividad, pago a 30 días."
)


def negotiated():
    sheet = decide(BRIEF, "lucia")["sheet"]
    sheet = decide("1950", "lucia", previous=sheet)["sheet"]
    assert sheet["quote"]["total"] == "1950.00"
    return sheet


def run(*messages):
    sheet = negotiated()
    for message in messages:
        outcome = decide(message, "lucia", previous=sheet)
        sheet = outcome["sheet"]
    return outcome


def items(outcome):
    return sorted((line["code"], line["quantity"]) for line in outcome["sheet"]["terms"]["deliverables"])


TIKTOKS = [("tiktok_video", 2)]
WITH_REEL = [("instagram_reel", 1), ("tiktok_video", 2)]


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        (["but i want an ig reel as well"], WITH_REEL),
        (["agreguen un reel también"], WITH_REEL),
        (["add a Reel"], WITH_REEL),
        (["one more TikTok"], [("tiktok_video", 3)]),
        (["otro TikTok más"], [("tiktok_video", 3)]),
        (["but i want an ig reel as well", "remove the reel"], TIKTOKS),
        (["but i want an ig reel as well", "sacá el reel"], TIKTOKS),
        (["but i want an ig reel as well", "without the reel then"], TIKTOKS),
        (["but i want an ig reel as well", "just the TikToks"], TIKTOKS),
        (["drop one TikTok"], [("tiktok_video", 1)]),
        (["swap the TikToks for a Reel"], [("instagram_reel", 1)]),
        (["cambiá los tiktoks por un reel"], [("instagram_reel", 1)]),
        (["instead of the TikToks, 2 reels"], [("instagram_reel", 2)]),
    ],
)
def test_edits_work_on_the_package_on_the_table(messages, expected):
    outcome = run(*messages)
    assert items(outcome) == expected
    terms = outcome["sheet"]["terms"]
    assert (terms["content_language"], terms["publication_date"]) == ("es", "2027-02-28")


def test_an_added_item_keeps_the_negotiated_discount():
    outcome = run("but i want an ig reel as well")
    quote = outcome["sheet"]["quote"]
    # The TikToks stay USD 50 under list; the Reel joins at its rate card.
    assert quote["total"] == "3150.00"


def test_removing_what_was_added_returns_to_the_negotiated_price():
    assert (
        run("but i want an ig reel as well", "remove the reel")["sheet"]["quote"]["total"] == "1950.00"
    )


def test_an_integral_change_replaces_everything_it_names():
    outcome = run(
        "Change of plans: 1 Reel and a set of 3 Stories in English, live 2027-03-10, with 30 days of ads."
    )
    assert items(outcome) == [("instagram_reel", 1), ("stories_set_of_three", 1)]
    terms = outcome["sheet"]["terms"]
    assert (terms["content_language"], terms["publication_date"], terms["paid_usage_days"]) == (
        "en",
        "2027-03-10",
        30,
    )


def test_a_question_about_an_edit_is_answered_not_read_as_an_unclear_change():
    outcome = run("but i want an ig reel as well", "so i add something and it is cheaper?")
    assert "exactly what should change" not in outcome["reply"]
    assert items(outcome) == WITH_REEL


def test_the_model_reading_keeps_items_it_carries_without_a_quote():
    sheet = negotiated()
    message = "but i want an ig reel as well"
    raw = {
        "act": "change",
        "package": {
            "items": [
                {"format": "tiktok_video", "quantity": 2, "quote": "2 TikToks"},
                {"format": "instagram_reel", "quantity": 1, "quote": "an ig reel"},
            ],
            "quote": "i want an ig reel as well",
        },
    }
    from test_challenge_qualification import PROFILES

    from app.challenge.reader import validate_read

    reading = validate_read(
        raw, message, PROFILES["lucia"]["rates"], current_items=sheet["terms"]["deliverables"]
    )
    assert sorted((i["code"], i["quantity"]) for i in reading.deliverables) == WITH_REEL
    assert read(raw, message, "lucia").deliverables is None  # without the table, the quote is missing


def model_turn(message, raw, previous, *, full):
    from test_challenge_qualification import PROFILES

    from app.challenge.reader import validate_read

    reading = validate_read(
        raw, message, PROFILES["lucia"]["rates"], current_items=previous["terms"]["deliverables"]
    )
    reading.full_package = full
    return decide(message, "lucia", previous=previous, reading=reading)


def test_the_model_reads_a_mixed_edit_in_context_with_no_keyword():
    # No "remove" or "add" verb: the meaning comes from the conversation.
    sheet = run("but i want an ig reel as well")["sheet"]
    message = "Thinking about it, the Reel is overkill for us; a set of 3 Stories would do the job."
    raw = {
        "act": "change",
        "package": {
            "items": [
                {"format": "tiktok_video", "quantity": 2, "quote": "TikToks"},
                {"format": "stories_set_of_three", "quantity": 1, "quote": "a set of 3 Stories"},
            ],
            "quote": "the Reel is overkill for us; a set of 3 Stories would do the job",
        },
    }
    outcome = model_turn(message, raw, sheet, full=True)
    assert items(outcome) == [("stories_set_of_three", 1), ("tiktok_video", 2)]


def test_a_partial_reading_from_a_small_model_only_adds():
    sheet = negotiated()
    message = "but i want an ig reel as well"
    raw = {
        "act": "change",
        "package": {
            "items": [{"format": "instagram_reel", "quantity": 1, "quote": "an ig reel"}],
            "quote": "i want an ig reel as well",
        },
    }
    assert items(model_turn(message, raw, sheet, full=False)) == WITH_REEL


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("drop a reel and add a set of 3 stories", [("instagram_reel", 1), ("stories_set_of_three", 2)]),
        (
            "quiero sacar un reel y sumar un tiktok",
            [("instagram_reel", 1), ("stories_set_of_three", 1), ("tiktok_video", 1)],
        ),
        ("sacá las historias y agregá un tiktok", [("instagram_reel", 2), ("tiktok_video", 1)]),
        ("actually just one reel and a tiktok", [("instagram_reel", 1), ("tiktok_video", 1)]),
    ],
)
def test_several_edits_in_one_message_apply_in_order_without_a_model(message, expected):
    sheet = decide(
        "Vendemos ropa deportiva. 2 Reels y un set de 3 historias en español, para el 2027-02-28, "
        "orgánico, sin exclusividad, pago a 30 días.",
        "lucia",
    )["sheet"]
    assert items(decide(message, "lucia", previous=sheet)) == expected
