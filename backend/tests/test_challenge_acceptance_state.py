"""Audit plan 3.2: a plain acceptance closes; anything less gets the terms back and one yes closes."""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation

LUCIA = PROFILES["lucia"]


def quoted(brief="We sell running shoes. One Instagram Reel in English on 2027-02-07, organic."):
    sheet = negotiation.negotiate(brief, 1, LUCIA, NOW)["sheet"]
    assert sheet["status"] == "quoted"
    return sheet


SPANISH = "Vendemos zapatillas de running. Un Reel de Instagram en español para el 7 de febrero de 2027, orgánico."


@pytest.mark.parametrize(
    "message",
    [
        "Great, we accept. Please send the contract.",
        "Perfect, we're happy to go ahead at USD 1,200.",
        "We're good with that, send over the agreement.",
        "Let's lock it in.",
        "Agreed — send the paperwork.",
        "Count us in.",
        "Yes please, book it.",
        "Happy with the terms, let's proceed.",
        "Fine by us.",
    ],
)
def test_a_plain_acceptance_closes(message):
    assert negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted()).get("accept")


@pytest.mark.parametrize(
    "message",
    [
        "Perfecto, cerramos así.",
        "Dale, avanzamos.",
        "Genial, aceptamos. Mándanos el contrato.",
        "Nos sirve, sigamos adelante.",
        "Ok, de acuerdo con los términos.",
        "Nos parece bien, adelante.",
        "Trato hecho por USD 1.200.",
        "Excelente, cuenten con nosotros.",
    ],
)
def test_a_plain_acceptance_closes_in_spanish(message):
    assert negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted(SPANISH)).get("accept")


@pytest.mark.parametrize(
    "message",
    [
        "Yes!",
        "Perfecto.",
        "Ok.",
        "Deal?",
        "Deal. When do you need the product?",
    ],
)
def test_a_yes_that_cannot_close_gets_the_terms_and_one_yes_closes(message):
    recap = negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted())
    assert not recap.get("accept")
    assert recap["sheet"]["pending_question"]["kind"] == "close_offer"
    assert "USD 1,200" in recap["reply"] and "rate stays" not in recap["reply"]
    assert negotiation.negotiate("Yes", 3, LUCIA, NOW, previous=recap["sheet"]).get("accept")


@pytest.mark.parametrize(
    "message",
    [
        "Deal, but we need 30 days of usage.",
        "Ok 1,000 then. Deal.",
        "Aceptamos si bajan a 1.000.",
        "We accept USD 900.",
    ],
)
def test_an_acceptance_that_changes_the_terms_never_closes(message):
    outcome = negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted())
    assert not outcome.get("accept")


def test_the_confirmation_belongs_to_one_turn_and_one_offer():
    recap = negotiation.negotiate("Yes!", 2, LUCIA, NOW, previous=quoted())
    # A different number in the yes is a counter, not a confirmation.
    assert not negotiation.negotiate("Yes, at 1,000.", 3, LUCIA, NOW, previous=recap["sheet"]).get(
        "accept"
    )
    # Any other turn in between ends the wait for a yes.
    asked = negotiation.negotiate("What's included in the Reel?", 3, LUCIA, NOW, previous=recap["sheet"])
    assert not asked["sheet"].get("pending_question")
    # The brand view never shows the flag.
    assert "pending_question" not in negotiation.brand_sheet(recap["sheet"])


@pytest.mark.parametrize(
    ("brief", "message", "language"),
    [
        (SPANISH, "Perfecto.", "es"),
        (SPANISH, "Ok.", "es"),
        ("We sell running shoes. One Instagram Reel in English on 2027-02-07, organic.", "Dale.", "en"),
        (SPANISH, "Can you do 2 Reels instead?", "en"),
    ],
)
def test_a_conversation_keeps_its_language_unless_the_brand_clearly_switches(brief, message, language):
    # Audit plan 3.7 (U6): one cue word is not a new language; a clear sentence is.
    outcome = negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted(brief))
    assert outcome["sheet"]["reply_language"] == language


def test_spanish_replies_write_amounts_the_spanish_way():
    from app.challenge.voice import Voice

    assert Voice(LUCIA, "es").usd("1200") == "USD 1.200"
    assert Voice(LUCIA, "es").usd("1917.50") == "USD 1.917,50"
    assert Voice(LUCIA, "en").usd("1917.50") == "USD 1,917.50"


