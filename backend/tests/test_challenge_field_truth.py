"""Audit plan 3.3: a term the brand stated is never asked again, and no item is dropped."""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation
from app.challenge.grammar.deliverables import unread_items
from app.challenge.terms import term_patch


@pytest.mark.parametrize(
    ("text", "field", "days"),
    [
        ("6 months of paid usage", "paid_usage_days", 180),
        ("paid usage for 2 months", "paid_usage_days", 60),
        ("3 meses de pauta", "paid_usage_days", 90),
        ("2 months of exclusivity", "exclusivity_days", 60),
        ("2 meses de exclusividad", "exclusivity_days", 60),
    ],
)
def test_periods_in_months_are_read_as_days(text, field, days):
    patch, unresolved = term_patch(text)
    assert patch[field][0] == days
    assert field not in unresolved


def test_a_stated_term_over_the_limit_goes_to_the_creator_instead_of_being_asked_again():
    brief = (
        "We sell protein bars. One Instagram Reel in English on 2027-02-07 with 6 months of "
        "paid usage and 90 days exclusivity, net 30."
    )
    opened = negotiation.negotiate(brief, 1, PROFILES["lucia"], NOW)
    assert opened["sheet"]["status"] == "awaiting_review"
    assert set(opened["candidate"]["reasons"]) >= {"paid_usage_limit", "exclusivity_limit"}
    assert "confirm the paid usage" not in opened["reply"]


def test_a_misspelled_item_is_read_and_quoted_with_the_rest():
    brief = "we sell yoga mats, 2 reals n 3 storys for feb 7 2027 in english, organic"
    opened = negotiation.negotiate(brief, 1, PROFILES["lucia"], NOW)
    assert opened["sheet"]["terms"]["deliverables"] == [
        {"code": "instagram_reel", "quantity": 2},
        {"code": "stories_set_of_three", "quantity": 1},
    ]


@pytest.mark.parametrize(
    "brief",
    [
        "We sell running shoes. 2 Reels and 2 carousels in English on 2027-02-07, organic.",
        "We sell running shoes. 1 Reel, 2 pins and a TikTok in English on 2027-02-07, organic.",
    ],
)
def test_an_item_that_cannot_be_placed_is_asked_about_never_dropped(brief):
    opened = negotiation.negotiate(brief, 1, PROFILES["lucia"], NOW)
    assert opened["sheet"]["status"] == "clarifying"
    assert not opened["sheet"].get("quote")
    assert "which deliverables" in opened["reply"]


@pytest.mark.parametrize(
    ("text", "unread"),
    [
        ("2 Reels and 2 carousels", ["2 carousels"]),
        ("1 Reel and 3 photos", ["3 photos"]),
        ("We are a fitness apparel brand. One Instagram Reel", []),
        ("2 Reels and 2 rounds of revisions", []),
        ("1 Reel, 2 TikToks and 1 YouTube integration", []),
        ("Un reel y 3 historias", []),
        ("One Reel on 2027-02-07, 30 days of paid usage", []),
    ],
)
def test_only_counted_items_listed_with_a_known_one_are_flagged(text, unread):
    assert unread_items(text) == unread


@pytest.mark.parametrize(
    ("brief", "status", "category"),
    [
        ("We're a craft brewery.", "declined", "alcohol"),
        ("Somos una cervecería artesanal.", "declined", "alcohol"),
        ("We sell alcohol-free beer.", "awaiting_review", "unclassified"),
        ("We make energy-drink mixers.", "awaiting_review", "unclassified"),
        ("Vendemos esterillas de yoga.", "quoted", "fitness_equipment"),
        ("We sell artisanal candles.", "awaiting_review", "unclassified"),
    ],
)
def test_the_brand_category_comes_from_how_the_brand_describes_itself(brief, status, category):
    tail = " One Instagram Reel in English on 2027-02-07, organic."
    opened = negotiation.negotiate(brief + tail, 1, PROFILES["lucia"], NOW)
    assert opened["sheet"]["status"] == status
    assert opened["sheet"]["terms"]["category"] == category


QUALITY_BRIEF = (
    "Hi Lucía! We're a fitness apparel brand launching new leggings. We'd love one Instagram Reel "
    "and a set of three Stories in Spanish, published on 2027-02-07. Organic only, no exclusivity, "
    "net 30. Budget is $1,500."
)


def test_a_partial_model_list_keeps_the_grammars_swap():
    from app.challenge.reader import validate_read

    lucia = PROFILES["lucia"]
    opened = negotiation.negotiate(QUALITY_BRIEF, 1, lucia, NOW)["sheet"]
    message = "Actually, could we swap the Reel for a TikTok video? Everything else the same."
    raw = {
        "act": "change",
        "package": {
            "items": [{"format": "tiktok_video", "quantity": 1, "quote": "a TikTok video"}],
            "quote": "a TikTok video",
        },
    }
    reading = validate_read(
        raw, message, lucia["rates"], today=NOW.date(), current_items=opened["terms"]["deliverables"]
    )
    outcome = negotiation.negotiate(message, 2, lucia, NOW, previous=opened, model_reading=reading)
    assert [item["code"] for item in outcome["sheet"]["terms"]["deliverables"]] == [
        "stories_set_of_three",
        "tiktok_video",
    ]
    assert outcome["sheet"]["quote"]["total"] == "1450.00"


def test_counts_and_phone_numbers_in_a_signature_are_not_prices():
    lucia = PROFILES["lucia"]
    opened = negotiation.negotiate(QUALITY_BRIEF, 1, lucia, NOW)["sheet"]
    email = (
        "Thanks Lucía's team!\n\nSame brief as above, but our media team wants to run the Reel as "
        "an ad for 30 days in the US only. Stories stay organic.\n\nBest,\nCarla Pérez\n"
        "Head of Marketing | +1 (305) 555-0199 | 2,000 stores nationwide"
    )
    quote = negotiation.negotiate(email, 2, lucia, NOW, previous=opened)["sheet"]["quote"]
    assert quote["total"] == "2010.00"
    assert quote["offer_terms"]["usage_territory"] == "US"


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Call +1 305 555 0199", None),
        ("We have 50,000 followers.", None),
        ("We can do 1,100. Call me at 305-555-0199", "1100.00"),
        ("1800?", "1800.00"),
    ],
)
def test_bare_counter_skips_counts_and_phones(text, amount):
    found = negotiation.bare_counter(text)
    assert (found[0] if found else None) == amount


def test_a_swapped_out_item_does_not_come_back_from_the_models_list():
    from app.challenge.reader import validate_read

    lucia = PROFILES["lucia"]
    opened = negotiation.negotiate(QUALITY_BRIEF, 1, lucia, NOW)["sheet"]
    message = "Actually, could we swap the Reel for a TikTok video? Everything else the same."
    # What Qwen returned in local v3.6: the old package plus the new item, quoting the message.
    raw = {
        "act": "change",
        "package": {
            "items": [
                {"format": "tiktok_video", "quantity": 1},
                {"format": "instagram_reel", "quantity": 1},
                {"format": "stories_set_of_three", "quantity": 1},
            ],
            "quote": message,
        },
    }
    reading = validate_read(
        raw, message, lucia["rates"], today=NOW.date(), current_items=opened["terms"]["deliverables"]
    )
    outcome = negotiation.negotiate(message, 2, lucia, NOW, previous=opened, model_reading=reading)
    assert sorted(item["code"] for item in outcome["sheet"]["terms"]["deliverables"]) == [
        "stories_set_of_three",
        "tiktok_video",
    ]
    assert outcome["sheet"]["quote"]["total"] == "1450.00"
