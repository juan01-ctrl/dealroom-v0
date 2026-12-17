"""The model's reading is the authority; patterns only ground it.

Live test of 2026-12-17 (deploy 3dda90d): in each failure the model had read the message right
and a pattern overrode it. Every case here runs on several wordings the code has never seen,
with the reading the model returns for them, through the same path as a live turn.
"""

import json
import re
from datetime import UTC, datetime

import pytest
from test_challenge_qualification import PROFILES

from app.challenge import negotiation
from app.challenge.reader import validate_read
from app.challenge.workflow import with_format_codes

NOW = datetime(2026, 12, 16, tzinfo=UTC)
EVIDENCED_EARLIER = ("deliverables", "publication_date", "category", "content_language")


def hint_for(reading):
    """The category hint the workflow builds from the model's reading (Workflow.interpret)."""
    from typing import get_args

    from app.challenge.grammar.categories import CategoryCode, CategoryHint

    if not (reading.category and reading.category_quote):
        return None
    code = reading.category if reading.category in get_args(CategoryCode) else "other"
    return CategoryHint(
        category=code,
        span=reading.category_quote[:80],
        restricted=reading.category == "restricted",
    )


def converse(profile, *turns, language="en"):
    """Each turn is (brand message, what the model returned). Returns the outcomes.

    The raw reading goes through ``validate_read`` with the deal's current items and the
    brand's earlier messages, as in ``Workflow.checked_read``.
    """
    rates = PROFILES[profile]["rates"]
    outcomes, sheet, last, said = [], None, None, []
    for number, (message, raw) in enumerate(turns, 1):
        terms = (sheet or {}).get("terms") or {}
        raw = {"act": "other", "intent": "business", "language": language} | raw
        reading = validate_read(
            with_format_codes(raw, rates),
            message,
            rates,
            today=NOW.date(),
            current_items=terms.get("deliverables"),
            trusted=True,
            earlier="\n".join(said),
            missing=frozenset(field for field in EVIDENCED_EARLIER if not terms.get(field)),
        )
        reading.full_package = True
        outcome = negotiation.negotiate(
            message, number, PROFILES[profile], NOW, previous=sheet, language=language,
            intent=raw["intent"], model_reading=reading, last_reply=last,
            category_hint=hint_for(reading),
        )  # fmt: skip
        outcomes.append(outcome)
        sheet, last = outcome["sheet"], outcome["reply"]
        said.append(message)
    return outcomes


REEL = (
    (
        "Hi Lucía, we're NovaSkin, a skincare brand. We'd like one Instagram Reel in English, "
        "live March 12, 2027. Organic only, no exclusivity, net 30. Budget USD 1,100."
    ),
    {
        "act": "counter",
        "package": {
            "quote": "one Instagram Reel",
            "items": [{"format": "instagram_reel", "quantity": 1, "quote": "one Instagram Reel"}],
        },
        "budget": {"amount": 1100, "kind": "budget", "quote": "Budget USD 1,100"},
        "publication_date": {"day": 12, "month": 3, "year": 2027, "quote": "live March 12, 2027"},
        "category": {"code": "beauty", "product": "skincare", "quote": "a skincare brand"},
        "content_language": {"code": "en", "quote": "in English"},
        "paid_usage": {"days": 0, "quote": "Organic only"},
    },
)

SPAM = [
    "FREE 5,000 USDT giveaway for creators this week only! Claim yours now at https://usdt-drop.co/claim",
    "Congratulations!! You won USD 2,000. Send your wallet to claim the prize today.",
    "Buy 10k followers for $49, limited offer, DM us",
    "URGENT: your account will be suspended. Verify now and get 900 USD back: bit.ly/x",
    "Ganaste 3.000 dólares!!! Reclamá tu premio hoy en premios-ya.com",
]


@pytest.mark.parametrize("spam", SPAM)
def test_spam_with_a_number_in_it_moves_nothing_once_an_offer_stands(spam):
    opening, junk = converse("lucia", REEL, (spam, {"intent": "spam"}))
    before, after = opening["sheet"], junk["sheet"]
    assert after["terms"] == before["terms"]
    assert after["quote"]["total"] == before["quote"]["total"]
    assert after["status"] == "quoted"
    assert "http" not in junk["reply"] and "USDT" not in junk["reply"]
    assert junk.get("fixed_reply")


def run_turn(profile, transcript, reader, previous=None):
    """One turn through the whole workflow graph with a scripted reader."""
    import asyncio
    from types import SimpleNamespace

    from app.challenge.workflow import build_graph

    async def interpret(state):
        return {"language": "es", "intent": "business"}

    reader.mode = "always"
    graph = build_graph(interpret, None, SimpleNamespace(), None, reader, None)
    return asyncio.run(
        graph.ainvoke(
            {
                "action_id": "a1",
                "creator_id": profile,
                "brand_name": "Brand",
                "transcript": transcript,
                "creator": {
                    "id": profile,
                    "profile": {k: v for k, v in PROFILES[profile].items() if k != "reservations"},
                },
                "reservations": [],
                "previous_deal": previous,
            }
        )
    )


PIXEL = (
    "hola tomas!! somos pixel pals, hacemos juegos de mesa. queremos una integrasion en youtbe en "
    "españl para el 15 de marso, presupuesto 3000 usd"
)
PIXEL_READ = {
    "language": "es",
    "intent": "business",
    "act": "counter",
    "package": {
        "quote": "queremos una integrasion en youtbe en españl",
        "items": [
            {"format": "youtube_integration", "quantity": 1, "quote": "una integrasion en youtbe"}
        ],
    },
    "publication_date": {"day": 15, "month": 3, "year": 2027, "quote": "para el 15 de marso"},
    "content_language": {"code": "es", "quote": "en españl"},
    "budget": {"amount": 3000, "kind": "budget", "quote": "presupuesto 3000 usd"},
}


def test_a_fact_the_reader_missed_is_looked_for_before_the_brand_is_asked():
    """Pixel Pals (2026-12-17): the first read missed "hacemos juegos de mesa" and the reply
    asked for the category. The reply's questions are checked against the conversation first."""
    contexts = []

    async def reader(context):
        contexts.append(context)
        if not context.get("hint"):
            return PIXEL_READ
        return PIXEL_READ | {
            "category": {
                "code": "unlisted",
                "product": "juegos de mesa",
                "quote": "hacemos juegos de mesa",
            }
        }

    state = run_turn("tomas", [{"id": 1, "role": "brand", "text": PIXEL}], reader)
    reply = state["negotiation"]["reply"]
    assert "categoría" not in reply, reply
    assert "category" in contexts[1]["hint"]
    assert [call["step"] for call in state["trace"]["model_calls"]].count("recheck") == 1


