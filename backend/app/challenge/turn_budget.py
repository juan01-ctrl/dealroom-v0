"""One monotonic deadline, request counter and recovery slot per worker turn."""

import asyncio
from collections import defaultdict, deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from math import ceil, isfinite
from time import perf_counter

PUBLICATION_RESERVE = 2.0


def can_retry(remaining_s: float, reserve_s: float, predicted_s: float, attempts: int) -> bool:
    return attempts == 0 and isfinite(predicted_s) and 0 < predicted_s <= remaining_s - reserve_s


def measurements():
    return defaultdict(lambda: deque(maxlen=256))


@lru_cache(maxsize=16)
def history(provider, model, prompt_hash):  # noqa: ARG001 - arguments partition the LRU cache
    return measurements()


@dataclass
class TurnBudget:
    deadline: float = field(default_factory=lambda: perf_counter() + 22.0)
    started: float = field(default_factory=lambda: perf_counter())
    calls: int = 0
    recoveries: int = 0
    timings: dict = field(default_factory=measurements)

    def remaining(self, reserve_seconds: float = 0) -> float:
        return max(0.0, self.deadline - perf_counter() - reserve_seconds)

    @property
    def reserve(self):
        samples = self.timings["publication"]
        if len(samples) < 100:
            return PUBLICATION_RESERVE
        return max(PUBLICATION_RESERVE, sorted(samples)[ceil(0.99 * len(samples)) - 1])

    def predicted(self, stage):
        samples = self.timings[stage]
        return sorted(samples)[ceil(0.95 * len(samples)) - 1] if len(samples) >= 20 else float("inf")

    def read_limit(self, reader, remaining):
        """Split the hosted read window only when a measured second attempt fits."""
        limit = getattr(reader, "timeout_seconds", remaining)
        if getattr(reader, "adaptive_timeout", False) and (
            self.recoveries or self.calls >= 7 or remaining - limit < max(5, self.predicted("read"))
        ):
            return remaining
        return min(limit, remaining)

    def take_call(self) -> None:
        if self.calls >= 8 or self.remaining(self.reserve) == 0:
            raise TimeoutError("Turn provider budget exhausted")
        self.calls += 1

    def observe(self, stage, seconds):
        if seconds > 0:
            self.timings[stage].append(seconds)

    def claim_rewrite(self, elapsed: float, limit: float) -> bool:
        """Reserve a second writer and verifier together, even on a cold worker."""
        if self.calls > 6 or elapsed <= 0:
            return False
        historical = self.predicted("rewrite")
        estimate = max(elapsed, historical) if isfinite(historical) else 2 * elapsed
        if estimate > limit or not can_retry(self.remaining(), self.reserve, estimate, self.recoveries):
            return False
        self.recoveries += 1
        return True

    def claim_recovery(self, stage, wait, limit):
        if self.calls >= 8:
            return False
        predicted = self.predicted(stage)
        # A semantic recheck follows a successful read, even on a cold worker.
        # Require room for twice the slowest observed read until p95 is available.
        if stage == "read" and not isfinite(predicted) and self.timings[stage]:
            predicted = 2 * max(self.timings[stage])
        if predicted > limit or not can_retry(
            self.remaining(), self.reserve + wait, predicted, self.recoveries
        ):
            return False
        self.recoveries += 1
        return True


active_budget: ContextVar[TurnBudget | None] = ContextVar("turn_budget", default=None)


def for_runtime(runtime):
    if not runtime or not (runtime.get("production") or runtime.get("bounded")):
        return None
    return TurnBudget(
        timings=history(runtime.get("provider"), runtime.get("model"), runtime.get("prompt_hash"))
    )


def recover(stage, wait=0, *, limit=float("inf")):
    budget = active_budget.get()
    return budget is None or budget.claim_recovery(stage, wait, limit)


def available(limit, extra=0):
    budget = active_budget.get()
    if budget is None:
        return limit
    if budget.calls >= 8:
        return 0
    return min(limit, budget.remaining(budget.reserve + extra))


async def count_provider_request(_request) -> None:
    if budget := active_budget.get():
        budget.take_call()


async def persist(operation):
    """Bound publication by the original deadline and retain its successful latency."""
    budget = active_budget.get()
    if budget is None:
        return await operation
    started = perf_counter()
    async with asyncio.timeout(budget.remaining()):
        result = await operation
    budget.observe("publication", perf_counter() - started)
    return result
