"""Scope reading as a matrix: formats, phrasings and package states, not single sentences.

Four rules (plan: scope reading):
1. A format name resolves through the creator's catalogue: "the Stories" is the Stories line
   the package holds, else the one the creator sells.
2. "Only" restricts what it is next to: "organic only" restricts usage, "just the Reel" items.
3. Items leave the package only on an explicit removal word.
4. "organic" describing the use means no paid usage; "organic" describing a product or a
   reach never does.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation

LUCIA, TOMAS = PROFILES["lucia"], PROFILES["tomas"]
BRIEF = "We sell running apparel. In English, live Feb 9, 2027. Budget is USD 1,500."
BOTH = "One Instagram Reel and a set of 3 Instagram Stories, 30 days of paid usage. " + BRIEF
REEL = "One Instagram Reel, organic only. " + BRIEF
TOMAS_BRIEF = (
    "We make mechanical keyboards. One YouTube integration and 2 YouTube Shorts in Spanish, "
    "live March 3, 2027, 30 days of paid usage. Budget USD 4,500."
)


def after(brief, message, profile=LUCIA):
    first = negotiation.negotiate(brief, 1, profile, NOW)
    outcome = negotiation.negotiate(
        message, 2, profile, NOW, previous=first["sheet"], last_reply=first["reply"]
    )
    return first["sheet"], outcome["sheet"]


def items(sheet):
    return {line["code"]: line["quantity"] for line in sheet["terms"]["deliverables"]}


REEL_AND_STORIES = [
    "Reel + Stories",
    "the Reel and the Stories",
    "the Reel and Stories",
    "the Reel plus the Stories",
    "Reel & Stories",
    "the Reel with the Stories",
    "el Reel y las historias",
    "el Reel más las historias",
]
PREFIXES = ["$1,650 for {}", "Make it {}", "OK, {}"]
TRAILING = ["", ", organic only", ", no exclusivity"]


@pytest.mark.parametrize("brief", [BOTH, REEL], ids=["package-has-stories", "package-lacks-stories"])
@pytest.mark.parametrize("trailing", TRAILING, ids=["plain", "organic-only", "no-exclusivity"])
@pytest.mark.parametrize("prefix", PREFIXES, ids=["counter", "make-it", "ok"])
@pytest.mark.parametrize("named", REEL_AND_STORIES)
def test_a_reel_and_the_stories_are_both_in_the_package(brief, trailing, prefix, named):
    _, sheet = after(brief, prefix.format(named) + trailing + ".")
    assert items(sheet) == {"instagram_reel": 1, "stories_set_of_three": 1}


@pytest.mark.parametrize("brief", [BOTH, REEL], ids=["package-has-stories", "package-lacks-stories"])
@pytest.mark.parametrize(
    "message",
    [
        "Make it two Reels and the Stories.",
        "Two Reels and the Stories, no exclusivity, net 30. Deal at $2,850.",
        "Two Reels + Stories, organic only.",
        "Dos Reels y las historias.",
    ],
)
def test_a_count_on_one_format_keeps_the_other_named_format(brief, message):
    _, sheet = after(brief, message)
    assert items(sheet) == {"instagram_reel": 2, "stories_set_of_three": 1}


@pytest.mark.parametrize(
    "message",
    [
        "The integration + the Shorts, organic only.",
        "Keep the integration and the Shorts, but organic.",
        "La integración y los Shorts, solo orgánico.",
    ],
)
def test_the_shorts_on_the_table_keep_their_count(message):
    _, sheet = after(TOMAS_BRIEF, message, TOMAS)
    assert items(sheet) == {"youtube_integration": 1, "youtube_short": 2}


@pytest.mark.parametrize(
    "message",
    [
        "Just the Reel.",
        "Only the Reel, organic.",
        "The Reel only.",
        "Drop the Stories.",
        "Without the Stories, please.",
        "Solo el Reel.",
        "Sacá las historias.",
    ],
)
def test_an_explicit_removal_still_removes(message):
    _, sheet = after(BOTH, message)
    assert items(sheet) == {"instagram_reel": 1}


@pytest.mark.parametrize(
    "message",
    [
        "Reel + Stories, organic.",
        "Same package but organic.",
        "We'd like it organic.",
        "Keep it organic please.",
        "Organic posting only.",
        "Organic, no paid usage.",
        "El Reel y las historias, uso orgánico.",
        "Bueno, que sea orgánico.",
    ],
)
def test_organic_for_the_use_removes_paid_usage(message):
    first, sheet = after(BOTH, message)
    assert first["terms"]["paid_usage_days"] == 30
    assert sheet["terms"]["paid_usage_days"] == 0, message
    assert items(sheet) == {"instagram_reel": 1, "stories_set_of_three": 1}


@pytest.mark.parametrize(
    "message",
    [
        "By the way, our leggings are made of organic cotton.",
        "Her organic reach is great.",
        "We love her organic growth this year.",
        "Not organic: we need the paid usage.",
        "Nuestra línea nueva es de algodón orgánico.",
    ],
)
def test_organic_for_a_product_or_a_reach_keeps_paid_usage(message):
    _, sheet = after(BOTH, message)
    assert sheet["terms"]["paid_usage_days"] == 30, message
