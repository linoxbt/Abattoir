"""The audit pipeline as plain synchronous functions (stages 1-5 so far).

The orchestrator (Phase 4) runs this in a worker thread and turns the callbacks
into SSE events; the CLI and tests call it directly.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from abattoir.config import Settings, get_settings
from abattoir.engine import EngineBase, select_engine
from abattoir.experiments import ExperimentStats, Progress, run_experiments, run_static
from abattoir.graph import DependencyGraph, build_graph
from abattoir.ingest import WorkbookData, load_workbook
from abattoir.layout import Layout, detect_layout
from abattoir.mapper import heuristic_map
from abattoir.models import Invariant, ModelMap, RuleResult
from abattoir.rules import RuleContext, generate_template_rules

Emit = Callable[[str, dict[str, Any]], None]


def _noop(event: str, data: dict[str, Any]) -> None:
    pass


@dataclass
class AuditState:
    """Everything the later stages (localize, price, fix, narrate) need."""

    book: WorkbookData
    graph: DependencyGraph
    layout: Layout
    engine: EngineBase
    model_map: ModelMap
    ctx: RuleContext
    invariants: list[Invariant]
    results: dict[str, RuleResult]
    stats: ExperimentStats
    warnings: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    deadline: float | None = None  # time.perf_counter() value the whole audit should finish by (M-6)
    engines: dict = field(default_factory=dict)  # patched engines by edit set, built once per audit

    def over_deadline(self, reserve_s: float = 0.0) -> bool:
        return self.deadline is not None and time.perf_counter() > self.deadline - reserve_s

    def note(self, warning: str) -> None:
        if warning not in self.warnings:
            self.warnings.append(warning)

    def failed_rules(self) -> list[tuple[Invariant, RuleResult]]:
        return [(inv, self.results[inv.id]) for inv in self.invariants if self.results[inv.id].failed]


POST_EXPERIMENT_RESERVE_S = 20.0  # localize, price, narrate and fix get at least this much of the deadline


def _experiment_budget(settings: Settings, deadline: float | None) -> float:
    """The experiment stage's time: its own cap, but never so long that the later stages miss the deadline."""
    if deadline is None:
        return settings.time_budget_s
    left = deadline - time.perf_counter() - POST_EXPERIMENT_RESERVE_S
    return max(5.0, min(settings.time_budget_s, left))


NOTHING_TESTED = ("nothing was tested: no rule could be built for this workbook, so the absence of findings "
                  "says nothing about its correctness")


def coverage_warnings(layout, model_map, book=None, graph=None) -> list[str]:
    """Say plainly what the audit could not check, so a quiet report is never mistaken for a clean one."""
    period_sheets = [sl for sl in layout.sheets.values() if sl.is_period_sheet]
    if not period_sheets:
        return ["no period header was found (a row of quarters, months, years or dates over the numbers), "
                "so the period rules (row patterns, totals by period, scenario isolation) could not run"]
    out = []
    if book is not None and graph is not None:
        # A valuation or summary sheet laid out as a list, not by period, gets no period rules. Formulas
        # that feed a period sheet are still exercised by the experiments; the ones nothing on a period
        # sheet depends on (a DCF total, a summary) are not, so say where they are (final review M-8).
        names = {sl.sheet for sl in period_sheets}
        feeding: set[str] = set()
        stack = [ref for ref in book.formulas if ref.rsplit("!", 1)[0] in names]
        while stack:
            for p in graph.g.predecessors(stack.pop()):
                if p not in feeding:
                    feeding.add(p)
                    stack.append(p)
        counts: dict[str, int] = {}
        for ref in book.formulas:
            sheet = ref.rsplit("!", 1)[0]
            if sheet not in names and ref not in feeding:
                counts[sheet] = counts.get(sheet, 0) + 1
        if counts:
            listed = ", ".join(f"{s!r} ({n} formula{'s' if n != 1 else ''})" for s, n in sorted(counts.items()))
            out.append(f"formulas outside the period sheets that feed nothing in them were not tested: {listed}; "
                       "review them by hand")
    if not any(k for sl in period_sheets for k in sl.period_kind.values()):
        msg = ("no Actual/Forecast marker was found (a row of A/F flags under the period headers, or suffixes "
               "such as 'FY2025A'), so actuals could not be told apart from forecasts")
        if model_map.scenario_selector:
            msg += f"; the scenario switch ({model_map.scenario_selector}) was not checked against actuals"
        out.append(msg)
    return out


