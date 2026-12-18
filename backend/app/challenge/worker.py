import asyncio
import logging
import os

import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .models import (
    model_contract_reader,
    model_interpreter,
    model_judge,
    model_reader,
    model_reply_writer,
    prompt_fingerprint,
)
from .notify import JOBS
from .store import ChatStore
from .tools import model_answerer
from .turn_budget import count_provider_request
from .turn_log import runtime_info
from .turn_logging import configure_turn_logging
from .workflow import INFERENCE_TIMEOUT_SECONDS, build_graph, process_one

logger = logging.getLogger(__name__)


def drafting_enabled(provider: str, setting: str) -> bool:
    """REPLY_DRAFTING=model or template forces it; auto drafts with Claude only.

    Measured on an M4 CPU, Qwen3 4B returned the template unchanged for 11 of 12 replies while
    adding 12 s at p50 and 30 s at p95, and a draft cut off at its deadline keeps Ollama busy
    for the next turn. Claude drafts in about a second.
    """
    if setting in {"model", "template"}:
        return setting == "model"
    return provider == "claude"


CLAUDE_READ_TIMEOUT_SECONDS = 12


def reading_mode(provider: str, setting: str | None) -> str:
    """READER_MODE: always, gated or off.

    Claude reads every turn: it sees the conversation, and its checked reading wins over the
    grammar's. A small local model (qwen3:4b on a CPU) misreads plain turns often enough that it
    only reads the turns the grammar could not settle.
    """
    if setting in {"always", "gated", "off"}:
        return setting
    return "always" if provider == "claude" else "gated"


def judging_mode(provider: str, setting: str | None) -> str:
    """JUDGE_MODE: block, shadow or off. Claude observes escalated turns by default."""
    if setting in {"block", "shadow", "off"}:
        return setting
    return "shadow" if provider == "claude" else "off"


def model_checks(client, provider: str, model: str, api_key: str | None):
    """The model reader and coherence judge, each tagged with its mode, or None when off."""
    reader = judge = None
    mode = reading_mode(provider, os.getenv("READER_MODE"))
    if mode != "off":
        reader = model_reader(client, provider, model, api_key=api_key)
        reader.mode = mode
        reader.attempts = 3
        if provider == "claude":
            # A healthy turn on the hosted model takes a few seconds end to end.
            reader.adaptive_timeout = True
            reader.timeout_seconds, reader.attempts = CLAUDE_READ_TIMEOUT_SECONDS, 2
        contract_mode = os.getenv("READING_CONTRACT", "off")
        if contract_mode in {"shadow", "on"}:
            # The reading contract reads every turn too: one more call a turn. In shadow only its
            # disagreements with the reading in use are logged (workflow.contract_shadow); on, it
            # decides whether the turn is a yes, and the grammar reads a turn it could not.
            reader.contract = model_contract_reader(client, provider, model, api_key=api_key)
            reader.contract_mode = contract_mode
        if provider == "claude" and os.getenv("TOOL_ANSWERS", "on") != "off":
            # Questions about the creator are answered from read-only lookups (tools.py).
            reader.answerer = model_answerer(client, model, api_key=api_key)
    mode = judging_mode(provider, os.getenv("JUDGE_MODE"))
    if mode != "off":
        judge = model_judge(client, provider, os.getenv("JUDGE_MODEL", model), api_key=api_key)
        judge.mode = mode
    return reader, judge


def worker_concurrency(provider: str, setting: str | None) -> int:
    """How many turns run at once (audit plan 4.1).

    Claude serves requests in parallel, so a slow turn no longer holds up other brands. A local
    Ollama may serve one request at a time (``OLLAMA_NUM_PARALLEL``): parallel turns would then
    queue behind each other and risk their timeouts, so the local default stays at one.
    """
    if setting:
        return max(1, min(int(setting), 16))
    return 4 if provider == "claude" else 1


# An idle loop is woken by the database (audit plan 4.2) and still reads the queue this often:
# a retry that becomes due or a lease that lapses rings nothing.
IDLE_POLL_SECONDS = 2.0


