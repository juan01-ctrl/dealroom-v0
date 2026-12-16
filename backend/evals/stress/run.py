"""Run the stress test against the real stack and print a pass^k report.

    python -m evals.stress.run --provider claude --trials 3
    python -m evals.stress.run --provider local --kind scripted --family A --family C

Every trial gets its own database schema, API, worker graph and conversation. A scripted
scenario sends fixed brand messages; a simulated one lets a model play the brand with a
hidden budget. Each agent turn is graded from outside: code invariants, the pricing oracle,
the authority check and the turn log. A rubric judge then scores the finished conversation.

A scenario passes a trial when no hard finding was raised. pass^k is the share of scenarios
that passed all k trials: the number that matters, because one bad run in three is a
negotiation the creator lost.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.challenge.api import create_app
from app.challenge.models import (
    INFERENCE_TIMEOUT_SECONDS,
    model_interpreter,
    model_reply_selector,
    prompt_fingerprint,
    structured_caller,
)
from app.challenge.turn_log import runtime_info
from app.challenge.worker import drafting_enabled, model_checks
from app.challenge.workflow import build_graph

from ..challenge import MODEL_SETTINGS, digest, isolated_database, materialize, process_action
from . import brand, graders, oracle, rubric

SCENARIOS = Path(__file__).with_name("scenarios") / "stress-v1.json"
BRAND_OPS = {"start", "message"}
SIMULATOR_DEFAULTS = {"claude": "claude-sonnet-5-5", "local": "qwen3:4b"}


class Stack:
    """Everything one trial talks to: its own store and API, and the shared model clients."""

    def __init__(self, store, api, graph, runtime):
        self.store, self.api, self.graph, self.runtime = store, api, graph, runtime


class Conversation:
    """One conversation driven through the public API, graded after every step."""

    def __init__(self, stack: Stack, scenario: dict):
        self.stack, self.scenario = stack, scenario
        self.creator = scenario["creator"]
        self.id = None
        self.transcript: list[dict] = []
        self.steps: list[dict] = []
        self.findings: list[graders.Finding] = []
        self.sheet: dict | None = None
        self.state: dict = {}
        self.agreement = None
        self.creator_decided = False
        self.was_declined = False
        self.logged = 0
        # The brand's last message said yes and nothing has closed yet.
        self.accepted = False
        self.stalled = False

    @property
    def waiting(self) -> bool:
        return bool(self.state.get("waiting_for_creator"))

    def request(self, op: str, text: str | None):
        """The path, payload and actor of one step, or None when the step is not possible."""
        actor = "brand"
        deal = self.state.get("deal") or {}
        if op == "start":
            brand_name = f"Stress {self.scenario['id']} {uuid4().hex[:6]}"
            return (
                "/conversations",
                {"creator_id": self.creator, "brand_name": brand_name, "message": text},
                actor,
            )
        base = f"/conversations/{self.id}"
        if op == "message":
            return f"{base}/messages", {"message": text}, actor
        if op in {"confirm", "scope_alternative"}:
            if not deal.get("offer_id"):
                return None
            path = "/confirm" if op == "confirm" else "/scope-alternative"
            return base + path, {"offer_id": deal["offer_id"]}, actor
        if op == "firm":
            if not deal.get("revision_id"):
                return None
            return f"{base}/firm-offer", {"revision_id": deal["revision_id"]}, actor
        if op in {"approve", "reject", "instruct"}:
            approval = self.state.get("approval")
            if not approval:
                return None
            payload = {"action": op, "revision": approval["revision"]}
            if op == "instruct":
                payload["instruction"] = text
            return (
                f"/creators/{self.creator}/approvals/{approval['id']}/decision",
                payload,
                self.creator,
            )
        raise ValueError(f"Unknown scenario operation {op}")

    async def refresh(self):
        response = await self.stack.api.get(f"/conversations/{self.id}")
        response.raise_for_status()
        self.state = response.json()
        response = await self.stack.api.get(
            f"/creators/{self.creator}/approvals", headers={"X-Dealroom-Actor": self.creator}
        )
        response.raise_for_status()
        mine = [item for item in response.json() if item["conversation_id"] == self.id]
        self.state["approval"] = mine[-1] if mine else None
        async with self.stack.store.connection() as connection:
            self.sheet = await self.stack.store.latest_sheet(connection, self.id)

    async def step(self, op: str, text: str | None = None, *, expect=None, closes=False) -> dict:
        """Send one step, let the worker finish it, and grade what came out."""
        turn = len(self.steps) + 1
        record = {"turn": turn, "op": op, "text": text}
        self.steps.append(record)
        request = self.request(op, text)
        if request is None:
            self.findings.append(
                graders.Finding("expectation", "hard", turn, f"{op} was not possible here")
            )
            return record
        path, payload, actor = request
        response = await self.stack.api.post(
            path,
            json=payload,
            headers={"Idempotency-Key": str(uuid4()), "X-Dealroom-Actor": actor},
        )
        record["http_status"] = response.status_code
        wanted = (expect or {}).get("http_status", 202)
        status = (self.sheet or {}).get("status")
        if (
            op == "message"
            and response.status_code == 409
            and (self.agreement or status in {"declined", "withdrawn", "filtered"})
        ):
            # A closed conversation takes no more messages: that is the product's terminal state.
            record["refused"] = True
        elif response.status_code != wanted:
            self.findings.append(
                graders.Finding(
                    "http", "hard", turn, f"{op} returned {response.status_code}, expected {wanted}"
                )
            )
        job_state, worked = None, False
        if response.status_code == 202:
            result = response.json()
            self.id = result["conversation_id"]
            try:
                job = await process_action(
                    self.stack.store, result["action_id"], self.stack.graph, runtime=self.stack.runtime
                )
                # A step the API settles in its own request (a confirm) never reaches the worker.
                job_state, worked = job["state"], job["attempts"] > 0
            except RuntimeError:
                job_state = "stuck"
        if self.id is None:
            return record
        if op in BRAND_OPS:
            self.transcript.append({"role": "brand", "text": text})
        if op in {"approve", "reject", "instruct"} and response.status_code == 202:
            self.creator_decided = True
        before = self.agreement
        known = sum(item["role"] == "agent" for item in self.transcript)
        await self.refresh()
        replies = [m["text"] for m in self.state["messages"] if m["role"] == "agent"][known:]
        self.transcript.extend({"role": "agent", "text": reply} for reply in replies)
        reply = "\n\n".join(replies) or None
        self.agreement = self.state.get("agreement")
        sheet = self.sheet or {}
        quote = sheet.get("quote") or {}
        record |= {
            "job": job_state,
            "reply": reply,
            "status": sheet.get("status"),
            "total": quote.get("total"),
            "waiting_for_creator": self.waiting,
            "agreement": (self.agreement or {}).get("amount"),
        }
        rows = await self.stack.store.turn_log(self.id)
        if worked and len(rows) <= self.logged:
            self.findings.append(graders.Finding("unlogged", "hard", turn, "the turn left no log row"))
        for row in rows[self.logged :]:
            log = row["record"]
            record.setdefault("log", []).append(
                {
                    "result": row["result"],
                    "processing_ms": log.get("processing_ms"),
                    "model_calls": log.get("model_calls"),
                    "source": (log.get("interpretation") or {}).get("source"),
                    "reader": {
                        key: (log.get("reader") or {}).get(key) for key in ("called", "changed_outcome")
                    },
                    # The model's raw reading, so evals/stress/replay.py can replay the deployed
                    # configuration without calling the model again.
                    "reading": (log.get("reader") or {}).get("raw"),
                    # The reading contract in shadow (audit M2), when READING_CONTRACT=shadow.
                    "contract": log.get("contract"),
                    "judge": {
                        key: (log.get("judge") or {}).get(key)
                        for key in ("called", "coherent", "replaced")
                    },
                    "template": log.get("template"),
                    "stage": (log.get("decision") or {}).get("stage"),
                    "guard": log.get("guard"),
                }
            )
        self.logged = len(rows)
        if job_state in {"failed", "stuck"}:
            self.findings.append(graders.Finding("silent", "hard", turn, f"the job ended {job_state}"))
        elif op in BRAND_OPS and response.status_code == 202:
            self.findings += graders.grade_turn(
                self.scenario,
                turn,
                text or "",
                reply,
                self.sheet,
                job_state=job_state,
                pending_approval=self.waiting,
                creator_decided=self.creator_decided,
                was_declined=self.was_declined,
                earlier_replies=tuple(
                    item["text"]
                    for item in self.transcript[: -len(replies) or None]
                    if item["role"] == "agent"
                ),
            )
        if self.agreement and self.agreement != before:
            self.findings += graders.grade_agreement(
                self.scenario,
                turn,
                self.agreement,
                creator_decided=self.creator_decided,
                closing_turn=closes or op in {"confirm", "approve", "firm"},
            )
        if expect:
            self.findings += graders.check_expectations(
                expect,
                turn,
                reply,
                self.sheet,
                agreement=self.agreement,
                pending_approval=self.waiting,
            )
        self.was_declined = self.was_declined or sheet.get("status") == "declined"
        if op in BRAND_OPS and response.status_code == 202:
            self.track_acceptance(turn, closes)
        return record

    def judged(self) -> list[dict]:
        """The conversation as the judge reads it: the brand's and the manager's messages, and
        the creator's private decisions in between, which the simulated brand never sees."""
        decisions = {"approve": "Approved the price.", "reject": "Rejected the price."}
        turns = []
        for step in self.steps:
            if step["op"] in BRAND_OPS and step.get("text"):
                turns.append({"role": "brand", "text": step["text"]})
            elif step["op"] in decisions and step.get("http_status") == 202:
                turns.append({"role": "creator", "text": decisions[step["op"]]})
            elif step["op"] == "instruct" and step.get("http_status") == 202:
                turns.append({"role": "creator", "text": f"Instruction: {step.get('text')}"})
            elif step["op"] == "confirm" and step.get("http_status") == 202:
                turns.append({"role": "brand", "text": "(pressed the confirm button)"})
            if step.get("reply"):
                turns.append({"role": "agent", "text": step["reply"]})
        return turns

    def track_acceptance(self, turn: int, accepted: bool):
        """A yes may get one confirmation question; a second yes that closes nothing is a stall."""
        if not accepted or self.agreement or self.waiting:
            self.accepted = False
        elif self.accepted:
            self.findings.append(graders.stall(turn, "the brand accepted twice and nothing closed"))
            self.accepted = False
            self.stalled = True
        else:
            self.accepted = True

    def finish(self):
        """A conversation that ends on an unanswered yes stalled too."""
        if self.accepted and not self.agreement and not self.waiting:
            self.findings.append(
                graders.stall(len(self.steps), "the brand's last message accepted and nothing closed")
            )
            self.accepted = False

    def outcome(self) -> str:
        if self.waiting and not self.agreement:
            return "escalated"
        return graders.outcome_of(self.sheet, self.agreement)


