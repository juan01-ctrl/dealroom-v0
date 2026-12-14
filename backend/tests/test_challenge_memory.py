"""Multi-turn memory: a follow-up changes only what it names and keeps everything said before."""

from datetime import UTC, datetime

import pytest
from test_challenge_pricing import PROFILES

from app.challenge import negotiation
from app.challenge.grammar.dates import date_evidence
from app.challenge.grammar.intent import is_refusal, is_short_assent, is_withdrawal
from app.challenge.terms import Terms, acceptance_target

NOW = datetime(2026, 12, 7, tzinfo=UTC)
OPENING = (
    "Hey Lucía! We're launching a new running apparel line and would love to work with you. "
    "We're looking for one Instagram Reel and a set of three Stories in Spanish, published on "
    "February 4, 2027. Organic use only, no exclusivity, and we pay net 30. We have $800 for the "
    "package. Is there a way to make that work?"
)
REEL_AND_STORIES = [
    {"code": "instagram_reel", "quantity": 1},
    {"code": "stories_set_of_three", "quantity": 1},
]


def conversation(*messages, profile="lucia", language="en"):
    sheet, outcome = None, None
    for message in messages:
        outcome = negotiation.negotiate(
            message, 15, PROFILES[profile], NOW, previous=sheet, language=language
        )
        sheet = outcome["sheet"]
    return outcome


def test_paid_usage_for_one_item_keeps_the_package_and_prices_only_that_item():
    outcome = conversation(
        OPENING,
        "Could we add 60 days of worldwide paid usage for the Reel so we can run it as an ad from "
        "our own brand account? The Stories would stay organic, and everything else would stay the "
        "same. What would the revised price be?",
    )
    assert outcome["sheet"]["quote"]["total"] == "1650.00"
    assert outcome["sheet"]["pending_question"]["amount"] == "2370.00"
    assert "for an Instagram Reel only" in outcome["reply"]
    outcome = negotiation.negotiate(
        "Add it.", 16, PROFILES["lucia"], NOW, previous=outcome["sheet"], last_reply=outcome["reply"]
    )
    sheet = outcome["sheet"]
    assert sheet["status"] == "quoted"
    assert sheet["terms"]["deliverables"] == REEL_AND_STORIES
    offered = sheet["quote"]["offer_terms"]
    assert offered["paid_usage_days"] == 60
    assert offered["usage_territory"] == "worldwide"
    assert offered["usage_deliverables"] == ["instagram_reel"]
    assert (offered["publication_date"], offered["content_language"]) == ("2027-02-04", "es")
    # 30% per 30 days on the Reel's USD 1,200, not on the whole USD 1,650 package.
    assert sheet["quote"]["paid_usage"] == "720.00"
    assert sheet["quote"]["total"] == "2370.00"
    assert "for an Instagram Reel only" in outcome["reply"]


@pytest.mark.parametrize(
    "follow_up",
    [
        "Could you add 30 days of exclusivity on the Reel?",
        "We'd like 30 days of paid usage on the Reel only.",
        "Do the Stories include a link sticker?",
        "And the Reel, will it be posted on TikTok too?",
        "What does the Reel include? How long is it?",
        "Is the Reel price negotiable?",
    ],
)
def test_a_follow_up_that_points_at_one_item_never_restates_the_package(follow_up):
    sheet = conversation(OPENING, follow_up)["sheet"]
    assert sheet["status"] == "quoted"
    assert sheet["terms"]["deliverables"] == REEL_AND_STORIES
    assert "deliverables" not in sheet["unresolved"]


def test_running_an_item_as_an_ad_asks_only_for_the_duration_and_remembers_the_item():
    asked = conversation(OPENING, "We'd also want to run the Reel as an ad. What would that cost?")
    assert asked["sheet"]["status"] == "clarifying"
    assert asked["sheet"]["unresolved"] == ["paid_usage_days"]
    assert asked["reply"] == "Could you confirm the paid usage duration?"
    priced = negotiation.negotiate(
        "30 days of paid usage, worldwide.", 16, PROFILES["lucia"], NOW, previous=asked["sheet"]
    )["sheet"]
    assert priced["quote"]["offer_terms"]["usage_deliverables"] == ["instagram_reel"]
    assert priced["quote"]["paid_usage"] == "360.00"


@pytest.mark.parametrize(
    ("follow_up", "field"),
    [
        ("What if we drop the paid usage?", "paid_usage_days"),
        ("Let's remove the 30 days of paid usage.", "paid_usage_days"),
        ("Please drop the exclusivity.", "exclusivity_days"),
        ("¿Podemos quitar la pauta?", "paid_usage_days"),
    ],
)
def test_rights_removed_in_plain_words_go_back_to_zero(follow_up, field):
    sheet = conversation(OPENING, "Add 30 days of paid usage and 30 days of exclusivity.", follow_up)[
        "sheet"
    ]
    assert sheet["status"] == "quoted"
    assert sheet["quote"]["offer_terms"][field] == 0
    assert sheet["terms"]["deliverables"] == REEL_AND_STORIES


