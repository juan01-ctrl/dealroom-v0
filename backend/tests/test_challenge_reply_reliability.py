import asyncio
from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_challenge_pricing import PROFILES
from test_challenge_qualification import decide

from app.challenge.drafting import draft_reply, draft_request
from app.challenge.grammar.dates import date_evidence
from app.challenge.negotiation import cover_questions
from app.challenge.terms import term_patch
from app.challenge.voice import Voice


@pytest.mark.parametrize(
    "wording",
    [
        "December 3 of 2026",
        "3 of December of 2026",
        "December 3rd, 2026",
        "December 3rd 2026",
        "Dec. 3, 2026",
        "3rd December, 2026",
        "3 December 2026",
        "3rd of December 2026",
        "el 3 de diciembre del 2026",
        "3 de diciembre de 2026",
        "3 de diciembre 2026",
        "2026-12-03",
        "December 3rd of 2026",
        "December 3, of 2026",
        "03 de diciembre del 2026",
    ],
)
def test_explicit_year_survives_parsing(wording):
    result, invalid = date_evidence(f"We need publication on {wording}.", date(2026, 12, 9))
    assert not invalid
    assert result and result[0] == date(2026, 12, 3)


def test_unrecognized_nearby_year_prevents_yearless_roll_forward():
    result, invalid = date_evidence(
        "Let's publish December 3 during calendar year 2026.", date(2026, 12, 9)
    )
    assert invalid
    assert result is None


@pytest.mark.parametrize(
    ("source", "profile", "status"),
    [
        (
            (
                "We make laptop stands. One YouTube integration in Spanish on 2027-01-14, "
                "240 days of worldwide paid usage, net 45, no exclusivity, budget USD 5,000. "
                "Do you delete the video after the license ends?"
            ),
            "tomas",
            "awaiting_review",
        ),
        (
            (
                "We're a betting site. One Reel in Spanish on 2027-01-14. "
                "Can you send a media kit? Do you delete the video after the license ends?"
            ),
            "lucia",
            "declined",
        ),
    ],
)
def test_reply_addresses_questions_alongside_the_decision(source, profile, status):
    outcome = decide(source, profile=profile)
    assert outcome["sheet"]["status"] == status
    # Decision D2: the creator's setting answers it, alongside the decision. A declined brand
    # still gets the answer, without an offer to renew (families R08).
    assert "nothing is deleted when the license ends" in outcome["reply"].casefold()
    assert ("renew" in outcome["reply"].casefold()) == (status != "declined")
    if status == "declined":
        assert "media kit" in outcome["reply"]


@pytest.mark.parametrize(
    ("lang", "template", "addition"),
    [
        (
            "es",
            "Solo Lucía puede responder esa consulta.",
            " Ya se lo dejé planteado a Lucía.",
        ),
        ("en", "Only Lucía can answer that.", " I've escalated that to Lucía."),
        ("en", "Could you share more details?", " Let's confirm by Friday."),
        ("es", "¿Nos comparten más detalles?", " Lo revisamos esta semana."),
        ("en", "Only Lucía can answer that.", " You'll hear back from us."),
        ("es", "Solo Lucía puede responder.", " Les mando novedades."),
    ],
)
def test_drafts_cannot_add_action_claims(lang, template, addition):
    async def drafter(_):
        return template + addition

    request = draft_request(
        template, policy={"id": "lucia"}, language=lang, creator_name="Lucía", brand_message=""
    )
    result = asyncio.run(draft_reply(drafter, request, 10))
    assert result.reply == template
    assert result.rejected in {"invalid_length", "question", "commitment"}


@pytest.mark.parametrize(
    ("source", "unread_field"),
    [
        ("A Reel, or two.", "deliverables"),
        ("Exclusivity for 30 days or 2 months.", "exclusivity_days"),
        ("30 days of paid usage or 2 months.", "paid_usage_days"),
        ("Publication on December 3 or January.", "publication_date"),
    ],
)
def test_partial_match_does_not_ignore_an_alternative(source, unread_field):
    patch, unresolved = term_patch(source, today=date(2026, 12, 9))
    assert unread_field in unresolved
    assert unread_field not in patch


@given(
    st.sampled_from(("The total is USD 1,200.", "I’ll run this by Lucía.", "What date works?")),
    st.sets(
        st.sampled_from(
            (
                ("Can you send your media kit?", "media kit"),
                ("Do you delete the video after the license ends?", "deleted"),
                ("Who should be on the call?", "“Who should be on the call?”"),
            )
        )
    ),
    st.booleans(),
    st.booleans(),
)
def test_reply_composition_keeps_the_decision_and_all_questions(decision, questions, change, missing):
    obligations = (" The new Reel is included." if change else "") + (
        " Please share the date." if missing else ""
    )
    template = decision + obligations
    reply, noted = cover_questions(
        " ".join(question for question, _ in sorted(questions)),
        Voice(PROFILES["lucia"], "en"),
        template,
        held=decision == "I’ll run this by Lucía.",
    )
    assert reply.startswith(template)
    assert all(topic in reply for _, topic in questions)
    # Every question the reply says was noted is in the note the creator sees.
    assert "noted your" not in reply or noted


def test_a_draft_can_keep_a_real_escalation_from_its_template():
    template = "I’ve escalated this to Lucía."

    async def drafter(_):
        return "brief"

    request = draft_request(
        template, policy={"id": "lucia"}, language="en", creator_name="Lucía", brand_message=""
    )
    result = asyncio.run(draft_reply(drafter, request, 10))
    assert result.reply == f"Thanks for the details. {template}"


@pytest.mark.parametrize(
    ("message", "category"),
    [
        ("We sell electrolyte drink mixes for running.", "sports_drinks"),
        ("Vendemos monitores de computadora.", "computer_peripherals"),
        ("We make cycling jerseys and shoes.", "fitness_apparel"),
        ("We sell trail running shoes.", "fitness_apparel"),
        ("We make a note taking app for classes.", "software_apps"),
    ],
)
def test_specific_product_wording_preserves_the_applicable_category_policy(message, category):
    from app.challenge.grammar.categories import categories_in

    assert set(categories_in(message)) == {category}
