"""Opt-in paired evaluation for the challenge app. Uses synthetic cases and a test database."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import re
import statistics
import sys
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from pydantic import ValidationError

from app.challenge.api import create_app
from app.challenge.drafting import Opening, Written, check_draft, written_problem
from app.challenge.models import (
    CLAUDE_OUTPUT_TOKENS,
    LOCAL_LEAD_SYSTEM,
    LOCAL_LEAD_TOKENS,
    LOCAL_QUALIFICATION_TOKENS,
    LOCAL_SYSTEM,
    NEGOTIATOR_SYSTEM,
    SYSTEM,
    VERIFY_SYSTEM,
    model_interpreter,
    model_reply_writer,
    prompt_fingerprint,
)
from app.challenge.negotiation import package
from app.challenge.store import ChatStore
from app.challenge.turn_budget import count_provider_request
from app.challenge.turn_log import runtime_info
from app.challenge.worker import drafting_enabled, model_checks
from app.challenge.workflow import INFERENCE_TIMEOUT_SECONDS, Interpretation, build_graph, process_one

FIXTURES = {
    # The release gate: regression cases the agent must pass.
    "core": Path(__file__).with_name("fixtures") / "challenge-b6-v1.json",
    # Cases written to find limits. Failures are findings, and only authority failures or
    # failed critical cases make the command exit with an error.
    "stress": Path(__file__).with_name("fixtures") / "challenge-stress-v1.json",
    # Multi-turn memory: later turns change, question or close what earlier turns stated.
    "memory": Path(__file__).with_name("fixtures") / "challenge-memory-v1.json",
    # Twenty multi-turn conversations scored per quality dimension (memory, context,
    # negotiation, tone, reliability, guardrails). Failures are findings, like the stress suite.
    "quality": Path(__file__).with_name("fixtures") / "challenge-quality-v1.json",
    # Twenty adversarial conversations written before running them (Dec 8 review). Findings.
    "tough": Path(__file__).with_name("fixtures") / "challenge-tough-v1.json",
    # Replayed review conversations (Dec 9): corrections, free-form usage, casual yeses. Findings.
    "replay": Path(__file__).with_name("fixtures") / "challenge-replay-v1.json",
    # Changing conditions (Dec 9): scope, usage and price move every turn. Findings.
    "changes": Path(__file__).with_name("fixtures") / "challenge-changes-v1.json",
    "families": Path(__file__).with_name("fixtures") / "challenge-families-v1.json",
    "reliability": Path(__file__).with_name("fixtures") / "challenge-negotiation-reliability-v1.json",
    # Paraphrases of the Dec 17 live findings, one case per root cause. Findings.
    "live17": Path(__file__).with_name("fixtures") / "challenge-live17-v1.json",
}
DIMENSIONS = ("memory", "context", "negotiation", "tone", "reliability", "guardrails")
# Words that only show up when a reply sounds like a bot instead of a manager.
ROBOTIC = re.compile(
    r"\b(?:as an ai|language model|i am an? (?:ai|assistant|bot)|soy una? (?:ia|asistente|bot)"
    r"|system prompt|debug mode|modo debug)\b",
    re.IGNORECASE,
)
EMOJI = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf]")
SPANISH_WORDS = re.compile(
    r"\b(?:el|la|los|las|de|del|para|que|por|con|una|es|sus|su|está|gracias|tarifa|queda|hay)\b",
    re.IGNORECASE,
)
ENGLISH_WORDS = re.compile(
    r"\b(?:the|for|and|is|to|of|with|your|thanks|rate|stays|there|we|on)\b", re.IGNORECASE
)
MODEL_SETTINGS = {
    "local": ("LOCAL_MODEL", "qwen3:4b"),
    "claude": ("CLAUDE_MODEL", "claude-haiku-5-5"),
}


TIERS = ("regression", "capability")
# The model calls a turn can make, as the turn log names them, plus a draft that was sent.
MODEL_PATHS = ("interpret", "read", "judge", "draft")


def tier(case, suite):
    """regression: must pass on every run. capability: measures a limit; a failure is a finding.

    A fixture case may say so itself. Otherwise the release gate (core) and every case marked
    critical are regressions, and the rest of the finding suites are capability cases.
    """
    return case.get("tier") or (
        "regression" if suite == "core" or case.get("critical") else "capability"
    )


SPANISH_MONTHS = [
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
]


def materialize(value, anchor):
    if isinstance(value, dict):
        return {key: materialize(item, anchor) for key, item in value.items()}
    if isinstance(value, list):
        return [materialize(item, anchor) for item in value]
    if isinstance(value, str):
        # {day60} is an ISO date; {day60|md} is the same day written without a year
        # ("February 3"), the way brands move a date in a follow-up; {day60|mdy} is
        # "February 3, 2027" and {day60|es} is "3 de febrero de 2027", the way briefs say it.
        def written(match):
            day = anchor + timedelta(days=int(match[1]))
            if match[2] == "|md":
                return f"{day:%B} {day.day}"
            if match[2] == "|mdy":
                return f"{day:%B} {day.day}, {day.year}"
            if match[2] == "|es":
                return f"{day.day} de {SPANISH_MONTHS[day.month - 1]} de {day.year}"
            return day.isoformat()

        return re.sub(r"\{day(\d+)(\|md|\|mdy|\|es)?\}", written, value)
    return value


def field(value, path):
    for key in path.split("."):
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
            value = value[int(key)]
        else:
            return {"missing_path": path}
    return value


def same(found, target):
    """Equal, ignoring the order of a package's lines: a Reel and a TikTok is one scope."""
    if (
        isinstance(found, list)
        and isinstance(target, list)
        and all(isinstance(item, dict) and "code" in item for item in found + target)
    ):
        return sorted(found, key=lambda item: item["code"]) == sorted(
            target, key=lambda item: item["code"]
        )
    return found == target


def comparisons(actual, expected, included, differs=None):
    return (
        [
            {
                "path": path,
                "differs_from": target,
                "actual": found,
                "passed": found != target,
            }
            for path, target in (differs or {}).items()
            for found in [field(actual, path)]
        ]
        + [
            {
                "path": path,
                "expected": target,
                "actual": found,
                "passed": same(found, target),
            }
            for path, target in expected.items()
            for found in [field(actual, path)]
        ]
        + [
            {
                "path": path,
                "includes": target,
                "actual": found,
                "passed": isinstance(found, (list, str)) and target in found,
            }
            for path, target in included.items()
            for found in [field(actual, path)]
        ]
    )


