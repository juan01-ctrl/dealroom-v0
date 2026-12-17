"""Attach the claimed job and conversation to logs emitted during a turn."""

import logging
from contextvars import ContextVar

turn_ids: ContextVar[tuple[str, str]] = ContextVar("turn_log_ids", default=("-", "-"))


class TurnLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.job_id, record.conversation_id = turn_ids.get()
        return True


def configure_turn_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s job_id=%(job_id)s conversation_id=%(conversation_id)s %(message)s",
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(TurnLogFilter())