def run_stages_1_to_5(
    path: str | Path,
    *,
    file_name: str | None = None,
    settings: Settings | None = None,
    emit: Emit = _noop,
    verify_engine: bool = True,
    map_fn: Callable[[WorkbookData, DependencyGraph, Layout], tuple[ModelMap, list[str]]] | None = None,
    extra_rules_fn: Callable[[RuleContext, list[Invariant]], tuple[list[Invariant], list[str]]] | None = None,
    deadline: float | None = None,
) -> AuditState:
    settings = settings or get_settings()
    timings: dict[str, float] = {}
    warnings: list[str] = []

    def stage(name: str):
        emit("stage", {"stage": name, "status": "started"})
        return time.perf_counter()

    def done(name: str, t: float, **extra) -> None:
        timings[name] = round(time.perf_counter() - t, 3)
        emit("stage", {"stage": name, "status": "done", "seconds": timings[name], **extra})

    t = stage("parse")
    book = load_workbook(path, file_name)
    warnings += book.warnings
    done("parse", t, sheets=len(book.sheets), formulas=len(book.formulas))

    t = stage("graph")
    graph = build_graph(book)
    layout = detect_layout(book, graph)
    selection = select_engine(book, graph, verify=verify_engine)
    warnings += selection.warnings
    engine = selection.engine
    done("graph", t, nodes=graph.g.number_of_nodes(), edges=graph.g.number_of_edges(), engine=engine.name,
         oracle_checked=selection.oracle_checked, oracle_states=selection.oracle_states)

    t = stage("map")
    if map_fn is not None:
        model_map, map_warnings = map_fn(book, graph, layout)
        warnings += map_warnings
    else:
        model_map = heuristic_map(book, graph, layout)
    warnings += coverage_warnings(layout, model_map, book, graph)
    emit("map", {"line_items": len(model_map.line_items), "periods": len(model_map.periods),
                 "scenario_selector": model_map.scenario_selector, "source": model_map.source})
    done("map", t)

    t = stage("rules")
    ctx = RuleContext(book=book, graph=graph, layout=layout, mm=model_map, engine=engine)
    invariants = generate_template_rules(ctx, warnings)
    if extra_rules_fn is not None:
        extra, rule_warnings = extra_rules_fn(ctx, invariants)
        warnings += rule_warnings
        invariants = invariants + extra
    for inv in invariants:
        emit("rule", {"id": inv.id, "type": inv.type.value, "code": inv.code, "statement": inv.statement,
                      "source": inv.source})
    if not invariants:
        warnings.append(NOTHING_TESTED)
    results = run_static(invariants, ctx)
    done("rules", t, rules=len(invariants))

    t = stage("experiment")

    def on_progress(p: Progress) -> None:
        emit("progress", {"experiments": p.experiments, "passed": p.passed, "failed": p.failed,
                          "rate_per_s": round(p.rate_per_s, 1), "rules_done": p.rules_done,
                          "rules_total": p.rules_total})

    def on_rule_done(inv: Invariant, res: RuleResult) -> None:
        emit("rule_result", {"id": inv.id, "failed": res.failed, "error": res.error,
                             "experiments": res.experiments_run,
                             "experiments_failed": res.experiments_failed,
                             "static_violations": len(res.static_violations)})

    results, stats = run_experiments(
        invariants, ctx, seed=settings.seed, max_experiments=settings.max_experiments,
        time_budget_s=_experiment_budget(settings, deadline), results=results,
        on_progress=on_progress, on_rule_done=on_rule_done)
    errored = [inv.id for inv in invariants if results[inv.id].error]
    if errored:
        warnings.append(f"{len(errored)} rule{'s' if len(errored) != 1 else ''} could not be evaluated "
                        f"({', '.join(errored[:5])}{' and more' if len(errored) > 5 else ''}); "
                        "they are not counted as passed")
    if stats.stopped_by_time:
        warnings.append(f"time budget reached after {stats.experiments_run} experiments; "
                        "remaining experiments were not run")
    done("experiment", t, experiments=stats.experiments_run, failed=stats.experiments_failed,
         rate_per_s=round(stats.rate_per_s, 1))

    return AuditState(book=book, graph=graph, layout=layout, engine=engine, model_map=model_map, ctx=ctx,
                      invariants=invariants, results=results, stats=stats, warnings=warnings, timings=timings,
                      deadline=deadline)
