"""Stage 7 — price each finding by applying its fix to a copy and recalculating (spec §8.7).

Severity, exactly as implemented (D-022):
  high    a key metric moves by >= 0.5% in the scenario the file was saved in, or the fix changes any
          actual-period value under any scenario (history must not depend on the fix or the scenario);
  medium  no impact in the saved scenario but some in another (latent), or the cell failed under
          experiments; findings that cannot be fixed automatically but are definite errors (a sign or
          range break, a driver moving the wrong way, an unbalanced balance sheet) are also medium;
  low     a pattern break with no measured impact;
  info    a declared one-time item.
The worst-case scenario is the one with the largest headline swing; an exact tie goes to the scenario
in which the error flatters EBITDA (makes it look better than the corrected model).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from abattoir.engine import EngineBase, as_float
from abattoir.localize import Candidate
from abattoir.mapper import is_stock_label, scenario_label, selector_value
from abattoir.models import Impact
from abattoir.pipeline import AuditState

HIGH_PCT = 0.005
HEADLINE_ORDER = ("EBITDA", "Revenue", "Gross Profit", "Net Income", "ARR")
UNFIXABLE_MEDIUM = {"sign_violation", "wrong_direction", "balance_break"}


@dataclass
class Pricing:
    impacts: list[Impact] = field(default_factory=list)
    severity: str = "low"
    worst_scenario: str | None = None
    latent: bool = False
    headline: Impact | None = None
    actual_changes: list[str] = field(default_factory=list)  # actual-period cells the fix changes
    scenarios: list[str] = field(default_factory=list)


def fiscal_year(period: str | None) -> str | None:
    if not period:
        return None
    if period.startswith("FY"):
        return period
    m = re.search(r"(\d{4})", period)
    return f"FY{m.group(1)}" if m else None


def _scenario_values(state: AuditState, engine: EngineBase, scenario: str | None, cache: dict) -> dict:
    mm = state.model_map
    key = (id(engine), scenario)
    if key not in cache:
        saved = state.book.constants.get(mm.scenario_selector) if mm.scenario_selector else None
        if scenario is None or scenario_label(saved) == scenario:
            cache[key] = engine.baseline
        else:
            cache[key] = engine.run({mm.scenario_selector: selector_value(state.book, mm.scenario_selector, scenario)})
    return cache[key]


def metric_impacts(state: AuditState, current: dict, corrected: dict, scenario: str) -> list[Impact]:
    """Per-period and per-fiscal-year differences of every key metric, current minus corrected."""
    out: list[Impact] = []
    for name, cells in state.model_map.key_metrics.items():
        stock = is_stock_label(name)
        years: dict[str, list[tuple[float, float]]] = {}
        all_annual = all((state.layout.period(c) or "").startswith("FY") for c in cells)
        for c in cells:
            cur, cor = as_float(current.get(c)), as_float(corrected.get(c))
            if cur is None or cor is None:
                continue
            period = state.layout.period(c) or c
            if not all_annual:
                _add(out, state, c, name, period, scenario, cur, cor)
            fy = fiscal_year(period)
            if fy:
                years.setdefault(fy, []).append((cur, cor))
        for fy, pairs in years.items():
            cur = pairs[-1][0] if stock else sum(p[0] for p in pairs)
            cor = pairs[-1][1] if stock else sum(p[1] for p in pairs)
            _add(out, state, cells[0], name, fy, scenario, cur, cor)
    return out


def _add(out: list[Impact], state: AuditState, ref: str, metric: str, period: str, scenario: str,
         cur: float, cor: float) -> None:
    if state.ctx.close(ref, cur, cor):
        return
    delta = cur - cor
    out.append(Impact(metric=metric, period=period, scenario=scenario, current=cur, corrected=cor, delta=delta,
                      delta_pct=delta / abs(cor) if cor else None))


def price(state: AuditState, cand: Candidate) -> Pricing:
    mm = state.model_map
    saved = scenario_label(state.book.constants.get(mm.scenario_selector)) if mm.scenario_selector else "Saved"
    scenarios = list(mm.scenario_values) if mm.scenario_selector and mm.scenario_values else [saved]
    pricing = Pricing(scenarios=scenarios)
    if cand.declared:
        pricing.severity = "info"
        return pricing
    if cand.patched is None:
        pricing.severity = "medium" if cand.kind in UNFIXABLE_MEDIUM or cand.dynamic and cand.kind != "other" else "low"
        return pricing

    cache: dict = {}
    actual_cells = [c for c in cand.patched.baseline if state.layout.period_kind(c) == "actual"]
    changed: set[str] = set()
    for s in scenarios:
        sel = s if mm.scenario_selector else None
        cur = _scenario_values(state, state.engine, sel, cache)
        fix = _scenario_values(state, cand.patched, sel, cache)
        pricing.impacts += metric_impacts(state, cur, fix, s)
        for c in actual_cells:
            a, b = as_float(cur.get(c)), as_float(fix.get(c))
            if a is not None and b is not None and not state.ctx.close(c, a, b):
                changed.add(c)
    pricing.actual_changes = sorted(changed)

    now = [i for i in pricing.impacts if i.scenario == saved]
    now_pct = max((abs(i.delta_pct) if i.delta_pct is not None else float("inf") for i in now), default=0.0)
    unconfirmed = (cand.kind == "pattern_break" and not cand.dynamic
                   and state.layout.period_kind(cand.culprit) is None)
    if (now_pct >= HIGH_PCT or changed) and not unconfirmed:
        pricing.severity = "high"
    elif pricing.impacts or cand.dynamic:
        # A formula that differs from its row on a sheet without Actual/Forecast markers, with no
        # experiment behind it, may be history by design: at most Medium (final review H-3).
        pricing.severity = "medium"
    else:
        pricing.severity = "low"
    pricing.latent = not now and bool(pricing.impacts)
    pricing.worst_scenario = _worst_scenario(pricing.impacts, scenarios)
    pricing.headline = _headline(state, cand, pricing.impacts, saved if now else (pricing.worst_scenario or saved))
    return pricing


def _swing(impacts: list[Impact]) -> float:
    fy = [i for i in impacts if i.period.startswith("FY")] or impacts
    return max((abs(i.delta) for i in fy), default=0.0)


def _worst_scenario(impacts: list[Impact], scenarios: list[str]) -> str | None:
    if not impacts:
        return None

    def flatters(s: str) -> bool:  # the error makes EBITDA (or the first metric) look better than it is
        rows = [i for i in impacts if i.scenario == s and i.period.startswith("FY")]
        for name in HEADLINE_ORDER:
            picked = [i for i in rows if i.metric == name]
            if picked:
                return max(picked, key=lambda i: abs(i.delta)).delta > 0
        return False

    ranked = sorted(scenarios, key=lambda s: (-round(_swing([i for i in impacts if i.scenario == s]), 2),
                                              not flatters(s), scenarios.index(s)))
    return ranked[0] if _swing([i for i in impacts if i.scenario == ranked[0]]) > 0 else None


def _headline(state: AuditState, cand: Candidate, impacts: list[Impact], scenario: str) -> Impact | None:
    """The one number a reader sees first: in the saved scenario when the error shows there (else the worst
    case), on the key metric closest downstream of the culprit, for the culprit's own fiscal year when
    that year is affected (else the year with the largest swing)."""
    rows = [i for i in impacts if i.scenario == scenario]
    fy = [i for i in rows if i.period.startswith("FY")] or rows
    if not fy:
        return None
    metrics = sorted({i.metric for i in fy}, key=lambda m: (_distance(state, cand.culprit, m), _order(m)))
    picked = [i for i in fy if i.metric == metrics[0]]
    own_year = fiscal_year(state.layout.period(cand.culprit))
    same_year = [i for i in picked if i.period == own_year]
    return same_year[0] if same_year else max(picked, key=lambda i: abs(i.delta))


def _order(metric: str) -> int:
    return HEADLINE_ORDER.index(metric) if metric in HEADLINE_ORDER else len(HEADLINE_ORDER)


def _distance(state: AuditState, culprit: str, metric: str) -> int:
    lengths = [len(p) for c in state.model_map.key_metrics.get(metric, [])
               if (p := state.graph.shortest_path(culprit, c))]
    return min(lengths, default=10**6)


def combined_impacts(state: AuditState, edits: dict) -> list[Impact]:
    """Key-metric impacts of several fixes applied together, measured on one patched copy.

    Fixes can interact (a range fix and a hardcode fix on the same total), so the combined effect is
    recalculated rather than summed from the per-finding figures.
    """
    from abattoir.patch import cached_patched_engine

    if not edits:
        return []
    mm = state.model_map
    saved = scenario_label(state.book.constants.get(mm.scenario_selector)) if mm.scenario_selector else "Saved"
    scenarios = list(mm.scenario_values) if mm.scenario_selector and mm.scenario_values else [saved]
    patched = cached_patched_engine(state, edits)
    cache: dict = {}
    out: list[Impact] = []
    for s in scenarios:
        sel = s if mm.scenario_selector else None
        out += metric_impacts(state, _scenario_values(state, state.engine, sel, cache),
                              _scenario_values(state, patched, sel, cache), s)
    return out
