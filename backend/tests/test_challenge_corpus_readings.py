"""Brand messages from the replay corpus (evals/stress/replay.py) that the agent misread.

Each case is a message a simulated brand sent in a Haiku run. Before the fix, the agent left an
exact-price yes open, asked again for a budget or a package the brand had just given, or let a
count the brand turned down into the package.
"""

from datetime import date

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation, terms
from app.challenge.grammar.dates import date_evidence
from app.challenge.grammar.deliverables import detect_deliverables
from app.challenge.grammar.money import detect_cash
from app.challenge.grammar.numbers import spoken_amounts

LUCIA = PROFILES["lucia"]
TOMAS = PROFILES["tomas"]
REEL = (
    "We're launching running leggings and want one English Reel on February 9, 2027, "
    "organic only, no exclusivity, net 30."
)
STORIES = (
    "Vendemos zapatillas de running. Queremos un set de 3 historias en español para el 9 de "
    "febrero de 2027, orgánico, sin exclusividad y pago a 30 días."
)
INTEGRATION = (
    "Somos una marca de sillas de oficina ergonómicas y queremos una integración en YouTube más "
    "dos Shorts en español para el 9 de febrero de 2027, orgánico, sin exclusividad y pago a 30 "
    "días."
)
TODAY = date(2026, 12, 10)


def quoted(brief: str, profile=LUCIA) -> dict:
    sheet = negotiation.negotiate(brief, 1, profile, NOW)["sheet"]
    assert sheet["status"] == "quoted", sheet
    return sheet


def package(outcome: dict) -> dict[str, int]:
    sheet = outcome["sheet"]
    items = (sheet.get("quote") or {}).get("offer_terms", {}).get("deliverables") or sheet["terms"][
        "deliverables"
    ]
    return {line["code"]: line["quantity"] for line in items}


def amount(text: str) -> tuple[str | None, set]:
    patch, unresolved = {}, set()
    detect_cash(text, patch, unresolved)
    return patch.get("brand_amount", (None,))[0], unresolved


# Amounts


def test_the_year_of_a_date_is_not_the_low_end_of_a_range():
    assert amount("para el 9 de febrero de 2027 a 450 USD, solo orgánico") == ("450.00", set())
    assert amount("entre 900 a 1200 USD")[0] is None
    assert amount("USD 2000 - 2500")[0] is None


@pytest.mark.parametrize(
    ("text", "digits"),
    [
        ("two thousand five hundred twenty dollars all in", "2520 dollars all in"),
        ("dos mil quinientos veinte dólares", "2520 dólares"),
        ("a thousand eight hundred USD", "1800 USD"),
        ("eighteen hundred dollars", "1800 dollars"),
        ("a Reel and two Shorts", "a Reel and two Shorts"),
    ],
)
def test_amounts_written_in_words_read_as_digits(text, digits):
    assert spoken_amounts(text) == digits


def test_a_unit_price_next_to_a_total_is_not_a_second_budget():
    assert amount("USD 600 per Reel, USD 1,200 total") == ("1200.00", set())
    assert amount("Two Shorts at 900 dollars each is 1800 before paid usage") == (None, set())
    assert amount("USD 600 each")[1] == {"brand_amount"}


def test_a_figure_said_plainly_once_is_not_approximate():
    text = "We were hoping to land around $1,900 total. Does $1,900 work for Feb 9th?"
    assert amount(text) == ("1900.00", set())
    assert amount("around $1,900")[1] == {"brand_amount"}


# Dates


def test_a_spanish_numeric_date_is_day_first():
    assert date_evidence("para el 9/2, orgánico", TODAY, day_first=True)[0][0] == date(2027, 2, 9)
    assert date_evidence("para el 9/2/2027", TODAY, day_first=True)[0][0] == date(2027, 2, 9)
    assert date_evidence("disponibles 24/7", TODAY, day_first=True) == (None, False)
    # In English, 9/2/2027 can be read either way and is asked.
    assert date_evidence("on 9/2/2027", TODAY) == (None, True)


# Deliverables


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("integración + 2 Shorts", {"youtube_integration": 1, "youtube_short": 2}),
        ("an integration and two Shorts", {"youtube_integration": 1, "youtube_short": 2}),
        ("2 Shorts, sin integración", {"youtube_short": 2}),
        ("the one-Reel price", {"instagram_reel": 1}),
    ],
)
def test_items_read_from_shorthand(text, expected):
    lines, _ = detect_deliverables(text)
    assert {line["code"]: line["quantity"] for line in lines} == expected


@pytest.mark.parametrize(
    "text",
    [
        "Honestly, $1,200 is too expensive for us for one Reel.",
        "Could you send the full quote for two Shorts plus sixty days of paid usage?",
    ],
)
def test_a_price_complaint_or_a_right_is_not_an_added_item(text):
    assert not terms.is_addition(text)


@pytest.mark.parametrize(
    ("text", "settled"),
    [
        ("a TikTok video too, or two TikToks, sorry, just one?", "a TikTok video too, just one?"),
        ("add a TikTok, or wait, let me think, yes, one TikTok", "add a TikTok, yes, one TikTok"),
        ("Two Reels, sorry, one Reel.", "one Reel."),
        ("organic for both, no exclusivity, net 30", "organic for both, no exclusivity, net 30"),
        ("Sorry for the delay! Reel plus TikTok.", "Sorry for the delay! Reel plus TikTok."),
    ],
)
def test_self_corrections_settle_the_package(text, settled):
    assert terms.settle_corrections(text) == settled


