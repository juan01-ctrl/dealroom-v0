"""Incomplete commercial requests cannot authorize a smaller agreement."""

import pytest
from test_model_authority import NOW, PROFILES

from app.challenge.conditions import close_blocker
from app.challenge.negotiation import negotiate

BRIEF = "We make gaming monitors. We need {} in Spanish on February 15, 2027. Organic, no exclusivity, net 30. Budget USD 5,000."
SPOT = "a sponsor spot in the middle of one of your regular uploads"
SHORTS = "two Shorts"


@pytest.mark.parametrize(
    "items",
    [
        f"{SPOT} plus {SHORTS}",
        f"{SHORTS} and {SPOT}",
        "one YouTube integration, a custom outro for our channel and two Shorts",
        "una aparición dentro de tu programa más dos Shorts",
        "two Shorts + one segment explaining our product",
        "two Shorts plus a mention during your next stream",
    ],
)
def test_partial_scope_blocks_every_close_path(items):
    outcome = negotiate(BRIEF.format(items), 1, PROFILES["tomas"], NOW)
    for turn in ("Deal.", "Yes."):
        sheet = outcome["sheet"]
        assert not outcome.get("accept") and not outcome.get("candidate")
        assert not sheet.get("quote")
        assert close_blocker(sheet) == "scope"
        assert "?" in outcome["reply"]
        outcome = negotiate(turn, 2, PROFILES["tomas"], NOW, previous=sheet, last_reply=outcome["reply"])
    assert not outcome.get("accept")


def test_persisted_scope_gap_blocks_confirmation_and_clears_on_withdrawal(conversation):
    chat = conversation(creator="tomas")
    chat.say(BRIEF.format(SHORTS))
    initial = chat.state
    assert chat.snapshot["confirmable"]
    chat.say("Please also add a short segment inside a regular upload.")
    assert chat.state["quote"] == initial["quote"]
    assert chat.snapshot["deal"]["close_blocker"] == "scope"
    assert not chat.snapshot["confirmable"]
    assert chat.confirm().status_code == 409
    chat.say("Deal.")
    assert not chat.agreement and close_blocker(chat.state) == "scope"
    chat.say("Drop the extra item. Just two Shorts.")
    assert chat.snapshot["confirmable"] and not chat.agreement
    assert chat.confirm().status_code == 202
    assert chat.agreement["terms"]["deliverables"] == [{"code": "youtube_short", "quantity": 2}]


@pytest.mark.parametrize(
    "items", ["two Shorts", "one YouTube integration plus two Shorts", "two Shorts and no other content"]
)
def test_fully_accounted_brief_still_quotes(items):
    offer = negotiate(BRIEF.format(items), 1, PROFILES["tomas"], NOW)
    assert offer["sheet"]["status"] == "quoted"
    assert not close_blocker(offer["sheet"])


def test_verified_description_is_covered_but_partial_read_is_not():
    from test_model_authority import converse

    source = BRIEF.format(f"{SPOT} plus {SHORTS}")
    items = [{"quantity": 2, "format": "youtube_short", "quote": SHORTS}]
    package = {"quote": f"{SPOT} plus {SHORTS}", "items": items}
    [partial] = converse("tomas", (source, {"package": package}))
    assert close_blocker(partial["sheet"]) == "scope"
    items.insert(0, {"format": "youtube_integration", "quantity": 1, "quote": SPOT, "described": True})
    [complete] = converse("tomas", (source, {"package": package}))
    assert complete["sheet"]["quote"]["total"] == "5300.00"


@pytest.mark.parametrize("extra", ["optional: a custom outro", "no extra segment", "sin otra mención"])
def test_excluded_content_does_not_block_a_complete_scope(extra):
    result = negotiate(BRIEF.format(f"{SHORTS} plus {extra}"), 1, PROFILES["tomas"], NOW)
    assert not result["sheet"].get("scope_gap")


def test_no_approval_for_partial_high_value_brief(conversation):
    chat = conversation(creator="tomas")
    chat.say(BRIEF.format(f"{SPOT} plus one dedicated YouTube video"))
    assert not chat.waiting_for_creator and not chat.agreement
    assert close_blocker(chat.state) == "scope"


def test_rights_and_count_coverage_are_checked_independently_of_a_usable_model_read():
    from app.challenge.scope_coverage import assess_scope

    sheet = {"source_id": 22, "terms": {"deliverables": [{"code": "youtube_short", "quantity": 1}]}}
    for text in (
        "two Shorts plus a paid usage license",
        "one Short plus 30 days of paid usage",
        "un Short más 30 días de pauta",
        "two Shorts plus one YouTube integration",
    ):
        coverage = assess_scope(text, None, sheet, "timeout")
        assert coverage.status == "uncertain" and coverage.uncovered and coverage.source_id == 22


@pytest.mark.parametrize(
    "added",
    [
        "a bespoke walkthrough inside your usual upload",
        "un recorte para nuestra cuenta",
        "a dedicated feature on your regular show",
    ],
)
def test_unnamed_units_do_not_need_an_exact_format_or_noun(added):
    sheet = negotiate(BRIEF.format(f"two Shorts plus {added}"), 1, PROFILES["tomas"], NOW)["sheet"]
    assert close_blocker(sheet) == "scope"


