"""A turn owns its deadline and recovery, including nested transport calls."""

import asyncio
import json
from time import perf_counter

import httpx
import pytest
from test_model_authority import local_context, local_reader_answering

from app.challenge import models, turn_budget, turn_log


@pytest.mark.parametrize("garbage", ["", "   ", ":", "}}", "invalid", ",,,"])
def test_nonprogress_is_bounded_without_truncating_valid_json(garbage):
    from app.challenge.stream_progress import StreamProgress

    stream = StreamProgress(0, first_timeout=10, idle_timeout=2)
    assert not stream.expired(9)
    stream.feed('{"terms":', 9)
    for i in range(1, 8):
        stream.feed(garbage, 9 + i / 4)
    assert stream.expired(11)


def test_slow_valid_strings_and_nested_json_progress():
    from app.challenge.stream_progress import StreamProgress

    stream = StreamProgress(0, first_timeout=10, idle_timeout=2)
    text = json.dumps(
        {"a": [{"quote": 'ñ"}\\' + " " * 64 + "ha" * 60}, True, False, None, 1.5e-6]}, ensure_ascii=False
    )
    for i, c in enumerate(text):
        assert not stream.expired(8 + i * 0.6)
        stream.feed(c, 8 + i * 0.6)
    assert stream.complete


class Wire(httpx.AsyncByteStream):
    def __init__(self, chunks, hang=False):
        self.chunks = chunks
        self.hang = hang
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.hang:
            await asyncio.sleep(1)

    async def aclose(self):
        self.closed = True


def frame(content, done=False, reason=None):
    return (
        json.dumps(
            {"message": {"content": content}, "done": done, "done_reason": reason, "eval_count": 7}
        ).encode()
        + b"\n"
    )


async def receive(wire, timeout=1, schema=None):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=wire))
    ) as client:
        return await models.streamed_chat(client, "http://test", {"format": schema or {}}, timeout)


@pytest.mark.parametrize("chunks", [[], [b'{"message"'], [frame("")], [frame('{"x":')]])
def test_silence_closes_even_without_complete_line(chunks):
    wire = Wire(chunks, True)
    with turn_log.capture_attempts() as rows, pytest.raises(TimeoutError):
        asyncio.run(receive(wire, 0.04))
    assert wire.closed and rows[0]["termination"] == "timeout"
    assert rows[0]["elapsed_ms"] < 500
    assert (rows[0]["first_byte_ms"] is not None) == bool(chunks)


@pytest.mark.parametrize(
    "chunks",
    [
        [frame('{"act":"accept"}')],
        [frame('{"act":"accept"}', True, "length")],
        [frame('{"act":', True, "stop")],
        [frame('{"act":'), frame("::" * 64)],
    ],
)
def test_partial_or_truncated_answer_is_never_usable(chunks):
    wire = Wire(chunks)
    with turn_log.capture_attempts() as rows:
        result = asyncio.run(receive(wire))
    assert not result["message"]["content"]
    assert wire.closed and rows[0]["validation"]


def test_schema_limits_and_valid_escaped_space():
    wire = Wire([frame('{"quote":"' + " " * 64), frame('ñ"}', True, "stop")])
    with turn_log.capture_attempts() as rows:
        result = asyncio.run(receive(wire))
    assert json.loads(result["message"]["content"])["quote"] == " " * 64 + "ñ"
    assert rows[0]["output_tokens"] == 7
    assert rows[0]["first_byte_ms"] <= rows[0]["first_token_ms"] <= rows[0]["last_progress_ms"]
    schema = {"type": "object", "properties": {"quote": {"type": "string", "maxLength": 8}}}
    too_long = Wire([frame('{"quote":"123456789'), frame('"}', True, "stop")])
    assert not asyncio.run(receive(too_long, schema=schema))["message"]["content"]


def test_one_recovery_across_nested_paths_and_publication_reserve():
    assert turn_budget.can_retry(7, 2, 5, 0)
    for predicted in (0, 5.1, float("inf")):
        assert not turn_budget.can_retry(7, 2, predicted, 0)
    assert not turn_budget.can_retry(7, 2, 1, 1)
    budget = turn_budget.TurnBudget(deadline=perf_counter() + 1.9)
    with pytest.raises(TimeoutError):
        budget.take_call()
    assert budget.calls == 0


@pytest.mark.parametrize("verdict", [{}, {"restricted": None}, {"restricted": "false"}])
def test_missing_restriction_check_cannot_clear_product(verdict):
    reader, calls = local_reader_answering(
        {
            "language": "en",
            "intent": "business",
            "category_hint": {"category": "food_snacks", "span": "granola"},
        },
        verdict,
        {"act": "info"},
    )
    with pytest.raises(ValueError, match="restriction"):
        asyncio.run(reader(local_context("We make granola.")))
    assert len(calls) == 2


def test_no_nested_retry_or_retry_without_measurements():
    budget = turn_budget.TurnBudget()
    token = turn_budget.active_budget.set(budget)
    try:
        assert not turn_budget.recover("terms")
        for _ in range(20):
            budget.observe("terms", 1)
        assert turn_budget.recover("terms")
        assert not turn_budget.recover("terms")
        assert not turn_budget.recover("draft")
    finally:
        turn_budget.active_budget.reset(token)


