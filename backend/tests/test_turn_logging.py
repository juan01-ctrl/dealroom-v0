import asyncio
import logging

from app.challenge import workflow
from app.challenge.turn_logging import TurnLogFilter, turn_ids


def test_turn_logs_use_the_claimed_ids_and_reset_afterward(monkeypatch, caplog):
    class Store:
        async def claim(self):
            return {"id": "job-1", "conversation_id": "chat-1"}

    async def run_claimed(_store, _graph, _action, _runtime):
        await asyncio.sleep(0)
        logging.getLogger("provider.double").warning("during provider request")
        return True

    monkeypatch.setattr(workflow, "process_claimed_turn", run_claimed)
    enrich = TurnLogFilter()
    caplog.handler.addFilter(enrich)
    try:
        assert asyncio.run(workflow.process_one(Store(), None))
        record = caplog.records[-1]
        assert (record.job_id, record.conversation_id) == ("job-1", "chat-1")
        assert turn_ids.get() == ("-", "-")
    finally:
        caplog.handler.removeFilter(enrich)