def test_explicit_complete_resolution_reprices_without_accepting():
    initial = negotiate(BRIEF.format(f"{SPOT} plus {SHORTS}"), 1, PROFILES["tomas"], NOW)
    clarification = negotiate(
        "One YouTube integration and two Shorts. Deal.",
        2,
        PROFILES["tomas"],
        NOW,
        previous=initial["sheet"],
        last_reply=initial["reply"],
    )
    assert not clarification.get("accept")
    assert not close_blocker(clarification["sheet"])
    assert clarification["sheet"]["quote"]["total"] == "5300.00"


def test_scope_guard_is_independent_of_negotiation():
    from app.challenge.guard import check_turn

    outcome = negotiate(BRIEF.format(SHORTS), 1, PROFILES["tomas"], NOW)
    source = BRIEF.format(f"{SPOT} plus {SHORTS}")
    assert any(v["invariant"] == "I-SCOPE" for v in check_turn(source, None, outcome, PROFILES["tomas"]))


def test_scope_resolution_does_not_consume_generic_or_conditional_assent():
    initial = negotiate(BRIEF.format(f"{SPOT} plus {SHORTS}"), 1, PROFILES["tomas"], NOW)
    for text in (
        "Two Shorts, organic only. Deal.",
        "Don't drop the extra item.",
        "Two Shorts and two Shorts.",
    ):
        follow = negotiate(text, 2, PROFILES["tomas"], NOW, previous=initial["sheet"])
        assert close_blocker(follow["sheet"]) == "scope", text
        assert not follow.get("accept")


def test_repeated_format_cannot_lose_one_of_its_units():
    source = BRIEF.format("one YouTube Short plus one YouTube Short")
    outcome = negotiate(source, 1, PROFILES["tomas"], NOW)
    assert close_blocker(outcome["sheet"]) == "scope" or outcome["sheet"]["quote"]["total"] == "1800.00"


def test_extra_unit_before_first_named_item_without_a_format_keyword():
    source = BRIEF.format("a branded walkthrough during your regular upload plus two Shorts")
    outcome = negotiate(source, 1, PROFILES["tomas"], NOW)
    assert close_blocker(outcome["sheet"]) == "scope"


def test_a_paid_license_is_not_equivalent_to_any_positive_usage_period():
    from app.challenge.scope_coverage import assess_scope

    sheet = {
        "source_id": 3,
        "terms": {"deliverables": [{"code": "youtube_short", "quantity": 2}], "paid_usage_days": 30},
    }
    assert (
        assess_scope("two Shorts plus 90 days of paid usage", None, sheet, "timeout").status
        == "uncertain"
    )


def test_approved_price_cannot_close_with_an_unresolved_addition(conversation):
    chat = conversation(creator="tomas")
    chat.say(BRIEF.format("one dedicated YouTube video"))
    assert chat.waiting_for_creator
    chat.approve()
    assert chat.snapshot["confirmable"]
    chat.say("Please add a custom feature inside your next upload.")
    assert close_blocker(chat.state) == "scope"
    chat.work()
    assert chat.confirm().status_code == 409
    chat.say("Yes.")
    assert not chat.agreement and not chat.waiting_for_creator


def test_scope_gap_survives_storage_and_cannot_be_bypassed_by_replaying_a_revision(conversation):
    from test_challenge_close import confirm

    chat = conversation(creator="tomas")
    chat.say(BRIEF.format(SHORTS))
    old = chat.state["offer_id"]
    chat.say("Please include one more placement during a live broadcast.")
    assert not chat.snapshot["confirmable"]
    assert confirm(chat.client, chat.id, old).status_code == 409
    chat.say("One YouTube integration and two Shorts.")
    assert chat.snapshot["confirmable"]
    assert confirm(chat.client, chat.id, old).status_code == 409
    assert chat.agreement is None


def test_timeout_cannot_price_a_comma_separated_subset(conversation):
    chat = conversation(creator="tomas")
    chat.say(BRIEF.format("two Shorts, a branded walkthrough on your show"), reading=TimeoutError())
    assert chat.turns[-1]["record"]["read_result"] == "timeout"
    assert close_blocker(chat.state) == "scope"
    assert not chat.state.get("quote")
    chat.say("Deal.")
    assert not chat.agreement and not chat.snapshot["confirmable"]


def test_followup_addition_cannot_erase_previous_missing_unit():
    outcome = negotiate(BRIEF.format(f"{SPOT} plus {SHORTS}"), 1, PROFILES["tomas"], NOW)
    follow = negotiate("Please add an interview.", 2, PROFILES["tomas"], NOW, previous=outcome["sheet"])
    gap = follow["sheet"]["scope_gap"]
    assert len(gap["uncovered"]) == 2
    assert gap["units"] == {"youtube_short": 2}
    partial = negotiate(
        "One YouTube integration and two Shorts.", 3, PROFILES["tomas"], NOW, previous=follow["sheet"]
    )
    assert close_blocker(partial["sheet"]) == "scope"


