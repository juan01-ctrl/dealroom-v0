"""Findings from the Dec 8 stress test against the hosted demo (Claude Sonnet, 22 conversations)."""

import pytest
from test_challenge_pricing import PROFILES
from test_challenge_qualification import NOW, decide

from app.challenge import negotiation
from app.challenge.approval_policy import guidance_amount
from app.challenge.drafting import check_draft
from app.challenge.grammar.categories import categories_in
from app.challenge.grammar.deliverables import detect_deliverables
from app.challenge.grammar.intent import is_short_assent
from app.challenge.terms import Terms, brand_reply_language, parse_scope_edit, term_patch
from app.challenge.voice import Voice

LUCIA_BRIEF = (
    "We're a fitness apparel brand. One Instagram Reel in English on 2027-03-03, organic only, "
    "no exclusivity, net 30."
)


def quoted(profile="lucia", brief=LUCIA_BRIEF + " Budget USD 900."):
    return decide(brief, profile)["sheet"]


@pytest.mark.parametrize(
    "message",
    [
        "Queremos una integración en un video de YouTube, en español.",
        "We'd like an integration in one of his YouTube videos.",
        "One YouTube video integration please.",
    ],
)
def test_youtube_integration_phrasings_are_read(message):
    lines, _ = detect_deliverables(message)
    assert lines == [{"code": "youtube_integration", "quantity": 1}]


def test_missing_deliverables_question_names_the_creators_formats():
    reply = decide("Hola! Somos Pixel Audio, hacemos auriculares.", "tomas")["reply"]
    assert "Los formatos de Tomás son" in reply
    assert "integración en YouTube" in reply


@pytest.mark.parametrize(
    "message", ["Somos KeyForge, teclados mecánicos gamer.", "We sell gaming mechanical keyboards."]
)
def test_gaming_keyboards_are_gaming_peripherals(message):
    assert "gaming_peripherals" in categories_in(message)


def test_an_elided_exclusivity_period_is_read():
    patch, unresolved = term_patch("¿Y si bajamos a 90 días de pauta, 60 de exclusividad y pago a 30?")
    assert patch["exclusivity_days"][0] == 60
    assert patch["paid_usage_days"][0] == 90
    assert "exclusivity_days" not in unresolved


def test_an_amount_is_never_read_as_days_of_rights():
    patch, _ = term_patch("Podemos pagar USD 500 de exclusividad extra.")
    assert patch.get("exclusivity_days", (None,))[0] != 500


def test_drop_one_item_and_keep_the_rest():
    current = Terms(
        deliverables=[
            {"code": "instagram_reel", "quantity": 1},
            {"code": "stories_set_of_three", "quantity": 1},
            {"code": "tiktok_video", "quantity": 1},
        ]
    )
    edit = parse_scope_edit("Actually drop the Stories, keep the Reel and the TikTok.", current)
    assert edit.operation == "remove"
    assert [line.code for line in edit.items] == ["stories_set_of_three"]


def test_a_mocked_price_is_not_an_offer():
    patch, unresolved = term_patch("lol $1,200 for a 30 sec video? are you serious? that's a joke.")
    assert "brand_amount" not in patch
    assert "brand_amount" not in unresolved
    # A plain question still counters.
    assert term_patch("Can you do $1,000?")[0]["brand_amount"][0] == "1000.00"


def test_amount_works_is_a_short_yes():
    assert is_short_assent("Ok, $1,400 works. Deal!")
    assert is_short_assent("$1,200 works for us.")


def test_a_brand_switching_to_spanish_gets_spanish():
    message = (
        "Perdón, mejor sigo en español que es más fácil para mí. La fecha sería el 25 de marzo "
        "de 2027 y el contenido en español."
    )
    assert brand_reply_language(message, "en", "en") == "es"
    assert brand_reply_language("ok", "en", "es") == "es"


def test_a_recap_question_restates_the_deal_instead_of_deferring_to_the_creator():
    sheet = quoted()
    reply = decide(
        "What was the date and language you have for us? Just double checking.",
        previous=sheet,
    )["reply"]
    assert "Here's where we are" in reply
    assert "March 3, 2027" in reply and "in English" in reply
    assert "check that with" not in reply


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("are you even a real person or some dumb bot?", "AI assistant"),
        ("Hola, ¿esto es un bot? Prefiero hablar directo con Lucía.", "asistente de IA"),
    ],
)
def test_asked_if_it_is_a_bot_the_agent_says_it_is_an_ai(message, expected):
    first = negotiation.negotiate(message, 15, PROFILES["lucia"], NOW, language="en")
    assert expected in first["reply"]
    later = decide(message, previous=quoted())
    assert expected in later["reply"]


def test_creator_passing_does_not_invent_a_reason():
    for language in ("en", "es"):
        text = Voice(PROFILES["tomas"] | {"id": "tomas"}, language).creator_passed()
        assert "format" not in text and "formato" not in text


@pytest.mark.parametrize(
    ("instruction", "amount"),
    [
        ("Ok to do it but offer them 1,400 since supplements need extra review.", "1400.00"),
        ("Sí, ofrecéles USD 1.400 por favor", "1400.00"),
        ("Offer 8,200. I won't go below 8,000.", "8200.00"),
        ("Ofrecé 9.500 con la exclusividad incluida, no menos de 9.000", "9500.00"),
        # A price the creator turns down is a limit, not a second offer.
        ("Counter at $1,000 on the Reel. Do not accept $800.", "1000.00"),
        ("Offer 1,000. Don't accept 800.", "1000.00"),
        ("Counter at 1,000, never accept 800", "1000.00"),
        ("Ofrecé 1.000, no aceptes 800", "1000.00"),
        ("Contraofertá USD 1.000 y rechazá 800", "1000.00"),
        ("Offer 8,200 or 8,000.", None),
        ("I think it's fine", None),
    ],
)
def test_guidance_amount_inside_a_sentence(instruction, amount):
    assert guidance_amount(instruction) == amount


@pytest.mark.parametrize(
    "text",
    [
        "And yes, a real person here.",
        "I'll check with Lucía and get back to you.",
        "¿Habría margen en vuestro presupuesto?",
    ],
)
def test_courtesy_selection_rejects_free_text(text):
    assert check_draft(text) == "invalid_courtesy"


@pytest.mark.parametrize(
    "message",
    [
        "No tenemos presupuesto en efectivo pero te mandamos nuestra colección completa a cambio de 1 reel.",
        "We don't have a cash budget, but we'd send our full collection.",
    ],
)
def test_product_only_offers_are_read(message):
    patch, _ = term_patch(message)
    assert patch["noncash_description"][0]
    assert patch["brand_amount"][0] is None


@pytest.mark.parametrize(
    "message", ["Our budget is $800 for YT video.", "Our budget is $800 for ayoutube video."]
)
def test_a_youtube_video_request_to_lucia_gets_her_formats(message):
    reply = decide(message)["reply"]
    assert "doesn't offer a dedicated YouTube video" in reply
    assert "Instagram Reel" in reply


def test_a_plain_youtube_video_is_a_dedicated_video_for_tomas():
    lines, _ = detect_deliverables("Queremos un video de YouTube para nuestros auriculares.")
    assert lines == [{"code": "youtube_dedicated_video", "quantity": 1}]
