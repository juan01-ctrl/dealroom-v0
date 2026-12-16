"""A request outside the creator's formats is named by the agent, never quoted from the brand.

Live re-test: "¿Me confirman si la campaña puede avanzar sin “asistas en persona a nuestro
evento de lanzamiento”?" pasted the brand's own words, in the brand's person, into the reply.
"""

import pytest
from test_challenge_qualification import NOW, PROFILES, decide

from app.challenge import negotiation
from app.challenge.reader import ModelReading, ReadRequirement

EVENT = (
    "Hola Tomás! Somos una marca de gaming y queremos que asistas en persona a nuestro evento "
    "de lanzamiento. ¿Cuánto cobrás por eso?"
)


def test_an_in_person_request_asks_for_its_details_in_the_agents_words():
    # Old contract: "Tomás no hace presencias en eventos", a refusal the creator never set.
    # Attendance is an inquiry: the agent asks for the event's date and place instead.
    outcome = decide(EVENT, "tomas")
    reply = outcome["reply"]
    assert [item["kind"] for item in outcome["sheet"]["pending_requirements"]] == ["in_person"]
    assert "no hace presencias" not in reply and "no hay tarifa" not in reply
    assert "fecha del evento" in reply and "ciudad o el lugar" in reply
    assert "“" not in reply and "asistas" not in reply
    assert "otra consulta" not in reply


@pytest.mark.parametrize(
    ("message", "asks"),
    [
        ("We sell headphones. We want Lucía to attend our launch event in New York.", "the event date"),
        ("We sell headphones. We need her to host our store opening.", "the city or venue"),
    ],
)
def test_english_in_person_requests_are_found_without_a_model(message, asks):
    outcome = decide(message)
    assert [item["kind"] for item in outcome["sheet"]["pending_requirements"]] == ["in_person"]
    assert "doesn't do in-person" not in outcome["reply"]
    assert asks in outcome["reply"]


def test_a_request_with_no_label_is_referred_to_and_never_quoted():
    message = "We sell headphones. We also need you to design our packaging for the launch."
    reading = ModelReading(
        requirements=[ReadRequirement(kind="other", quote="design our packaging for the launch")]
    )
    outcome = negotiation.negotiate(message, 1, PROFILES["lucia"], NOW, model_reading=reading)
    reply = outcome["reply"]
    assert "Part of what you're asking for is outside what Lucía offers." in reply
    assert "go ahead without it?" in reply
    assert "packaging" not in reply and "“" not in reply


def test_named_requests_keep_their_labels():
    reply = decide("We sell headphones. One Reel. We also need the raw footage.")["reply"]
    assert "go ahead without raw assets?" in reply
    assert "Those requests are outside this scope." in reply


def test_a_question_that_is_the_in_person_request_is_not_noted_as_another_question():
    reply = decide(
        "We sell headphones. One Reel in English on 2027-02-07. Can she also come to our store?"
    )["reply"]
    assert "the city or venue" in reply and "doesn't do in-person" not in reply
    assert "other question" not in reply
