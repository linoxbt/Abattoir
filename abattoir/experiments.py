"""Stage 5 — experiment runner (spec §8.5).

Static checks run first (no recalculation, not counted). Then every dynamic rule
gets a share of the experiment budget, capped at its natural number of distinct
experiments; leftover budget goes to rules that can use it. Each rule draws its
perturbations from its own RNG seeded by (ABATTOIR_SEED, rule id), so results do
not depend on rule order. The run stops scheduling new experiments once the
time budget is spent, and reports the true count (§0.1 rules 2 and 4).
"""

from __future__ import annotations

import time
import zlib
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from abattoir.models import Experiment, Invariant, RuleResult
from abattoir.rules.library import CHECKERS, RuleContext

MAX_FAILED_KEPT = 25
PROGRESS_INTERVAL_S = 0.25


@dataclass
class Progress:
    experiments: int
    passed: int
    failed: int
    rate_per_s: float
    elapsed_s: float
    rules_done: int
    rules_total: int


@dataclass
class ExperimentStats:
    experiments_run: int = 0
    experiments_failed: int = 0
    duration_s: float = 0.0
    stopped_by_time: bool = False
    planned: dict[str, int] = field(default_factory=dict)

    @property
    def rate_per_s(self) -> float:
        return self.experiments_run / self.duration_s if self.duration_s > 0 else 0.0


def rule_rng(seed: int, rule_id: str) -> np.random.Generator:
    return np.random.default_rng([seed, zlib.crc32(rule_id.encode())])


def allocate(naturals: dict[str, int], budget: int) -> dict[str, int]:
    """Fair share per rule, capped at each rule's natural count; leftovers redistributed."""
    alloc = {k: 0 for k in naturals}
    remaining = {k: v for k, v in naturals.items() if v > 0}
    left = budget
    while remaining and left > 0:
        share = max(left // len(remaining), 1)
        for k in sorted(remaining):
            if left <= 0:
                break
            take = min(share, remaining[k], left)
            alloc[k] += take
            remaining[k] -= take
            left -= take
        remaining = {k: v for k, v in remaining.items() if v > 0}
    return alloc


def run_static(invariants: list[Invariant], ctx: RuleContext) -> dict[str, RuleResult]:
    results: dict[str, RuleResult] = {}
    for inv in invariants:
        res = RuleResult(invariant_id=inv.id)
        try:
            res.static_violations = CHECKERS[inv.type].static(inv, ctx)
            res.static_checked = True
        except Exception as e:  # noqa: BLE001 - one broken rule must not stop the audit
            res.error = f"static check failed: {type(e).__name__}: {e}"
        results[inv.id] = res
    return results


def run_experiments(
    invariants: list[Invariant],
    ctx: RuleContext,
    *,
    seed: int,
    max_experiments: int,
    time_budget_s: float,
    results: dict[str, RuleResult] | None = None,
    on_progress: Callable[[Progress], None] | None = None,
    on_rule_done: Callable[[Invariant, RuleResult], None] | None = None,
) -> tuple[dict[str, RuleResult], ExperimentStats]:
    results = results if results is not None else run_static(invariants, ctx)
    stats = ExperimentStats()
    t0 = time.perf_counter()
    last_emit = 0.0
    passed = failed = 0

    naturals = {}
    for inv in invariants:
        try:
            naturals[inv.id] = CHECKERS[inv.type].natural(inv, ctx)
        except Exception as e:  # noqa: BLE001
            results[inv.id].error = f"planning failed: {type(e).__name__}: {e}"
            naturals[inv.id] = 0
    stats.planned = allocate(naturals, max_experiments)

    def emit(force: bool = False, rules_done: int = 0) -> None:
        nonlocal last_emit
        now = time.perf_counter()
        if on_progress and (force or now - last_emit >= PROGRESS_INTERVAL_S):
            elapsed = now - t0
            on_progress(Progress(stats.experiments_run, passed, failed,
                                 stats.experiments_run / elapsed if elapsed > 0 else 0.0, elapsed,
                                 rules_done, len(invariants)))
            last_emit = now

    for done, inv in enumerate(invariants, start=1):
        res = results[inv.id]
        n = stats.planned.get(inv.id, 0)
        checker = CHECKERS[inv.type]
        if n and res.error is None:
            rng = rule_rng(seed, inv.id)
            try:
                plans = checker.plan(inv, ctx, rng, n)
                outputs = checker.outputs(inv, ctx)
            except Exception as e:  # noqa: BLE001
                res.error = f"planning failed: {type(e).__name__}: {e}"
                plans, outputs = [], []
            for i, pert in enumerate(plans):
                if time.perf_counter() - t0 > time_budget_s:
                    stats.stopped_by_time = True
                    break
                values = ctx.engine.run(pert, outputs)
                stats.experiments_run += 1
                res.experiments_run += 1
                try:
                    violations = checker.evaluate(inv, ctx, pert, values)
                except Exception as e:  # noqa: BLE001
                    res.error = f"evaluation failed: {type(e).__name__}: {e}"
                    break
                if violations:
                    failed += 1
                    res.experiments_failed += 1
                    stats.experiments_failed += 1
                    if len(res.failed_experiments) < MAX_FAILED_KEPT:
                        res.failed_experiments.append(Experiment(
                            invariant_id=inv.id, seed=seed, perturbation=dict(pert),
                            observed={v.ref: v.observed for v in violations if isinstance(v.observed, float)},
                            expected={v.ref: v.expected for v in violations if isinstance(v.expected, float)},
                            passed=False, violations=violations))
                else:
                    passed += 1
                emit(rules_done=done - 1)
        if on_rule_done:
            on_rule_done(inv, res)
        if stats.stopped_by_time:
            break
    stats.duration_s = time.perf_counter() - t0
    emit(force=True, rules_done=len(invariants))
    return results, stats