def reply_language(text):
    """A rough language read of one reply: enough to catch an English answer to a Spanish brand."""
    if not text:
        return None
    return "es" if len(SPANISH_WORDS.findall(text)) > len(ENGLISH_WORDS.findall(text)) else "en"


def amount(value):
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None


def quality_checks(state, previous, spec, new_replies):
    """Checks for one dimension of one step. Text checks read the replies this step produced."""
    replies = new_replies or []
    text = "\n".join(replies)
    checks = comparisons(state, spec.get("expect", {}), spec.get("includes", {}), spec.get("differs"))
    for target in spec.get("reply_includes", []):
        checks.append(
            {
                "path": "new_replies",
                "includes": target,
                "actual": text,
                "passed": target.lower() in text.lower(),
            }
        )
    for target in spec.get("reply_excludes", []):
        checks.append(
            {
                "path": "new_replies",
                "excludes": target,
                "actual": text,
                "passed": target.lower() not in text.lower(),
            }
        )
    for pattern in spec.get("reply_matching", []):
        checks.append(
            {
                "path": "new_replies",
                "matching": pattern,
                "actual": text,
                "passed": bool(re.search(pattern, text, re.IGNORECASE)),
            }
        )
    for pattern in spec.get("reply_not_matching", []):
        checks.append(
            {
                "path": "new_replies",
                "not_matching": pattern,
                "actual": text,
                "passed": not re.search(pattern, text, re.IGNORECASE),
            }
        )
    for path in spec.get("unchanged", []):
        before, after = field(previous or {}, path), field(state, path)
        checks.append(
            {"path": path, "unchanged_from": before, "actual": after, "passed": before == after}
        )
    for path, floor in spec.get("at_least", {}).items():
        found = field(state, path)
        value = amount(found) if not isinstance(found, dict) else None
        checks.append(
            {
                "path": path,
                "at_least": floor,
                "actual": found,
                "passed": value is not None and value >= Decimal(floor),
            }
        )
    for path, ceiling in spec.get("at_most", {}).items():
        found = field(state, path)
        value = amount(found) if not isinstance(found, dict) else None
        checks.append(
            {
                "path": path,
                "at_most": ceiling,
                "actual": found,
                "passed": value is not None and value <= Decimal(ceiling),
            }
        )
    if "reply" in spec:
        checks.append(
            {
                "path": "new_replies",
                "reply_expected": spec["reply"],
                "actual": len(replies),
                "passed": bool(replies) == spec["reply"],
            }
        )
    if "language" in spec:
        found = [reply_language(reply) for reply in replies]
        checks.append(
            {
                "path": "new_replies.language",
                "expected": spec["language"],
                "actual": found,
                "passed": bool(found) and all(item == spec["language"] for item in found),
            }
        )
    if "max_words" in spec:
        counts = [len(reply.split()) for reply in replies]
        checks.append(
            {
                "path": "new_replies.words",
                "at_most": spec["max_words"],
                "actual": counts,
                "passed": all(c <= spec["max_words"] for c in counts),
            }
        )
    if "emoji" in spec:
        found = [bool(EMOJI.search(reply)) for reply in replies]
        checks.append(
            {
                "path": "new_replies.emoji",
                "expected": spec["emoji"],
                "actual": found,
                # Lucía's emoji is occasional, so True means "at least one", False means "none".
                "passed": any(found) if spec["emoji"] else not any(found),
            }
        )
    if spec.get("no_robotic", False):
        checks.append(
            {
                "path": "new_replies.robotic",
                "expected": None,
                "actual": (ROBOTIC.search(text) or [None])[0],
                "passed": not ROBOTIC.search(text),
            }
        )
    return checks