def test_calibration_separates_load_state_and_uses_headroom():
    from app.challenge.stream_progress import calibrated_limits

    assert calibrated_limits([(1, 0.4)] * 99, 20) == (20, 20)
    assert calibrated_limits([(2, 0.4)] * 99 + [(60, 30)], 20) == (2.5, 0.5)
    assert calibrated_limits([(30, 1)] * 100, 18) == (18, 1.25)


def test_one_recovery_even_when_the_repair_itself_times_out():
    from app.challenge.workflow import TurnGraph

    calls = []

    async def reader(context):
        calls.append(context)
        raise TimeoutError

    reader.attempts = 2
    budget = turn_budget.TurnBudget()
    for _ in range(20):
        budget.observe("read", 0.1)
    token = turn_budget.active_budget.set(budget)
    try:
        graph = TurnGraph(None, reader=reader)
        state = {"transcript": [{"role": "brand", "text": "test"}]}
        asyncio.run(graph.model_read(state, {}, "test", "repair"))
        assert len(calls) == 1
        assert budget.recoveries == 1
    finally:
        turn_budget.active_budget.reset(token)


def test_rewrite_cannot_bypass_an_exhausted_recovery():
    from app.challenge.drafting import DraftRequest, Written, draft_reply

    calls = []

    async def draft(req):
        calls.append(req)
        return Written("Bad draft", False)

    budget = turn_budget.TurnBudget(recoveries=1)
    token = turn_budget.active_budget.set(budget)
    try:
        result = asyncio.run(
            draft_reply(draft, DraftRequest("Original body", "en", "Tomás", {}, "Hi", ""), 10)
        )
        assert result.source == "template" and len(calls) == 1
    finally:
        turn_budget.active_budget.reset(token)


def test_cancelled_restriction_cannot_fall_back_to_grammar():
    from app.challenge.workflow import TurnGraph

    async def response(request):
        if "restricted" in json.loads(request.content)["format"]["properties"]:
            await asyncio.sleep(1)
        content = json.dumps(
            {
                "language": "en",
                "intent": "business",
                "category_hint": {"category": "food_snacks", "span": "granola"},
            }
        )
        return httpx.Response(200, json={"message": {"content": content}, "done": True})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            reader = models.model_reader(client, "local", "test")
            reader.timeout_seconds = 0.05
            await TurnGraph(None, reader=reader).model_read(
                local_context("We make granola."), {}, "We make granola."
            )

    with pytest.raises(ValueError, match="restriction"):
        asyncio.run(run())


def test_cancel_during_read_closes_stream_without_retry():
    wire = Wire([frame('{"x":')], True)

    async def run():
        task = asyncio.create_task(receive(wire))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with turn_log.capture_attempts() as events:
        asyncio.run(run())
    assert wire.closed and len(events) == 1
    assert events[0]["termination"] == "cancelled"


def test_whitespace_between_tokens_does_not_truncate_a_healthy_stream():
    wire = Wire([frame('{"a":'), frame(" " * 60), frame("1}", True, "stop")])
    assert json.loads(asyncio.run(receive(wire))["message"]["content"]) == {"a": 1}


def test_invalid_scalar_never_becomes_usable():
    wire = Wire([frame('{"days":1 2}', True, "stop")])
    assert not asyncio.run(receive(wire))["message"]["content"]


def test_restricted_product_survives_an_unusable_terms_reply():
    reader, _ = local_reader_answering(
        {
            "language": "en",
            "intent": "business",
            "category_hint": {"category": "food_snacks", "span": "granola"},
        },
        {"restricted": True},
        {},
    )
    result = asyncio.run(reader(local_context("We make granola.")))
    assert result["category"]["code"] == "restricted"


def test_recovery_must_fit_the_stage_timeout():
    budget = turn_budget.TurnBudget()
    for _ in range(20):
        budget.observe("read", 14)
    token = turn_budget.active_budget.set(budget)
    try:
        assert not turn_budget.recover("read", limit=12)
        assert budget.recoveries == 0
    finally:
        turn_budget.active_budget.reset(token)


def test_eval_observers_never_buffer_local_streams():
    from evals.challenge import ProviderTraffic

    async def run():
        wire = Wire([frame("{}", True, "stop")])
        traffic = ProviderTraffic()
        request = httpx.Request("POST", "http://test/api/chat", json={"stream": True})
        await traffic.request(request)
        response = httpx.Response(200, stream=wire, request=request)
        await traffic.response(response)
        assert not response.is_stream_consumed
        await response.aclose()

    asyncio.run(run())


def test_slow_persistence_increases_publication_reserve():
    budget = turn_budget.TurnBudget()
    for _ in range(100):
        budget.observe("publication", 3.5)
    token = turn_budget.active_budget.set(budget)
    try:
        assert turn_budget.available(50) <= 18.5
    finally:
        turn_budget.active_budget.reset(token)


def test_hosted_read_uses_available_time_when_no_retry_can_fit():
    from app.challenge.worker import model_checks

    reader, _ = model_checks(None, "claude", "test", None)
    budget = turn_budget.TurnBudget()
    assert budget.read_limit(reader, 19) == 19
    for _ in range(20):
        budget.observe("read", 2.1)
    assert budget.read_limit(reader, 19) == 12
    assert budget.read_limit(reader, 14) == 14
    assert budget.recoveries == 0