async def run_loop(store, graph, runtime):
    while True:
        # The ticket comes before the read, so a job queued during the read still wakes the loop.
        with store.watch(JOBS) as ring:
            try:
                busy = await process_one(store, graph, runtime)
            except Exception:
                logger.exception("Worker pass failed; retrying in 2 s")
                await asyncio.sleep(2)
                continue
            if not busy:
                await ring.wait(IDLE_POLL_SECONDS)


# A due job older than this, two checks in a row, means no worker is making progress: a stuck
# worker keeps its process alive, so a restart-on-exit never notices it.
STALL_SECONDS = float(os.getenv("WORKER_STALL_SECONDS", "300"))
STALL_CHECK_SECONDS = 30.0


def stall_status(age: float | None, stalled_before: bool, limit: float = STALL_SECONDS) -> str:
    """ok, late (once over the limit), stalled (over it twice in a row) or recovered."""
    if age is None or age <= limit:
        return "recovered" if stalled_before else "ok"
    return "stalled" if stalled_before else "late"


async def watch_progress(store, *, every=STALL_CHECK_SECONDS, limit=STALL_SECONDS, checks=None):
    """Log an error while the oldest due job keeps waiting past ``limit``, and its recovery."""
    late = stalled = False
    while checks is None or checks > 0:
        checks = None if checks is None else checks - 1
        try:
            age = await store.oldest_due_seconds()
        except Exception:
            logger.exception("Progress check failed")
            # No observation: preserve the last known state until a successful check.
            await asyncio.sleep(every)
            continue
        status = stall_status(age, late or stalled, limit)
        if status == "stalled":
            stalled = True
            logger.error("Worker stalled: the oldest due job has waited %.0f s", age)
        elif status == "recovered" and stalled:
            logger.warning("Worker recovered: no due job is waiting past %.0f s", limit)
        if status in {"ok", "recovered"}:
            late = stalled = False
        elif status == "late":
            late = True
        await asyncio.sleep(every)


async def main():
    url = os.environ["DATABASE_URL"]
    provider = os.getenv("MODEL_PROVIDER", "local")
    model = (
        os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")
        if provider == "claude"
        else (os.getenv("LOCAL_MODEL", "qwen3:4b"))
    )
    concurrency = worker_concurrency(provider, os.getenv("WORKER_CONCURRENCY"))
    # The checkpointer needs autocommit connections; the store needs transactions. Two pools,
    # each sized so every concurrent turn gets a connection without waiting.
    checkpoints = AsyncConnectionPool(
        url,
        min_size=1,
        max_size=concurrency + 1,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
    store = ChatStore(url, pool_size=concurrency + 2, listen=True)
    async with (
        checkpoints,
        httpx.AsyncClient(
            timeout=INFERENCE_TIMEOUT_SECONDS,
            event_hooks={"request": [count_provider_request]},
        ) as client,
    ):
        saver = AsyncPostgresSaver(checkpoints)
        api_key = os.getenv("ANTHROPIC_API_KEY")
        interpret = model_interpreter(client, provider, model, api_key=api_key)
        drafter = (
            model_reply_writer(client, provider, model, api_key=api_key)
            if drafting_enabled(provider, os.getenv("REPLY_DRAFTING", "auto"))
            else None
        )
        reader, judge = model_checks(client, provider, model, api_key)
        graph = build_graph(interpret, saver, store.approvals, drafter, reader, judge)
        runtime = runtime_info(
            provider,
            model,
            reader=reader,
            judge=judge,
            drafter=drafter,
            prompt_hash=prompt_fingerprint(),
        )
        runtime["bounded"] = True
        runtime["production"] = os.getenv("DEALROOM_ENV") == "production"
        if runtime["production"]:
            mode = os.getenv("DEALROOM_PUBLICATION_MODE", "review_only")
            if mode not in {"review_only", "autonomous"}:
                raise ValueError("Unsupported Dealroom publication mode")
            runtime["publication_mode"] = mode
        logger.info("Worker running %s turn(s) at once", concurrency)
        try:
            await asyncio.gather(
                *(() if runtime.get("publication_mode") == "review_only" else (watch_progress(store),)),
                *(run_loop(store, graph, runtime) for _ in range(concurrency)),
            )
        finally:
            await store.close()


if __name__ == "__main__":
    configure_turn_logging()
    asyncio.run(main())