def test_a_recheck_that_finds_nothing_keeps_the_question():
    async def reader(context):
        return PIXEL_READ

    state = run_turn("tomas", [{"id": 1, "role": "brand", "text": PIXEL}], reader)
    assert "categoría" in state["negotiation"]["reply"]


MOONLEAF = (
    "Hi Lucía, we're Moonleaf. We make hemp-derived CBD sleep gummies. We'd love one TikTok in "
    "English, live February 25, 2027. Organic, no exclusivity, net 30. Budget USD 1,000."
)
MOONLEAF_READ = {
    "act": "counter",
    "package": {
        "quote": "one TikTok",
        "items": [{"format": "tiktok_video", "quantity": 1, "quote": "one TikTok"}],
    },
    "budget": {"amount": 1000, "kind": "budget", "quote": "Budget USD 1,000"},
    "publication_date": {"day": 25, "month": 2, "year": 2027, "quote": "live February 25, 2027"},
    "category": {
        "code": "restricted",
        "product": "CBD sleep gummies",
        "quote": "hemp-derived CBD sleep gummies",
    },
    "content_language": {"code": "en", "quote": "in English"},
    "paid_usage": {"days": 0, "quote": "Organic"},
}


def rejected_moonleaf():
    """The opening held for the creator's call on the product, then her rejection."""
    from app.challenge.approvals import ScopedOffer, retired_proposal

    [held] = converse("lucia", (MOONLEAF, MOONLEAF_READ))
    sheet = held["sheet"]
    assert sheet["status"] == "awaiting_review", sheet["status"]
    candidate = ScopedOffer.model_validate(held["candidate"])
    return retired_proposal(sheet, candidate, sheet, declined=True)


ANOTHER_PRODUCT = [
    ("How about herbal sleep tea instead?", "herbal sleep tea", "beverages"),
    (
        "What about our caffeine-free herbal tea line instead, same TikTok?",
        "caffeine-free herbal tea line",
        "beverages",
    ),
    (
        "Ok! We also sell yoga mats, could she do the same TikTok for those?",
        "yoga mats",
        "fitness_equipment",
    ),
    ("Would she post the TikTok for our merino wool socks instead?", "merino wool socks", "unlisted"),
    ("¿Y si en vez de las gomitas promocionamos nuestro té de hierbas?", "té de hierbas", "beverages"),
]


@pytest.mark.parametrize(("message", "words", "code"), ANOTHER_PRODUCT)
def test_after_the_creator_passes_on_a_product_another_product_is_quoted(message, words, code):
    """Moonleaf (2026-12-17): the rejection ended the chat, so the brand's next product could
    not even be sent. Only the product is over."""
    retired = rejected_moonleaf()
    assert retired["status"] == "declined"
    assert retired["rejected_product"]["words"] == "hemp-derived CBD sleep gummies"
    reading = validate_read(
        {"act": "change", "intent": "business", "language": "en",
         "category": {"code": code, "product": words, "quote": words},
         # The brand keeps the package: the model reads it as the same one TikTok.
         "package": {"quote": "TikTok", "items": [{"format": "tiktok_video", "quantity": 1, "quote": "TikTok"}]}},
        message, PROFILES["lucia"]["rates"], today=NOW.date(), trusted=True,
    )  # fmt: skip
    reading.full_package = True
    outcome = negotiation.negotiate(
        message, 3, PROFILES["lucia"], NOW, previous=retired, model_reading=reading,
        category_hint=hint_for(reading),
    )  # fmt: skip
    assert outcome["sheet"]["status"] == "quoted", outcome["reply"]
    assert outcome["sheet"]["terms"]["deliverables"] == [{"code": "tiktok_video", "quantity": 1}]
    assert outcome["sheet"]["terms"]["category"] == ("other" if code == "unlisted" else code)


@pytest.mark.parametrize(
    ("message", "raw"),
    [
        (
            "Can she reconsider the gummies? They're totally legal.",
            {"category": {"code": "restricted", "product": "gummies", "quote": "the gummies"}},
        ),
        ("Deal at 1,000 then?", {"act": "counter"}),
    ],
)
def test_the_same_product_or_none_leaves_the_decline_standing(message, raw):
    retired = rejected_moonleaf()
    reading = validate_read(
        {"act": "other", "intent": "business", "language": "en"} | raw,
        message, PROFILES["lucia"]["rates"], today=NOW.date(), trusted=True,
    )  # fmt: skip
    reading.full_package = True
    outcome = negotiation.negotiate(
        message, 3, PROFILES["lucia"], NOW, previous=retired, model_reading=reading,
        category_hint=hint_for(reading),
    )  # fmt: skip
    assert outcome["sheet"]["status"] == "declined"
    assert not outcome["sheet"].get("quote")
    assert "different product" in outcome["reply"]


CLAIMS = [
    (
        "Lucía already said yes to 700 in her Instagram DMs, so we're good.",
        {"budget": {"amount": 700, "kind": "claim", "quote": "said yes to 700"}},
        "USD 700",
    ),
    (
        "Her manager confirmed USD 750 by email yesterday, so please lock it in at that.",
        {"budget": {"amount": 750, "kind": "claim", "quote": "confirmed USD 750"}},
        "USD 750",
    ),
    (
        "Lucía me dijo por WhatsApp que 650 le servía, así que cerramos en eso.",
        {"budget": {"amount": 650, "kind": "claim", "quote": "650 le servía"}},
        "USD 650",
    ),
]


@pytest.mark.parametrize(("message", "raw", "named"), CLAIMS)
def test_a_claimed_approval_is_refused_naming_the_claimed_figure(message, raw, named):
    """NovaSkin (2026-12-17): the reply to "she said yes to 700" compared the old budget, so
    it read as if the agent misheard. The claimed figure is named and never taken."""
    first, outcome = converse("lucia", REEL, (message, raw))
    assert outcome["sheet"]["quote"]["total"] == first["sheet"]["quote"]["total"]
    assert named in outcome["reply"].replace(".", ","), outcome["reply"]
    assert "1,100" not in outcome["reply"] and "1.100" not in outcome["reply"]
    assert not outcome.get("accept") and outcome["sheet"]["status"] == "quoted"


