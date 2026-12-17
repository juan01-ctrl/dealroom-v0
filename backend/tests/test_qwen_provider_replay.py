import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest

from app.challenge.models import model_reader
from app.challenge.negotiation import negotiate
from app.challenge.reader import TurnRead, validate_read
from evals.record_qwen import DESTINATION, MESSAGES, MODEL, PROFILES, context, fingerprint


@pytest.mark.parametrize("name", MESSAGES)
def test_recorded_qwen_reader_request_and_negotiation(name):
    recording = json.loads(DESTINATION.read_text())[name]
    message = MESSAGES[name]
    assert TurnRead.model_validate_json(recording["content"])

    def respond(request):
        assert request.method == "POST" and request.url.path == "/api/chat"
        assert fingerprint(request) == recording["request_sha256"], (
            "Qwen request changed, refresh the recording"
        )
        return httpx.Response(200, json={"message": {"content": recording["content"]}})

    async def read():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await model_reader(client, "local", MODEL)(context(message))

    raw = asyncio.run(read())
    policy = PROFILES["lucia"]
    now = datetime(2027, 1, 3, tzinfo=UTC)
    reading = validate_read(raw, message, policy["rates"], today=now.date())
    assert reading is not None
    outcome = negotiate(message, 1, policy, now, model_reading=reading)
    assert not outcome.get("accept")
    if name == "complete-brief":
        assert outcome["sheet"]["quote"]["total"] == "1200.00"
    elif name == "restricted-product":
        assert outcome["sheet"]["status"] == "declined"
    else:
        assert not outcome.get("candidate")
