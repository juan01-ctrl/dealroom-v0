"""The reader's schema has to compile on Claude.

Claude turns the JSON schema into a grammar and refuses one past an internal size with 400
"Schema is too complex". On 2026-12-17 one more enum field pushed the reader over that size and
every live read failed. The reader schema that compiled live (deploy 47e7b82) had 17 optional
fields and 12 unions; these limits keep the schema sent to Claude well below it.
"""

from app.challenge.models import claude_schema, required_defaults
from app.challenge.reader import TurnRead

COMPILED_LIVE = {"optional": 17, "unions": 12}


def budget(schema) -> dict:
    counts = {"optional": 0, "unions": 0}

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("properties"), dict):
                required = set(node.get("required", []))
                counts["optional"] += sum(name not in required for name in node["properties"])
            counts["unions"] += "anyOf" in node
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return counts


def sent_to_claude() -> dict:
    return claude_schema(required_defaults(TurnRead.model_json_schema()))


def test_the_reader_schema_stays_well_within_what_compiled_live():
    counts = budget(sent_to_claude())
    assert counts["optional"] <= COMPILED_LIVE["optional"] - 4, counts
    assert counts["unions"] <= COMPILED_LIVE["unions"], counts


def test_a_field_with_a_default_is_required_only_in_the_schema():
    schema = sent_to_claude()
    assert {"intent", "questions", "requirements", "notes"} <= set(schema["required"])
    assert "package" not in schema["required"]  # a null default may still be left out
    # A reading that leaves them out still parses.
    assert TurnRead.model_validate({"act": "info"}).questions == []