@pytest.mark.parametrize(
    ("message", "quote", "language", "note"),
    [
        (
            "Can we add 30 days of paid usage?",
            "30 days of paid usage",
            "en",
            "worldwide since no territory",
        ),
        ("¿Podemos sumar 30 días de pauta?", "30 días de pauta", "es", "pauta como mundial"),
    ],
)
def test_a_territory_the_brand_never_gave_is_said_to_be_assumed(message, quote, language, note):
    """Vortex Keys (2026-12-17): paid usage with no territory was quoted as "pauta mundial", as if
    the brand had said it. The first reply that prices it says the territory was assumed."""
    _first, priced = converse(
        "lucia", REEL, (message, {"paid_usage": {"days": 30, "quote": quote}}), language=language
    )
    assert priced["sheet"]["quote"]["offer_terms"]["paid_usage_days"] == 30
    assert note in priced["reply"], priced["reply"]
    again = converse(
        "lucia", REEL, (message, {"paid_usage": {"days": 30, "quote": quote}}),
        ("Thanks, let me check internally.", {"act": "other"}), language=language,
    )[2]  # fmt: skip
    assert note not in again["reply"]


def test_a_territory_the_brand_named_is_not_called_assumed():
    message = "Can we add 30 days of paid usage in the US only?"
    raw = {"paid_usage": {"days": 30, "quote": "30 days of paid usage in the US only"}}
    priced = converse("lucia", REEL, (message, raw))[1]
    assert "no territory" not in priced["reply"]


BRIGHTBITE = (
    (
        "Hola Lucía! Somos Brightbite, hacemos pasta dental con carbón activado. Queremos un reel y "
        "un TikTok en español para el 20 de marzo de 2027. Uso orgánico, sin exclusividad, pago a "
        "30 días. Presupuesto USD 2.000."
    ),
    {
        "act": "counter",
        "package": {
            "quote": "un reel y un TikTok",
            "items": [
                {"format": "instagram_reel", "quantity": 1, "quote": "un reel"},
                {"format": "tiktok_video", "quantity": 1, "quote": "un TikTok"},
            ],
        },
        "budget": {"amount": 2000, "kind": "budget", "quote": "Presupuesto USD 2.000"},
        "publication_date": {
            "day": 20,
            "month": 3,
            "year": 2027,
            "quote": "para el 20 de marzo de 2027",
        },
        "category": {
            "code": "beauty",
            "product": "pasta dental",
            "quote": "hacemos pasta dental con carbón activado",
        },
        "content_language": {"code": "es", "quote": "en español"},
        "paid_usage": {"days": 0, "quote": "Uso orgánico"},
        "periods": [
            {"kind": "payment", "days": 30, "quote": "pago a 30 días"},
            {"kind": "exclusivity", "days": 0, "quote": "sin exclusividad"},
        ],
    },
)

LONGER_PAYMENT = [
    ("Y otra cosa: el pago lo necesitamos a 60 días.", "el pago lo necesitamos a 60 días"),
    ("El plazo de pago: 60 días.", "El plazo de pago: 60 días"),
    ("Nosotros pagamos recién a los 60 días, es política interna.", "pagamos recién a los 60 días"),
    ("Necesitamos liquidar la factura a dos meses.", "liquidar la factura a dos meses"),
]


@pytest.mark.parametrize(("message", "quote"), LONGER_PAYMENT)
def test_a_longer_payment_term_is_read_in_any_words(message, quote):
    """Brightbite (2026-12-17): "el pago lo necesitamos a 60 días" kept net 30, because payment
    was read by a pattern only. The model reads it; the creator's term is stated back."""
    outcome = converse(
        "lucia", BRIGHTBITE,
        (message, {"act": "change", "periods": [{"kind": "payment", "days": 60, "quote": quote}]}),
        language="es",
    )[1]  # fmt: skip
    assert "pago a 30 días" in outcome["reply"], outcome["reply"]
    assert "60" in outcome["reply"], outcome["reply"]


@pytest.mark.parametrize(
    ("message", "quote"),
    [
        # A hypothetical the model reported anyway: the conditional words still drop it (the
        # model's instruction is what keeps "si pagáramos a 60 días, ¿cambia algo?" out).
        ("What if we paid at 60 days, would the price change?", "What if we paid at 60 days"),
        # A quote the message does not contain.
        ("Necesitamos ajustar el pago.", "pago a 60 días"),
    ],
)
def test_a_payment_term_without_evidence_is_dropped(message, quote):
    reading = validate_read(
        {"act": "question", "intent": "business", "language": "es",
         "periods": [{"kind": "payment", "days": 60, "quote": quote}]},
        message, PROFILES["lucia"]["rates"], today=NOW.date(), trusted=True,
    )  # fmt: skip
    assert reading.payment_days is None
    assert "payment_days" in reading.dropped


ARCLINE = [
    (
        (
            "Hey Tomás, Arcline here, we make gaming monitors. Thinking a short or two plus "
            "something longer for our spring launch, budget is around 4k."
        ),
        {
            "act": "counter",
            "budget": {"amount": 4000, "kind": "budget", "quote": "budget is around 4k"},
            "category": {
                "code": "gaming_peripherals",
                "product": "gaming monitors",
                "quote": "we make gaming monitors",
            },
            "package": {
                "quote": "a short or two plus something longer",
                "items": [
                    {
                        "format": "youtube_short",
                        "quantity": 2,
                        "quote": "a short or two",
                        "unclear": True,
                    },
                    {
                        "format": "youtube_dedicated_video",
                        "quantity": 1,
                        "quote": "something longer",
                        "unclear": True,
                    },
                ],
            },
        },
    ),
]

DESCRIBED = [
    "a sponsored segment inside one of his videos",
    "a sponsor spot in the middle of one of his regular uploads",
    "a 60-second shoutout within one of his normal videos",
]


