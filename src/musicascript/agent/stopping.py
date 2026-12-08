"""Deterministic stop criteria for the revise loops (issue #27).

The loops observe one number per rendered version: the objective-check deficit from
`musicascript.analysis.evaluate.objective_deficit` (0 = every sanity check passes; it is not a
quality score). `StopTracker.observe` decides, from that deficit and the caller-supplied
elapsed time / estimated cost, whether to stop:

* ``target_reached``   deficit <= target (default 0: all checks pass; None disables it)
* ``max_iterations``   number of observed versions reached the cap
* ``no_improvement``   ``patience`` consecutive versions improved the best deficit by less
                       than ``min_improvement``; an equal deficit counts as no progress
                       even with ``min_improvement == 0``. Finite deficits are only
                       counted while the best deficit is above 0 (once every check passes
                       there is nothing objective to improve); a NaN/Inf deficit always
                       counts and never becomes the best version.
* ``max_wall_time`` / ``max_est_cost``  caps (only when given)

Time and cost are passed in, never read from a clock here, so the decision is a pure
function of the observation sequence (tests use fake values).
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import Any

HARD_MAX_ITERATIONS = 8
TOKEN_ESTIMATE = "ceil(chars / 4) heuristic over system + prompt + reply; not a tokenizer count"


def est_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


@dataclass(frozen=True)
class StopPolicy:
    max_iterations: int = 3
    min_improvement: float = 0.05
    patience: int = 1
    target_deficit: float | None = 0.0
    max_wall_s: float | None = None
    max_est_cost_usd: float | None = None
    # Prices (USD per million estimated tokens) for loops that estimate their own cost.
    usd_per_mtok_in: float | None = None
    usd_per_mtok_out: float | None = None

    def est_cost(self, tokens_in: int, tokens_out: int) -> float | None:
        if self.usd_per_mtok_in is None or self.usd_per_mtok_out is None:
            return None
        return (tokens_in * self.usd_per_mtok_in + tokens_out * self.usd_per_mtok_out) / 1e6

    def clamped(self) -> StopPolicy:
        return dataclasses.replace(
            self,
            max_iterations=max(1, min(int(self.max_iterations), HARD_MAX_ITERATIONS)),
            min_improvement=max(0.0, float(self.min_improvement)),
            patience=max(1, int(self.patience)),
            target_deficit=None
            if self.target_deficit is None
            else max(0.0, float(self.target_deficit)),
        )


@dataclass(frozen=True)
class StopDecision:
    stop: bool
    reason: str  # "continue" when not stopping
    iteration: int
    deficit: float
    best_deficit: float
    improvement: float | None  # vs. best before this observation; None on the first

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class StopTracker:
    policy: StopPolicy
    best: float | None = None
    best_index: int | None = None
    stale: int = 0
    decisions: list[StopDecision] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.policy = self.policy.clamped()

    @property
    def iterations(self) -> int:
        return len(self.decisions)

    def budget_exceeded(self, elapsed_s: float, est_cost_usd: float | None = None) -> str | None:
        """Reason to stop *before* producing another version, or None."""
        p = self.policy
        if p.max_wall_s is not None and elapsed_s >= p.max_wall_s:
            return "max_wall_time"
        if p.max_est_cost_usd is not None and est_cost_usd is not None:
            if est_cost_usd >= p.max_est_cost_usd:
                return "max_est_cost"
        return None

    def observe(
        self, deficit: float, elapsed_s: float = 0.0, est_cost_usd: float | None = None
    ) -> StopDecision:
        p = self.policy
        prev = self.best
        finite = math.isfinite(deficit)
        improvement = None if prev is None or not finite else prev - deficit
        if not finite:
            # a NaN/Inf deficit is never progress and never becomes the best version
            self.stale += 1
        elif prev is not None and prev > 0.0 and improvement is not None:
            # equal deficits are never progress, even with min_improvement == 0
            stalled = improvement <= 0.0 or improvement < p.min_improvement
            self.stale = self.stale + 1 if stalled else 0
        if finite and (prev is None or deficit < prev):
            self.best, self.best_index = deficit, len(self.decisions)
        n = len(self.decisions) + 1
        if finite and p.target_deficit is not None and deficit <= p.target_deficit:
            reason = "target_reached"
        elif self.stale >= p.patience:
            reason = "no_improvement"
        elif n >= p.max_iterations:
            reason = "max_iterations"
        else:
            reason = self.budget_exceeded(elapsed_s, est_cost_usd) or "continue"
        d = StopDecision(
            stop=reason != "continue",
            reason=reason,
            iteration=n,
            deficit=deficit,
            best_deficit=deficit if self.best is None else self.best,
            improvement=None if improvement is None else round(improvement, 6),
        )
        self.decisions.append(d)
        return d

    def report(self) -> dict[str, Any]:
        return {
            "policy": dataclasses.asdict(self.policy),
            "best_deficit": self.best,
            "best_iteration": None if self.best_index is None else self.best_index + 1,
            "decisions": [d.to_dict() for d in self.decisions],
        }
