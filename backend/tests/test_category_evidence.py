"""Product evidence must survive translation without granting the reader authority."""

import pytest

from app.challenge import reader


def check(text, quote, code="beauty", **extra):
    raw = {"category": {"code": code, "quote": quote, **extra}, "act": "info"}
    return reader.validate_read(raw, text, {}, trusted=True)


@pytest.mark.parametrize(
    ("words", "label", "code"),
    [
        ("lociones hidratantes", "moisturizing lotions", "beauty"),
        ("guantes de ciclismo", "cycling gloves", "fitness_apparel"),
        ("lámparas de mesa", "desk lamps", "other"),
        ("mezclas de frutos secos", "trail mix", "food_snacks"),
    ],
)
def test_category_evidence_is_invariant_to_label_language(words, label, code):
    for fields in ({"product": words}, {"product": label}, {}):
        r = check(f"¡Hola! Fabricamos {words}.", words, code, **fields)
        assert (r.category, r.category_quote) == (code, words)


@pytest.mark.parametrize(
    ("text", "quote"),
    [
        ("Vendemos lociones hidratantes.", "moisturizing lotions"),
        ("No vendemos lociones hidratantes.", "vendemos lociones hidratantes"),
        ("We do not sell scented lotions.", "scented lotions"),
        ("You said: “We sell lotions.”", "We sell lotions"),
        ("Queremos un Reel para el mes de junio.", "para el mes de junio"),
        ("Vendemos velas. El presupuesto es para junio.", "para junio"),
        ("Vendemos velas. La competencia fabrica lociones.", "lociones"),
        ("Hacemos un Reel en español.", "un Reel en español"),
        ("We sell handmade candles.", "hand"),
    ],
)
def test_unrelated_or_translated_evidence_cannot_authorize(text, quote):
    r = check(text, quote, product="para otro producto")
    assert r.category is None and "category" in r.dropped


def test_source_identity_and_unicode_offsets():
    msg = {"role": "brand", "text": "✨ ¡Hola! Vendemos aceites perfumados.", "id": 42}
    messages = [{"role": "agent", "id": 41, "text": "Vendemos libros."}, msg]
    raw = {"code": "beauty", "quote": "aceites perfumados"}
    proof = reader.resolve_category(raw, messages)
    assert proof.verdict == "grounded" and proof.source_id == 42
    assert msg["text"][proof.start : proof.end] == proof.evidence == raw["quote"]
    assert reader.resolve_category({"code": "beauty", "span_id": proof.span_id}, messages) == proof
    for change in [{"source_id": 41}, {"span_id": "bogus"}, {"quote": "libros"}]:
        assert reader.resolve_category(raw | change, messages).verdict == "missing"
    assert reader.resolve_category(raw, messages + [dict(msg, id=43, text="OK")]).verdict == "missing"


def test_dangerous_disagreement_cannot_lower_scrutiny():
    for text in ["We sell vodka and watches.", "We sell running shoes and beer."]:
        assert (
            reader.resolve_category(
                {"quote": text, "code": "beauty"}, [{"role": "brand", "text": text, "id": 1}]
            ).verdict
            == "ambiguous"
        )
    assert check("We sell running shoes.", "running shoes", "restricted").category == "restricted"


def test_reader_v2_has_a_single_unknown_code_and_no_label_dependency():
    schema = reader.ReadCategory.model_json_schema()
    assert list(schema["properties"]) == ["quote", "code"]
    codes = schema["properties"]["code"]["enum"]
    assert "other" not in codes and {"unlisted", "restricted"} <= set(codes)
    for code in ("other", "unlisted"):
        assert check("We make woven baskets.", "woven baskets", code).category == "other"


def test_history_only_recovers_missing_product_and_preserves_origin():
    history = [
        {"role": "brand", "id": 10, "text": "Vendemos lociones."},
        {"role": "agent", "id": 11, "text": "We sell beer."},
        {"role": "brand", "id": 12, "text": "Perfecto."},
    ]
    raw = {"act": "info", "category": {"quote": "lociones", "code": "beauty"}}

    def read(text, missing):
        return reader.validate_read(raw, text, {}, category_messages=history, missing=missing)

    assert read("Perfecto.", {"category"}).category_proof.source_id == 10
    assert not read("Perfecto.", set()).category
    assert not read("Vendemos otra cosa.", {"category"}).category


def test_local_qualification_normalizes_both_unknown_codes():
    from app.challenge.models import local_qualification

    for code in ("unlisted", "other"):
        assert (
            local_qualification(
                {"language": "es", "category_hint": {"span": "jabones", "category": code}}
            )["category"]["code"]
            == "unlisted"
        )


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Our deadline is tomorrow.", "deadline"),
        ("Our audience loves gaming keyboards.", "gaming keyboards"),
        ("We sell ceramic mugs and need delivery tomorrow.", "delivery tomorrow"),
        ("We sell climbing gloves for our summer launch.", "summer launch"),
        ("We sell clothing, not the lotions.", "lotions"),
        ("Our team uses perfume.", "perfume"),
        ("We sell handmade candles.", "sell"),
    ],
)
def test_a_quoted_non_product_does_not_become_a_product(text, words):
    assert check(text, words).category is None