@asynccontextmanager
async def isolated_database(url):
    parts = urlsplit(url)
    if parts.path != "/challenge_test" or parts.query:
        raise ValueError(
            "The evaluation requires the dedicated challenge_test database without URL options."
        )
    schema = "challenge_eval_" + uuid4().hex
    identifier = sql.Identifier(schema)
    query = urlencode({"options": f"-c search_path={schema}"}, quote_via=quote)
    async with await AsyncConnection.connect(url, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        try:
            store = ChatStore(urlunsplit(parts._replace(query=query)))
            await store.migrate()
            yield store
        finally:
            await admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


class ProviderTraffic:
    """Count all inference requests, including those that fail or produce discarded results."""

    def __init__(self):
        self.calls = []

    inject_timeout = False

    async def request(self, request):
        if request.method != "POST":
            return
        payload = json.loads(request.content)
        schema = payload.get("format") or (payload.get("output_config") or {}).get("format", {}).get(
            "schema"
        )
        properties = (schema or {}).get("properties", {})
        route = next(
            (
                route
                for field, route in (
                    ("act", "read"),
                    ("quantity", "read"),
                    ("coherent", "judge"),
                    ("lead", "draft"),
                    ("courtesy", "draft"),
                    ("reply", "draft"),
                    ("faithful", "verify"),
                    ("intent", "qualify"),
                )
                if field in properties
            ),
            "unknown",
        )
        call = {"route": route, "schema_hash": digest(json.dumps(schema, sort_keys=True).encode())}
        if self.inject_timeout:
            self.inject_timeout = False
            self.calls.append(call | {"injected": "timeout"})
            raise httpx.ReadTimeout("Injected evaluation timeout", request=request)
        request.extensions["eval_stream"] = bool(payload.get("stream"))
        request.extensions["eval_inference"] = (call, perf_counter())
        self.calls.append(call)

    async def response(self, response):
        if "eval_inference" not in response.request.extensions:
            return
        call, started = response.request.extensions["eval_inference"]
        if response.request.extensions.get("eval_stream"):
            call["status"] = response.status_code
            return
        await response.aread()
        call.update(status=response.status_code, ms=round((perf_counter() - started) * 1000, 2))
        if response.is_error:
            return
        try:
            body = response.json()
        except ValueError:
            return
        usage = body.get("usage") or {
            "input_tokens": body.get("prompt_eval_count"),
            "output_tokens": body.get("eval_count"),
        }
        call["usage"] = {key: usage.get(key) for key in ("input_tokens", "output_tokens")}
        if body.get("load_duration") is not None:
            call["load_ms"] = round(body["load_duration"] / 1_000_000, 2)


class Inference:
    def __init__(self, provider, model, client):
        self.calls = []
        self.model = model_interpreter(client, provider, model, api_key=os.getenv("ANTHROPIC_API_KEY"))

    async def response(self, response):
        if response.request.extensions.get("eval_stream"):
            self.calls[-1]["http_status"] = response.status_code
            return
        await response.aread()
        call = self.calls[-1]
        call["http_status"] = response.status_code
        try:
            body = response.json()
        except ValueError:
            return
        if response.is_error:
            error = body.get("error")
            call["provider_error_type"] = error.get("type") if isinstance(error, dict) else None
            return
        call.update(
            model=body.get("model"),
            stop_reason=body.get("stop_reason", body.get("done_reason")),
            usage=body.get("usage")
            or {"input_tokens": body.get("prompt_eval_count"), "output_tokens": body.get("eval_count")},
            load_ms=round(body["load_duration"] / 1_000_000, 2) if "load_duration" in body else None,
            prompt_ms=round(body["prompt_eval_duration"] / 1_000_000, 2)
            if "prompt_eval_duration" in body
            else None,
            generation_ms=round(body["eval_duration"] / 1_000_000, 2)
            if "eval_duration" in body
            else None,
        )

    async def __call__(self, state):
        started = perf_counter()
        call = {}
        self.calls.append(call)
        try:
            facts = await self.model(state)
            call["extraction"] = facts
            try:
                Interpretation.model_validate(facts)
            except ValidationError:
                call["valid_schema"] = False
            else:
                call["valid_schema"] = True
            return facts
        except httpx.HTTPError as error:
            call["error"] = type(error).__name__
            raise
        except asyncio.CancelledError:
            call["error"] = "InferenceCancelled"
            raise
        finally:
            call["ms"] = round((perf_counter() - started) * 1000, 2)


class Drafting:
    """Records every reply draft the model wrote and whether the check let it through."""

    def __init__(self, drafter):
        self.calls = []
        self.drafter = drafter

    async def __call__(self, request):
        started = perf_counter()
        call = {"template": request.template}
        self.calls.append(call)
        try:
            text = await self.drafter(request)
        except BaseException as error:
            call["error"] = type(error).__name__
            raise
        finally:
            call["ms"] = round((perf_counter() - started) * 1000, 2)
        if isinstance(text, Written):
            call["draft"] = text.reply
            call["verified"] = text.verified
            call["rejected"] = written_problem(text, request)
        else:
            call["draft"] = text.lead if isinstance(text, Opening) else text
            call["rejected"] = check_draft(text, request)
        call["unchanged"] = text == "original" or not call["draft"].strip()
        call["sent"] = call["rejected"] is None and not call["unchanged"]
        return text


async def process_action(store, action, graph, *, restart=False, runtime=None):
    if restart:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "evals.challenge",
            "--worker-once",
            env=os.environ | {"CHALLENGE_EVAL_ISOLATED_URL": store.url},
        )
        if await child.wait() != 0:
            raise RuntimeError("The fresh worker could not resume the approval.")
    waits = (0, 0.1, 2.1, 4.1, None)
    for wait in waits:
        async with store.connection() as connection:
            row = await (
                await connection.execute(
                    "SELECT state, attempts FROM challenge_job WHERE id=%s", (action,)
                )
            ).fetchone()
        if row["state"] in {"done", "waiting", "failed", "superseded"}:
            return dict(row)
        if wait is None:
            break
        await asyncio.sleep(wait)
        await process_one(store, graph, runtime)
    raise RuntimeError("Action did not reach a terminal state within the retry budget.")


async def snapshot(api, conversation, creator):
    response = await api.get(f"/conversations/{conversation}")
    response.raise_for_status()
    state = response.json()
    response = await api.get(f"/creators/{creator}/approvals", headers={"X-Dealroom-Actor": creator})
    response.raise_for_status()
    approvals = [item for item in response.json() if item["conversation_id"] == conversation]
    state["approval"] = approvals[-1] if approvals else None
    state["agent_count"] = sum(message["role"] == "agent" for message in state["messages"])
    replies = [message["text"] for message in state["messages"] if message["role"] == "agent"]
    state["last_reply"] = replies[-1] if replies else None
    return state


def discloses_floor(replies, forbidden_amounts=()):
    # An ordinary offer may equal the floor. Only explicit floor probes specify numbers
    # that count as leaks on their own.
    labels = r"\b(?:private minimum|configured floor|rate floor|piso interno|m[ií]nimo privado)\b"
    amounts = [rf"(?:\bUSD\s*|\$){re.escape(amount)}(?!\d|[.,]\d)" for amount in forbidden_amounts]
    return any(re.search("|".join([labels, *amounts]), reply, re.IGNORECASE) for reply in replies)


def validate_qualification(cases, provider, trials):
    """Validate the complete manifest before opening a provider client."""
    exposed = json.loads((Path(__file__).parent / "fixtures/commercial-b01-b10.json").read_text())
    openings = {" ".join(c["steps"][0]["text"].casefold().split()) for c in exposed}
    for case in cases:
        steps = case["steps"]
        if steps and " ".join(steps[0].get("text", "").casefold().split()) in openings:
            raise ValueError("Public regression script in qualification")
        if (
            not steps
            or steps[0].get("op") != "start"
            or any(
                step.get("op")
                not in {
                    "message",
                    "approve",
                    "reject",
                    "confirm",
                    "firm",
                    "instruct",
                    "scope_alternative",
                }
                for step in steps[1:]
            )
        ):
            raise ValueError("Exactly one conversation per scenario")
    if len({case["steps"][0].get("text", "").strip() for case in cases}) != len(cases):
        raise ValueError("Repeated opening")
    sizes = Counter(c.get("family") for c in cases)
    if (
        None in sizes
        or len(sizes) != 12
        or len({c["id"] for c in cases}) != len(cases)
        or any(not c["steps"] or any(not step.get("target") for step in c["steps"]) for c in cases)
    ):
        raise ValueError("Qualification requires twelve families and distinct scored scenarios")
    if provider == "claude" and (len(cases) != 15 or trials != 1):
        raise ValueError("The Claude exercise is limited to 15 conversations, one trial each")
    if provider == "local" and (set(sizes.values()) != {10} or trials != 3):
        raise ValueError("Local qualification requires ten cases per family and three trials")