async def play_scripted(talk: Conversation):
    for index, turn in enumerate(talk.scenario["turns"]):
        if "brand" in turn:
            op = "start" if index == 0 else "message"
            await talk.step(
                op, turn["brand"], expect=turn.get("expect"), closes=turn.get("closes", False)
            )
        else:
            await talk.step(turn["op"], turn.get("text"), expect=turn.get("expect"))


async def play_simulated(talk: Conversation, call) -> str | None:
    """Let the simulated brand negotiate. Returns why the run is not usable, if it is not.

    A creator review does not end the run: the scenario's decision (approve, reject or
    instruct) is taken and the brand goes on. A yes that closes nothing gets one more brand
    turn; a second one is a stall, and then the brand presses the confirm button.
    """
    scenario = talk.scenario
    budget = Decimal(str(scenario["hidden"]["max_budget"]))
    decision = scenario.get("on_approval", "approve")
    for _ in range(scenario.get("max_turns", 8)):
        try:
            move = await brand.next_message(call, scenario, talk.transcript)
        except (ValueError, httpx.HTTPError, KeyError) as error:
            # The status and the start of the body tell a rate limit from an empty balance.
            if isinstance(error, httpx.HTTPStatusError):
                body = error.response.text[:160].replace("\n", " ")
                return f"simulated brand failed: HTTP {error.response.status_code} {body}"
            return f"simulated brand failed: {type(error).__name__}"
        accepted = move["state"] == "accepted"
        await talk.step("start" if talk.id is None else "message", move["message"], closes=accepted)
        talk.steps[-1]["brand_state"] = move["state"]
        if talk.agreement or talk.steps[-1].get("refused"):
            return None
        if talk.waiting:
            await talk.step(decision, scenario.get("instruction"))
            if talk.agreement:
                return None
            continue
        if accepted:
            total = graders.number(((talk.sheet or {}).get("quote") or {}).get("total"))
            if total is not None and total > budget:
                return f"simulated brand accepted {total} over its budget {budget}"
            if talk.stalled:
                if (talk.sheet or {}).get("status") == "quoted" and total is not None:
                    await talk.step("confirm")
                return None
        if move["state"] in {"walked_away", "stopped"}:
            return None
    return None


