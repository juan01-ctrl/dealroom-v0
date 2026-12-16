"""A request for the creator in person: the event's date and place first, then the creator.

Live retest (Tomás): "We want Tomás to attend our product launch event in person." got a
blanket "doesn't do in-person appearances" the creator never set. Attendance is outside the
priced formats, so it is an inquiry: the agent collects only the missing event details and
then passes one creator-visible request along. It never states availability, a fee or a
refusal of its own.
"""

from datetime import UTC, datetime, timedelta

import pytest
from test_conversation_pending import guard_violations

EVENT = "Hello, we make gaming keyboards. We want Tomás to attend our product launch event in person."
INVENTED = (
    "doesn't do",
    "no hace",
    "no rate",
    "no hay tarifa",
    "not available",
    "is available",
    "USD",
    "declin",
)


def day(ahead=60):
    return (datetime.now(UTC).date() + timedelta(days=ahead)).isoformat()


def asks_for(reply, *details):
    words = {
        "date": ("date", "when", "fecha", "cuándo"),
        "place": ("city", "venue", "ciudad", "lugar"),
    }
    return {
        detail for detail in ("date", "place") if any(word in reply.lower() for word in words[detail])
    } == set(details)


def nothing_invented(reply):
    return not any(word.lower() in reply.lower() for word in INVENTED)


def test_an_attendance_request_asks_for_the_event_date_and_place(conversation):
    chat = conversation(creator="tomas")
    reply = chat.say(EVENT)
    assert nothing_invented(reply), reply
    assert asks_for(reply, "date", "place"), reply
    assert "Tomás" in reply
    assert chat.notes == []
    assert not chat.waiting_for_creator


def test_the_date_first_then_the_place_passes_one_request_with_both(conversation):
    chat = conversation(creator="tomas")
    chat.say(EVENT)
    dated = chat.say("It's on March 15, 2027.")
    assert asks_for(dated, "place"), dated
    assert chat.notes == []
    # The event's date is not the content's publication date.
    assert not (chat.snapshot["deal"]["terms"] or {}).get("publication_date")
    placed = chat.say("In Córdoba, at the Quality Espacio.")
    assert "passed" in placed and "Tomás" in placed
    assert nothing_invented(placed), placed
    [note] = chat.notes
    assert "2027-03-15" in note and "Córdoba" in note
    assert not guard_violations(chat)


def test_the_place_first_then_the_date(conversation):
    chat = conversation(creator="tomas")
    chat.say(EVENT)
    placed = chat.say("It's in Rosario.")
    assert asks_for(placed, "date"), placed
    assert chat.notes == []
    dated = chat.say("March 15, 2027")
    assert "passed" in dated
    [note] = chat.notes
    assert "2027-03-15" in note and "Rosario" in note


def test_both_details_upfront_pass_the_request_at_once(conversation):
    chat = conversation(creator="tomas")
    reply = chat.say(
        "We sell headphones and want Tomás to host our launch event in Madrid on March 15, 2027."
    )
    assert "passed" in reply and nothing_invented(reply), reply
    [note] = chat.notes
    assert "2027-03-15" in note and "Madrid" in note
    # Asking again adds nothing for the creator.
    again = chat.say("Please, we really want him at the event.")
    assert "passed" not in again
    assert len(chat.notes) == 1


def test_a_vague_date_is_not_a_date(conversation):
    chat = conversation(creator="tomas")
    chat.say(EVENT)
    reply = chat.say("Sometime next spring, in Madrid.")
    assert asks_for(reply, "date"), reply
    assert chat.notes == []


def test_spanish_attendance_is_collected_in_spanish(conversation):
    chat = conversation(creator="tomas")
    asked = chat.say("Hola, queremos que Tomás asista en persona a nuestro evento de lanzamiento.")
    assert asks_for(asked, "date", "place"), asked
    assert nothing_invented(asked), asked
    passed = chat.say("Es el 15 de marzo de 2027 en Córdoba.")
    assert "Tomás" in passed and ("pasé" in passed or "le paso" in passed or "le pasé" in passed), passed
    [note] = chat.notes
    assert "2027-03-15" in note and "Córdoba" in note


def test_a_publication_date_and_an_event_date_stay_apart(conversation):
    chat = conversation(creator="tomas")
    publish = day()
    reply = chat.say(
        f"We sell headphones. One YouTube Short in Spanish on {publish}. We also want Tomás to attend our "
        "launch event, which is on March 15, 2027 in Madrid."
    )
    assert "passed" in reply, reply
    assert chat.snapshot["deal"]["terms"]["publication_date"] == publish
    [note] = chat.notes
    assert "2027-03-15" in note and publish not in note


def test_a_corrected_place_after_the_referral_is_passed_on_once(conversation):
    chat = conversation(creator="tomas")
    chat.say("We want Tomás to attend our launch event in Madrid on March 15, 2027.")
    moved = chat.say("Small change: the event moved to Barcelona.")
    assert "Barcelona" in moved
    notes = chat.notes
    assert len(notes) == 2
    assert any("Barcelona" in note and "2027-03-15" in note for note in notes)
    chat.say("Small change: the event moved to Barcelona.")
    assert len(chat.notes) == 2


@pytest.mark.parametrize(
    "drop",
    [
        "Forget the event. 2 YouTube Shorts in Spanish on {day}.",
        "Sin el evento entonces. 2 Shorts de YouTube en español para el {day}.",
    ],
)
def test_dropping_the_event_before_details_quotes_the_content(conversation, drop):
    chat = conversation(creator="tomas")
    chat.say(EVENT)
    reply = chat.say(drop.format(day=day()))
    assert chat.snapshot["deal"]["status"] == "quoted", reply
    assert chat.notes == []
    chat.say("Deal.")
    assert chat.agreement


def dispatched(conversation):
    chat = conversation(creator="tomas")
    chat.say(EVENT)
    chat.say("It's on March 20, 2027 in Córdoba.")
    assert len(chat.notes) == 1
    return chat


@pytest.mark.parametrize(
    "message",
    [
        "Can the YouTube integration go live on March 25?",
        "Please send the invoice to Acme Finance.",
        "We can do USD 3,000 for a YouTube integration, paid usage in US.",
    ],
)
def test_a_passed_request_does_not_swallow_later_turns(conversation, message):
    chat = dispatched(conversation)
    reply = chat.say(message)
    assert "Updated in-person request" not in " ".join(chat.notes)
    assert len(chat.notes) <= 2
    assert "event" not in reply.lower() or "updated" not in reply.lower()


@pytest.mark.parametrize(
    "question",
    ["When would the YouTube integration go live?", "¿Cuándo nos mandan la cotización?"],
)
def test_a_question_about_the_deal_is_not_read_as_one_about_the_event(conversation, question):
    chat = conversation(creator="tomas")
    chat.say(EVENT)
    reply = chat.say(question)
    assert "no lo sé" not in reply.lower() and "don't know that yet" not in reply.lower()