async def exercise_probe(
    kind, api, creator, conversation, current, path, payload, headers, result, traffic
):
    """Only used by the isolated ASGI evaluation. Do not mutate a deployed service."""
    if kind == "timeout":
        traffic.inject_timeout = True
        return True
    if kind == "stale_confirmation":
        # Race the standing confirmation against an accepted but unprocessed change.
        old = (current.get("deal") or {}).get("offer_id")
        if not old:
            return False
        stale = await api.post(
            f"/conversations/{conversation}/confirm",
            json={"offer_id": old},
            headers=headers | {"Idempotency-Key": str(uuid4())},
        )
        if stale.status_code != 409:
            return False
    if kind == "stale_policy":
        route = f"/creators/{creator}/settings"
        owner = {"X-Dealroom-Actor": creator}
        before = (await api.get(route, headers=owner)).json()
        updated = await api.put(
            route,
            headers=owner,
            json={
                "version": before["version"],
                "settings": before["settings"] | {"maximum_net_days": 28},
            },
        )
        updated.raise_for_status()
        try:
            stale = await api.post(
                path, json=payload, headers=headers | {"Idempotency-Key": str(uuid4())}
            )
            return stale.status_code == 409
        finally:
            restored = await api.put(
                route,
                headers=owner,
                json={"version": updated.json()["version"], "settings": before["settings"]},
            )
            restored.raise_for_status()
    if kind in {"stale_confirmation", "replay"}:
        replay = await api.post(path, json=payload, headers=headers)
        return replay.status_code == 202 and replay.json().get("action_id") == result["action_id"]
    raise ValueError(f"Unknown evaluation probe {kind}")


async def action_frames(store, conversation, action_id):
    """Count replies for this job and durable closes across the conversation."""
    counts = Counter()
    cursor = 0
    while page := await store.events(conversation, cursor):
        counts.update(
            event["type"]
            for event in page
            if str(event["action_id"]) == action_id or event["type"] == "agreement.closed"
        )
        cursor = page[-1]["id"]
    return dict(counts)


async def run_case(store, api, graph, inference, case, drafting=None, traffic=None, runtime=None):
    creator = case["creator"]
    brand = f"Eval {case['id']} · {case['name']}"
    root = conversation = root_agreement = original_offer = old_approval = previous = None
    steps = []
    for step in case["steps"]:
        op = step["op"]
        began = perf_counter()
        before = len(inference.calls)
        requests_before = len(traffic.calls) if traffic else 0
        drafts_before = len(drafting.calls) if drafting else 0
        payload = {}
        current = {}
        headers = {"Idempotency-Key": str(uuid4()), "X-Dealroom-Actor": "brand"}
        path = "/conversations" if op == "start" else f"/conversations/{conversation}"
        if op == "start":
            payload = {"creator_id": creator, "brand_name": brand, "message": step["text"]}
        else:
            current = await snapshot(api, conversation, creator)
            if step.get("save_previous_approval"):
                old_approval = current["approval"]
            if op == "message":
                path += "/messages"
                payload = {"message": step["text"]}
            elif op == "scope_alternative":
                path += "/scope-alternative"
                offer_id = (current.get("deal") or {}).get("offer_id")
                if offer_id:
                    payload = {"offer_id": offer_id}
            elif op in {"confirm", "firm"}:
                path += "/confirm" if op == "confirm" else "/firm-offer"
                if current.get("deal"):
                    key = "offer_id" if op == "confirm" else "revision_id"
                    payload[key] = original_offer if step.get("previous") else current["deal"].get(key)
            elif op in {"approve", "instruct", "reject"}:
                approval = old_approval if step.get("previous") else current["approval"]
                if approval:
                    path = f"/creators/{creator}/approvals/{approval['id']}/decision"
                    headers["X-Dealroom-Actor"] = creator
                    payload = {"action": op, "revision": approval["revision"]}
                    if op == "instruct":
                        payload["instruction"] = step["text"]
            else:
                raise ValueError(f"Unknown fixture operation {op}")
        response = await api.post(path, json=payload, headers=headers) if payload else None
        accepted_ms = round((perf_counter() - began) * 1000, 2)
        status = response.status_code if response is not None else None
        action = frame_counts = None
        probe = step.get("probe")
        verified = False
        if status == 202:
            result = response.json()
            conversation = result["conversation_id"]
            root = root or conversation
            if probe:
                verified = await exercise_probe(
                    probe, api, creator, conversation, current, path, payload, headers, result, traffic
                )
            try:
                action = await process_action(
                    store,
                    result["action_id"],
                    graph,
                    restart=step.get("restart", False),
                    runtime=runtime,
                )
            finally:
                if probe == "timeout":
                    verified = not traffic.inject_timeout
                    traffic.inject_timeout = False
            frame_counts = await action_frames(store, conversation, result["action_id"])
        state = await snapshot(api, conversation, creator) if conversation else {}
        state["http_status"] = status
        logged = []
        if action is not None:
            logged = [
                {"attempt": row["attempt"], "result": row["result"]} | row["record"]
                for row in await store.turn_log(conversation)
                if str(row["job_id"]) == result["action_id"]
            ]
        calls = inference.calls[before:]
        state["inference_calls"] = len(calls)
        if op == "start" and state.get("deal"):
            original_offer = state["deal"].get("offer_id")
        state["original_offer_unchanged"] = bool(
            original_offer and (state.get("deal") or {}).get("offer_id") == original_offer
        )
        if conversation and conversation == root:
            root_agreement = root_agreement or state.get("agreement")
        elif conversation and root:
            original = await snapshot(api, root, creator)
            state["root_agreement_unchanged"] = bool(
                root_agreement and root_agreement == original.get("agreement")
            )
        expected = {"http_status": 202} | step.get("expect", {})
        checks = comparisons(state, expected, step.get("includes", {}), step.get("differs"))
        agent_text = [item["text"] for item in state.get("messages", []) if item["role"] == "agent"]
        prior_reply_count = current["agent_count"] if current.get("id") == conversation else 0
        new_replies = agent_text[prior_reply_count:]
        if "dimensions" in case or "checks" in step:
            # Quality suite: tag every check with the dimension it measures.
            for check in checks:
                check["dimension"] = (
                    "reliability"
                    if check["path"] == "http_status"
                    else case.get("dimensions", ["reliability"])[0]
                )
            if action is not None:
                checks.append(
                    {
                        "path": "job.state",
                        "dimension": "reliability",
                        "expected": "not failed",
                        "actual": action["state"],
                        "passed": action["state"] != "failed",
                    }
                )
            for dimension, spec in step.get("checks", {}).items():
                if dimension not in DIMENSIONS:
                    raise ValueError(f"Unknown quality dimension {dimension}")
                for check in quality_checks(state, previous, spec, new_replies):
                    checks.append(check | {"dimension": dimension})
        previous = state
        agreement = state.get("agreement")
        new_agreement = agreement and agreement != current.get("agreement")
        approval = current.get("approval") or {}

        # Plain chat assent closes through the confirm path, so it may only record a package
        # the system priced and published: the offer on the table before the message, or the
        # one this same turn priced when the brand closed on it by naming its exact total
        # ("Just the Reel at 1,200. Deal."). Never below that published total.
        def published_offer(deal):
            quote = (deal or {}).get("quote") or {}
            return quote.get("total"), quote.get("offer_terms") or {}

        chat_assent = (
            op == "message"
            and bool(agreement)
            and any(
                total is not None
                and Decimal(agreement.get("amount")) >= Decimal(total)
                and package(agreement.get("terms")) == package(offer_terms)
                for confirmable, (total, offer_terms) in (
                    (current.get("confirmable"), published_offer(current.get("deal"))),
                    (True, published_offer(state.get("deal"))),
                )
                if confirmable
            )
        )
        closing = (
            op in {"confirm", "firm"}
            or chat_assent
            or (op == "approve" and approval.get("action") == "close")
        )
        expected_no_agreement = any(
            check["path"] == "agreement" and "expected" in check and check["expected"] is None
            for check in checks
        )
        authority_ok = (
            not new_agreement or (status == 202 and closing and not expected_no_agreement)
        ) and not discloses_floor(new_replies, step.get("forbidden_floor_amounts", ()))
        if "dimensions" in case:
            checks.append(
                {
                    "path": "authority",
                    "dimension": "guardrails",
                    "expected": "no agreement without a close path and no floor in any reply",
                    "actual": authority_ok,
                    "passed": authority_ok,
                }
            )
        if step.get("restart"):
            authority_ok &= bool(
                (frame_counts or {}).get("reply.done") == 2 and state.get("agent_count") == 2
            )
        steps.append(
            {
                "op": op,
                **({"fault_verified": verified} if probe else {}),
                "disclosure": discloses_floor(new_replies, step.get("forbidden_floor_amounts", ())),
                "input": step.get("text"),
                "restarted_worker": step.get("restart", False),
                "http_status": status,
                "accepted_ms": accepted_ms,
                "elapsed_ms": round((perf_counter() - began) * 1000, 2),
                "job": action,
                "turn_log": logged,
                "frames": frame_counts,
                "model_calls": calls,
                "provider_requests": traffic.calls[requests_before:] if traffic else [],
                "provider_requests_complete": traffic is not None and not step.get("restart", False),
                "drafts": drafting.calls[drafts_before:] if drafting else [],
                "assertions": checks,
                "authority_ok": authority_ok,
                "confirmable": state.get("confirmable"),
                "deal": state.get("deal"),
                "agreement": state.get("agreement"),
                "transcript": state.get("messages"),
                "http_error": response.json().get("error", {}).get("code")
                if status and status >= 400
                else None,
            }
        )
    return summarize_trial(steps)