@pytest.mark.parametrize("standing", [False, True])
def test_answer_naming_only_the_extra_cannot_replace_original_units(standing):
    prior = None
    if standing:
        prior = negotiate(BRIEF.format(SHORTS), 1, PROFILES["tomas"], NOW)["sheet"]
    source = f"Please add {SPOT}." if standing else BRIEF.format(f"{SPOT} plus {SHORTS}")
    gap = negotiate(source, 2, PROFILES["tomas"], NOW, previous=prior)
    answer = negotiate("One YouTube integration.", 3, PROFILES["tomas"], NOW, previous=gap["sheet"])
    sheet = answer["sheet"]
    assert close_blocker(sheet) == "scope"
    assert sheet["terms"]["deliverables"] == [{"code": "youtube_short", "quantity": 2}]
    assert "full" in answer["reply"]
    resolved = negotiate(
        "Two Shorts and one YouTube integration.", 4, PROFILES["tomas"], NOW, previous=sheet
    )
    assert not close_blocker(resolved["sheet"])
    assert resolved["sheet"]["quote"]["total"] == "5300.00"


@pytest.mark.parametrize(
    "phrase",
    [
        "two Shorts, plus a branded walkthrough",
        "two Shorts and a product demo",
        "two Shorts and a brand takeover",
    ],
)
def test_list_members_survive_repeated_separators_and_modifiers(phrase):
    assert close_blocker(negotiate(BRIEF.format(phrase), 1, PROFILES["tomas"], NOW)["sheet"]) == "scope"


@pytest.mark.parametrize(
    "phrase", ["Please include a product demo.", "Also a sponsor spot.", "También una mención."]
)
def test_additions_block_prior_quote_across_phrasings(phrase):
    initial = negotiate(BRIEF.format(SHORTS), 1, PROFILES["tomas"], NOW)
    outcome = negotiate(phrase, 2, PROFILES["tomas"], NOW, previous=initial["sheet"])
    assert close_blocker(outcome["sheet"]) == "scope"
    assert not negotiate("Deal.", 3, PROFILES["tomas"], NOW, previous=outcome["sheet"]).get("accept")


@pytest.mark.parametrize(
    "message",
    ["Drop the spot.", "For the two Shorts only, use Spanish.", "I just wanted to confirm two Shorts."],
)
def test_partial_withdrawal_or_incidental_qualifier_cannot_clear_a_bundle(message):
    initial = negotiate(
        BRIEF.format("two Shorts and a custom outro and a sponsor spot"), 1, PROFILES["tomas"], NOW
    )
    assert len(initial["sheet"]["scope_gap"]["uncovered"]) == 2
    outcome = negotiate(message, 2, PROFILES["tomas"], NOW, previous=initial["sheet"])
    assert close_blocker(outcome["sheet"]) == "scope"


@pytest.mark.parametrize(
    "message",
    [
        "What is the price for two Shorts?",
        "What would two Shorts and one YouTube integration cost?",
        "Drop the mention.",
    ],
)
def test_questions_and_unrelated_withdrawals_keep_the_addition_open(message):
    prior = negotiate(BRIEF.format(SHORTS), 1, PROFILES["tomas"], NOW)
    gap = negotiate("Please add a sponsor spot.", 2, PROFILES["tomas"], NOW, previous=prior["sheet"])
    answer = negotiate(message, 3, PROFILES["tomas"], NOW, previous=gap["sheet"])
    assert close_blocker(answer["sheet"]) == "scope"


@pytest.mark.parametrize(
    ("item", "reference", "code"),
    [
        ("one Instagram Reel", "The Reel is for organic use only", "instagram_reel"),
        ("un Reel", "El Reel es para uso orgánico", "instagram_reel"),
        ("one YouTube Short", "That Short is for organic distribution", "youtube_short"),
        ("one TikTok video", "The TikTok video is for 30 days of paid usage", "tiktok_video"),
    ],
)
def test_definite_reference_does_not_add_a_unit(item, reference, code):
    from app.challenge.scope_coverage import assess_scope

    source = f"We need {item}. {reference}, net 30."
    sheet = {
        "source_id": 1,
        "terms": {"deliverables": [{"code": code, "quantity": 1}], "paid_usage_days": 30},
    }
    coverage = assess_scope(source, None, sheet, "fallback")
    assert coverage.status == "complete" and coverage.units == {code: 1}
    if "paid usage" in reference:
        sheet["terms"]["paid_usage_days"] = 0
        assert assess_scope(source, None, sheet, "fallback").status == "uncertain"


@pytest.mark.parametrize("extra", ["one Reel", "another Reel", "a second Reel", "one branded interview"])
def test_referencing_previous_item_does_not_hide_new_request(extra):
    from app.challenge.scope_coverage import assess_scope

    source = f"One Reel. The Reel is organic, plus {extra}."
    sheet = {"source_id": 1, "terms": {"deliverables": [{"code": "instagram_reel", "quantity": 1}]}}
    assert assess_scope(source, None, sheet, "fallback").status == "uncertain"
