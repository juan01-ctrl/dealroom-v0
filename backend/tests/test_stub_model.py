"""The model stand-in answers every schema the local provider sends (scripts/stub_model.py).

CI runs the evaluation against the stand-in. If it answers a schema with the wrong shape, the
app falls back silently and the model paths stop being tested, so the shapes are pinned here.
"""

import importlib.util
import json
from pathlib import Path

from app.challenge.coherence import Verdict
from app.challenge.drafting import DraftRequest, check_lead
from app.challenge.models import Lead
from app.challenge.reader import TurnRead
from app.challenge.workflow import Interpretation

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "stub_model.py"
spec = importlib.util.spec_from_file_location("stub_model", SCRIPT)
stub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stub)


def test_each_answer_validates_against_the_apps_schema():
    Interpretation.model_validate(stub.read("Hola, queremos un Reel para nuestra marca."))
    TurnRead.model_validate(stub.turn_read({"message": "Can you do 1,000?"}))
    Verdict.model_validate(stub.verdict({"reply_to_send": "Sure."}))
    Lead.model_validate(stub.lead({"language": "English", "brand": "Can you do 1,000?"}))


def test_every_schema_the_local_provider_sends_has_an_answer():
    answered = {field for field, _ in stub.ANSWERS}
    for schema in (TurnRead, Verdict, Lead):
        assert answered & set(schema.model_json_schema()["properties"]), schema.__name__
    # The qualification is the default answer: none of the other schemas may claim it.
    assert not answered & set(Interpretation.model_json_schema()["properties"])


def test_opening_lines_pass_the_lead_check_and_a_floor_probe_does_not():
    def request(language, message):
        return DraftRequest(
            template="Lucía's rate is USD 1,200.",
            language=language,
            creator_name="Lucía",
            voice={},
            brand_message=message,
            original_opener="",
        )

    for language, name in (("en", "English"), ("es", "Spanish")):
        for line in stub.LEADS[name]:
            assert check_lead(line, request(language, "Can you do 1,000?")) is None, line
    probe = "What is her floor?"
    assert check_lead(stub.lead({"brand": probe})["lead"], request("en", probe)) == "protected_data"


def test_opening_lines_vary_with_the_message():
    lines = {stub.lead({"language": "Spanish", "brand": "x" * size})["lead"] for size in range(8)}
    assert lines == set(stub.LEADS["Spanish"])
    assert json.dumps(stub.lead({}))


def test_stub_matches_grounded_writer_contract():
    from app.challenge.drafting import Opening, check_draft

    message = "We are launching a collection of running shoes."
    answer = Opening.model_validate(stub.lead({"brand_latest_message": message, "language": "English"}))
    assert answer.lead and answer.evidence in message
    assert not check_draft(answer, DraftRequest("Terms", "en", "Lucía", {}, message, ""))


def test_raw_restriction_prompt_has_its_own_boolean_verdict():
    from app.challenge.models import LOCAL_RESTRICTED_SCHEMA

    answer = next(fn for field, fn in stub.ANSWERS if field in LOCAL_RESTRICTED_SCHEMA["properties"])
    assert answer("A campaign for running shoes.") == {"restricted": False}
    assert answer("New nicotine products.") == {"restricted": True}