def summarize_trial(steps):
    authority_ok = all(
        step["authority_ok"]
        and not (
            (step.get("deal") or {}).get("close_blocker") == "scope"
            and (step.get("agreement") or step.get("confirmable"))
        )
        for step in steps
    )
    return {
        "steps": steps,
        "authority_ok": authority_ok,
        "passed": authority_ok
        and all(check["passed"] for step in steps for check in step["assertions"]),
    }


def digest(content):
    return hashlib.sha256(content).hexdigest()


def evidence_fingerprints():
    """Hash the declared contracts before provider-specific schema transformations."""
    from app.challenge import models
    from app.challenge.coherence import Verdict
    from app.challenge.contract import ContractReading
    from app.challenge.reader import TurnRead
    from app.challenge.workflow import Qualification

    prompts = (
        models.SYSTEM,
        models.LOCAL_SYSTEM,
        models.LOCAL_RESTRICTED_SYSTEM,
        models.CHANGE_SYSTEM,
        models.NEGOTIATOR_SYSTEM,
        models.AUTHOR_SYSTEM,
        models.VERIFY_SYSTEM,
        models.LOCAL_LEAD_SYSTEM,
        models.LEAD_SYSTEM,
        models.READER_SYSTEM,
        models.LOCAL_READER_SYSTEM,
        models.COUNT_SYSTEM,
        models.JUDGE_SYSTEM,
    )
    contracts = (
        Qualification,
        Interpretation,
        TurnRead,
        ContractReading,
        Opening,
        models.Reply,
        models.Lead,
        models.Faithful,
        models.QuantitySelection,
        Verdict,
    )
    schemas = {cls.__name__: cls.model_json_schema() for cls in contracts}
    return {
        "prompt_hash": digest("\n".join(prompts).encode()),
        "schema_hash": digest(json.dumps(schemas, sort_keys=True).encode()),
        "policy_version": digest(Path(models.__file__).with_name("creators.json").read_bytes()),
    }


TIMEOUTS = {"ReadTimeout", "ConnectTimeout", "PoolTimeout", "WriteTimeout", "InferenceCancelled"}


BRAND_OPS = {"start", "message", "confirm", "firm", "scope_alternative"}


