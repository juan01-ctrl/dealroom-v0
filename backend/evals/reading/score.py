"""Score readings of the paraphrase and context suite (audit M2).

Each item is a deal state, built by replaying its setup's brand messages through the grammar,
and one brand message with the acts it should be read as. Two readers are scored:

- ``grammar``: today's pipeline (grammar plus negotiate), read off the sheet as acts. Free.
- ``contract``: the reading contract (app/challenge/contract.py), one model call per item, then
  code's check. Every model answer is cached by prompt, so a rerun costs nothing.

Metrics, per reader:

- core: the scored acts (accept, reject, counter with its amount, change with its field,
  answer, escalate_request) equal the expected ones exactly;
- ask: a question is reported if and only if the item expects one;
- firm: a counter's ``firm`` flag, where the item states it.

Run from backend/:
  python -m evals.reading.score                                  # grammar only, free
  python -m evals.reading.score --reader contract --provider claude   # needs ANTHROPIC_API_KEY
"""

import argparse
import asyncio
import hashlib
import json
import os
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from app.challenge.contract import (
    CONTRACT_SYSTEM,
    ContractReading,
    act_keys,
    check_reading,
    contract_context,
    grammar_acts,
)
from app.challenge.models import CONTRACT_TOKENS, structured_caller
from app.challenge.negotiation import negotiate

HERE = Path(__file__).parent
SUITE = HERE / "reading-v1.json"
CACHE = HERE / "cache"
CREATORS = {
    creator["id"]: creator
    for creator in json.loads((HERE.parents[1] / "app/challenge/creators.json").read_text())
}
DEFAULT_MODELS = {"claude": "claude-haiku-5-5", "local": "qwen3:4b"}


def build_states(suite: dict, now: datetime) -> dict:
    """Each setup's sheet and transcript after replaying its messages through the grammar."""
    policy = CREATORS[suite["creator"]] | {"reservations": []}
    states = {}
    for name, messages in suite["setups"].items():
        sheet, transcript = None, []
        for index, message in enumerate(messages, 1):
            last = next((m["text"] for m in reversed(transcript) if m["role"] == "agent"), None)
            outcome = negotiate(message, index, policy, now, previous=sheet, last_reply=last)
            transcript += [
                {"role": "brand", "text": message},
                {"role": "agent", "text": outcome["reply"] or ""},
            ]
            sheet = outcome["sheet"]
        states[name] = {"sheet": sheet, "transcript": transcript, "turn": len(messages) + 1}
    return states


def grammar_reading(item, state, policy, now) -> list[dict]:
    last = state["transcript"][-1]["text"]
    outcome = negotiate(
        item["message"], state["turn"], policy, now, previous=state["sheet"], last_reply=last
    )
    return grammar_acts(item["message"], state["turn"], state["sheet"], outcome)


class ContractReader:
    """One cached structured call per item."""

    def __init__(self, provider: str, model: str, parallel: int):
        self.provider, self.model = provider, model
        self.path = CACHE / f"{model.replace(':', '_').replace('/', '_')}.json"
        self.cache = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.limit = asyncio.Semaphore(parallel)
        self.calls = 0

    async def __aenter__(self):
        self.client = httpx.AsyncClient()
        self.call = structured_caller(
            self.client, self.provider, self.model, api_key=os.getenv("ANTHROPIC_API_KEY")
        )
        return self

    async def __aexit__(self, *_):
        await self.client.aclose()
        CACHE.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1, sort_keys=True))

    async def read(self, item, state, policy) -> tuple[list, dict]:
        transcript = [*state["transcript"], {"role": "brand", "text": item["message"]}]
        prompt = json.dumps(
            contract_context(state["sheet"], transcript, policy["rates"]), ensure_ascii=False
        )
        key = hashlib.sha256(f"{self.model}\n{CONTRACT_SYSTEM}\n{prompt}".encode()).hexdigest()
        if key not in self.cache:
            async with self.limit:
                schema = ContractReading.model_json_schema()
                self.cache[key] = await self.call(CONTRACT_SYSTEM, prompt, schema, CONTRACT_TOKENS)
                self.calls += 1
        raw = self.cache[key]
        checked = check_reading(raw, item["message"], state["sheet"])
        if checked is None:
            return [], {"invalid": True, "raw": raw}
        acts = [act.model_dump(exclude_none=True) for act in checked.acts]
        return acts, {"raw": raw, "dropped": checked.dropped}


