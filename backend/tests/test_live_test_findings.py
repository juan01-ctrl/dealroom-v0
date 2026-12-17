"""Found by one live conversation on the hosted demo (Claude), replayed here without a model.

A brand asked for an Instagram Reel and three Stories, pushed on price, then asked for the
creator at its launch event. Three things went wrong:

- "we'd love Lucía to attend our launch event in person" was not read as a request at all,
  so the reply restated the offer, and the event's date the brand gave next became the
  content's publication date;
- "can you do better?" with no new number dropped the price of the smaller package
  (USD 1,200 to 1,135) while the full package held at its rate;
- the model's reading failed on every turn: its schema grew past what Claude's structured
  outputs compile ("Schema is too complex"), so the agent ran on the grammar alone.
"""

from app.challenge.models import claude_schema, required_defaults
from app.challenge.reader import TurnRead

BRIEF = (
    "Hi Lucía! We're Pulso, a fitness apparel brand launching a new leggings line. We'd love one "
    "Instagram Reel plus a set of 3 Stories in Spanish, published on February 10, 2027. Organic "
    "only, no exclusivity, net 30. Our budget is USD 1,300."
)


def schema_cost(schema: dict) -> tuple[int, int]:
    """Optional properties and union-typed properties, counted the way Claude counts them."""
    definitions = schema.get("$defs", {})
    optional = unions = 0

    def walk(node, seen):
        nonlocal optional, unions
        if isinstance(node, list):
            for item in node:
                walk(item, seen)
            return
        if not isinstance(node, dict):
            return
        if "$ref" in node:
            name = node["$ref"].rsplit("/", 1)[-1]
            if name not in seen:
                walk(definitions[name], seen | {name})
            return
        if "anyOf" in node or isinstance(node.get("type"), list):
            unions += 1
        properties = node.get("properties") or {}
        optional += sum(1 for key in properties if key not in set(node.get("required", [])))
        for key, value in node.items():
            if key != "$defs":
                walk(value, seen)

    walk(schema, frozenset())
    return optional, unions


def test_the_turn_reading_schema_stays_within_what_claude_compiled_in_production():
    # The reader schema last compiled by Claude on the hosted demo had 17 optional and 12
    # union-typed properties. Claude also caps the compiled grammar's size, which the explicit
    # limits (24 and 16) do not show: growing past this budget needs a live check first.
    # Measured on the schema actually sent: fields with a default go out required (#93).
    optional, unions = schema_cost(claude_schema(required_defaults(TurnRead.model_json_schema())))
    assert optional <= 17 and unions <= 12, (optional, unions)


def test_a_request_to_attend_the_launch_event_is_heard_mid_negotiation(conversation):
    chat = conversation(creator="lucia")
    chat.say(BRIEF)
    chat.say("Can you do better?")
    asked = chat.say("Separately, we'd love Lucía to attend our leggings launch event in person.")
    assert "date" in asked.lower() or "when" in asked.lower(), asked
    assert "Yes, that’s what the offer covers" not in asked
    passed = chat.say("It's on March 5, 2027 at our store in Palermo, Buenos Aires.")
    assert "passed" in passed, passed
    [note] = chat.notes
    assert "2027-03-05" in note and "Palermo" in note
    # The event's date never becomes the content's publication date.
    assert chat.snapshot["deal"]["terms"]["publication_date"] == "2027-02-10"


def test_asking_for_a_better_price_without_a_number_keeps_the_smaller_package_price(conversation):
    chat = conversation(creator="lucia")
    first = chat.say(BRIEF)
    assert "USD 1,200" in first, first
    stepped = chat.say("That's too high for us.")
    assert "USD 1,575" in stepped, stepped
    again = chat.say("We really want both the Reel and the Stories. Can you do better?")
    # One step per package: the second push asks for a final number, it does not move again.
    assert "USD 1,575" in again, again
    assert "USD 1,135" not in again, again
    assert chat.snapshot["deal"]["scope_alternative"]["total"] == "1200.00"


def test_turning_down_the_price_keeps_the_smaller_package_in_view(conversation):
    # A no that walks away gets a gracious close; but the price is the reason, and the smaller
    # package already offered fits the brand's budget. Dropping it left the brand with nothing
    # to answer (live test, turn 3). "That's too high for us" alone is a push on the price, not
    # a goodbye: test_pulso_negotiation covers it.
    for message in ("That's too expensive for us, we'll pass.", "Too expensive for us, we'll pass."):
        chat = conversation(creator="lucia")
        chat.say(BRIEF)
        reply = chat.say(message)
        assert "USD 1,200" in reply, reply
        assert "USD 1,650" not in reply, reply


def test_a_no_that_is_not_about_price_does_not_push_the_smaller_package(conversation):
    chat = conversation(creator="lucia")
    chat.say(BRIEF)
    reply = chat.say("Not interested, thanks.")
    assert "USD 1,200" not in reply, reply