# Live-retest step 7: simulated brands close by restating the offer, often with a paperwork
# request. Each of these stalled until the brand pressed the button.
RESTATED_REEL = "We sell running shoes. One Instagram Reel in Spanish on February 9, 2027, organic only, no exclusivity, net 30."
RESTATED_STORIES = "Vendemos zapatillas. Un set de 3 historias en español para el 9 de febrero de 2027, orgánico, sin exclusividad, pago a 30 días."


@pytest.mark.parametrize(
    ("brief", "message"),
    [
        (
            RESTATED_REEL,
            "Okay, 1,200 for the Reel on Feb 9, organic only, no exclusivity, net 30 - that works for us, let's lock it in. Send over whatever you need to confirm and we'll get the paperwork moving.",
        ),
        (
            RESTATED_REEL,
            "Perfect, we're locked in at 1,200 for the Reel on Feb 9, organic only, no exclusivity, net 30. Thanks for working with us on this, I'll send the paperwork over shortly!",
        ),
        (
            RESTATED_REEL,
            "Okay, 1,200 for a single Reel, organic only, no exclusivity, net 30 works for us. Let's lock it in, can you send over the agreement?",
        ),
        (
            RESTATED_REEL,
            "Great, we're ready to lock it in: one Spanish Reel on Feb 9, organic only, no exclusivity, net 30, at $1,200. Please send the agreement over whenever it's ready and we'll get it signed.",
        ),
        (
            RESTATED_REEL,
            "Yes, confirming: one Instagram Reel in Spanish on February 9, 2027, organic use only, no exclusivity, net 30, for USD 1,200. Thanks for working with us on this!",
        ),
        (
            RESTATED_REEL,
            "Great, 1,200 it is. Please go ahead and lock in one Spanish Reel on Feb 9, organic only, no exclusivity, net 30, and send over whatever you need from us to get it moving.",
        ),
        (
            RESTATED_REEL,
            "Yes, confirmed on exactly those terms: one Spanish Reel on Feb 9, 2027, organic only, no exclusivity, net 30, USD 1,200. Any update on the posting time and the shipping address for the samples?",
        ),
        (
            RESTATED_REEL,
            "Perfect, consider it locked in at 1,200 for the Reel on Feb 9, organic only, no exclusivity, net 30. Please send over the contract and invoice details.",
        ),
        (
            RESTATED_STORIES,
            "Perfecto, entonces cerramos el set de 3 historias en español para el 9 de febrero de 2027, orgánico, sin exclusividad, a USD 450 y pago a 30 días. ¿Me pasás los pasos para confirmarlo y la factura? ¡Gracias por la paciencia!",
        ),
        (
            RESTATED_STORIES,
            "¡Genial, entonces lo dejamos confirmado! Set de 3 historias en español el 9 de febrero, USD 450, orgánico, sin exclusividad y pago a 30 días. Mil gracias, quedamos atentos a los próximos pasos 🙌",
        ),
        (
            RESTATED_STORIES,
            "¡Dale, perfecto! Cerramos el set de 3 Stories por 450 USD, el 9 de febrero de 2027, orgánico, sin exclusividad y pago a 30 días. Mandame los pasos para confirmarlo. ¡Gracias!",
        ),
    ],
)
def test_a_yes_that_restates_the_offer_closes(brief, message):
    sheet = negotiation.negotiate(brief, 1, LUCIA, NOW)["sheet"]
    assert sheet["status"] == "quoted"
    assert negotiation.negotiate(message, 2, LUCIA, NOW, previous=sheet).get("accept")


@pytest.mark.parametrize(
    "message",
    [
        "Okay, 1,100 for the Reel on Feb 9, organic only, no exclusivity, net 30 - that works for us, let's lock it in.",
        "Perfect, let's lock it in at USD 1,200 for the Reel, no exclusivity, net 30. Please send the confirmation and I'll get it to my client for sign-off today.",
        "Deal at 1,200 for the Reel, but we also need a Story.",
        "Deal at 1,200 for the Reel on Feb 9 once legal signs off.",
        "Okay, 1,200 works for us. Can you do net 15 instead?",
        "Deal at 1,200 if you add a Story.",
        "1,200 works for the Reel on Feb 9. Is that your best price?",
        "We're locked in at 1,200 for the Reel, plus whitelisting for 30 days.",
    ],
)
def test_a_restated_yes_that_changes_or_hedges_does_not_close(message):
    sheet = negotiation.negotiate(RESTATED_REEL, 1, LUCIA, NOW)["sheet"]
    assert not negotiation.negotiate(message, 2, LUCIA, NOW, previous=sheet).get("accept")