def test_removing_paid_usage_clears_its_item_scope():
    sheet = conversation(
        OPENING, "Add 30 days of paid usage for the Reel.", "Let's drop the paid usage."
    )["sheet"]
    assert sheet["quote"]["offer_terms"]["usage_deliverables"] is None


@pytest.mark.parametrize(
    ("follow_up", "deliverables"),
    [
        (
            "Could we do 2 Reels instead of one?",
            [{"code": "instagram_reel", "quantity": 2}, REEL_AND_STORIES[1]],
        ),
        (
            "Can we make it two sets of Stories?",
            [REEL_AND_STORIES[0], {"code": "stories_set_of_three", "quantity": 2}],
        ),
        ("Let's drop the Stories and keep just the Reel.", [REEL_AND_STORIES[0]]),
        ("What would just the Reel cost?", [REEL_AND_STORIES[0]]),
        (
            "Could we also add a TikTok video?",
            [*REEL_AND_STORIES, {"code": "tiktok_video", "quantity": 1}],
        ),
    ],
)
def test_scope_changes_keep_the_items_they_do_not_name(follow_up, deliverables):
    sheet = conversation(OPENING, follow_up)["sheet"]
    assert sheet["status"] == "quoted"
    assert sheet["terms"]["deliverables"] == deliverables
    assert sheet["terms"]["publication_date"] == "2027-02-04"


def test_a_licensed_item_stays_licensed_when_another_item_is_added():
    sheet = conversation(
        "Hola Tomás, somos una marca de auriculares. Queremos una integración en YouTube en español "
        "para el 15 de febrero de 2027. Uso orgánico, sin exclusividad, pago a 30 días. Presupuesto USD 3.500.",
        "¿Podemos agregar 30 días de pauta para la integración?",
        "¿Y si sumamos un Short?",
        profile="tomas",
        language="es",
    )["sheet"]
    assert [line["code"] for line in sheet["terms"]["deliverables"]] == [
        "youtube_integration",
        "youtube_short",
    ]
    assert sheet["quote"]["offer_terms"]["usage_deliverables"] == ["youtube_integration"]
    assert sheet["quote"]["paid_usage"] == "700.00"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Can we push the date to Feb 11?", "2027-02-11"),
        ("Could we move it to February 20th instead?", "2027-02-20"),
        ("¿Podemos mover la fecha al 20 de febrero?", "2027-02-20"),
        ("Let's do 3 March.", "2027-03-03"),
        ("Publish on December 20.", "2026-12-20"),
    ],
)
def test_a_date_without_a_year_is_the_next_such_day(message, expected):
    found, ambiguous = date_evidence(message, NOW.date())
    assert not ambiguous
    assert found[0].isoformat() == expected
    assert date_evidence(message) == (None, False)


@pytest.mark.parametrize(
    "message",
    ["We may 2x the budget.", "30 days of paid usage.", "February 4, 2027 works.", "3 Reels."],
)
def test_yearless_dates_do_not_read_other_numbers(message):
    found, ambiguous = date_evidence(message, NOW.date())
    assert not ambiguous
    assert found is None or found[0].isoformat() == "2027-02-04"


def test_a_moved_date_keeps_the_rest_of_the_brief():
    sheet = conversation(OPENING, "Can we push the date to Feb 11?")["sheet"]
    assert sheet["quote"]["offer_terms"]["publication_date"] == "2027-02-11"
    assert sheet["terms"]["deliverables"] == REEL_AND_STORIES
    assert sheet["terms"]["brand_amount"] == "800.00"


def test_deal_at_the_quoted_amount_closes_and_a_lower_one_does_not():
    sheet = conversation(OPENING, "Ok, $1,400 is our max.")["sheet"]
    total = sheet["quote"]["total"]
    assert is_short_assent(f"Deal at ${total}.")
    assert acceptance_target(f"Deal at ${total}.", sheet) == "offer"
    assert acceptance_target("Deal at $1,000.", sheet) is None


@pytest.mark.parametrize(
    "message",
    [
        "That's too expensive for us, we'll pass. Thanks!",
        "Unfortunately that's out of our budget, we'll have to pass.",
        "Es muy caro para nosotros, pasamos. Gracias.",
    ],
)
def test_a_polite_no_is_a_refusal_not_a_counter(message):
    assert is_refusal(message)


@pytest.mark.parametrize(
    "message",
    [
        "No thanks, we'll go with another creator.",
        "Thanks for the quick answer, but we've decided to go with another creator for this one.",
        "Gracias, decidimos ir con otra creadora.",
    ],
)
def test_choosing_another_creator_ends_the_negotiation(message):
    assert is_withdrawal(message)
    assert conversation(OPENING, message)["sheet"]["status"] == "withdrawn"


def test_usage_scope_is_dropped_for_items_no_longer_in_the_package():
    terms = Terms(
        deliverables=[REEL_AND_STORIES[1]],
        paid_usage_days=30,
        usage_deliverables=["instagram_reel"],
    )
    assert terms.usage_deliverables is None