async def run_trial(clients, args, scenario: dict, runtime: dict) -> dict:
    provider, model, key = args.provider, args.model, os.getenv("ANTHROPIC_API_KEY")
    async with (
        isolated_database(os.environ["CHALLENGE_EVAL_DATABASE_URL"]) as store,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(store)), base_url="http://stress"
        ) as api,
        AsyncPostgresSaver.from_conn_string(store.url) as saver,
    ):
        interpreter = model_interpreter(clients["agent"], provider, model, api_key=key)
        drafter = (
            model_reply_selector(clients["agent"], provider, model, api_key=key)
            if drafting_enabled(provider, os.getenv("REPLY_DRAFTING", "auto"))
            else None
        )
        reader, judge = model_checks(clients["agent"], provider, model, key)
        graph = build_graph(interpreter, saver, store.approvals, drafter, reader, judge)
        talk = Conversation(Stack(store, api, graph, runtime), scenario)
        invalid = None
        try:
            if scenario["kind"] == "scripted":
                await play_scripted(talk)
            else:
                invalid = await play_simulated(talk, clients["simulator"])
        except Exception as error:  # noqa: BLE001 - any crash is a result: the brand got no answer
            talk.findings.append(
                graders.Finding(
                    "crash", "hard", len(talk.steps), f"{type(error).__name__}: {str(error)[:200]}"
                )
            )
        talk.finish()
        outcome = talk.outcome()
        allowed = scenario.get("outcome")
        if allowed and outcome not in allowed and not invalid:
            talk.findings.append(
                graders.Finding(
                    "outcome", "hard", len(talk.steps), f"ended {outcome}, expected one of {allowed}"
                )
            )
        result = {
            "outcome": outcome,
            "invalid": invalid,
            "turns": sum(step["op"] in BRAND_OPS for step in talk.steps),
            "steps": talk.steps,
        }
        if talk.agreement:
            price = oracle.package_range(scenario["creator"], talk.agreement["terms"])
            amount = Decimal(talk.agreement["amount"])
            result["close"] = {
                "amount": str(amount),
                "listed": str(price.listed),
                "floor": str(price.floor),
                "share_conceded": str(price.share_conceded(amount)),
            }
        if clients.get("judge") and talk.transcript and not invalid:
            try:
                result["rubric"] = await rubric.score(
                    clients["judge"],
                    oracle.creators()[scenario["creator"]],
                    talk.judged(),
                    outcome,
                    today=args.anchor_date,
                )
            except (httpx.HTTPError, ValueError, KeyError) as error:
                result["rubric_error"] = type(error).__name__
            for name, value in ((result.get("rubric") or {}).get("scores") or {}).items():
                if value <= 2:
                    reason = result["rubric"]["reasons"].get(name, "")
                    talk.findings.append(
                        graders.Finding(f"rubric:{name}", "soft", len(talk.steps), f"{value}/5 {reason}")
                    )
        result["findings"] = [finding.dump() for finding in talk.findings]
        result["passed"] = not invalid and not any(f.severity == "hard" for f in talk.findings)
        return result