RESTATED_PAIR = "We sell running shoes. One Instagram Reel and one TikTok video in Spanish on February 9, 2027, organic only, no exclusivity, net 30."
RESTATED_PAID = "We sell running shoes. One Instagram Reel in Spanish on February 9, 2027 with 30 days of worldwide paid usage, no exclusivity, net 30."


@pytest.mark.parametrize(
    ("brief", "message"),
    [
        (
            RESTATED_PAIR,
            "Ok, {total} for the Reel plus the TikTok, organic, no exclusivity, net 30 works for us. Let's lock it in, thanks for being flexible with all my changes!",
        ),
        (
            RESTATED_PAIR,
            "Perfect, we're locked in at ${total} for the Reel plus the TikTok on Feb 9, 2027, organic, no exclusivity, net 30. Please send over the agreement and we'll get it signed. Thanks so much!",
        ),
        (
            RESTATED_PAIR,
            "Our budget is {total} USD all in, so Reel plus TikTok, organic, Feb 9, no exclusivity, net 30 at {total} works for us. Deal, let's lock it in!",
        ),
        (
            RESTATED_PAID,
            "Yes, confirming: Instagram Reel in Spanish on Feb 9, 2027, 30 days worldwide paid usage, no exclusivity, net 30, USD {total}. Please send over the details and next steps.",
        ),
        (
            RESTATED_PAID,
            "Ok, {total} for the full scope works for us, let's go ahead. Can you send over the booking confirmation and invoice details so we can get it moving this week?",
        ),
    ],
)
def test_a_restated_yes_on_a_package_closes(brief, message):
    # Second Haiku run: a pair of deliverables and an offer with paid usage still stalled.
    sheet = negotiation.negotiate(brief, 1, LUCIA, NOW)["sheet"]
    total = f"{int(float(sheet['quote']['total'])):,}"
    assert negotiation.negotiate(message.format(total=total), 2, LUCIA, NOW, previous=sheet).get(
        "accept"
    )


def test_organic_restated_on_an_offer_with_paid_usage_does_not_close():
    sheet = negotiation.negotiate(RESTATED_PAID, 1, LUCIA, NOW)["sheet"]
    total = f"{int(float(sheet['quote']['total'])):,}"
    message = (
        f"Ok, {total} for the Reel, organic, no exclusivity, net 30 works for us. Let's lock it in."
    )
    assert not negotiation.negotiate(message, 2, LUCIA, NOW, previous=sheet).get("accept")


@pytest.mark.parametrize(
    ("brief", "message", "expected"),
    [
        (RESTATED_PAIR, "Reel plus TikTok, organic, Feb 9, no exclusivity, net 30.", 1),
        (RESTATED_PAIR, "Plus one more Reel.", 2),
        (RESTATED_REEL, "Plus a TikTok, please.", 1),
    ],
)
def test_items_listed_with_plus_restate_the_package_instead_of_doubling_it(brief, message, expected):
    # Second Haiku run: "Reel plus TikTok" restated as the package was quoted as 2 Reels and 2 TikToks.
    sheet = negotiation.negotiate(brief, 1, LUCIA, NOW)["sheet"]
    lines = negotiation.negotiate(message, 2, LUCIA, NOW, previous=sheet)["sheet"]["quote"][
        "offer_terms"
    ]["deliverables"]
    assert {line["code"]: line["quantity"] for line in lines}["instagram_reel"] == expected
    assert {line["code"] for line in lines} == {"instagram_reel", "tiktok_video"}


@pytest.mark.parametrize(
    ("message", "field", "value"),
    [
        (
            "Okay, 1,200 for the Reel on Feb 10, organic only, no exclusivity, net 30 works for us, let's lock it in.",
            "publication_date",
            "2027-02-10",
        ),
        (
            "Okay, 1,200 for the Reel on Feb 9, organic only, no exclusivity, net 15 works for us, let's lock it in.",
            "payment_days",
            15,
        ),
    ],
)
def test_a_yes_that_changes_a_term_requires_confirmation_even_at_the_same_price(message, field, value):
    sheet = negotiation.negotiate(RESTATED_REEL, 1, LUCIA, NOW)["sheet"]
    outcome = negotiation.negotiate(message, 2, LUCIA, NOW, previous=sheet)
    assert not outcome.get("accept")
    assert negotiation.negotiate("Deal.", 3, LUCIA, NOW, previous=outcome["sheet"]).get("accept")
    assert outcome["sheet"]["quote"]["total"] == "1200.00"
    assert outcome["sheet"]["quote"]["offer_terms"][field] == value
