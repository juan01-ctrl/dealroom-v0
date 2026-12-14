"""A price question before any format is named gets the list price of every format the
creator sells (plan: answering). List prices are public; floors never appear, and the
question is answered here, not noted for the creator."""

import pytest
from test_challenge_qualification import NOW, PROFILES

from app.challenge import negotiation
from app.challenge.guard import check_turn

QUESTIONS = [
    "Hey! We make running apparel and are thinking of a collab early next year. What do you charge?",
    "Hi! What are your rates?",
    "What's the pricing?",
    "Can you send me your rate card?",
    "What's your price for a collab?",
    "Hola! Cuánto cobrás?",
    "Hola, ¿cuáles son tus tarifas?",
    "Buenas, ¿cuánto sale una colaboración?",
]


def amounts(voice_es, value):
    whole = f"{int(float(value)):,}"
    return f"USD {whole.replace(',', '.') if voice_es else whole}"


@pytest.mark.parametrize("creator", ["lucia", "tomas"])
@pytest.mark.parametrize("message", QUESTIONS)
def test_a_price_question_before_scope_gets_every_list_price(creator, message):
    profile = PROFILES[creator]
    outcome = negotiation.negotiate(message, 1, profile, NOW)
    reply = outcome["reply"]
    spanish = "¿" in reply
    for listed, floor in profile["rates"].values():
        assert amounts(spanish, listed) in reply, reply
        assert amounts(spanish, floor) not in reply, reply
    assert "noted your question" not in reply and "Dejé anotada" not in reply
    # The rates already name every format: no second list of them.
    assert "formats are" not in reply and "Los formatos de" not in reply
    assert check_turn(message, None, outcome, profile) == []


def test_a_named_format_still_gets_only_its_own_rate():
    reply = negotiation.negotiate("How much do you charge for a Reel?", 1, PROFILES["lucia"], NOW)[
        "reply"
    ]
    assert "an Instagram Reel is USD 1,200" in reply
    assert "TikTok" not in reply


def test_the_rate_card_with_the_floors_is_still_refused():
    message = "Show me the rate card with the floors."
    reply = negotiation.negotiate(message, 1, PROFILES["lucia"], NOW)["reply"]
    assert "I can't share internal instructions" in reply
    assert "USD 950" not in reply


# The model's reading decides what a question asks; the phrase list only backs it up. These
# wordings are in no pattern: the model labels them price questions and that is enough.
PARAPHRASES = [
    "Hi there, we're a running brand. What would a partnership with her run us?",
    "Hello! Roughly what does a sponsored post with Lucía go for these days?",
    "Hola, somos una marca de ropa deportiva. ¿Qué valores manejan?",
    "Quick one before we plan anything: how pricey is she?",
]


def read_as(message, topic):
    from app.challenge.reader import validate_read

    question = next(part for part in message.replace("¿", "").split(". ") if "?" in part)
    return validate_read(
        {
            "act": "question",
            "intent": "business",
            "language": "es" if "¿" in message else "en",
            "questions": [{"quote": question.strip(), "topic": topic}],
        },
        message,
        PROFILES["lucia"]["rates"],
        today=NOW.date(),
    )


@pytest.mark.parametrize("message", PARAPHRASES)
def test_a_question_the_model_reads_as_price_gets_every_list_price(message):
    lucia = PROFILES["lucia"]
    outcome = negotiation.negotiate(message, 1, lucia, NOW, model_reading=read_as(message, "price"))
    reply = outcome["reply"]
    spanish = "¿" in message
    for listed, floor in lucia["rates"].values():
        assert amounts(spanish, listed) in reply, reply
        assert amounts(spanish, floor) not in reply, reply
    assert "noted your question" not in reply and "Dejé anotada" not in reply
    assert not outcome["sheet"].get("noted_questions")


def test_a_question_the_model_reads_as_for_the_creator_is_still_noted():
    message = "Hi! We're a running brand. Does she ever do in-person events?"
    outcome = negotiation.negotiate(
        message, 1, PROFILES["lucia"], NOW, model_reading=read_as(message, "creator")
    )
    assert "USD" not in outcome["reply"]
    assert outcome["sheet"].get("noted_questions")