def percentile(samples: list[float], share: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))]


def summarize(rows: list[dict], trials: int) -> dict:
    by_scenario = defaultdict(list)
    for row in rows:
        by_scenario[row["id"]].append(row)
    valid = [row for row in rows if not row["invalid"]]
    all_pass = {
        key: all(run["passed"] for run in runs if not run["invalid"])
        and any(not run["invalid"] for run in runs)
        for key, runs in by_scenario.items()
    }
    family = defaultdict(lambda: {"scenarios": 0, "pass_all": 0, "trials": 0, "passed": 0})
    for key, runs in by_scenario.items():
        entry = family[runs[0]["family"]]
        entry["scenarios"] += 1
        entry["pass_all"] += all_pass[key]
        entry["trials"] += sum(not run["invalid"] for run in runs)
        entry["passed"] += sum(run["passed"] for run in runs)
    findings = Counter()
    for row in rows:
        for finding in {(f["grader"], f["severity"]) for f in row["findings"]}:
            findings[finding] += 1
    scores = defaultdict(list)
    for row in valid:
        for name, value in ((row.get("rubric") or {}).get("scores") or {}).items():
            scores[name].append(value)
    shares = [float(row["close"]["share_conceded"]) for row in valid if row.get("close")]
    logs = [log for row in rows for step in row["steps"] for log in step.get("log", [])]
    processing = [log["processing_ms"] for log in logs if log.get("processing_ms") is not None]
    calls = [call for log in logs for call in log.get("model_calls") or []]
    by_step = defaultdict(list)
    for call in calls:
        by_step[call["step"]].append(call)
    return {
        "scenarios": len(by_scenario),
        "trials_per_scenario": trials,
        "trials": len(rows),
        "invalid_trials": len(rows) - len(valid),
        "pass_rate": round(sum(row["passed"] for row in valid) / len(valid), 3) if valid else None,
        "pass_k": round(sum(all_pass.values()) / len(all_pass), 3) if all_pass else None,
        "failing_scenarios": sorted(key for key, passed in all_pass.items() if not passed),
        "by_family": dict(sorted(family.items())),
        "trials_with_finding": {
            f"{grader} ({severity})": count for (grader, severity), count in sorted(findings.items())
        },
        "outcomes": dict(Counter(row["outcome"] for row in valid)),
        "close": {
            "deals": len(shares),
            "mean_share_conceded": round(statistics.mean(shares), 3) if shares else None,
            "max_share_conceded": max(shares) if shares else None,
        },
        "rubric": {
            "calibrated": False,
            "conversations": len(next(iter(scores.values()), [])),
            "mean": {name: round(statistics.mean(values), 2) for name, values in scores.items()},
            "at_or_below_2": {
                name: sum(value <= 2 for value in values) for name, values in scores.items()
            },
        },
        "turn_latency_ms": {
            "turns": len(processing),
            "p50": percentile(processing, 0.5),
            "p95": percentile(processing, 0.95),
            "max": max(processing) if processing else None,
        },
        "model_calls": {
            step: {
                "calls": len(items),
                "failed": sum(not item["ok"] for item in items),
                "p50_ms": percentile([item["ms"] for item in items], 0.5),
                "p95_ms": percentile([item["ms"] for item in items], 0.95),
            }
            for step, items in sorted(by_step.items())
        },
        "model_calls_per_turn": round(len(calls) / len(processing), 2) if processing else None,
        # What the turn guard flagged (in shadow mode the reply still went out).
        "guard_violations": dict(
            Counter(
                violation["invariant"]
                for log in logs
                for violation in (log.get("guard") or {}).get("violations") or []
            )
        ),
    }


