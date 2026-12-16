import pytest
from test_live_test_findings import BRIEF


@pytest.mark.parametrize("reading", [None, {"act": "pushback"}, {"act": "question"}, {"act": "info"}])
@pytest.mark.parametrize(
    "text",
    [
        "Can you send the media kit? That is too high for us.",
        "That is too high for us. Can you send the media kit?",
    ],
)
def test_mixed_turn_covers_both(conversation, fixed_workflow_clock, reading, text):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    reply = chat.say(text, reading=reading)
    assert chat.snapshot["deal"]["quote"]["total"] == "1575.00"
    assert "media kit" in reply.lower()
    assert "same package" in reply and "net 30" not in reply


def test_plain_note(conversation, fixed_workflow_clock):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    reply = chat.say(
        "Quick note: the leggings launch with a discount code for lower back support.",
        reading={"act": "info"},
    )
    assert chat.snapshot["deal"]["quote"]["total"] == "1650.00"
    assert "USD" not in reply
    assert reply == "Thanks for the heads-up."


BRIEF_ES = (
    "¡Hola Lucía! Somos Pulso, una marca de ropa deportiva que lanza una línea de calzas. Queremos "
    "un Reel de Instagram y un set de 3 Stories en español, publicados el 10 de febrero de 2027. "
    "Solo orgánico, sin exclusividad, pago a 30 días. Nuestro presupuesto es de USD 1.300."
)


@pytest.mark.parametrize("reading", [None, {"act": "pushback"}, {"act": "question"}, {"act": "info"}])
@pytest.mark.parametrize(
    "text",
    [
        "¿Nos pueden mandar el media kit? Se nos va de presupuesto.",
        "Se nos va de presupuesto. ¿Nos pueden mandar el media kit?",
    ],
)
def test_mixed_turn_covers_both_in_spanish(conversation, fixed_workflow_clock, reading, text):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF_ES)
    reply = chat.say(text, reading=reading)
    assert chat.snapshot["deal"]["quote"]["total"] == "1575.00"
    assert "media kit" in reply.lower()
    assert "anot" not in reply.lower(), reply


@pytest.mark.parametrize("reading", [{"act": "question"}, {"act": "info"}])
def test_a_question_with_a_loose_price_word_moves_nothing(conversation, fixed_workflow_clock, reading):
    chat = conversation(creator="lucia", brand="Pulso")
    chat.say(BRIEF)
    chat.say("Can you send the media kit? We plan a discount code for the launch.", reading=reading)
    assert chat.snapshot["deal"]["quote"]["total"] == "1650.00"
