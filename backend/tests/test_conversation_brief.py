"""Reply quality and the brief's own words.

- One price statement per reply: a standard rate already given is not followed by "the price
  depends on the scope" (R10).
- A written reply may not deny a fact the template states, nor name a format nobody asked
  for (R10).
- The brief's content notes are kept in the brand's words, shown back, and never priced (R11).
- A budget under every standard rate on the card is said in the first reply, with the
  starting price; label-value briefs ("Exclusivity period: 1 month") are read (R12).
"""

from datetime import UTC, datetime, timedelta

import pytest
from test_challenge_qualification import NOW, PROFILES
from test_conversation_closing import brief

from app.challenge import negotiation
from app.challenge.drafting import check_full, draft_request
from app.challenge.reader import ReadNote, brief_notes, validate_read
from app.challenge.terms import term_patch

# R10: one price statement.


@pytest.mark.parametrize(
    "message",
    [
        "Hi, skincare brand. How much is a YouTube Short? What is the lowest price?",
        "Hi, skincare brand. What's the price of a YouTube Short, and your best price?",
    ],
)
def test_a_standard_rate_is_not_followed_by_the_price_depends_on_the_scope(message):
    reply = negotiation.negotiate(message, 1, PROFILES["tomas"], NOW)["reply"]
    assert "USD 900" in reply
    assert "depends on the scope" not in reply


def test_with_no_rate_given_the_scope_answer_stays():
    reply = negotiation.negotiate(
        "Hi, skincare brand here. What is the lowest price Tomás can do?", 1, PROFILES["tomas"], NOW
    )["reply"]
    assert "USD" not in reply
    assert "depends on the scope" in reply


# R10: the draft check.

FACTS = (
    "Lucía's rate for an Instagram Reel in English on March 3, 2027 is USD 1,200. Terms: organic "
    "use only, no exclusivity, net 30."
)


def draft(facts=FACTS, brand="Can you send the terms again?"):
    return draft_request(
        facts,
        policy={"id": "lucia"},
        language="en",
        creator_name="Lucía",
        brand_message=brand,
        transcript=[{"role": "brand", "text": brand}],
        situation={},
        offered=["instagram_reel"],
    )


@pytest.mark.parametrize(
    "reply",
    [
        (
            "Lucía's rate for an Instagram Reel in English is USD 1,200, organic use only, no exclusivity, "
            "net 30. I don't have the go-live date yet, so March 3, 2027 is a placeholder."
        ),
        (
            "We still don't have the publication date. The Reel in English on March 3, 2027 is USD 1,200, "
            "organic use only, no exclusivity, net 30."
        ),
    ],
)
def test_a_draft_that_denies_a_stated_date_is_rejected(reply):
    assert check_full(reply, draft()) == "false_denial"


def test_a_denial_is_allowed_when_the_template_does_not_state_the_field():
    facts = "Could you confirm the publication date for the Instagram Reel?"
    reply = "I don't have the publication date yet: could you confirm it for the Instagram Reel?"
    assert check_full(reply, draft(facts)) is None


def test_a_draft_that_names_a_format_nobody_asked_for_is_rejected():
    reply = (
        "Lucía's rate for an Instagram Reel and a TikTok video in English on March 3, 2027 is "
        "USD 1,200. Terms: organic use only, no exclusivity, net 30."
    )
    assert check_full(reply, draft()) == "new_format"


def test_a_format_the_brand_named_may_be_named_back():
    reply = (
        "TikTok isn't part of this one: Lucía's rate for an Instagram Reel in English on March 3, "
        "2027 is USD 1,200. Terms: organic use only, no exclusivity, net 30."
    )
    assert check_full(reply, draft(brand="Could we swap it for a TikTok?")) is None


def test_the_faithful_draft_passes():
    reply = (
        "Here it is again: an Instagram Reel in English on March 3, 2027 for USD 1,200, organic "
        "use only, no exclusivity, net 30."
    )
    assert check_full(reply, draft()) is None


# R11: content notes.

MESSAGE = (
    "We sell running shoes. One Instagram Reel in English on 2027-02-07, organic. Please show the "
    "new trail sole up close and mention the free returns. Use #RunFree."
)


def test_only_notes_in_the_brands_words_and_without_terms_are_kept():
    notes = [
        ReadNote(quote="show the new trail sole up close"),
        ReadNote(quote="mention the free returns"),
        ReadNote(quote="say it is the best shoe ever"),
        ReadNote(quote="One Instagram Reel in English"),
    ]
    assert brief_notes(notes, MESSAGE) == [
        "show the new trail sole up close",
        "mention the free returns",
    ]
    priced = "Budget USD 900 for the Reel. Exclusivity for 30 days."
    assert brief_notes([ReadNote(quote="Budget USD 900 for the Reel")], priced) == []
    assert brief_notes([ReadNote(quote="Exclusivity for 30 days")], priced) == []