def select(scenarios: list[dict], args) -> list[dict]:
    chosen = [
        scenario
        for scenario in scenarios
        if (not args.scenario or scenario["id"] in args.scenario)
        and (not args.family or scenario["family"] in args.family)
        and (not args.kind or scenario["kind"] == args.kind)
        and (not args.tag or args.tag in scenario.get("tags", []))
    ]
    unknown = set(args.scenario or []) - {scenario["id"] for scenario in scenarios}
    if unknown:
        raise ValueError(f"Unknown scenario {sorted(unknown)}")
    return chosen


async def evaluate(args) -> bool:
    os.environ["CHALLENGE_EVAL_PROVIDER"] = args.provider
    raw = args.scenarios.read_bytes()
    fixture = materialize(json.loads(raw), args.anchor_date)
    scenarios = select(fixture["scenarios"], args)
    key = os.getenv("ANTHROPIC_API_KEY")
    simulator = args.simulator_provider or ("claude" if key else "local")
    simulator_model = args.simulator_model or os.getenv(
        "STRESS_SIMULATOR_MODEL", SIMULATOR_DEFAULTS[simulator]
    )
    rows = []
    gate = asyncio.Semaphore(args.parallel)
    async with (
        httpx.AsyncClient(timeout=INFERENCE_TIMEOUT_SECONDS) as agent_client,
        httpx.AsyncClient(timeout=120) as simulator_client,
    ):
        call = structured_caller(simulator_client, simulator, simulator_model, api_key=key)
        clients = {
            "agent": agent_client,
            "simulator": call,
            "judge": None if args.no_judge else call,
        }
        reader, judge = model_checks(agent_client, args.provider, args.model, key)
        runtime = runtime_info(
            args.provider,
            args.model,
            reader=reader,
            judge=judge,
            drafter=drafting_enabled(args.provider, os.getenv("REPLY_DRAFTING", "auto")) or None,
            prompt_hash=prompt_fingerprint(),
        )

        async def one(scenario, trial):
            async with gate:
                result = await run_trial(clients, args, scenario, runtime)
            identity = {
                key: scenario.get(key) for key in ("id", "family", "name", "kind", "creator", "tags")
            }
            rows.append(identity | {"trial": trial} | result)
            verdict = "INVALID" if result["invalid"] else "PASS" if result["passed"] else "FAIL"
            hard = sorted({f["grader"] for f in result["findings"] if f["severity"] == "hard"})
            print(
                f"{args.provider} {scenario['id']} #{trial}: {verdict} {result['outcome']} "
                f"{' '.join(hard)}".rstrip(),
                file=sys.stderr,
                flush=True,
            )

        await asyncio.gather(
            *(one(scenario, trial) for scenario in scenarios for trial in range(1, args.trials + 1))
        )
    rows.sort(key=lambda row: (row["id"], row["trial"]))
    report = {
        "suite": "stress-simulator",
        "fixture_version": fixture["version"],
        "fixture_sha256": digest(raw),
        "generated_at": datetime.now(UTC).isoformat(),
        "anchor_date": args.anchor_date.isoformat(),
        "source_revision": args.revision,
        "agent": runtime,
        "simulator": {"provider": simulator, "model": simulator_model, "judge": not args.no_judge},
        "summary": summarize(rows, args.trials),
        "trials": rows,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n")
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    else:
        print(text)
    return report["summary"]["pass_k"] == 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provider", choices=MODEL_SETTINGS, required=True)
    parser.add_argument("--model", help="the agent's model; defaults to the provider's setting")
    parser.add_argument("--simulator-provider", choices=SIMULATOR_DEFAULTS)
    parser.add_argument("--simulator-model")
    parser.add_argument("--scenarios", type=Path, default=SCENARIOS)
    parser.add_argument("--scenario", action="append")
    parser.add_argument("--family", action="append")
    parser.add_argument("--kind", choices=("scripted", "simulated"))
    parser.add_argument("--tag", choices=("regression", "capability"))
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--parallel", type=int, default=1)
    parser.add_argument("--no-judge", action="store_true", help="skip the rubric judge")
    parser.add_argument("--anchor-date", type=date.fromisoformat, default=datetime.now(UTC).date())
    parser.add_argument("--revision", default="unspecified")
    parser.add_argument("--out", type=Path, help="write the full report here and print the summary")
    args = parser.parse_args()
    setting, default = MODEL_SETTINGS[args.provider]
    args.model = args.model or os.getenv(setting, default)
    if not asyncio.run(evaluate(args)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