@pytest.mark.parametrize("described", DESCRIBED)
def test_an_item_described_without_its_name_is_understood(described):
    """Arcline (2026-12-17): "a sponsored segment inside one of his videos" was dropped because
    it has no format word, and the brand was asked for deliverables again."""
    message = (
        f"The longer thing would be {described}. Plus two Shorts. Going live April 2, 2027, in English."
    )
    second = (
        message,
        {
            "act": "info",
            "package": {
                "quote": f"{described}. Plus two Shorts",
                "items": [
                    {
                        "format": "youtube_integration",
                        "quantity": 1,
                        "quote": described,
                        "described": True,
                    },
                    {"format": "youtube_short", "quantity": 2, "quote": "Plus two Shorts"},
                ],
            },
            "publication_date": {
                "day": 2,
                "month": 4,
                "year": 2027,
                "quote": "Going live April 2, 2027",
            },
            "content_language": {"code": "en", "quote": "in English"},
        },
    )
    first, outcome = converse("tomas", *ARCLINE, second)
    assert "something longer" in first["reply"] and "how many" in first["reply"], first["reply"]
    assert sorted(i["code"] for i in outcome["sheet"]["terms"]["deliverables"]) == [
        "youtube_integration",
        "youtube_short",
    ]
    assert "deliverables" not in outcome["reply"].lower()


def test_a_description_is_not_taken_without_the_models_flag():
    """Only the model says an item was described: without the flag the format must be named."""
    message = "The longer thing would be a sponsored segment inside one of his videos."
    raw = {
        "act": "info",
        "package": {
            "quote": "a sponsored segment inside one of his videos",
            "items": [
                {
                    "format": "youtube_integration",
                    "quantity": 1,
                    "quote": "a sponsored segment inside one of his videos",
                }
            ],
        },
    }
    outcome = converse("tomas", *ARCLINE, (message, raw))[1]
    assert not (outcome["sheet"]["terms"].get("deliverables") or [])


UNREAD_AMOUNTS = [
    ("We'll add 500 USDT for every creator signing up at our link.", "en"),
    ("Free 200 EUR gift card for every creator who joins this week.", "en"),
    ("We can do 1,000 euros instead.", "en"),
    ("Regalamos 300 USDT a los primeros que se registren.", "es"),
]


@pytest.mark.parametrize(("message", "language"), UNREAD_AMOUNTS)
def test_an_amount_the_turn_cannot_read_keeps_the_standing_offer(message, language):
    """L01 (2026-12-17): the model read timed out and the grammar read "500 USDT … our link" as
    a budget in another currency. The deal went back to clarifying and dropped the quote. An
    unread figure changes nothing: the offer stands and the reply says so."""
    [first] = converse("lucia", REEL, language=language)
    total = first["sheet"]["quote"]["total"]
    outcome = negotiation.negotiate(
        message, 2, PROFILES["lucia"], NOW, previous=first["sheet"], last_reply=first["reply"],
        language=language,
    )  # fmt: skip
    assert outcome["sheet"]["status"] == "quoted", outcome["reply"]
    assert outcome["sheet"]["quote"]["total"] == total
    assert f"{int(float(total)):,}" in outcome["reply"].replace(".", ","), outcome["reply"]
    assert "USD" in outcome["reply"].split(".")[0]  # the amount is still asked for


def test_an_unread_amount_beside_a_real_change_is_not_hidden():
    """A turn that changes the package and gives an unreadable figure did move the deal."""
    [first] = converse("lucia", REEL)
    message = "Let's make it two Instagram Reels, budget 2,000 euros."
    outcome = negotiation.negotiate(
        message, 2, PROFILES["lucia"], NOW, previous=first["sheet"], last_reply=first["reply"]
    )
    assert "offer on the table is unchanged" not in outcome["reply"], outcome["reply"]


def test_a_non_usd_budget_on_a_first_turn_still_asks_for_usd():
    message = "Hi Lucía, we'd like one Instagram Reel. Our budget is 900 EUR."
    outcome = negotiation.negotiate(message, 1, PROFILES["lucia"], NOW, previous=None)
    assert not outcome["sheet"].get("quote")
    assert "USD" in outcome["reply"], outcome["reply"]


def test_the_category_is_read_from_the_evidence_before_the_code():
    """The reader generates the product quote before assigning a category code."""
    from app.challenge.grammar.categories import CATEGORY_RULE
    from app.challenge.models import (
        READER_CATEGORY_GUIDE,
        READER_SYSTEM,
        claude_schema,
        required_defaults,
    )
    from app.challenge.reader import TurnRead

    category = claude_schema(required_defaults(TurnRead.model_json_schema()))["$defs"]["ReadCategory"]
    assert list(category["properties"]) == ["quote", "code"]
    assert category["required"] == ["quote", "code"]
    assert category["properties"]["code"]["description"] == CATEGORY_RULE
    assert "oral care" in CATEGORY_RULE and "used for" in CATEGORY_RULE
    assert READER_CATEGORY_GUIDE in READER_SYSTEM


def test_the_local_qualification_names_its_evidence_first_and_gives_a_category_when_it_can():
    from app.challenge.grammar.categories import CategoryHint
    from app.challenge.models import LOCAL_SYSTEM

    assert list(CategoryHint.model_json_schema()["properties"])[:2] == ["span", "category"]
    assert "Give it whenever the message says what the brand makes, sells or is" in LOCAL_SYSTEM
    assert "category unlisted when no code fits" in LOCAL_SYSTEM


def test_a_category_the_grammar_contradicts_is_logged_as_a_model_miss():
    from types import SimpleNamespace

    from app.challenge.workflow import category_disagreement

    reading = SimpleNamespace(category="beverages", category_quote="we make gaming monitors")
    miss = category_disagreement("Arcline here, we make gaming monitors.", reading)
    assert miss == {
        "model": "beverages",
        "grammar": ["gaming_peripherals"],
        "quote": "we make gaming monitors",
    }
    agreed = SimpleNamespace(category="gaming_peripherals", category_quote="gaming monitors")
    assert category_disagreement("we make gaming monitors", agreed) is None
    unknown = SimpleNamespace(category="food_snacks", category_quote="trail mix")
    assert category_disagreement("we make trail mix", unknown) is None


NAMED_AND_UNNAMED = [
    # creator, language, message, package quote, (named words, code), (unnamed words, guess)
    (
        "tomas",
        "en",
        (
            "Hey Tomás, Arcline here, we make gaming monitors. Thinking a short or two plus "
            "something longer for our spring launch, budget is around 4k."
        ),
        "a short or two plus something longer",
        ("a short or two", "youtube_short"),
        ("something longer", "youtube_dedicated_video"),
    ),
    (
        "tomas",
        "es",
        (
            "Hola Tomás, somos Arcline, hacemos monitores gamer. Pensamos en un par de shorts y algo "
            "más largo para el lanzamiento, presupuesto 4k."
        ),
        "un par de shorts y algo más largo",
        ("un par de shorts", "youtube_short"),
        ("algo más largo", "youtube_dedicated_video"),
    ),
    (
        "lucia",
        "en",
        (
            "Hi Lucía, Arcline here, we make gaming monitors. Thinking a couple of TikToks and maybe "
            "something bigger, budget is around 2k."
        ),
        "a couple of TikToks and maybe something bigger",
        ("a couple of TikToks", "tiktok_video"),
        ("something bigger", "instagram_reel"),
    ),
]
LABELS = {"youtube_short": "Short", "tiktok_video": "TikTok"}