def note_reading():
    return {
        "act": "change",
        "notes": [
            {"quote": "show the new trail sole up close"},
            {"quote": "mention the free returns"},
        ],
    }


def test_a_note_survives_a_long_thread_and_shows_in_the_recap_and_agreement(conversation):
    chat = conversation()
    day = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()
    chat.say(MESSAGE.replace("2027-02-07", day), reading=note_reading())
    total = chat.snapshot["deal"]["quote"]["total"]
    for message in (
        "Thanks, checking internally.",
        "Does Lucía have a media kit?",
        "Could we do USD 1,000?",
        "What about USD 1,100?",
        "Ok, let me check with my team.",
        "Is the date flexible?",
        "Thanks.",
        "We're still reviewing.",
    ):
        chat.say(message)
    recap = chat.say("Can you recap the terms?")
    assert "“show the new trail sole up close”" in recap
    assert "“#RunFree”" in recap
    deal = chat.snapshot["deal"]
    assert deal["brief_notes"][:3] == [
        "show the new trail sole up close",
        "mention the free returns",
        "#RunFree",
    ]
    assert deal["quote"]["total"] <= total
    chat.confirm()
    assert chat.agreement
    assert chat.snapshot["deal"]["brief_notes"]


def test_a_note_never_changes_the_price():
    plain = negotiation.negotiate(MESSAGE.split(" Please")[0], 1, PROFILES["lucia"], NOW)
    raw = {"act": "change", "notes": [{"quote": "show the new trail sole up close"}]}
    reading = validate_read(raw, MESSAGE, PROFILES["lucia"]["rates"], today=NOW.date())
    noted = negotiation.negotiate(MESSAGE, 1, PROFILES["lucia"], NOW, model_reading=reading)
    assert noted["sheet"]["brief_notes"] == ["show the new trail sole up close", "#RunFree"]
    assert noted["sheet"]["quote"]["total"] == plain["sheet"]["quote"]["total"]


# R12: a budget under the card, and label-value briefs.


@pytest.mark.parametrize(
    ("creator", "message", "language", "expected"),
    [
        (
            "tomas",
            (
                "We sell coffee. One Instagram Reel and a TikTok in English for March 10, 2027. "
                "Compensation is targeting $400 for creators."
            ),
            "en",
            "USD 400 is under Tomás's standard rates: the lowest is a Twitch mention at USD 600.",
        ),
        (
            "tomas",
            (
                "Hola, somos una marca de café. Queremos un Reel de Instagram en español para el 10 de "
                "marzo de 2027. Presupuesto USD 300."
            ),
            "es",
            (
                "USD 300 queda por debajo de las tarifas estándar de Tomás: la más baja es una mención en "
                "Twitch a USD 600."
            ),
        ),
        (
            "lucia",
            "We sell coffee. Some content for March 10, 2027. Budget USD 200.",
            "en",
            "USD 200 is under Lucía's standard rates",
        ),
    ],
)
def test_a_budget_under_every_standard_rate_is_said_in_the_first_reply(
    creator, message, language, expected
):
    outcome = negotiation.negotiate(message, 1, PROFILES[creator], NOW, language=language)
    assert expected in outcome["reply"]
    assert not outcome["sheet"].get("quote")


@pytest.mark.parametrize(
    "message",
    [
        "We sell coffee. One Instagram Reel in English for March 10, 2027. Budget USD 800.",
        "We sell coffee. One YouTube Short in English for March 10, 2027. Budget USD 400.",
    ],
)
def test_no_fit_sentence_when_the_budget_reaches_the_card_or_a_card_format_is_quoted(message):
    reply = negotiation.negotiate(message, 1, PROFILES["tomas"], NOW)["reply"]
    assert "under Tomás's standard rates" not in reply


@pytest.mark.parametrize(
    ("text", "field", "days"),
    [
        ("Category Exclusivity period: 1 month", "exclusivity_days", 30),
        ("Exclusivity: 30 days", "exclusivity_days", 30),
        ("Exclusividad: 2 meses", "exclusivity_days", 60),
        ("Paid Rights: 60 days", "paid_usage_days", 60),
        ("Paid rights: 2 months", "paid_usage_days", 60),
        ("Paid usage: 30 days", "paid_usage_days", 30),
        ("Pauta: 90 días", "paid_usage_days", 90),
    ],
)
def test_label_value_periods_are_read(text, field, days):
    patch = term_patch(text)[0]
    assert patch[field][0] == days


def test_a_label_value_brief_is_priced_with_its_periods():
    outcome = negotiation.negotiate(
        f"{brief()} Paid Rights: 60 days. Exclusivity period: 1 month.".replace(
            "organic only, no exclusivity, ", ""
        ),
        1,
        PROFILES["lucia"],
        NOW,
    )
    terms = outcome["sheet"]["terms"]
    assert (terms["paid_usage_days"], terms["exclusivity_days"]) == (60, 30)
    assert outcome["sheet"]["quote"]


