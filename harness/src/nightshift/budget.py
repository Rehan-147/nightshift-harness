"""Budget governor: hard limits on what a single repair job may spend.

Every model call and tool call is charged here *before* the next step runs.
When a limit is crossed the job stops and ends honestly (DIAGNOSIS_ONLY or
REQUIRES_HUMAN_REVIEW); it never silently keeps spending.

Prices are configuration, not code constants scattered around the harness.
The defaults below are Anthropic list prices per million tokens as of
2026-11 and must be re-checked against the live pricing page before launch.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float
    cache_write_multiplier: float = 1.25  # 5-minute cache writes cost 1.25x base input


DEFAULT_PRICES: dict[str, ModelPrice] = {
    "claude-opus-5-5": ModelPrice(4.00, 20.00, 0.20),
    "claude-sonnet-5-5": ModelPrice(2.00, 10.00, 0.10),
    "claude-haiku-5-5": ModelPrice(0.10, 0.50, 0.01),
}


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True)
class BudgetLimits:
    max_usd: float = 4.00
    max_tool_calls: int = 120
    max_wall_seconds: float = 30 * 60
    max_model_calls: int = 80
    # The state machine allows VERIFICATION_FAILED/JUDGING -> PATCHING; this caps that loop.
    max_patch_attempts: int = 3


class BudgetExceeded(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def cost_usd(model: str, usage: Usage, prices: dict[str, ModelPrice] = DEFAULT_PRICES) -> float:
    try:
        p = prices[model]
    except KeyError as exc:
        # Unknown model = unknown cost. Refuse rather than under-count.
        raise BudgetExceeded(f"no price configured for model '{model}'") from exc
    per = 1_000_000
    return (
        usage.input_tokens * p.input_per_mtok / per
        + usage.output_tokens * p.output_per_mtok / per
        + usage.cache_read_input_tokens * p.cache_read_per_mtok / per
        + usage.cache_creation_input_tokens * p.input_per_mtok * p.cache_write_multiplier / per
    )


@dataclass
class BudgetGovernor:
    limits: BudgetLimits = field(default_factory=BudgetLimits)
    prices: dict[str, ModelPrice] = field(default_factory=lambda: dict(DEFAULT_PRICES))
    clock: Callable[[], float] = time.monotonic

    spent_usd: float = 0.0
    tool_calls: int = 0
    model_calls: int = 0
    patch_attempts: int = 0
    _started: float | None = None

    def __post_init__(self) -> None:
        self._started = self.clock()

    @property
    def elapsed_seconds(self) -> float:
        return self.clock() - (self._started or 0.0)

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.limits.max_usd - self.spent_usd)

    def check(self) -> None:
        """Raise if any limit has been reached. Call before starting each step."""
        if self.spent_usd >= self.limits.max_usd:
            raise BudgetExceeded(f"cost limit reached (${self.spent_usd:.2f} of ${self.limits.max_usd:.2f})")
        if self.tool_calls >= self.limits.max_tool_calls:
            raise BudgetExceeded(f"tool-call limit reached ({self.tool_calls})")
        if self.model_calls >= self.limits.max_model_calls:
            raise BudgetExceeded(f"model-call limit reached ({self.model_calls})")
        if self.elapsed_seconds >= self.limits.max_wall_seconds:
            raise BudgetExceeded(f"time limit reached ({self.elapsed_seconds:.0f}s)")

    def charge_model(self, model: str, usage: Usage) -> float:
        """Record a completed model call. Returns its cost. Raises if this call crossed a limit."""
        cost = cost_usd(model, usage, self.prices)
        self.spent_usd += cost
        self.model_calls += 1
        self.check()
        return cost

    def charge_tool(self) -> None:
        self.check()
        self.tool_calls += 1

    def start_patch_attempt(self) -> int:
        """Call on every entry into PATCHING. Returns the attempt number (1-based)."""
        self.check()
        if self.patch_attempts >= self.limits.max_patch_attempts:
            raise BudgetExceeded(f"patch-attempt limit reached ({self.patch_attempts})")
        self.patch_attempts += 1
        return self.patch_attempts