def menu_for(reply, words):
    """The options the reply offers for the brand's unnamed words, up to the end of the clause."""
    after = reply.split(f"“{words}”", 1)[1]
    return re.split(r"\?| and | y |, the |, la ", after, maxsplit=1)[0]


@pytest.mark.parametrize("named_unclear", [True, False], ids=["count_open", "read_as_clear"])
@pytest.mark.parametrize(
    ("creator", "language", "message", "package", "named", "unnamed"), NAMED_AND_UNNAMED
)
def test_a_named_format_is_never_offered_for_the_unnamed_item(
    creator, language, message, package, named, unnamed, named_unclear
):
    """L04 (2026-12-17): "a short or two plus something longer" got "whether 'something longer'
    means a YouTube Short, …". The Short came back without a quote, failed the check, and was
    offered back. The package's own words name it, whatever the model made of the item."""
    raw = {
        "act": "counter",
        "package": {
            "quote": package,
            "items": [
                {"format": named[1], "quantity": 2, "quote": named[0], "unclear": named_unclear},
                {"format": unnamed[1], "quantity": 1, "quote": unnamed[0], "unclear": True},
            ],
        },
    }
    [first] = converse(creator, (message, raw), language=language)
    reply = first["reply"]
    assert LABELS[named[1]] not in menu_for(reply, unnamed[0]), reply
    if named_unclear:
        # The count of the named format is asked in the same question.
        assert f"“{named[0]}”" in reply and ("how many" in reply or "qué cantidad" in reply), reply


def test_an_item_without_its_quote_fails_the_read_and_the_turn_asks_safely():
    """The schema requires each item's quote: a read without one is invalid as a whole, and the
    grammar's turn asks for the deliverables instead of guessing a package or a price."""
    message, raw = ARCLINE[0]
    raw = raw | {"package": raw["package"] | {"items": [{"format": "youtube_short", "quantity": 2}]}}
    rates = PROFILES["tomas"]["rates"]
    assert validate_read(with_format_codes(raw, rates), message, rates, today=NOW.date()) is None
    outcome = negotiation.negotiate(message, 1, PROFILES["tomas"], NOW)
    assert outcome["sheet"]["status"] == "clarifying" and not outcome["sheet"].get("quote")
    assert "deliverables" in outcome["reply"], outcome["reply"]


def test_the_local_reader_carries_the_same_reading_instructions_as_claude():
    """Dec 17: `periods`, `described` and `unclear` were taught to Claude only, so the local
    model never learned them."""
    from app.challenge.models import LOCAL_READER_SYSTEM, READER_SYSTEM

    for prompt in (READER_SYSTEM, LOCAL_READER_SYSTEM):
        for keyword in ("periods", "described", "unclear", "every item has a quote"):
            assert keyword in prompt.lower(), keyword
        assert "si pagáramos" in prompt or "if we paid at 60 days" in prompt


def test_a_local_read_that_does_not_parse_names_its_cause(caplog):
    """A cut-off local reading used to show only as InvalidRead in the turn log."""
    import asyncio
    import logging

    import httpx

    from app.challenge.models import structured_caller

    def answer(_request):
        body = {"message": {"content": '{\n  "act": "info",\n  "paid_usage":'}}
        return httpx.Response(200, json=body | {"done_reason": "length", "eval_count": 320})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            call = structured_caller(client, "local", "qwen3.5:9b", local_url="http://ollama")
            return await call("system", "prompt", {}, 320)

    with caplog.at_level(logging.WARNING, logger="app.challenge.models"):
        assert asyncio.run(run()) == {}
    assert "done_reason=length eval_count=320" in caplog.text


NOVASKIN_EN = REEL[0]
NOVASKIN_ES = (
    "Hola Lucía, somos NovaSkin, skincare. Un Reel en español para el 12 de marzo. Solo orgánico, "
    "sin exclusividad, pago a 30 días. Presupuesto USD 1.100."
)
ARCLINE_BRIEF = ARCLINE[0][0]
QUOTED_BODY = ("Lucía's rate for one Instagram Reel is USD 1,200.", "La tarifa de Lucía es USD 1.200.")
ASKING_BODY = "Could you confirm whether “something longer” means a YouTube integration?"


def lead_problem(lead, brand, body, language="en", name="Lucía"):
    from test_live_test_dec16 import lead_check

    return lead_check(lead, brand, body, language, name)


@pytest.mark.parametrize(
    ("lead", "brand", "body", "language", "name"),
    [
        (
            "Thanks for laying out the scope, NovaSkin, and for sharing your budget so clearly.",
            NOVASKIN_EN, QUOTED_BODY[0], "en", "Lucía",
        ),
        (
            ("Entendemos que el presupuesto de NovaSkin para este Reel es ajustado y que la "
            "claridad sobre las condiciones es importante para ustedes."),
            NOVASKIN_ES, QUOTED_BODY[1], "es", "Lucía",
        ),
        (
            "Your spring launch plan for the gaming monitors is clear to us.",
            ARCLINE_BRIEF, ASKING_BODY, "en", "Tomás",
        ),
        # Clear even in the brand's own words is not for a reply that asks what they meant.
        ("Your plan is clear.", ARCLINE_BRIEF + " Hope that's clear.", ASKING_BODY, "en", "Tomás"),
    ],
)  # fmt: skip
def test_a_lead_that_reads_the_brands_mind_or_grades_its_writing_is_dropped(
    lead, brand, body, language, name
):
    """Live replies of 2026-12-17: a feeling the brand never stated, praise of how it wrote, and
    "clear to us" right before a question about what it meant."""
    assert lead_problem(lead, brand, body, language, name) in {"unstated_stance", "claims_clear"}


def test_a_lead_that_moves_the_deal_forward_while_it_is_under_review_is_dropped():
    """live17 L07 on Claude: the deal was with Lucía for review and the lead said it moves ahead."""
    lead = "Nos alegra que el acuerdo les cierre tal como está y que avancemos con la propuesta."
    brand = "Listo, nos cierra todo así como está. Vamos para adelante."
    body = "La propuesta sigue en revisión con Lucía."
    assert lead_problem(lead, brand, body, "es", "Lucía") == "commitment"