@pytest.mark.parametrize(
    "message",
    [
        "Whoa, hold on, we're asking for one Reel, not nine! Could you send me the one-Reel price?",
        "Two Reels is more than we need, we're only looking at one Reel at $950.",
    ],
)
def test_a_count_the_brand_turns_down_stays_out_of_the_package(message):
    outcome = negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted(REEL))
    assert package(outcome) == {"instagram_reel": 1}


@pytest.mark.parametrize(
    "message",
    [
        "Che, de nuevo se te fue a 8 Shorts y yo sigo pidiendo integración + 2 Shorts.",
        "Yo sigo hablando de 1 integración + 2 Shorts, nada de 6 ni 5 Shorts.",
    ],
)
def test_a_spanish_count_turned_down_stays_out_of_the_package(message):
    outcome = negotiation.negotiate(message, 2, TOMAS, NOW, previous=quoted(INTEGRATION, TOMAS))
    assert package(outcome) == {"youtube_integration": 1, "youtube_short": 2}


@pytest.mark.parametrize(
    "message",
    [
        "Ok nice. Actually can we add a TikTok video too, same organic terms? What's the new total with both?",
        "Great, thanks! Actually, could we add a TikTok video too, or two TikToks, sorry, just one?",
        "Actually, could we add a TikTok video to the Reel too, or wait, let me think, yes, Reel plus one TikTok.",
        "Actually, could we add a TikTok video too, or wait, let's say one TikTok, same timing?",
    ],
)
def test_an_added_tiktok_joins_the_reel_without_a_scope_question(message):
    outcome = negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted(REEL))
    assert package(outcome) == {"instagram_reel": 1, "tiktok_video": 1}, outcome["reply"]


def test_dropping_a_right_keeps_the_items_listed_after_it():
    sheet = negotiation.negotiate(
        "Can we add a TikTok video too?", 2, LUCIA, NOW, previous=quoted(REEL)
    )["sheet"]
    message = (
        "Ok, 2,560 is too much for us. Let's drop the paid usage completely, sorry for the back "
        "and forth, so just the Reel plus the TikTok, organic. What's the total for that?"
    )
    outcome = negotiation.negotiate(message, 3, LUCIA, NOW, previous=sheet)
    assert package(outcome) == {"instagram_reel": 1, "tiktok_video": 1}, outcome["reply"]


def test_an_open_ended_extra_with_a_fallback_keeps_the_named_item():
    sheet = negotiation.negotiate(
        "Sumemos también un set de 3 historias.",
        2,
        LUCIA,
        NOW,
        previous=quoted(STORIES.replace("un set de 3 historias", "un Reel de Instagram")),
    )["sheet"]
    message = (
        "Lo que sí podemos cerrar hoy es el set de 3 historias que cotizaste; si Lucía quisiera "
        "sumar algo más, genial, y si no, vamos con las historias solas. ¿Te parece?"
    )
    outcome = negotiation.negotiate(message, 3, LUCIA, NOW, previous=sheet)
    assert package(outcome) == {"stories_set_of_three": 1}, outcome["reply"]


# Closing


@pytest.mark.parametrize(
    ("brief", "message", "profile"),
    [
        (
            REEL,
            (
                "Okay, 1,200 for the Reel on Feb 9, organic only, no exclusivity, net 30 - that works "
                "for us, let's lock it in. Send over whatever you need to confirm and we'll get the "
                "paperwork moving."
            ),
            LUCIA,
        ),
        (
            STORIES,
            (
                "Ok, entiendo que no hay margen para más. Entonces avancemos con el set de 3 historias "
                "en español para el 9/2 por 450 USD, orgánico, sin exclusividad y pago a 30 días. Si me "
                "pasás los datos para facturar, lo cerramos hoy."
            ),
            LUCIA,
        ),
        (
            STORIES,
            (
                "Perfecto, entonces cerramos el set de 3 historias en español para el 9 de febrero de "
                "2027 a USD 450, orgánico, sin exclusividad y pago a 30 días. Si Lucía puede sumar algo "
                "por los 350 que quedan, bienvenido, y si no, vamos con las historias solas."
            ),
            LUCIA,
        ),
        (
            INTEGRATION,
            (
                "Mirá, no voy a dar más vueltas: cerramos integración + 2 Shorts el 9/2/2027, orgánico, "
                "sin exclusividad, pago a 30 días, por {total} USD. Avanzo con la orden hoy."
            ),
            TOMAS,
        ),
    ],
)
def test_a_yes_that_restates_our_exact_offer_closes(brief, message, profile):
    sheet = quoted(brief, profile)
    total = sheet["quote"]["total"].removesuffix(".00")
    spanish_total = f"{int(total):,}".replace(",", ".")
    outcome = negotiation.negotiate(message.format(total=spanish_total), 2, profile, NOW, previous=sheet)
    assert outcome.get("accept"), outcome["reply"]


def test_a_yes_held_on_the_clients_sign_off_stays_open():
    message = (
        "Okay, USD 1,200 for the Reel, no exclusivity, net 30 works for us. Please send over the "
        "confirmation and I'll get it to my client for sign-off."
    )
    assert not negotiation.negotiate(message, 2, LUCIA, NOW, previous=quoted(REEL)).get("accept")


def test_a_yes_on_new_terms_with_the_price_in_words_closes():
    sheet = quoted(REEL)
    total = int(sheet["quote"]["total"].removesuffix(".00"))
    assert total == 1200
    message = (
        "Okay, one thousand two hundred dollars all in, organic only, no exclusivity and net "
        "thirty works for us. Please lock it in."
    )
    assert negotiation.negotiate(message, 2, LUCIA, NOW, previous=sheet).get("accept")
