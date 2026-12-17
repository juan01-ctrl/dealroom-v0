"""Retry a single stateless provider request without rerunning a negotiation node."""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import cache, wraps
from random import uniform
from time import monotonic
from typing import Any, TypedDict

import httpx
from langchain_core.runnables.config import set_config_context
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import RetryPolicy

_graph_node = ContextVar("provider_graph_node", default=False)
_attempt = ContextVar("provider_attempt", default=False)
MAX_ATTEMPTS = 3


def model_node[**P, T](node: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    @wraps(node)
    async def run(*args: P.args, **kwargs: P.kwargs) -> T:
        token = _graph_node.set(True)
        try:
            return await node(*args, **kwargs)
        finally:
            _graph_node.reset(token)

    return run


def retryable(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status == 429 or 500 <= status < 600
    return isinstance(error, (TimeoutError, httpx.TransportError))


def retry_after(error: Exception) -> float:
    if not isinstance(error, httpx.HTTPStatusError):
        return 0
    value = error.response.headers.get("Retry-After")
    if not value:
        return 0
    if value.isascii() and value.isdecimal():
        return int(value)
    try:
        instant = parsedate_to_datetime(value)
        # HTTP-date is UTC, including the obsolete format without a zone.
        return max(
            0,
            (
                (instant if instant.tzinfo else instant.replace(tzinfo=UTC)) - datetime.now(UTC)
            ).total_seconds(),
        )
    except (TypeError, ValueError, OverflowError):
        return 0


class RetryBudgetExpired(Exception):
    """The next attempt would exceed the caller's deadline."""


@dataclass
class Request:
    call: Callable[[], Awaitable[Any]]
    deadline: float | None
    wait_until: float = 0


class Result(TypedDict, total=False):
    response: Any


async def request_node(state: Result, runtime: Runtime[Request]) -> Result:
    job = runtime.context
    wait = job.wait_until - monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    token = _attempt.set(True)
    try:
        return {"response": await job.call()}
    except (TimeoutError, httpx.HTTPError) as error:
        if retryable(error):
            job.wait_until = monotonic() + retry_after(error)
            if job.deadline is not None and job.wait_until >= job.deadline:
                raise RetryBudgetExpired from error
        raise
    finally:
        _attempt.reset(token)


@cache
def request_graph(attempts: int):
    graph = StateGraph(Result, context_schema=Request)
    graph.add_node(
        "provider_request",
        request_node,
        retry_policy=RetryPolicy(
            initial_interval=0.2,
            max_attempts=attempts,
            jitter=True,
            retry_on=retryable,
        ),
    )
    graph.add_edge(START, "provider_request")
    graph.add_edge("provider_request", END)
    return graph.compile(checkpointer=False)


async def graph_request[T](
    call: Callable[[], Awaitable[T]],
    *,
    attempts: int = MAX_ATTEMPTS,
    deadline: float | None = None,
) -> T:
    try:
        graph = request_graph(max(1, min(attempts, MAX_ATTEMPTS)))
        # Keep turn-local logging and budgets. The provider request needs its own
        # runnable config so it cannot inherit the parent's synchronous checkpointing.
        with set_config_context({}) as context:
            result = await asyncio.create_task(
                graph.ainvoke({}, context=Request(call, deadline)), context=context
            )
    except RetryBudgetExpired as error:
        if error.__cause__ is not None:
            raise error.__cause__ from None
        raise
    return result["response"]


async def post_model(client: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
    async def send() -> httpx.Response:
        response = await client.post(url, **kwargs)
        if response.status_code == 429 or 500 <= response.status_code < 600:
            response.raise_for_status()
        return response

    if _attempt.get():
        return await client.post(url, **kwargs)
    if _graph_node.get():
        try:
            return await graph_request(send)
        except httpx.HTTPStatusError as error:
            return error.response  # The caller still logs and raises the final response.

    for attempt in range(MAX_ATTEMPTS):
        try:
            return await send()
        except (TimeoutError, httpx.HTTPError) as error:
            if not retryable(error):
                raise
            if attempt + 1 == MAX_ATTEMPTS:
                if isinstance(error, httpx.HTTPStatusError):
                    return error.response
                raise
            await asyncio.sleep(max(retry_after(error), 0.2 * 2**attempt + uniform(0, 0.2)))
    raise RuntimeError("Provider retry exhausted without a response")
