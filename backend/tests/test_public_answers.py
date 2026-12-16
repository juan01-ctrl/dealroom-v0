import json

from test_tool_answers import LUCIA, QUESTION, keep

from app.challenge.tools import lookups


def test_public_projection():
    terms = {"private_notes": {"en": "INTERNAL_MARKER"}, "filming": {"en": "INTERNAL_MARKER"}}
    policy = {**LUCIA, "working_terms": terms}
    assert "INTERNAL_MARKER" not in json.dumps(lookups(policy, "en"))


def test_field_relevance():
    assert keep([(QUESTION, ["followers.Instagram"])]) == []
    question = "Has Lucía approved our offer?"
    assert keep([(question, ["followers.TikTok"])], questions=[question]) == []
