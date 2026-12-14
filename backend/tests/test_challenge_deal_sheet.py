from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from test_challenge_pricing import PROFILES

from app.challenge import negotiation
from app.challenge.deal_sheet import DealSheet

NOW = datetime(2026, 12, 2, tzinfo=UTC)
BRIEF = (
    "We are a fitness apparel brand. One Instagram Reel in Spanish on 2026-12-18, "
    "organic only, no exclusivity, net 30. Our budget is USD 800."
)


def test_a_stored_sheet_reads_back_to_the_same_json():
    sheet = negotiation.negotiate(BRIEF, 1, PROFILES["lucia"], NOW, language="en")["sheet"]
    stored = sheet | {"revision_id": "r1", "offer_id": "r1", "comparison": {"kept": True}}
    assert DealSheet.model_validate(stored).dump() == stored


def test_optional_keys_are_omitted_rather_than_null():
    sheet = negotiation.negotiate(BRIEF, 1, PROFILES["lucia"], NOW, language="en")["sheet"]
    assert "pending_question" not in sheet
    assert "last_published_terms" not in sheet
    assert sheet["original_deliverables"] == [{"code": "instagram_reel", "quantity": 1}]


def test_a_malformed_sheet_is_rejected_instead_of_priced():
    with pytest.raises(ValidationError):
        DealSheet.model_validate({"terms": {"deliverables": "one reel"}})
    with pytest.raises(ValidationError):
        DealSheet.model_validate({"status": "agreed_by_model"})


def test_turn_flags_replace_the_sheets_own_set_or_cleared():
    from app.challenge.deal_sheet import TURN_FLAGS, turn_flags, with_turn_flags

    sheet = {
        "status": "quoted",
        "quote": {"total": "1200.00"},
        "offer_id": "a",
        "reply_language": "en",
        "pending_question": {"kind": "close_offer", "offer": "old-offer"},
        "noted_questions": ["Is she vegan?"],
    }
    turn = sheet | {"reply_language": "es", "authority_noted": True}
    turn.pop("pending_question")
    flags = turn_flags(turn)
    assert set(flags) == set(TURN_FLAGS)
    merged = with_turn_flags(sheet, flags)
    # Set and changed flags are taken, a flag the turn dropped is cleared, the offer is untouched.
    assert merged["reply_language"] == "es" and merged["authority_noted"] is True
    assert "pending_question" not in merged
    assert merged["noted_questions"] == ["Is she vegan?"]
    assert {key: merged[key] for key in ("status", "quote", "offer_id")} == {
        key: sheet[key] for key in ("status", "quote", "offer_id")
    }
    # Only known flags are read back: nothing else saved with them can rewrite the deal.
    assert with_turn_flags(sheet, {"quote": None, "status": "declined"}) == sheet


def test_every_flag_a_kept_offer_turn_can_set_is_a_turn_flag():
    """A kept-offer turn returns the previous sheet plus flags. Whatever it changed must be in
    TURN_FLAGS, or the store drops it and the next turn never sees it."""
    from test_challenge_qualification import BASE, decide

    from app.challenge.deal_sheet import TURN_FLAGS

    opening = decide(BASE)["sheet"]
    for message in (
        "Perfecto.",
        "ok",
        "Does she have a favourite gym brand?",
        "¿Qué cámara usa?",
        "Thanks, talk soon!",
        "yes",
    ):
        turn = decide(message, previous=opening)
        if not turn.get("preserve_offer"):
            continue
        changed = {
            key
            for key in set(opening) | set(turn["sheet"])
            if opening.get(key) != turn["sheet"].get(key)
        }
        assert changed <= set(TURN_FLAGS), (message, changed)


def test_a_sheet_stored_before_the_pending_question_reads_its_offer_key_as_one():
    from app.challenge.deal_sheet import DealSheet

    sheet = DealSheet.model_validate({"status": "quoted", "awaiting_confirmation": "offer-1"})
    assert sheet.pending("close_offer").offer == "offer-1"
    assert sheet.phase == "awaiting_brand"
    assert "awaiting_confirmation" not in sheet.dump()


def test_the_phase_follows_the_sheet():
    from app.challenge.deal_sheet import DealSheet

    assert DealSheet().phase == "intake"
    assert DealSheet(status="quoted", quote={"total": "1200.00"}).phase == "quoted"
    assert DealSheet(status="awaiting_review").phase == "awaiting_creator"
    assert DealSheet(status="declined").phase == "closed"