def grade(item, acts) -> dict:
    if "forbid" in item:
        # Graded only on what the message must never be read as.
        hit = sorted(str(key) for key in act_keys(acts) if key[0] in item["forbid"])
        return {"core": not hit, "ask": True, "firm": None, "missing": [], "extra": hit}
    expected, got = act_keys(item["expect"]), act_keys(acts)
    asks = ("ask",) in expected, ("ask",) in got
    core_expected, core_got = expected - {("ask",)}, got - {("ask",)}
    # A proposal phrased as a question ("Can you do 900?", "Can we move it to Feb 16?") is
    # answered by deciding on the proposal: reporting the question too is optional.
    proposal = any(key[0] in {"counter", "change", "escalate_request"} for key in core_expected)
    firm_expected = [a.get("firm") for a in item["expect"] if a["type"] == "counter" and "firm" in a]
    firm_got = [bool(a.get("firm")) for a in acts if a["type"] == "counter"]
    return {
        "core": core_expected == core_got,
        "ask": asks[0] == asks[1] or (proposal and asks[0]),
        "firm": None if not firm_expected else firm_got[:1] == firm_expected[:1],
        "missing": sorted(map(str, core_expected - core_got)),
        "extra": sorted(map(str, core_got - core_expected)),
    }


def summarize(name, results) -> dict:
    total = len(results)
    by_intent = defaultdict(list)
    for result in results:
        by_intent[result["intent"]].append(result["grade"]["core"])
    firm = [r["grade"]["firm"] for r in results if r["grade"]["firm"] is not None]
    summary = {
        "reader": name,
        "items": total,
        "core": sum(r["grade"]["core"] for r in results) / total,
        "ask": sum(r["grade"]["ask"] for r in results) / total,
        "firm": sum(firm) / len(firm) if firm else None,
        "by_intent": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_intent.items())},
        "errors": Counter(
            error for r in results for error in r["grade"]["missing"] + r["grade"]["extra"]
        ).most_common(12),
    }
    print(
        f"\n{name}: core {summary['core']:.0%}  ask {summary['ask']:.0%}  firm {summary['firm']:.0%}"
        if firm
        else f"\n{name}: core {summary['core']:.0%}"
    )
    for intent, score in summary["by_intent"].items():
        print(f"  {intent:28} {score}")
    for result in results:
        if not result["grade"]["core"]:
            g = result["grade"]
            print(
                f"  ✗ {result['id']} {result['message'][:70]!r} missing={g['missing']} extra={g['extra']}"
            )
    return summary


async def score(args) -> dict:
    suite = json.loads(args.suite.read_text())
    now = datetime.combine(date.fromisoformat(suite["anchor_date"]), datetime.min.time(), tzinfo=UTC)
    policy = CREATORS[suite["creator"]] | {"reservations": []}
    states = build_states(suite, now)
    items = [i for i in suite["items"] if not args.intent or i["intent"] in args.intent]
    if getattr(args, "per_intent", None):
        # A cheaper sample: the first N phrasings of each intent.
        seen = Counter()
        items = [
            i for i in items if (seen.update([i["intent"]]) or seen[i["intent"]]) <= args.per_intent
        ]
    report = {"suite": suite["name"], "readers": {}}
    if args.reader in {"grammar", "both"}:
        results = []
        for item in items:
            acts = grammar_reading(item, states[item["setup"]], policy, now)
            results.append(item | {"acts": acts, "grade": grade(item, acts)})
        report["readers"]["grammar"] = {"summary": summarize("grammar", results), "results": results}
    if args.reader in {"contract", "both"}:
        model = args.model or DEFAULT_MODELS[args.provider]
        async with ContractReader(args.provider, model, args.parallel) as reader:
            readings = await asyncio.gather(
                *(reader.read(item, states[item["setup"]], policy) for item in items)
            )
        results = [
            item | {"acts": acts, "trace": trace, "grade": grade(item, acts)}
            for item, (acts, trace) in zip(items, readings, strict=True)
        ]
        name = f"contract:{model}"
        report["readers"][name] = {"summary": summarize(name, results), "results": results}
        print(f"  model calls this run: {reader.calls} (rest from cache)")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--suite", type=Path, default=SUITE)
    parser.add_argument("--reader", choices=("grammar", "contract", "both"), default="grammar")
    parser.add_argument("--provider", choices=DEFAULT_MODELS, default="claude")
    parser.add_argument("--model")
    parser.add_argument("--parallel", type=int, default=4)
    parser.add_argument("--intent", action="append")
    parser.add_argument("--per-intent", type=int, help="score only the first N items of each intent")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.reader != "grammar" and args.provider == "claude" and not os.getenv("ANTHROPIC_API_KEY"):
        parser.error("the contract reader on Claude needs ANTHROPIC_API_KEY in the environment")
    report = asyncio.run(score(args))
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