def test_source_retraction_blocks_earlier_evidence():
    history = [{"role": "brand", "text": "Vendemos lociones.", "id": 1}]
    raw = {"act": "info", "category": {"quote": "lociones", "code": "beauty"}}
    reading = reader.validate_read(
        raw, "Ya no vendemos lociones.", {}, missing={"category"}, category_messages=history
    )
    assert not reading.category


def test_a_product_without_an_ingredient_is_still_a_product():
    assert check("Hacemos cremas sin perfume.", "cremas sin perfume").category == "beauty"


def test_rejected_product_cannot_be_reopened_by_a_translated_label():
    from test_model_authority import NOW, PROFILES, hint_for, rejected_moonleaf

    from app.challenge.negotiation import negotiate

    source = "En vez de eso, vendemos gomitas de cáñamo."
    reading = check(source, "gomitas de cáñamo", "food_snacks", product="herbal candy")
    result = negotiate(
        source,
        3,
        PROFILES["lucia"],
        NOW,
        previous=rejected_moonleaf(),
        model_reading=reading,
        category_hint=hint_for(reading),
    )
    assert result["sheet"]["status"] == "declined" and not result["sheet"].get("quote")


def test_guard_rejects_a_product_attributed_to_an_agent():
    from test_model_authority import NOW, PROFILES

    from app.challenge.guard import check_turn
    from app.challenge.negotiation import negotiate

    source = "We sell running shoes. One Instagram Reel in Spanish on February 15, 2027. Organic only, no exclusivity, net 30."
    outcome = negotiate(source, 2, PROFILES["lucia"], NOW)
    assert outcome["sheet"]["quote"]
    outcome["category_proof"] = {
        "source_id": 1,
        "code": "fitness_apparel",
        "evidence": "running shoes",
        "span_id": "1:8:21",
        "verdict": "grounded",
    }
    messages = [{"role": "agent", "text": source, "id": 1}, {"role": "brand", "id": 2, "text": source}]
    assert any(
        v["invariant"] == "I-CATEGORY"
        for v in check_turn(source, None, outcome, PROFILES["lucia"], transcript=messages)
    )


def test_product_from_earlier_turn_is_persisted_with_its_own_message_id():
    from test_model_authority import run_turn

    async def read(context):
        return {
            "language": "es",
            "act": "info",
            "category": {"code": "beauty", "quote": "lociones hidratantes"},
        }

    messages = [
        {"role": "brand", "text": "Fabricamos lociones hidratantes.", "id": 15},
        {
            "role": "brand",
            "id": 17,
            "text": "Un Reel en español para el 15 de febrero de 2027. Uso orgánico, sin exclusividad y pago a 30 días.",
        },
    ]
    outcome = run_turn("lucia", messages, read)["negotiation"]
    assert outcome["sheet"]["evidence"]["category"]["message_id"] == 15


@pytest.mark.parametrize(
    ("text", "quote"),
    [
        ("Nimbus is a financial platform.", "a financial platform"),
        ("Neblina es una plataforma de inversión.", "plataforma de inversión"),
        ("Somos una plataforma de inversión.", "una plataforma de inversión"),
    ],
)
def test_self_identification_can_trigger_review(text, quote):
    assert check(text, quote, "restricted").category == "restricted"


def test_an_unknown_or_fabricated_span_does_not_crash_the_reader():
    for raw in (
        {"span_id": "9" * 5000 + ":1:2"},
        {"span_id": "1:3:1000"},
        {"quote": "We sell"},
        {"quote": "watches", "source_id": 5},
    ):
        proof = reader.resolve_category(
            {"code": "unlisted"} | raw, [{"role": "brand", "text": "We sell watches", "id": 1}]
        )
        assert proof.verdict == "missing"


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("consumer_electronics", "quoted"),
        ("dietary_supplements", "awaiting_review"),
        ("restricted", "awaiting_review"),
    ],
)
def test_only_policy_sensitive_disagreements_need_review(code, status):
    from test_model_authority import run_turn

    async def read(context):
        return {"language": "en", "act": "info", "category": {"code": code, "quote": "running shoes"}}

    source = "We sell running shoes. One Instagram Reel in Spanish on February 15, 2027. Organic only, no exclusivity, net 30."
    outcome = run_turn("lucia", [{"role": "brand", "id": 12, "text": source}], read)["negotiation"]
    assert outcome["sheet"]["status"] == status
    if status == "quoted":
        assert outcome["sheet"]["terms"]["category"] == "fitness_apparel"


