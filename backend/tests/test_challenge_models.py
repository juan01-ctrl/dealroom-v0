import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.challenge.workflow import IncompleteReply


@pytest.mark.parametrize(("status", "terminal"), [(400, True), (429, False), (503, False)])
def test_worker_retries_transient_provider_errors_only(status, terminal):
    from app.challenge.workflow import process_one

    action = {"id": "test-action", "creator_id": "lucia", "brand_name": "Brand", "transcript": []}
    request = httpx.Request("POST", "http://provider.invalid/chat")
    error = httpx.HTTPStatusError("Provider error", request=request, response=httpx.Response(status))

    async def astream(*_, **__):
        raise error
        yield  # an async generator, as the compiled graph's astream

    graph = SimpleNamespace(checkpointer=None, astream=astream)
    store = SimpleNamespace(claim=AsyncMock(return_value=action), fail=AsyncMock())

    assert asyncio.run(process_one(store, graph))
    store.fail.assert_awaited_once()
    assert store.fail.await_args.args == (action,)
    assert store.fail.await_args.kwargs["terminal"] is terminal
    # A turn that ends for good carries a holding reply for the brand.
    assert "holding" in store.fail.await_args.kwargs


@pytest.mark.parametrize("provider", ["local", "claude"])
def test_adapters_supply_a_schema_and_return_the_same_typed_facts(provider):
    from app.challenge.models import model_interpreter

    facts = {"language": "es", "intent": "business"}

    def fake_provider(request):
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "test-model", "model": "test-model"}]})
        body = json.loads(request.content)
        assert "¿Les interesa un Reel?" in str(body["messages"])
        if provider == "local":
            assert request.url.path == "/api/chat"
            assert body["think"] is False
            assert body["format"]["properties"]["language"]["enum"] == ["en", "es"]
            assert "dedicated_offer" not in body["format"]["properties"]
            assert body["options"]["num_predict"] == 128
            return httpx.Response(200, json={"message": {"content": json.dumps(facts)}})
        assert request.url.path == "/v1/messages"
        assert request.headers["x-api-key"] == "synthetic"
        assert set(body).isdisjoint({"temperature", "top_p", "top_k"})
        assert body["thinking"] == {"type": "disabled"}
        assert body["output_config"]["format"]["type"] == "json_schema"
        schema = body["output_config"]["format"]["schema"]
        assert "dedicated_offer" not in schema["properties"]
        assert schema["properties"]["intent"]["enum"] == ["business", "spam", "nonsense"]
        assert "minLength" not in schema["$defs"]["CategoryHint"]["properties"]["span"]
        assert schema["additionalProperties"] is False
        return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(facts)}]})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_provider)) as client:
            interpret = model_interpreter(client, provider, "test-model", api_key="synthetic")
            result = await interpret(
                {
                    "transcript": [{"role": "brand", "text": "¿Les interesa un Reel?"}],
                    "creator_id": "lucia",
                }
            )
            assert result == facts

    asyncio.run(exercise())


@pytest.mark.parametrize("installed", [True, False])
def test_warmup_provisions_only_when_needed_and_bounds_generation(installed):
    from app.challenge.bootstrap import prepare_local_model

    requested = []
    evaluated_digest = "359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7"

    def local_engine(request):
        requested.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": "qwen3:4b", "digest": evaluated_digest}]}
            )
        body = json.loads(request.content)
        assert body["model"] == "qwen3:4b"
        if request.url.path == "/api/show":
            return httpx.Response(200 if installed else 404, json={})
        if request.url.path == "/api/pull":
            assert body["stream"] is False
            return httpx.Response(200, json={"status": "success"})
        assert request.url.path == "/api/generate"
        assert request.extensions["timeout"]["read"] == 300
        assert body["keep_alive"] == -1
        assert request.extensions["timeout"]["connect"] == 5
        assert body["options"]["num_predict"] <= 8
        return httpx.Response(200, json={"done": True, "response": "OK"})

    with httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(local_engine)) as client:
        prepare_local_model(client, "qwen3:4b")

    assert requested == (
        ["/api/show", "/api/tags", "/api/generate"]
        if installed
        else ["/api/show", "/api/pull", "/api/tags", "/api/generate"]
    )