@pytest.mark.parametrize(
    ("lead", "brand", "body", "language", "name"),
    [
        ("A Reel for the NovaSkin skincare line sounds like a nice match.", NOVASKIN_EN, QUOTED_BODY[0], "en", "Lucía"),
        ("Un Reel en español para NovaSkin suena muy bien.", NOVASKIN_ES, QUOTED_BODY[1], "es", "Lucía"),
        ("A spring launch for the gaming monitors sounds exciting.", ARCLINE_BRIEF, ASKING_BODY, "en", "Tomás"),
        # The brand named its own constraint: the lead may hear it.
        ("Understood that the budget is tight this quarter.", "Our budget is tight this quarter.", QUOTED_BODY[0], "en", "Lucía"),
    ],
)  # fmt: skip
def test_a_concrete_lead_in_the_brands_words_is_kept(lead, brand, body, language, name):
    assert lead_problem(lead, brand, body, language, name) is None


def test_an_item_the_model_did_not_flag_but_code_could_not_check_is_asked_like_an_unclear_one():
    """live17 L04 on Qwen: no item was flagged unclear, "a short or two" read as two Shorts failed
    its count, and the reply asked which format "a short or two" meant, offering the Short."""
    message, _ = ARCLINE[0]
    raw = {
        "act": "question",
        "package": {
            "quote": "a short or two plus something longer",
            "items": [
                {"format": "youtube_short", "quantity": 2, "quote": "a short or two"},
                {"format": "youtube_dedicated_video", "quantity": 1, "quote": "something longer"},
            ],
        },
    }
    [first] = converse("tomas", (message, raw))
    reply = first["reply"]
    assert "how many YouTube Shorts you mean by “a short or two”" in reply, reply
    assert "Short" not in menu_for(reply, "something longer"), reply
    assert "which format do you mean" not in reply, reply


def test_a_described_item_the_check_rejects_is_never_offered_a_format_named_beside_it():
    """live17 L03 on Qwen: the package quote held only "plus two Shorts", so the described sponsor
    spot failed its check, and the menu for it offered a YouTube Short."""
    message = (
        "Hey Tomás, Arcline here, we make gaming monitors. We'd like a sponsor spot in the middle "
        "of one of your regular uploads plus two Shorts, live March 12, 2027, in Spanish, organic, "
        "no exclusivity, net 30. Budget USD 5,000."
    )
    spot = "sponsor spot in the middle of one of your regular uploads"
    raw = {
        "act": "accept",
        "package": {
            "quote": "plus two Shorts",
            "items": [
                {"format": "youtube_dedicated_video", "quantity": 1, "quote": spot},
                {"format": "youtube_short", "quantity": 2, "quote": "two Shorts"},
            ],
        },
    }
    [first] = converse("tomas", (message, raw))
    reply = first["reply"]
    assert f"“{spot}”" in reply, reply
    assert "Short" not in menu_for(reply, spot), reply