@pytest.mark.parametrize(
    ("text", "quote"),
    [
        ("How about 30 days?", "30 days"),
        ("Our offer is USD 1000", "offer"),
        ("Our new brand is looking to work with you", "looking"),
        ("We sell watches for summer.", "summer"),
        ("Our customers like coffee.", "coffee"),
        ("Nuestro público prefiere bebidas.", "bebidas"),
    ],
)
def test_product_requires_a_commercial_role(text, quote):
    assert check(text, quote).category is None


def test_two_independent_product_claims_cannot_be_collapsed_to_one():
    msg = {"role": "brand", "id": 1, "text": "We sell books. We also sell bicycles."}
    proof = reader.resolve_category({"code": "unlisted", "quote": "books"}, [msg])
    assert proof.verdict == "ambiguous"


@pytest.mark.parametrize(
    "question",
    [
        "Can we make it work?",
        "Could we make that happen?",
        "Should we offer more?",
        "¿Hacemos un trato?",
    ],
)
def test_negotiation_questions_are_not_second_products(question):
    msg = {"role": "brand", "id": 1, "text": f"We sell paper lanterns. {question}"}
    proof = reader.resolve_category({"code": "unlisted", "quote": "paper lanterns"}, [msg])
    assert proof.verdict == "grounded"


@pytest.mark.parametrize(
    "context", ["for our summer campaign", "for our next launch", "para nuestra próxima campaña"]
)
def test_campaign_modifiers_do_not_introduce_a_second_product(context):
    msg = {"role": "brand", "id": 5, "text": f"We make climbing helmets. Two videos {context}."}
    proof = reader.resolve_category({"code": "fitness_equipment", "quote": "climbing helmets"}, [msg])
    assert not proof.multiple_products and proof.verdict == "grounded"


@pytest.mark.parametrize(
    ("message", "quote"),
    [
        ("¿Se copan con una colaboración para nuestros aceites perfumados?", "aceites perfumados"),
        ("The star of this brief? Hand-poured candles.", "Hand-poured candles"),
        ("🧴 Línea de otoño — bálsamos sin fragancia.", "bálsamos sin fragancia"),
        ("Sur le devant de la scène cette saison : nos savons artisanaux.", "savons artisanaux"),
    ],
)
def test_model_selects_evidence_without_a_recognized_introduction(message, quote):
    result = check(message, quote)
    assert result.category == "beauty" and result.category_quote == quote


@pytest.mark.parametrize(
    ("code", "words"),
    [
        ["fashion", "sacos de lino"],
        ["jewelry_watches", "relojes analógicos"],
        ["home_decor", "velas de soja"],
        ["furniture", "office chairs"],
        ["kitchenware", "sartenes de hierro"],
        ["household_care", "jabón para ropa"],
        ["pet_supplies", "correas para perros"],
        ["toys_games", "juegos de mesa"],
        ["video_games", "videojuegos de estrategia"],
        ["education", "online courses"],
        ["books_media", "audiolibros infantiles"],
        ["automotive", "repuestos para autos"],
        ["outdoor_recreation", "carpas plegables"],
        ["arts_crafts", "acuarelas"],
        ["events_entertainment", "entradas para conciertos"],
        ["restaurants", "cafeterías de especialidad"],
        ["telecom", "planes de telefonía móvil"],
        ["stationery", "cuadernos artesanales"],
    ],
)
def test_extended_catalog_across_providers_and_sheet(code, words):
    from test_model_authority import run_turn

    from app.challenge.grammar.categories import CATEGORY_MEANINGS
    from app.challenge.models import local_qualification

    msg = f"Vendemos {words}. Un Reel en español para el 15 de febrero de 2027. Uso orgánico, sin exclusividad y pago a 30 días."
    assert code in CATEGORY_MEANINGS
    local = local_qualification({"language": "es", "category_hint": {"span": words, "category": code}})
    assert local["category"]["code"] == code

    async def read(context):
        return {"language": "es", "act": "info", "category": {"code": code, "quote": words}}

    state = run_turn("lucia", [{"role": "brand", "id": 18, "text": msg}], read)
    sheet = state["negotiation"]["sheet"]
    assert sheet["terms"]["category"] == code
    assert sheet["status"] == "quoted"


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("We sell online casino games.", "video_games"),
        ("We sell trading courses.", "education"),
        ("We make fast food.", "restaurants"),
    ],
)
def test_broader_catalog_does_not_erase_policy_restrictions(text, code):
    from test_model_authority import run_turn

    async def read(context):
        return {"language": "en", "act": "info", "category": {"code": code, "quote": text}}

    creator = "tomas" if code == "education" else "lucia"
    item = "one YouTube integration" if creator == "tomas" else "one Reel"
    message = f"{text} We want {item} in Spanish on February 15, 2027. Organic, no exclusivity, net 30."
    result = run_turn(creator, [{"id": 17, "role": "brand", "text": message}], read)["negotiation"]
    assert result["sheet"]["status"] == "declined"