def test_a_slow_warmup_is_retried_once_then_fails_with_a_clear_message():
    from app.challenge.bootstrap import prepare_local_model

    attempts = []

    def slow_engine(request):
        if request.url.path == "/api/show":
            return httpx.Response(200, json={})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("still loading", request=request)
        return httpx.Response(200, json={"done": True, "response": "OK"})

    with httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(slow_engine)) as client:
        prepare_local_model(client, "other-model")
    assert len(attempts) == 2

    def stuck_engine(request):
        if request.url.path == "/api/show":
            return httpx.Response(200, json={})
        raise httpx.ReadTimeout("still loading", request=request)

    with (
        httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(stuck_engine)) as client,
        pytest.raises(RuntimeError, match="WARMUP_TIMEOUT_SECONDS"),
    ):
        prepare_local_model(client, "other-model")


def test_default_warmup_warns_on_unevaluated_weights_and_can_be_strict(monkeypatch, capsys):
    from app.challenge.bootstrap import prepare_local_model

    def local_engine(request):
        if request.url.path == "/api/show":
            return httpx.Response(200, json={})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:4b", "digest": "0" * 64}]})
        return httpx.Response(200, json={"done": True, "response": "OK"})

    with httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(local_engine)) as client:
        prepare_local_model(client, "qwen3:4b")
    assert "Qwen3 manifest digest" in capsys.readouterr().err

    monkeypatch.setenv("STRICT_MODEL_DIGEST", "1")
    with (
        httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(local_engine)) as client,
        pytest.raises(RuntimeError, match="Qwen3 manifest digest"),
    ):
        prepare_local_model(client, "qwen3:4b")


def test_local_dedicated_brief_uses_the_same_bounded_qualification_schema():
    from app.challenge.models import model_interpreter

    latest = "One dedicated YouTube video in Spanish on 2027-04-15 for speakers. USD 8100, organic only."

    def provider(request):
        body = json.loads(request.content)
        messages = body["messages"]
        assert "dedicated_offer" not in body["format"]["properties"]
        assert body["options"]["num_predict"] == 128
        assert messages[-1] == {"role": "user", "content": latest}
        return httpx.Response(
            200, json={"message": {"content": '{"language":"en","intent":"business"}'}}
        )

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            interpret = model_interpreter(client, "local", "test-model")
            await interpret(
                {
                    "creator_id": "tomas",
                    "transcript": [
                        {"role": "brand", "text": "Earlier outreach for a different product"},
                        {"role": "agent", "text": "Can you send your terms?"},
                        {"role": "brand", "text": latest},
                    ],
                }
            )

    asyncio.run(exercise())


@pytest.mark.parametrize(("running", "budget"), [(["qwen3:4b"], 50), ([], 100), (None, 50)])
def test_a_cold_local_model_gets_room_to_load_and_stays_loaded(running, budget):
    """The first turn after Ollama drops the model pays ~30 s of load time on a laptop CPU.

    That turn gets the cold budget instead of timing out at 50 s and aborting the load, every
    request asks Ollama to keep the model resident, and an unreachable /api/ps keeps the
    normal budget.
    """
    from app.challenge.models import model_interpreter
    from app.challenge.workflow import COLD_LOAD_TIMEOUT_SECONDS

    seen = {}

    def fake_ollama(request):
        if request.url.path == "/api/ps":
            if running is None:
                return httpx.Response(500)
            return httpx.Response(
                200, json={"models": [{"name": name, "model": name} for name in running]}
            )
        body = json.loads(request.content)
        seen["keep_alive"] = body["keep_alive"]
        seen["timeout"] = request.extensions["timeout"]["read"]
        return httpx.Response(
            200, json={"message": {"content": json.dumps({"language": "en", "intent": "business"})}}
        )

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_ollama), timeout=50) as client:
            interpret = model_interpreter(client, "local", "qwen3:4b")
            await interpret(
                {"transcript": [{"role": "brand", "text": "One Reel"}], "creator_id": "lucia"}
            )
            return interpret

    interpret = asyncio.run(exercise())
    assert seen == {"keep_alive": -1, "timeout": budget}
    assert interpret.max_seconds == COLD_LOAD_TIMEOUT_SECONDS


