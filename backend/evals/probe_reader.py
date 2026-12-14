"""Replay a suite's conversations through the grammar and the model reader, without the API.

For each brand turn it prints the model's raw reading, what code kept and dropped, and the deal
terms after the turn, so a failing step shows whether the model misread or code rejected it.

Run: python -m evals.probe_reader --suite changes [--case CC01] (needs OLLAMA_URL or a Claude key)
"""

import argparse
import asyncio
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from app.challenge.models import model_reader
from app.challenge.negotiation import negotiate
from app.challenge.reader import validate_read
from app.challenge.workflow import reader_context
from evals.challenge import FIXTURES, materialize

CREATORS = {
    c["id"]: c
    for c in json.loads((Path(__file__).parents[1] / "app/challenge/creators.json").read_text())
}


async def probe(case, reader, anchor):
    policy = CREATORS[case["creator"]] | {"reservations": []}
    now = datetime.combine(anchor, datetime.min.time(), tzinfo=UTC)
    transcript, previous, message_id = [], None, 0
    print(f"\n=== {case['id']} {case['name']}")
    for step in case["steps"]:
        if step["op"] not in {"start", "message"}:
            continue
        message_id += 1
        transcript.append({"role": "brand", "text": step["text"], "id": message_id})
        state = {"transcript": transcript, "previous_deal": previous}
        raw = await reader(reader_context(state, policy))
        reading = validate_read(raw, step["text"], policy["rates"], today=anchor)
        outcome = negotiate(
            step["text"],
            message_id,
            policy,
            now,
            previous=previous,
            language=case.get("language", "en"),
            model_reading=reading,
        )
        previous = outcome["sheet"]
        terms = previous.get("terms") or {}
        kept = reading.model_dump(exclude_none=True, exclude_defaults=True) if reading else None
        print(f"\n> {step['text']}")
        print(f"  raw:  {json.dumps(raw, ensure_ascii=False)}")
        print(f"  kept: {json.dumps(kept, ensure_ascii=False, default=str)}")
        print(
            f"  after: status={previous.get('status')} items="
            f"{[(d['code'], d['quantity']) for d in terms.get('deliverables') or []]} "
            f"ads={terms.get('paid_usage_days')} amount={terms.get('brand_amount')} "
            f"total={(previous.get('quote') or {}).get('total')} accept={outcome.get('accept')}"
        )
        print(f"  reply: {outcome['reply'][:200]}")
        message_id += 1
        transcript.append({"role": "agent", "text": outcome["reply"], "id": message_id})


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=FIXTURES, default="changes")
    parser.add_argument("--case", action="append")
    parser.add_argument("--anchor-date", type=date.fromisoformat, default=datetime.now(UTC).date())
    args = parser.parse_args()
    fixture = materialize(json.loads(FIXTURES[args.suite].read_bytes()), args.anchor_date)
    provider = os.getenv("MODEL_PROVIDER", "local")
    model = (
        os.getenv("LOCAL_MODEL", "qwen3:4b")
        if provider == "local"
        else os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")
    )
    async with httpx.AsyncClient(timeout=120) as client:
        reader = model_reader(client, provider, model, api_key=os.getenv("ANTHROPIC_API_KEY"))
        for case in fixture["cases"]:
            if not args.case or case["id"] in args.case:
                await probe(case, reader, args.anchor_date)


if __name__ == "__main__":
    asyncio.run(main())