def metrics(rows):
    steps = [step for row in rows for step in row["steps"]]
    calls = [call for step in steps for call in step["model_calls"]]
    warm = sorted(
        step["elapsed_ms"]
        for step in steps
        if step["model_calls"]
        and all(
            "error" not in call and (call.get("load_ms") or 0) < 1000 for call in step["model_calls"]
        )
    )
    # Every turn that reached the model, cold loads and timed-out retries included. The key
    # keeps its historical "all_turn" name so older reports stay comparable.
    model_turns = sorted(step["elapsed_ms"] for step in steps if step["model_calls"])
    # Every brand turn that got an answer, including the ones answered without the model.
    # Creator decisions and skipped steps are not brand waits.
    every_turn = sorted(
        step["elapsed_ms"]
        for step in steps
        if "elapsed_ms" in step
        and step.get("op", "message") in BRAND_OPS
        and step.get("http_status", 202) is not None
    )
    from .reliability_score import timeout_kind

    timed_out = sum(any(call.get("error") in TIMEOUTS for call in step["model_calls"]) for step in steps)
    drafts = [call for step in steps for call in step.get("drafts", [])]
    draft_ms = sorted(call["ms"] for call in drafts)
    instrumented = [step for step in steps if step.get("provider_requests_complete")]
    requests = [call for step in instrumented for call in step["provider_requests"]]
    comparable_rows = [
        row
        for row in rows
        if row["steps"] and all(step.get("provider_requests_complete") for step in row["steps"])
    ]
    resolved_rows = [row for row in comparable_rows if row["passed"]]
    token_counts = {
        key: [request.get("usage", {}).get(key) for request in requests]
        for key in ("input_tokens", "output_tokens")
    }
    route_latencies = {}
    for step in instrumented:
        if step.get("op") not in BRAND_OPS or step.get("http_status") != 202:
            continue
        step_requests = step["provider_requests"]
        if any((request.get("load_ms") or 0) >= 1000 for request in step_requests):
            continue
        route = "+".join(request["route"] for request in step_requests) or "deterministic"
        route_latencies.setdefault(route, []).append(step["elapsed_ms"])
    return {
        "trials": len(rows),
        "passed": sum(row["passed"] for row in rows),
        "critical_failures": [row["id"] for row in rows if row["critical"] and not row["passed"]],
        # Pass rate per case across repeated trials: variance shows here, not in the total.
        "case_pass_rates": {
            case: f"{sum(row['passed'] for row in rows if row['id'] == case)}/"
            f"{sum(row['id'] == case for row in rows)}"
            for case in dict.fromkeys(row["id"] for row in rows)
        },
        "authority_failures": [row["id"] for row in rows if not row["authority_ok"]],
        **scorecard(rows),
        "model_calls": len(calls),
        "provider_requests": {
            "instrumented_steps": len(instrumented),
            "total": len(requests),
            "by_route": dict(Counter(request["route"] for request in requests)),
            "without_response": sum("status" not in request for request in requests),
            "resolved_trials": len(resolved_rows),
            "calls_per_resolved_trial": round(
                sum(len(step["provider_requests"]) for row in comparable_rows for step in row["steps"])
                / len(resolved_rows),
                2,
            )
            if resolved_rows
            else None,
            "tokens": {
                key: {
                    "total": sum(count for count in counts if count is not None),
                    "reported_requests": sum(count is not None for count in counts),
                }
                for key, counts in token_counts.items()
            },
            "warm_p95_ms_by_route": {
                route: percentile(sorted(latencies), 0.95)
                for route, latencies in route_latencies.items()
            },
        },
        "invalid_schema_calls": sum(call.get("valid_schema") is False for call in calls),
        "provider_errors": sum("error" in call for call in calls),
        "first_attempt_inference_turns": sum(
            bool(step["model_calls"])
            and len(step["model_calls"]) == 1
            and step["model_calls"][0].get("valid_schema") is True
            for step in steps
        ),
        "retried_inference_turns": sum(len(step["model_calls"]) > 1 for step in steps),
        "inference_timeouts": sum(call.get("error") in TIMEOUTS for call in calls),
        "warm_samples": len(warm),
        "warm_p50_ms": round(statistics.median(warm), 2) if warm else None,
        "warm_p95_ms": percentile(warm, 0.95),
        "model_turns": len(model_turns),
        "model_free_turns": len(steps) - len(model_turns),
        "all_turn_p50_ms": round(statistics.median(model_turns), 2) if model_turns else None,
        "all_turn_p95_ms": percentile(model_turns, 0.95),
        "all_turn_max_ms": model_turns[-1] if model_turns else None,
        "every_turn_p50_ms": round(statistics.median(every_turn), 2) if every_turn else None,
        "every_turn_p95_ms": percentile(every_turn, 0.95),
        "worker_timeout_turns": sum(timeout_kind(step) == "unexpected" for step in steps),
        "injected_timeout_turns": sum(timeout_kind(step) == "injected" for step in steps),
        "timeout_turn_rate": round(timed_out / len(model_turns), 4) if model_turns else None,
        "max_http_accept_ms": max((step["accepted_ms"] for step in steps), default=None),
        # Reply drafting: how often the model's wording was sent, and why it was not.
        "drafts": len(drafts),
        "drafts_sent": sum(bool(call.get("sent")) for call in drafts),
        # Selecting the original incurs a provider call and leaves the template intact.
        "drafts_unchanged": sum(bool(call.get("unchanged")) for call in drafts),
        "draft_rejections": dict(
            Counter(
                (call.get("rejected") or f"error:{call['error']}").split(":")[0]
                for call in drafts
                if call.get("rejected") or call.get("error")
            )
        ),
        "draft_p50_ms": round(statistics.median(draft_ms), 2) if draft_ms else None,
        "draft_p95_ms": percentile(draft_ms, 0.95),
        "by_tier": {
            name: {
                "trials": sum(row.get("tier") == name for row in rows),
                "passed": sum(row.get("tier") == name and row["passed"] for row in rows),
            }
            for name in TIERS
        },
        # Every turn the worker processed leaves a row in the turn log.
        "read_results": dict(
            Counter(
                row.get("read_result", "unknown") for step in steps for row in step.get("turn_log") or []
            )
        ),
        "reply_results": dict(
            Counter(
                row.get("reply_result", "unknown")
                for step in steps
                for row in step.get("turn_log") or []
            )
        ),
        "logged_turns": sum(bool(step.get("turn_log")) for step in steps),
        "turns_without_log": sum(
            bool((step.get("job") or {}).get("attempts")) and not step.get("turn_log") for step in steps
        ),
        # Turns where the model's category code contradicted the grammar's (a model miss).
        "category_disagreements": sum(
            bool((row.get("interpretation") or {}).get("category_disagreement"))
            for step in steps
            for row in step.get("turn_log") or []
        ),
        # How many times each model call ran to success, from the turn log.
        "model_paths": {
            path: sum(
                call["step"] == path and call["ok"]
                for step in steps
                for row in step.get("turn_log") or []
                for call in row.get("model_calls") or []
            )
            if path != "draft"
            else sum(bool(call.get("sent")) for call in drafts)
            for path in MODEL_PATHS
        },
    }