def test_the_cold_budget_fits_inside_the_job_lease_and_compose_keeps_the_model_loaded():
    from pathlib import Path

    from app.challenge.workflow import COLD_LOAD_TIMEOUT_SECONDS

    store = (Path(__file__).parents[1] / "app" / "challenge" / "store.py").read_text()
    assert "lease_until=now() + interval '120 seconds'" in store
    assert COLD_LOAD_TIMEOUT_SECONDS + 10 < 120
    compose = (Path(__file__).parents[2] / "compose.yaml").read_text()
    ollama = compose.split("\n  ollama:\n", 1)[1].split("\n  model-init:\n", 1)[0]
    assert 'OLLAMA_KEEP_ALIVE: "-1"' in ollama


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("busy CPU", request=httpx.Request("POST", "http://ollama/api/chat")),
        httpx.ConnectError("restarting", request=httpx.Request("POST", "http://ollama/api/chat")),
        TimeoutError(),
        httpx.HTTPStatusError(
            "overloaded",
            request=httpx.Request("POST", "http://ollama/api/chat"),
            response=httpx.Response(503),
        ),
        # A reply cut off at max_tokens: code reads the turn, as for a timeout.
        IncompleteReply("max_tokens"),
    ],
)
def test_a_slow_or_unavailable_model_still_gets_the_brand_a_reply(error):
    """On a busy laptop CPU the model can miss its budget. Code reads that turn instead of failing it."""
    from app.challenge.workflow import build_graph

    async def interpret(state):
        raise error

    state = asyncio.run(
        build_graph(interpret).ainvoke(
            {
                "action_id": "slow",
                "creator_id": "lucia",
                "transcript": [
                    {"role": "brand", "text": "Hola, queremos trabajar con Lucía en una campaña."}
                ],
            }
        )
    )
    assert state["interpretation"]["language"] == "es"
    assert state["reply"].startswith("¡Gracias por escribir!")


def test_a_rejected_model_request_still_fails_the_turn():
    from app.challenge.workflow import build_graph

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

    async def interpret(state):
        raise httpx.HTTPStatusError("bad key", request=request, response=httpx.Response(401))

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(
            build_graph(interpret).ainvoke(
                {
                    "action_id": "bad",
                    "creator_id": "lucia",
                    "transcript": [{"role": "brand", "text": "Hi"}],
                }
            )
        )


@pytest.mark.parametrize(
    ("model", "thinking", "effort"),
    [
        ("claude-haiku-5-5", {"type": "disabled"}, None),
        ("claude-sonnet-5-5", {"type": "between_tools"}, None),
        ("claude-opus-5-5", None, "low"),
    ],
)
def test_claude_requests_use_a_reasoning_setting_each_model_accepts(model, thinking, effort):
    from app.challenge.models import model_interpreter

    def fake_claude(request):
        body = json.loads(request.content)
        assert body["model"] == model
        assert body.get("thinking") == thinking
        assert body["output_config"].get("effort") == effort
        assert body["output_config"]["format"]["type"] == "json_schema"
        return httpx.Response(200, json={"content": [{"type": "text", "text": '{"language":"en"}'}]})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_claude)) as client:
            interpret = model_interpreter(client, "claude", model, api_key="synthetic")
            assert await interpret({"transcript": [{"role": "brand", "text": "Hi"}]}) == {
                "language": "en"
            }

    asyncio.run(exercise())


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_a_cut_off_or_refused_claude_reply_is_named_not_read_as_empty(stop_reason):
    from app.challenge.models import claude_messages

    def provider(request):
        half = '{"act": "accept", "package": [{"code": "instagram_re'
        return httpx.Response(
            200, json={"content": [{"type": "text", "text": half}], "stop_reason": stop_reason}
        )

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            await claude_messages(client, "synthetic", "claude-haiku-5-5", messages=[])

    with pytest.raises(IncompleteReply) as raised:
        asyncio.run(exercise())
    assert raised.value.stop_reason == stop_reason


def test_a_structured_read_has_room_for_a_long_brief():
    from app.challenge.models import CLAUDE_READ_TOKENS, structured_caller

    sent = {}

    def provider(request):
        sent.update(json.loads(request.content))
        return httpx.Response(
            200, json={"content": [{"type": "text", "text": "{}"}], "stop_reason": "end_turn"}
        )

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            call = structured_caller(client, "claude", "claude-haiku-5-5", api_key="synthetic")
            return await call("system", "prompt", {"type": "object"}, 320)

    assert asyncio.run(exercise()) == {}
    assert sent["max_tokens"] == CLAUDE_READ_TOKENS >= 1000


def test_the_drafter_has_room_to_rewrite_a_long_quote():
    from app.challenge.drafting import DraftRequest
    from app.challenge.models import model_drafter

    budgets = []

    def provider(request):
        body = json.loads(request.content)
        budgets.append(body["max_tokens"])
        text = '{"reply": "Hi"}' if len(budgets) == 1 else '{"faithful": true, "problem": ""}'
        return httpx.Response(
            200, json={"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
        )

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            draft = model_drafter(client, "claude", "claude-haiku-5-5", api_key="synthetic")
            request = DraftRequest("Hi", "en", "Lucía", {}, "Hello", "Hi")
            return await draft(request)

    assert asyncio.run(exercise()).reply == "Hi"
    assert budgets[0] >= 1000 and budgets[1] >= 400