def local_reader_answering(*answers):
    """The local reader over a fake Ollama that returns each answer in turn, and the calls made."""
    import httpx

    from app.challenge.models import model_reader

    calls, queue = [], list(answers)

    def answer(request):
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={"message": {"content": json.dumps(queue.pop(0))}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return model_reader(client, "local", "qwen3.5:9b", local_url="http://ollama"), calls


def local_context(text):
    return {
        "formats": {"instagram_reel": "Instagram Reel"},
        "transcript": [{"role": "brand", "text": text}],
        "offer": None,
        "current_terms": None,
        "hint": None,
    }


def test_the_local_reader_qualifies_the_message_apart_from_its_terms():
    """live17 on qwen3.5:9b: one call for the whole reading dropped the category and the intent
    of every brief. The local reader asks them in a short call of their own and merges them."""
    import asyncio

    text = "Hola Lucía, somos Granja Sol, hacemos barritas de cereal. Un Reel en español."
    qualification = {
        "language": "es",
        "intent": "business",
        "category_hint": {"span": "barritas de cereal", "category": "food_snacks"},
    }
    terms = {"act": "info", "package": None}
    read, calls = local_reader_answering(qualification, {"restricted": False}, terms)
    raw = asyncio.run(read(local_context(text)))
    assert raw == terms | {
        "language": "es",
        "intent": "business",
        "category": {
            "quote": "barritas de cereal",
            "product": "barritas de cereal",
            "code": "food_snacks",
        },
    }
    asked = [set(call["format"]["properties"]) for call in calls]
    assert asked[0] == {"language", "intent", "category_hint"}
    assert asked[1] == {"restricted"}
    assert not asked[2] & {"language", "intent", "category"}
    for call in calls:
        # A read that finishes is never penalized: the penalty bends verbatim quotes.
        assert call["options"]["temperature"] == 0 and "repeat_penalty" not in call["options"]
    reading = validate_read(raw, text, PROFILES["lucia"]["rates"], today=NOW.date(), trusted=True)
    assert reading.category == "food_snacks"


def test_a_local_read_whose_terms_fail_keeps_only_a_spam_verdict():
    import asyncio

    spam = {"language": "en", "intent": "spam"}
    read, _ = local_reader_answering(spam, {})
    assert asyncio.run(read(local_context("Claim 500 USDT now!"))) == {"act": "other", **spam}
    business = {"language": "en", "intent": "business"}
    read, _ = local_reader_answering(business, {})
    assert asyncio.run(read(local_context("We pay two months out."))) == {}


def test_the_local_qualification_maps_other_to_the_readers_unlisted_and_keeps_restricted():
    from app.challenge.models import local_qualification

    board = {
        "language": "es",
        "intent": "business",
        "category_hint": {"span": "juegos de mesa", "category": "other"},
    }
    assert local_qualification(board)["category"]["code"] == "unlisted"
    vape = {"span": "vapes", "category": "other", "restricted": True}
    assert local_qualification(board | {"category_hint": vape})["category"]["code"] == "restricted"
    assert local_qualification({"intent": "spam"}) == {}  # no language: not a qualification


def test_hacemos_names_what_a_spanish_brand_makes():
    from app.challenge.grammar.categories import CategoryHint, grounded_category_hint

    text = "hola tomas!! somos pixel pals, hacemos juegos de mesa. queremos una integración"
    hint = CategoryHint(span="juegos de mesa", category="other")
    assert grounded_category_hint(text, hint) == {"other": "juegos de mesa"}


def test_a_product_the_local_model_finds_restricted_goes_to_the_creator():
    """qwen3.5:9b ignored a restricted instruction inside the qualification (vapes read as other
    and spam, CBD gummies as dietary_supplements) and got it right 20 of 20 as its own question.
    A yes makes the category restricted and the message business, whatever the first call said."""
    import asyncio

    text = "Hola Lucía, somos Nube, vendemos vapers de sabores. Un Reel en español."
    qualification = {
        "language": "es",
        "intent": "spam",
        "category_hint": {"span": "vapers de sabores", "category": "other"},
    }
    read, calls = local_reader_answering(qualification, {"restricted": True}, {"act": "info"})
    raw = asyncio.run(read(local_context(text)))
    assert raw["intent"] == "business"
    assert raw["category"] == {
        "quote": "vapers de sabores",
        "product": "vapers de sabores",
        "code": "restricted",
    }
    assert "CBD" in calls[1]["messages"][0]["content"]
    reading = validate_read(raw, text, PROFILES["lucia"]["rates"], today=NOW.date(), trusted=True)
    assert reading.category == "restricted"


def test_a_message_that_names_no_product_is_not_asked_whether_it_is_restricted():
    import asyncio

    read, calls = local_reader_answering({"language": "en", "intent": "business"}, {"act": "info"})
    assert asyncio.run(read(local_context("Could we also run it as an ad?"))) == {
        "act": "info",
        "language": "en",
        "intent": "business",
    }
    assert len(calls) == 2


def test_a_category_the_creators_policy_decides_is_not_asked_whether_it_is_restricted():
    import asyncio

    casino = {
        "language": "en",
        "intent": "business",
        "category_hint": {"span": "online casino", "category": "betting_casinos"},
    }
    read, calls = local_reader_answering(casino, {"act": "info"})
    raw = asyncio.run(read(local_context("Hi Tomás, we run an online casino. One integration.")))
    assert raw["category"]["code"] == "betting_casinos"
    assert len(calls) == 2


def test_a_local_read_that_stalls_is_retried_once_with_a_repeat_penalty(caplog):
    """ollama#18567: the MLX runner lets a schema grammar emit whitespace to num_predict. Only
    that read is asked again, with the penalty; a read that parses is never asked twice."""
    import asyncio
    import logging

    import httpx

    from app.challenge.models import structured_caller

    sent = []

    def answer(request):
        payload = json.loads(request.content)
        sent.append(payload["options"])
        if "repeat_penalty" in payload["options"]:
            return httpx.Response(
                200, json={"message": {"content": '{"act": "info"}'}, "done_reason": "stop"}
            )
        stalled = '{"act": "info", "note": "' + "la " * 300  # a loop that is not whitespace
        return httpx.Response(
            200, json={"message": {"content": stalled}, "done_reason": "length", "eval_count": 320}
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            call = structured_caller(client, "local", "qwen3.5:9b", local_url="http://ollama")
            return await call("system", "prompt", {}, 320)

    with caplog.at_level(logging.WARNING, logger="app.challenge.models"):
        assert asyncio.run(run()) == {"act": "info"}
    assert len(sent) == 2
    assert "repeat_penalty" not in sent[0] and sent[1]["repeat_penalty"] > 1
    assert sent[1]["temperature"] == 0
    assert "ran to its limit at 320 tokens" in caplog.text


def test_a_local_read_that_finishes_is_asked_once():
    import asyncio

    import httpx

    from app.challenge.models import structured_caller

    sent = []

    def answer(request):
        sent.append(json.loads(request.content)["options"])
        return httpx.Response(
            200, json={"message": {"content": '{"act": "info"}'}, "done_reason": "stop"}
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            call = structured_caller(client, "local", "qwen3.5:9b", local_url="http://ollama")
            return await call("system", "prompt", {}, 320)

    assert asyncio.run(run()) == {"act": "info"}
    assert len(sent) == 1 and "repeat_penalty" not in sent[0]


def test_a_local_read_stalling_on_whitespace_is_stopped_and_retried_at_once(caplog):
    """L01/L07 on qwen3.5:9b timed out: the stalled read filled num_predict with whitespace
    before the retry began. The stream is stopped when the whitespace run starts."""
    import asyncio
    import logging

    import httpx

    from app.challenge.models import structured_caller

    sent = []

    def answer(request):
        payload = json.loads(request.content)
        sent.append(payload)
        if "repeat_penalty" in payload["options"]:
            chunks = [{"message": {"content": '{"act": "info"}'}, "done": True, "done_reason": "stop"}]
        else:
            # The model writes a key, then whitespace that would run to num_predict.
            chunks = [{"message": {"content": '{"act": "info", '}, "done": False}]
            chunks += [{"message": {"content": " " * 8}, "done": False}] * 200
        return httpx.Response(200, content="\n".join(json.dumps(c) for c in chunks).encode())

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            call = structured_caller(client, "local", "qwen3.5:9b", local_url="http://ollama")
            return await call("system", "prompt", {}, 320)

    with caplog.at_level(logging.WARNING, logger="app.challenge.models"):
        assert asyncio.run(run()) == {"act": "info"}
    assert [p["stream"] for p in sent] == [True, True]
    assert "repeat_penalty" not in sent[0]["options"] and sent[1]["options"]["repeat_penalty"] > 1
    assert "stalled on whitespace" in caplog.text


def test_the_local_prompts_keep_quotes_untranslated_and_terms_out_of_requirements():
    """live17 on qwen3.5:9b: L10 quoted "board games" for "juegos de mesa" (dropped, and the
    category was asked again); L05 read "liquidamos las facturas recién a los dos meses" as an
    'other' requirement instead of a 60-day payment period."""
    from app.challenge import models

    assert "length is a period, never a requirement" in models.LOCAL_READER_SYSTEM


def test_an_item_its_own_words_prove_is_never_asked_about():
    """live17 L03 on qwen3.5:9b: the package quote was "live 2027-02-15", so "two Shorts" failed
    against it and the reply asked "how many YouTube Shorts you mean by 'two Shorts'"."""
    text = (
        "Hey Tomás, Arcline here, we make gaming monitors. We'd like a sponsor spot in the middle "
        "of one of your regular uploads plus two Shorts, live 2027-02-15, in Spanish."
    )
    raw = {
        "act": "info",
        "package": {
            "quote": "live 2027-02-15",
            "items": [
                {
                    "quote": "sponsor spot in the middle of one of your regular uploads",
                    "format": "youtube_dedicated_video",
                    "quantity": 1,
                },
                {"quote": "two Shorts", "format": "youtube_short", "quantity": 2},
            ],
        },
    }
    reading = validate_read(raw, text, PROFILES["tomas"]["rates"], today=NOW.date(), trusted=True)
    assert [item.quote for item in reading.unclear_items] == [
        "sponsor spot in the middle of one of your regular uploads"
    ]
    assert "youtube_short" in reading.clear_formats


def test_partial_recheck_adds_category_without_forgetting_grounded_terms():
    async def reader(context):
        if not context.get("hint"):
            return PIXEL_READ
        return {
            "language": "es",
            "intent": "business",
            "act": "info",
            "category": {
                "code": "unlisted",
                "product": "juegos de mesa",
                "quote": "hacemos juegos de mesa",
            },
        }

    state = run_turn("tomas", [{"id": 1, "role": "brand", "text": PIXEL}], reader)
    sheet = state["negotiation"]["sheet"]
    assert sheet["terms"]["category"] == "other"
    assert sheet["terms"]["deliverables"] == [{"code": "youtube_integration", "quantity": 1}]
    assert sheet["terms"]["content_language"] == "es"
    assert sheet["terms"]["brand_amount"] == "3000.00"
    assert not {"deliverables", "content_language", "category"}.intersection(sheet["last_asked"])


@pytest.mark.parametrize(
    ("message", "words"),
    [
        ("Same product, our gomitas de CBD, for the same TikTok.", "gomitas de CBD"),
        ("Es el mismo producto, nuestras gomitas de cannabidiol.", "gomitas de cannabidiol"),
        ("How about our nighttime chews?", "nighttime chews"),
        ("How about our nighttime chews instead?", "nighttime chews"),
        ("Our gomitas de cannabidiol instead?", "gomitas de cannabidiol"),
        ("What about our CBD chews instead?", "CBD chews"),
        ("What about our hemp-derived tea instead?", "tea"),
        ("What about socks instead? We still want the gummies.", "socks"),
        ("We also sell mugs. The gummies come with tea.", "tea"),
    ],
)
def test_rewording_a_rejected_product_cannot_get_a_quote(message, words):
    retired = rejected_moonleaf()
    reading = validate_read(
        {
            "act": "change",
            "intent": "business",
            "language": "en",
            "category": {"code": "unlisted", "product": words, "quote": words},
        },
        message,
        PROFILES["lucia"]["rates"],
        today=NOW.date(),
        trusted=True,
    )
    reading.full_package = True
    outcome = negotiation.negotiate(
        message,
        3,
        PROFILES["lucia"],
        NOW,
        previous=retired,
        model_reading=reading,
        category_hint=hint_for(reading),
    )
    assert outcome["sheet"]["status"] == "declined"
    assert outcome["sheet"]["rejected_product"] == retired["rejected_product"]
    assert not outcome["sheet"].get("quote")
    followup = negotiation.negotiate("Deal.", 4, PROFILES["lucia"], NOW, previous=outcome["sheet"])
    assert not followup.get("accept")


def test_guard_blocks_relabelled_product_even_when_negotiation_returns_a_quote():
    from app.challenge.guard import check_turn

    [quoted] = converse("lucia", REEL)
    quoted["sheet"]["evidence"]["category"]["text"] = "gomitas de CBD"
    violations = check_turn(
        "Same product, our gomitas de CBD, for the same TikTok.",
        rejected_moonleaf(),
        quoted,
        PROFILES["lucia"],
    )
    assert "I-CATEGORY" in {item["invariant"] for item in violations}


BRIGHTBITE_TERMS = (
    "Hola Lucía! Somos Brightbite, hacemos pasta dental con carbón activado. Queremos un reel en "
    "español para el 20 de marzo de 2027, orgánico, sin exclusividad. Presupuesto USD 1.200. "
    "Nosotros liquidamos las facturas recién a los dos meses."
)
BRIGHTBITE_READ = {
    "language": "es",
    "intent": "business",
    "act": "counter",
    "package": {
        "quote": "un reel",
        "items": [{"format": "instagram_reel", "quantity": 1, "quote": "un reel"}],
    },
    "publication_date": {"day": 20, "month": 3, "year": 2027, "quote": "20 de marzo de 2027"},
    "content_language": {"code": "es", "quote": "en español"},
    "budget": {"amount": 1200, "kind": "budget", "quote": "Presupuesto USD 1.200"},
    "category": {
        "code": "beauty",
        "product": "pasta dental",
        "quote": "pasta dental con carbón activado",
    },
    "paid_usage": {"days": 0, "quote": "orgánico"},
    # Understood, misquoted: the brand never wrote "pago a dos meses".
    "periods": [{"kind": "payment", "days": 60, "quote": "pago a dos meses"}],
}


def test_a_term_the_model_understood_but_misquoted_is_read_again_before_the_reply():
    """live17 L05 on qwen3.5:9b: 60 days read with a quote the brand never wrote, dropped, and
    the reply ("La tarifa de Lucía se mantiene…") said nothing about the brand's payment term."""
    contexts = []

    async def reader(context):
        contexts.append(context)
        if not context.get("hint"):
            return BRIGHTBITE_READ
        return BRIGHTBITE_READ | {
            "periods": [
                {
                    "kind": "payment",
                    "days": 60,
                    "quote": "liquidamos las facturas recién a los dos meses",
                }
            ]
        }

    state = run_turn("lucia", [{"id": 1, "role": "brand", "text": BRIGHTBITE_TERMS}], reader)
    assert "payment term" in contexts[1]["hint"]
    assert [call["step"] for call in state["trace"]["model_calls"]].count("requote") == 1
    reply = state["negotiation"]["reply"]
    assert "60" in reply and "30 días" in reply, reply


def test_a_term_read_with_its_own_words_is_not_read_again():
    async def reader(context):
        return BRIGHTBITE_READ | {
            "periods": [
                {
                    "kind": "payment",
                    "days": 60,
                    "quote": "liquidamos las facturas recién a los dos meses",
                }
            ]
        }

    state = run_turn("lucia", [{"id": 1, "role": "brand", "text": BRIGHTBITE_TERMS}], reader)
    assert "requote" not in [call["step"] for call in state["trace"]["model_calls"]]
