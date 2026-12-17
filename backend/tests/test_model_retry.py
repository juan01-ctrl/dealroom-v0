import asyncio

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from app.challenge.model_retry import model_node, post_model, retry_after


@pytest.mark.parametrize("in_graph", [False, True])
@pytest.mark.parametrize("statuses", [[429, 529, 200], [503, 502, 503, 200], [400, 200], [408, 200]])
def test_provider_retries_are_bounded_and_do_not_stack(in_graph, statuses):
    server = FastAPI()
    received = []

    @server.post("/model")
    async def model():
        status = statuses[len(received)]
        received.append(status)
        return PlainTextResponse("response", status_code=status)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server)) as client:

            async def request():
                return await post_model(client, "http://fake-provider/model")

            send = model_node(request) if in_graph else request
            return (await send()).status_code

    attempts = 1 if statuses[0] in {400, 408} else 3
    assert asyncio.run(run()) == statuses[attempts - 1]
    assert received == statuses[:attempts]


def test_provider_retry_after_accepts_http_dates():
    request = httpx.Request("POST", "http://fake-provider/model")
    response = httpx.Response(
        503, headers={"Retry-After": "Wed, 21 Oct 2099 07:28:00 GMT"}, request=request
    )
    error = httpx.HTTPStatusError("unavailable", request=request, response=response)
    assert retry_after(error) > 0


@pytest.mark.parametrize("in_graph", [False, True])
def test_provider_timeout_retries(in_graph):
    attempts = 0

    def timeout_then_reply(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("fake server timed out", request=request)
        return httpx.Response(200)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_then_reply)) as client:

            async def request():
                return await post_model(client, "http://fake-provider/model")

            send = model_node(request) if in_graph else request
            return await send()

    assert asyncio.run(run()).status_code == 200
    assert attempts == 2


def test_request_inside_a_durable_turn_uses_its_own_retry_graph():
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import START, StateGraph

    @model_node
    async def turn(state: dict):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(200))
        ) as client:
            response = await post_model(client, "http://fake-provider/model")
        return state | {"status": response.status_code}

    graph = StateGraph(dict)
    graph.add_node("turn", turn)
    graph.add_edge(START, "turn")
    compiled = graph.compile(checkpointer=InMemorySaver())
    result = asyncio.run(
        compiled.ainvoke({}, {"configurable": {"thread_id": "test"}}, durability="sync")
    )
    assert result == {"status": 200}
