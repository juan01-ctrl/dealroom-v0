"""Time the local model's reading call on the opening message of every eval case.

Sends exactly the request the worker sends (model_interpreter), so the numbers are what a brand
waits for the model on a turn that needs it. Ollama's own timings split each call into load,
prompt and generation. With the stack running:

    docker compose exec -T worker python -m evals.local_latency > latency.json
    docker compose exec -T worker python -m evals.local_latency --model qwen3:1.7b > small.json
"""

import argparse
import asyncio
import json
import platform
import statistics
from pathlib import Path
from time import perf_counter

import httpx

from app.challenge.models import local_model_loaded, model_interpreter

FIXTURES = Path(__file__).with_name("fixtures")


def openings():
    for name in ("challenge-b6-v1.json", "challenge-stress-v1.json"):
        for case in json.loads((FIXTURES / name).read_text())["cases"]:
            step = case["steps"][0]
            yield {
                "case": case["id"],
                "text": step["text"],
                "category": (step.get("expect") or {}).get("deal.terms.category"),
            }


def percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))] if ordered else None


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://ollama:11434")
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--option",
        action="append",
        default=[],
        help="Extra Ollama option for the experiment, e.g. num_thread=4. Not used by the app.",
    )
    args = parser.parse_args()
    extra = {key: json.loads(value) for key, value in (item.split("=", 1) for item in args.option)}

    class Client(httpx.AsyncClient):
        async def post(self, url, *, json=None, **kwargs):
            if extra and json and "options" in json:
                json = json | {"options": json["options"] | extra}
            return await super().post(url, json=json, **kwargs)

    timings = []

    async def record(response):
        if response.url.path.endswith("/api/chat"):
            await response.aread()
            body = response.json()
            timings.append(
                {
                    key: round(body.get(f"{key}_duration", 0) / 1e6, 1)
                    for key in ("load", "prompt_eval", "eval", "total")
                }
                | {
                    "prompt_tokens": body.get("prompt_eval_count"),
                    "output_tokens": body.get("eval_count"),
                }
            )

    cases = list(openings())[: args.limit or None]
    rows = []
    async with Client(timeout=300, event_hooks={"response": [record]}) as client:
        interpret = model_interpreter(client, "local", args.model, local_url=args.url)
        warm = await local_model_loaded(client, args.url, args.model)
        # One untimed call loads the model and the shared system prompt.
        await interpret({"transcript": [{"role": "brand", "text": "Hello"}], "action_id": "warmup"})
        timings.clear()
        for _ in range(args.repeat):
            for case in cases:
                started = perf_counter()
                result = await interpret(
                    {"transcript": [{"role": "brand", "text": case["text"]}], "action_id": case["case"]}
                )
                hint = (result.get("category_hint") or {}).get("category")
                rows.append(
                    {
                        "case": case["case"],
                        "ms": round((perf_counter() - started) * 1000, 1),
                        "expected_category": case["category"],
                        "category": hint,
                        "intent": result.get("intent"),
                        "language": result.get("language"),
                    }
                    | timings[-1]
                )

    ms = [row["ms"] for row in rows]
    graded = [row for row in rows if row["expected_category"]]
    print(
        json.dumps(
            {
                "url": args.url,
                "model": args.model,
                "extra_options": extra,
                "machine": platform.platform(),
                "was_loaded": warm,
                "calls": len(rows),
                "p50_ms": statistics.median(ms),
                "p95_ms": percentile(ms, 0.95),
                "max_ms": max(ms),
                "mean_prompt_tokens": statistics.mean(row["prompt_tokens"] or 0 for row in rows),
                "mean_output_tokens": statistics.mean(row["output_tokens"] or 0 for row in rows),
                "p50_prompt_eval_ms": statistics.median(row["prompt_eval"] for row in rows),
                "p50_generation_ms": statistics.median(row["eval"] for row in rows),
                "category_matches": f"{sum(r['category'] == r['expected_category'] for r in graded)}"
                f"/{len(graded)}",
                "rows": rows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