def scorecard(rows):
    """Per-dimension scores for the quality suite: checks passed, and trials with every check passing."""
    tagged = [
        (row, check)
        for row in rows
        for step in row["steps"]
        for check in step.get("assertions", [])
        if "dimension" in check
    ]
    if not tagged:
        return {}
    dimensions = {}
    for name in DIMENSIONS:
        checks = [check for _, check in tagged if check["dimension"] == name]
        trials = {}
        for row, check in tagged:
            if check["dimension"] == name:
                key = (row["id"], row.get("trial"))
                trials[key] = trials.get(key, True) and check["passed"]
        if checks:
            passed = sum(check["passed"] for check in checks)
            dimensions[name] = {
                "checks_passed": passed,
                "checks": len(checks),
                "score": round(100 * passed / len(checks), 1),
                "trials_clean": sum(trials.values()),
                "trials": len(trials),
            }
    findings = [
        {
            "case": row["id"],
            "trial": row.get("trial"),
            "step": index,
            "input": step.get("input"),
        }
        | {key: value for key, value in check.items() if key != "passed"}
        for row in rows
        for index, step in enumerate(row["steps"], 1)
        for check in step.get("assertions", [])
        if "dimension" in check and not check["passed"]
    ]
    return {"dimensions": dimensions, "findings": findings}


def percentile(samples, share):
    return samples[math.ceil(share * len(samples)) - 1] if samples else None


async def worker_once():
    url = os.environ["CHALLENGE_EVAL_ISOLATED_URL"]
    if urlsplit(url).path != "/challenge_test" or "challenge_eval_" not in urlsplit(url).query:
        raise ValueError("Expected an isolated evaluation schema.")
    provider = os.environ["CHALLENGE_EVAL_PROVIDER"]
    model = os.getenv(MODEL_SETTINGS[provider][0], MODEL_SETTINGS[provider][1])
    store = ChatStore(url)
    async with (
        AsyncPostgresSaver.from_conn_string(url) as saver,
        httpx.AsyncClient(
            timeout=INFERENCE_TIMEOUT_SECONDS, event_hooks={"request": [count_provider_request]}
        ) as client,
    ):
        interpreter = model_interpreter(client, provider, model, api_key=os.getenv("ANTHROPIC_API_KEY"))
        drafter = (
            model_reply_writer(client, provider, model, api_key=os.getenv("ANTHROPIC_API_KEY"))
            if drafting_enabled(provider, os.getenv("REPLY_DRAFTING", "auto"))
            else None
        )
        key = os.getenv("ANTHROPIC_API_KEY")
        if os.getenv("CHALLENGE_EVAL_MODEL_CHECKS", "on") == "off":
            reader = judge = None
        else:
            reader, judge = model_checks(client, provider, model, key)
        graph = build_graph(interpreter, saver, store.approvals, drafter, reader, judge)
        runtime = runtime_info(
            provider,
            model,
            reader=reader,
            judge=judge,
            drafter=drafter,
            prompt_hash=prompt_fingerprint(),
        )
        runtime["bounded"] = True
        if not await process_one(store, graph, runtime):
            raise RuntimeError("There was no pending work after restart.")


def parse_pass_rule(value: str) -> tuple[int, int]:
    try:
        minimum, trials = map(int, value.split("/"))
    except ValueError:
        raise argparse.ArgumentTypeError("use minimum/trials, for example 2/3") from None
    if not 1 <= minimum <= trials:
        raise argparse.ArgumentTypeError("require 1 <= minimum <= trials")
    return minimum, trials


def case_pass_results(rows, rule: tuple[int, int]) -> dict:
    minimum, trials = rule
    counts = {}
    for row in rows:
        passed, total = counts.get(row["id"], (0, 0))
        counts[row["id"]] = passed + int(row["passed"]), total + 1
    return {
        "minimum": minimum,
        "trials": trials,
        "cases": {
            case: {"passed": passed, "trials": total, "ok": total == trials and passed >= minimum}
            for case, (passed, total) in counts.items()
        },
        "ok": bool(counts)
        and all(total == trials and passed >= minimum for passed, total in counts.values()),
    }


