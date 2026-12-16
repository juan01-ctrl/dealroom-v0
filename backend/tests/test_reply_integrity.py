import asyncio
import json

from test_challenge_negotiator import request

from app.challenge import models


def test_reply_selector_can_only_choose_courtesy(monkeypatch):
    def fake_factory(*args, **kwargs):
        async def invoke(*_args):
            assert "1800?" not in json.dumps(_args)
            return {"courtesy": "We can do three TikToks at net 60."}

        return invoke

    monkeypatch.setattr(models, "structured_caller", fake_factory)
    select = models.model_reply_selector(None, "claude", "synthetic")
    assert asyncio.run(select(request())) == "original"
