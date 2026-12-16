"""Shared provider deadline and request cap for a claimed production turn."""

from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter


@dataclass
class TurnBudget:
    deadline: float = field(default_factory=lambda: perf_counter() + 22.0)
    calls: int = 0

    def remaining(self, reserve_seconds: float = 0) -> float:
        return max(0.0, self.deadline - perf_counter() - reserve_seconds)

    def take_call(self) -> None:
        if self.calls >= 8 or self.remaining() == 0:
            raise TimeoutError("Turn provider budget exhausted")
        self.calls += 1


active_budget: ContextVar[TurnBudget | None] = ContextVar("turn_budget", default=None)


async def count_provider_request(_request) -> None:
    if budget := active_budget.get():
        budget.take_call()