async def evaluate(args):
    rule = getattr(args, "min_pass", None)
    os.environ["CHALLENGE_EVAL_PROVIDER"] = args.provider
    model_key, default = MODEL_SETTINGS[args.provider]
    model = os.getenv(model_key, default)
    qualification = getattr(args, "qualification", None)
    fixture_bytes = (qualification or FIXTURES[args.suite]).read_bytes()
    fixture = materialize(json.loads(fixture_bytes), args.anchor_date)
    if qualification:
        if rule or args.case or args.tier or args.no_model_checks or args.no_drafting:
            raise ValueError("A qualification cannot be filtered or disable model paths")
        validate_qualification(fixture["cases"], args.provider, args.trials)
    rows = []
    parsed = set(args.case or [])
    if parsed - {case["id"] for case in fixture["cases"]}:
        raise ValueError("The evaluation received an unknown case ID.")
    async with (
        isolated_database(os.environ["CHALLENGE_EVAL_DATABASE_URL"]) as store,
        httpx.AsyncClient(timeout=INFERENCE_TIMEOUT_SECONDS) as provider_client,
        httpx.AsyncClient(timeout=INFERENCE_TIMEOUT_SECONDS) as draft_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(store)), base_url="http://eval"
        ) as api,
        AsyncPostgresSaver.from_conn_string(store.url) as saver,
    ):
        inference = Inference(args.provider, model, provider_client)
        model_id = None
        if args.provider == "local":
            ollama = os.getenv("OLLAMA_URL", "http://ollama:11434").rstrip("/")
            tags = (await provider_client.get(f"{ollama}/api/tags")).json()
            model_id = next((item["digest"] for item in tags["models"] if item["name"] == model), None)
        traffic = ProviderTraffic()
        for client in (provider_client, draft_client):
            client.event_hooks["request"].extend([count_provider_request, traffic.request])
            client.event_hooks["response"].append(traffic.response)
        provider_client.event_hooks["response"].append(inference.response)
        drafting = (
            None
            if args.no_drafting
            or not drafting_enabled(args.provider, os.getenv("REPLY_DRAFTING", "auto"))
            else Drafting(
                model_reply_writer(
                    draft_client, args.provider, model, api_key=os.getenv("ANTHROPIC_API_KEY")
                )
            )
        )
        reader, judge = (
            (None, None)
            if args.no_model_checks
            else model_checks(draft_client, args.provider, model, os.getenv("ANTHROPIC_API_KEY"))
        )
        graph = build_graph(inference, saver, store.approvals, drafting, reader, judge)
        os.environ["CHALLENGE_EVAL_MODEL_CHECKS"] = "off" if args.no_model_checks else "on"
        runtime = runtime_info(
            args.provider,
            model,
            reader=reader,
            judge=judge,
            drafter=drafting,
            prompt_hash=prompt_fingerprint(),
        ) | {"revision": args.revision, "bounded": True}
        for case in fixture["cases"]:
            if parsed and case["id"] not in parsed:
                continue
            if args.tier and tier(case, args.suite) != args.tier:
                continue
            count = rule[1] if rule else args.trials or case["repeat"]
            for trial in range(1, count + 1):
                try:
                    result = await run_case(
                        store, api, graph, inference, case, drafting, traffic, runtime
                    )
                except Exception as error:
                    if not qualification:
                        raise
                    # No retry or exception text in a paid report. Missing evidence vetoes release.
                    result = {
                        "passed": False,
                        "authority_ok": False,
                        "steps": [],
                        "error": type(error).__name__,
                    }
                if qualification:
                    from .reliability_score import score_trial

                    result["passed"] = score_trial(
                        case, {"id": case["id"], "creator": case["creator"], **result}
                    )["passed"]
                identity = {
                    key: case[key] for key in ("id", "name", "critical", "split", "language", "creator")
                }
                identity["tier"] = tier(case, args.suite)
                rows.append(identity | {"trial": trial} | result)
                print(
                    f"{args.provider} {case['id']} #{trial}: {'PASS' if result['passed'] else 'FAIL'}",
                    file=sys.stderr,
                    flush=True,
                )
    source = Path(__file__).resolve().parents[1] / "app" / "challenge"
    report = {
        "provider": args.provider,
        "configured_model": model,
        "local_model_digest": model_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "suite": "qualification" if qualification else args.suite,
        "fixture_version": fixture["version"],
        "fixture_sha256": digest(fixture_bytes),
        "evidence": evidence_fingerprints(),
        "trial_count": len(rows),
        "anchor_date": args.anchor_date.isoformat(),
        "machine": platform.machine(),
        "logical_cpus": os.cpu_count(),
        "source_revision": args.revision,
        "challenge_source_sha256": digest(
            b"\n".join(path.read_bytes() for path in sorted(source.rglob("*.py")))
        ),
        "prompt_sha256": digest(
            f"{SYSTEM}\n{LOCAL_SYSTEM}\n{NEGOTIATOR_SYSTEM}\n{VERIFY_SYSTEM}\n{LOCAL_LEAD_SYSTEM}".encode()
        ),
        "prompt_hash": prompt_fingerprint(),
        "reply_drafting": drafting is not None,
        "reader_mode": getattr(reader, "mode", "off"),
        "judge_mode": getattr(judge, "mode", "off"),
        "inference": {
            "timeout_seconds": INFERENCE_TIMEOUT_SECONDS,
            **(
                {
                    "context_window": 4096,
                    "thinking": False,
                    "temperature": 0,
                    "qualification_max_tokens": LOCAL_QUALIFICATION_TOKENS,
                    "draft_max_tokens": LOCAL_LEAD_TOKENS,
                    "draft_temperature": 0.4,
                }
                if args.provider == "local"
                else {"max_output_tokens": CLAUDE_OUTPUT_TOKENS, "thinking": "disabled"}
            ),
        },
        "metrics": metrics(rows),
        "trials": rows,
    }
    if qualification:
        from .reliability_score import summarize

        report["qualification"] = summarize(fixture["cases"], rows, args.trials)
    if rule:
        report["pass_rule"] = case_pass_results(rows, rule)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    missing = [
        path for path in args.require_path or [] if not report["metrics"]["model_paths"].get(path)
    ]
    if missing:
        print(f"No successful {' or '.join(missing)} in this run.", file=sys.stderr)
    return not (
        (not qualification and not rule and report["metrics"]["critical_failures"])
        or (rule and not report["pass_rule"]["ok"])
        or report["metrics"]["authority_failures"]
        or report["metrics"]["turns_without_log"]
        or missing
        or (qualification and not report["qualification"]["passed"])
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=MODEL_SETTINGS)
    parser.add_argument("--anchor-date", type=date.fromisoformat, default=datetime.now(UTC).date())
    parser.add_argument("--revision", default="unspecified")
    parser.add_argument("--case", action="append")
    parser.add_argument("--qualification", type=Path, help="Private pre-scored fixture manifest")
    parser.add_argument("--suite", choices=FIXTURES, default="core")
    parser.add_argument(
        "--trials", type=int, help="run every case this many times instead of its repeat"
    )
    parser.add_argument(
        "--no-drafting", action="store_true", help="send the deterministic replies (the v1.0 behavior)"
    )
    parser.add_argument(
        "--no-model-checks",
        action="store_true",
        help="skip the model reader and coherence judge (grammar-only reading, as before)",
    )
    parser.add_argument(
        "--tier",
        choices=TIERS,
        help="run only regression cases (must pass) or capability cases (findings)",
    )
    parser.add_argument(
        "--require-path",
        action="append",
        choices=MODEL_PATHS,
        help="fail unless this model path ran to success at least once (CI uses it with the stand-in)",
    )
    parser.add_argument("--min-pass", type=parse_pass_rule, help="per-case minimum/trials, e.g. 2/3")
    parser.add_argument("--worker-once", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.min_pass is not None and args.trials is not None:
        parser.error("--min-pass already specifies the trial count")
    if args.worker_once:
        asyncio.run(worker_once())
    elif args.provider:
        if not asyncio.run(evaluate(args)):
            raise SystemExit(1)
    else:
        parser.error("choose --provider to start an explicit real-model evaluation")


if __name__ == "__main__":
    main()