def test_the_draft_check_knows_every_format_on_the_deal():
    from app.challenge.workflow import offered_formats

    sheet = {
        "terms": {"deliverables": [{"code": "tiktok_video", "quantity": 2}]},
        "quote": {"offer_terms": {"deliverables": [{"code": "instagram_reel", "quantity": 1}]}},
    }
    previous = {"terms": {"deliverables": [{"code": "stories_set_of_three", "quantity": 1}]}}
    assert offered_formats({"sheet": sheet}, previous) == [
        "tiktok_video",
        "instagram_reel",
        "stories_set_of_three",
    ]


def test_a_question_is_never_kept_as_a_content_note():
    message = "Would she shoot in a studio or outside? A mountain hike would be ideal. Can she tag us?"
    notes = [
        ReadNote(quote="Would she shoot in a studio or outside"),
        ReadNote(quote="Can she tag us?"),
        ReadNote(quote="A mountain hike would be ideal"),
    ]
    assert brief_notes(notes, message) == ["A mountain hike would be ideal"]


@pytest.mark.parametrize(
    ("message", "note"),
    [
        (
            (
                "Budget USD 1,200. Key talking point: the bottle is made from recycled aluminum, "
                "please say it on camera."
            ),
            "the bottle is made from recycled aluminum",
        ),
        (
            "Talking points: battery lasts two days; fast charging",
            "battery lasts two days; fast charging",
        ),
        ("CTA - use code RUN20 at checkout.", "use code RUN20 at checkout"),
        ("Key message: made for night runs. Thanks!", "made for night runs"),
        (
            "Mensaje clave: hecho con plástico reciclado, por favor mencionalo.",
            "hecho con plástico reciclado",
        ),
    ],
)
def test_a_labelled_talking_point_is_read_by_code(message, note):
    assert negotiation.labeled_notes(message) == [note]


def test_a_labelled_note_that_names_a_price_is_not_a_note():
    assert negotiation.labeled_notes("Call to action: visit the store, budget $500") == []


@pytest.mark.parametrize(
    ("quote", "grammar", "model", "kept"),
    [
        # The brand wrote the year: the model moving it is a misreading, not a second date.
        ("December 3 of 2026", "2026-12-03", "2027-12-03", "2026-12-03"),
        ("December 3, 2026", "2026-12-03", "2027-12-03", "2026-12-03"),
        ("3 de diciembre de 2026", "2026-12-03", "2027-12-03", "2026-12-03"),
        # No year written, or a different day: still a question.
        ("December 3", "2026-12-03", "2027-12-03", None),
        ("December 3 of 2026", "2026-12-03", "2026-12-04", None),
    ],
)
def test_a_year_the_brand_wrote_wins_over_the_models_reading(quote, grammar, model, kept):
    from datetime import date

    from app.challenge.reader import ModelReading, merge_fields

    patch = {"publication_date": (date.fromisoformat(grammar), quote)}
    issues, unresolved = {}, set()
    reading = ModelReading(publication_date=date.fromisoformat(model), publication_date_quote=quote)
    merge_fields(patch, unresolved, issues, reading)
    found = patch.get("publication_date", (None,))[0]
    assert (found.isoformat() if found else None) == kept
    assert ("publication_date" in issues) is (kept is None)


def test_the_budget_fit_sentence_is_said_once_per_budget():
    first = negotiation.negotiate(
        "We sell coffee. One Instagram Reel and a TikTok in English for March 10, 2027. Budget $400.",
        1,
        PROFILES["tomas"],
        NOW,
    )
    fit = "under Tomás's standard rates"
    assert fit in first["reply"]
    same = negotiation.negotiate(
        "What about just a UGC video?", 2, PROFILES["tomas"], NOW, previous=first["sheet"]
    )
    assert fit not in same["reply"]
    raised = negotiation.negotiate(
        "We could do $500 instead.", 3, PROFILES["tomas"], NOW, previous=same["sheet"]
    )
    assert "USD 500 is under Tomás's standard rates" in raised["reply"]


@pytest.mark.parametrize(
    "text",
    [
        "Exclusivity: none",
        "Exclusivity: none, zero days, so Tomás is not restricted in any way.",
        "Exclusividad: ninguna",
        "zero days of exclusivity",
        "Exclusivity: 0 days",
        "Exclusivity is not needed.",
    ],
)
def test_a_labelled_or_zero_exclusivity_is_no_exclusivity(text):
    # Live-retest step 7: "Exclusivity: none" was asked about four times in a row.
    from app.challenge.terms import term_patch

    patch, unresolved = term_patch(text)
    assert patch["exclusivity_days"][0] == 0 and not unresolved
    assert term_patch("Exclusivity: 60 days")[0]["exclusivity_days"][0] == 60
