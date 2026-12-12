"""Stage 6 — localize rule failures to culprit cells and group them into findings (spec §8.6).

1. Static checks (I1, I2, I7, I8, I9 on the baseline) already point at the cell that is wrong, so their
   cells are culprits as they stand. The balance identity (I10) is a symptom: it is merged into a
   culprit in the same column when there is one.
2. Dynamic violations spread downstream, so only *roots* are culprits: a violating cell none of whose
   precedents (transitively) violated anything. Every other violation is attached, as a consequence,
   to the roots upstream of it.
3. Each culprit is classified by the fast paths first (invisible hardcode, short range, scenario leak),
   then pattern break, broken link, roll-up, sign, direction; each class has its own fix.
4. Culprits of one class in one row are one finding (B1's eight forecast totals, B3's four actuals).
5. The trace runs one failing experiment on the model and on the fixed copy: the expected delta at
   every step is what the fixed model does, the observed delta is what this model does.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from abattoir.engine import CompiledEngine, EngineBase, Unsupported, XLError, as_float
from abattoir.formula import CellRef, FormulaError, parse, references
from abattoir.mapper import scenario_label, selector_value
from abattoir.models import Fix, Invariant, InvariantType, TraceStep, Violation
from abattoir.patch import cached_patched_engine
from abattoir.pipeline import AuditState
from abattoir.refs import col_letter, coords, quote_sheet, sort_key
from abattoir.rules.library import _translate

T = InvariantType
STATIC_CULPRIT_TYPES = {T.ROW_CONSISTENCY, T.RANGE_COMPLETENESS, T.ADDITIVITY, T.ROLLUP, T.SIGN_RANGE}
FIX_KIND = {"short_range": "extend_range", "incomplete_total": "extend_range", "rollup_range": "extend_range",
            "invisible_hardcode": "restore_formula", "hardcode": "restore_formula",
            "pattern_break": "restore_formula", "broken_link": "restore_formula",
            "scenario_leak": "remove_scenario_link"}
TRACE_MAX = 9  # steps shown before the culprit are trimmed to the input plus the nearest ones


@dataclass
class Hit:
    inv: Invariant
    violation: Violation
    experiment: Any = None  # models.Experiment for dynamic violations

    @property
    def ref(self) -> str:
        return self.violation.ref


@dataclass
class Candidate:
    """A finding before pricing and narration."""

    kind: str
    culprit: str
    cells: list[str]
    hits: list[Hit]
    fix: Fix | None = None
    title: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    trace: list[TraceStep] = field(default_factory=list)
    declared: bool = False
    patched: EngineBase | None = None  # engine over the fixed copy, reused by pricing

    @property
    def invariant_ids(self) -> list[str]:
        return sorted({h.inv.id for h in self.hits})

    @property
    def dynamic(self) -> bool:
        return any(h.experiment is not None for h in self.hits)


# ----------------------------------------------------------------------------- helpers


def _content(state: AuditState, ref: str):
    return state.book.formulas.get(ref, state.book.constants.get(ref))


def _row_pattern(state: AuditState, ref: str) -> tuple[str | None, int, int]:
    """(exemplar cell of the row's majority formula pattern, its count, group size) for ``ref``'s period kind."""
    sheet, row, _ = coords(ref)
    kind = state.layout.period_kind(ref)
    group = [c for c in state.layout.row_cells(sheet, row)
             if c != ref and state.layout.period_kind(c) == kind and c in state.book.formulas
             and state.layout.cells[c].r1c1 is not None]
    counts: dict[str, list[str]] = {}
    for c in group:
        counts.setdefault(state.layout.cells[c].r1c1, []).append(c)
    if not counts:
        return None, 0, len(group)
    cells = max(counts.values(), key=len)
    return cells[0], len(cells), len(group) + 1


def _restored_formula(state: AuditState, ref: str) -> str | None:
    """The row's majority formula translated to ``ref`` (needs a clear majority of same-kind siblings)."""
    exemplar, n, size = _row_pattern(state, ref)
    if exemplar is None or n < 2 or n * 2 < size:
        return None
    formula = _translate(state.book.formulas[exemplar], exemplar, ref, state.layout)
    if formula is None or _reads_outside_periods(state, formula, ref):
        return None
    return formula


def _reads_outside_periods(state: AuditState, formula: str, ref: str) -> bool:
    """The copied formula reads its own sheet left of the first period through a relative reference (the
    label column): copying a roll-forward to the first period gives =A8, never a sensible fix (H-3)."""
    sheet = coords(ref)[0]
    sl = state.layout.sheets.get(sheet)
    first = sl.first_period_col if sl else None
    if first is None:
        return False
    try:
        node = parse(formula, sheet, state.book.parse_context())
    except FormulaError:
        return True
    for r in references(node):
        rsheet, lo = (coords(r.ref)[0], coords(r.ref)[2]) if isinstance(r, CellRef) else (r.sheet, r.c1)
        relative = not r.text.rpartition("!")[2].startswith("$")  # $B$3 is an input, wherever it sits
        if rsheet == sheet and lo < first and relative:
            return True
    return False


def _sum_formula(cells: list[str]) -> str:
    """=SUM over cells of one column on one sheet, merging consecutive rows into ranges."""
    sheet = cells[0].rsplit("!", 1)[0]
    rows = sorted(coords(c)[1] for c in cells)
    col = col_letter(coords(cells[0])[2])
    runs, start = [], rows[0]
    for a, b in zip(rows, rows[1:] + [None]):
        if b != a + 1:
            runs.append(f"{col}{start}" if start == a else f"{col}{start}:{col}{a}")
            start = b
    del sheet
    return f"=SUM({','.join(runs)})"


def _summed_rows(node, sheet: str, col: int) -> set[int] | None:
    """Rows a pure sum adds up (SUM over same-column ranges, or a + chain of same-column cells).
    None when the formula does anything else (a scale, a subtraction, a term from another sheet)."""
    from abattoir.formula import Binary, Call, CellRef, RangeRef

    if isinstance(node, CellRef):
        s, r, c = coords(node.ref)
        return {r} if s == sheet and c == col else None
    if isinstance(node, RangeRef):
        return set(range(node.r1, node.r2 + 1)) if node.sheet == sheet and node.c1 == node.c2 == col else None
    if isinstance(node, Binary) and node.op == "+":
        a, b = _summed_rows(node.left, sheet, col), _summed_rows(node.right, sheet, col)
        return a | b if a is not None and b is not None else None
    if isinstance(node, Call) and node.name == "SUM" and node.args:
        rows: set[int] = set()
        for arg in node.args:
            got = _summed_rows(arg, sheet, col)
            if got is None:
                return None
            rows |= got
        return rows
    return None


def _extended_total(state: AuditState, cell: str, kids: list[str]) -> str | None:
    """The total with its missing lines added, when it is a pure sum of lines in its own column.

    Any other formula (``/1000``, ``-Discounts``, ``+Other!X``) gets no automatic fix: rewriting it as a
    plain SUM of the lines the labels suggest would drop terms the modeller meant (audit B-11).
    """
    sheet, _, col = coords(cell)
    node = state.graph.asts.get(cell)
    rows = _summed_rows(node, sheet, col) if node is not None else None
    if rows is None:
        return None
    wanted = rows | {coords(k)[1] for k in kids}
    if wanted == rows:
        return None
    return _sum_formula([f"{sheet}!{col_letter(col)}{r}" for r in sorted(wanted)])


def _sum_over(cells: list[str], home_sheet: str) -> str:
    """=SUM over cells of one row (possibly on another sheet), as one range when consecutive."""
    sheet = cells[0].rsplit("!", 1)[0]
    _, row, c0 = coords(cells[0])
    cols = [coords(c)[2] for c in cells]
    prefix = "" if sheet == home_sheet else quote_sheet(sheet) + "!"
    if cols == list(range(c0, c0 + len(cols))) and all(coords(c)[1] == row for c in cells):
        return f"=SUM({prefix}{col_letter(c0)}{row}:{col_letter(cols[-1])}{row})"
    return "=SUM(" + ",".join(prefix + c.rsplit("!", 1)[1] for c in cells) + ")"


def _periods_text(state: AuditState, cells: list[str]) -> str:
    periods = [p for p in (state.layout.period(c) for c in cells) if p]
    if not periods:
        return ""
    return periods[0] if len(periods) == 1 or periods[0] == periods[-1] else f"{periods[0]}–{periods[-1]}"


def _label(state: AuditState, ref: str) -> str:
    return state.layout.row_label(ref) or ref


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


# ----------------------------------------------------------------------------- stage 6


def collect_hits(state: AuditState) -> list[Hit]:
    hits: list[Hit] = []
    for inv, res in state.failed_rules():
        hits += [Hit(inv, v) for v in res.static_violations]
        hits += [Hit(inv, v, e) for e in res.failed_experiments for v in e.violations]
    return hits


def localize(state: AuditState) -> list[Candidate]:
    graph = state.graph
    hits = collect_hits(state)
    static_culprits = {h.ref for h in hits if h.experiment is None and h.inv.type in STATIC_CULPRIT_TYPES}
    # The balance identity is checked at the assets cell, which is rarely where the error is: a symptom only.
    dynamic_bad = {h.ref for h in hits if h.experiment is not None and h.inv.type != T.BALANCE}
    suspicious = static_culprits | dynamic_bad
    roots = set(static_culprits)
    roots |= {r for r in dynamic_bad - static_culprits if not (graph.ancestors(r) & suspicious)}

    # Each root starts with the hits on its own cell; every other hit is a consequence of some root upstream.
    own: dict[str, list[Hit]] = {r: [] for r in roots}
    consequences: list[tuple[Hit, list[str]]] = []
    orphans: list[Hit] = []
    for h in hits:
        if h.ref in own:
            own[h.ref].append(h)
            continue
        owners = [r for r in roots if h.ref in graph.descendants(r)]
        if owners:
            consequences.append((h, owners))
        else:
            orphans.append(h)

    # Classify and group culprits of one class in one row.
    groups: dict[tuple[str, str, int], list[str]] = {}
    for r in sorted(roots, key=sort_key):
        sheet, row, _ = coords(r)
        groups.setdefault((_classify(state, r, own[r]), sheet, row), []).append(r)
    candidates: list[Candidate] = []
    group_of: dict[str, Candidate] = {}
    for (kind, _, _), cells in groups.items():
        cells.sort(key=sort_key)
        cand = Candidate(kind=kind, culprit=cells[0], cells=cells, hits=_dedupe([h for c in cells for h in own[c]]))
        candidates.append(cand)
        group_of.update({c: cand for c in cells})
    for cand in candidates:
        _build_fix(state, cand)

    # A consequence belongs to the root whose fix changes how that cell behaves in the failing experiment
    # (restoring H6's formula makes the silent gross-profit cell respond; widening B1's total does not).
    # Static consequences, or no decisive fix, fall back to the nearest root.
    runs: dict[int, dict] = {}
    for h, owners in consequences:
        chosen = [r for r in owners if h.experiment is not None and _fix_explains(state, group_of[r], h, runs)]
        if not chosen:
            dist = {r: len(graph.shortest_path(r, h.ref) or ()) for r in owners}
            chosen = [r for r in owners if dist[r] == min(dist.values())]
        for cand in {id(group_of[r]): group_of[r] for r in chosen}.values():
            cand.hits.append(h)

    # Balance-identity symptoms with no culprit upstream: merge into a culprit in the same column on one
    # of the identity's rows, else report at the assets cell.
    for h in orphans:
        if h.inv.type == T.BALANCE:
            rows = {int(i.rsplit("!", 1)[1]) for i in (h.inv.params.get("liabilities"), h.inv.params.get("equity")) if i}
            sheet, _, col = coords(h.ref)
            home = next((c for c in candidates for cell in c.cells
                         if coords(cell)[0] == sheet and coords(cell)[2] == col and coords(cell)[1] in rows), None)
            if home:
                home.hits.append(h)
                continue
            extra = Candidate(kind="balance_break", culprit=h.ref, cells=[h.ref], hits=[h])
        else:
            extra = Candidate(kind="other", culprit=h.ref, cells=[h.ref], hits=[h])
        _build_fix(state, extra)
        candidates.append(extra)

    candidates += _declared_breaks(state)
    for c in candidates:
        c.hits = _dedupe(c.hits)
        _describe(state, c)
        c.trace = [] if c.declared else build_trace(state, c)
    return sorted(candidates, key=lambda c: sort_key(c.culprit))


LOCALIZE_RESERVE_S = 10.0  # leave this much of the audit deadline for pricing, narration and the fix file


def _fix_explains(state: AuditState, cand: Candidate, h: Hit, runs: dict[int, dict]) -> bool:
    if cand.patched is None:
        return False
    if state.over_deadline(LOCALIZE_RESERVE_S):
        # Out of time: the caller falls back to the nearest culprit upstream instead of re-running (M-6).
        state.note("time budget reached while attributing symptoms to culprits: the remaining symptoms were "
                   "assigned to the nearest culprit upstream instead of being re-checked by experiment")
        return False
    pert = dict(h.experiment.perturbation)
    key = id(h.experiment)
    if key not in runs:
        runs[key] = state.engine.run(pert)
    cur_d = _delta(runs[key], state.engine.baseline, h.ref)
    fix_d = _delta(cand.patched.run(pert), cand.patched.baseline, h.ref)
    return cur_d is not None and fix_d is not None and not state.ctx.close(h.ref, cur_d, fix_d)


def _delta(after: dict, before: dict, ref: str) -> float | None:
    a, b = as_float(after.get(ref)), as_float(before.get(ref))
    return None if a is None or b is None else a - b


def _dedupe(hits: list[Hit]) -> list[Hit]:
    seen, out = set(), []
    for h in hits:
        key = (h.inv.id, h.ref, id(h.experiment))
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out


def _classify(state: AuditState, ref: str, hits: list[Hit]) -> str:
    own = {h.inv.type for h in hits if h.ref == ref}
    static_own = {h.inv.type for h in hits if h.ref == ref and h.experiment is None}
    book = state.book
    if ref not in book.formulas and ref in book.constants and _restored_formula(state, ref):
        return "invisible_hardcode" if _formula_equals_constant(state, ref) else "hardcode"
    if T.RANGE_COMPLETENESS in static_own:
        return "short_range"
    if T.ADDITIVITY in static_own and _total_children(state, hits, ref):
        return "incomplete_total"
    if T.SCENARIO_ISOLATION in own and ref in book.formulas and _reads_scenario_directly(state, ref):
        return "scenario_leak"
    if T.ROW_CONSISTENCY in static_own:
        return "pattern_break"
    if T.ROLLUP in own:
        return "rollup_range"
    if T.SIGN_RANGE in own:
        return "sign_violation"
    if T.MONOTONIC in own:
        return "wrong_direction"
    if T.PROPAGATION in own and ref in book.formulas and _restored_formula(state, ref) and \
            state.layout.cells[ref].r1c1 != state.layout.cells[_row_pattern(state, ref)[0]].r1c1:
        return "broken_link"
    return "other"


def _reads_scenario_directly(state: AuditState, ref: str) -> bool:
    """An actual-period formula that reaches the scenario selector through a precedent outside the actual
    periods (B11 reads the scenario multiplier). A margin cell that only reads leaked actuals is a
    consequence of the leak, not a leak."""
    selector = state.model_map.scenario_selector
    if not selector or state.layout.period_kind(ref) != "actual":
        return False
    for p in state.graph.precedents(ref):
        if p == selector or (state.layout.period_kind(p) != "actual" and selector in state.graph.ancestors(p)):
            return True
    return False


def _formula_equals_constant(state: AuditState, ref: str) -> bool:
    formula = _restored_formula(state, ref)
    value = None
    if isinstance(state.engine, CompiledEngine):
        # The cell is a typed number now, so nothing upstream depends on it: its formula's value is the
        # formula over today's baseline. No need to rebuild the whole model for one cell (perf).
        try:
            value = state.engine.evaluate_formula(parse(formula, coords(ref)[0], state.book.parse_context()))
        except (FormulaError, Unsupported):
            value = None
    if value is None:
        value = cached_patched_engine(state, {ref: formula}).baseline.get(ref)
    a, b = as_float(value), as_float(state.book.constants[ref])
    if a is None or b is None:
        return False  # the formula gives an error or text there: it cannot equal the typed number
    return state.ctx.close(ref, a, b)


def _total_children(state: AuditState, hits: list[Hit], ref: str) -> list[str]:
    inv = next((h.inv for h in hits if h.ref == ref and h.inv.type == T.ADDITIVITY), None)
    if inv is None:
        return []
    col = coords(ref)[2]
    return [state.ctx.cell_in_row(c, col) for c in inv.params.get("children", [])
            if state.ctx.exists(state.ctx.cell_in_row(c, col))]


def _declared_breaks(state: AuditState) -> list[Candidate]:
    """Info findings: one-time rows the rules deliberately exempted (the decoy, §9.3)."""
    out = []
    for li in state.model_map.line_items:
        if not li.declared_break:
            continue
        cells = [c for c in state.ctx.item_cells(li.id)
                 if c in state.book.constants and (as_float(state.book.constants[c]) or 0) != 0]
        if cells:
            out.append(Candidate(kind="declared_break", culprit=cells[0], cells=cells, hits=[], declared=True))
    return out


# ----------------------------------------------------------------------------- fixes and descriptions


def _build_fix(state: AuditState, c: Candidate) -> None:
    edits: dict[str, str | float] = {}
    if c.kind in ("invisible_hardcode", "hardcode", "pattern_break", "broken_link"):
        for cell in c.cells:
            f = _restored_formula(state, cell)
            if f:
                edits[cell] = f
    elif c.kind == "short_range":
        children = next(h.inv.params["children"] for h in c.hits if h.inv.type == T.RANGE_COMPLETENESS)
        for cell in c.cells:
            col = coords(cell)[2]
            kids = [state.ctx.cell_in_row(k, col) for k in children]
            edits[cell] = _sum_formula([k for k in kids if state.ctx.exists(k)])
    elif c.kind == "incomplete_total":
        for cell in c.cells:
            kids = _total_children(state, c.hits, cell)
            fixed = _extended_total(state, cell, kids) if kids else None
            if fixed:
                edits[cell] = fixed
    elif c.kind == "rollup_range":
        inv = next(h.inv for h in c.hits if h.inv.type == T.ROLLUP)
        for cell in c.cells:
            quarters = inv.params["map"].get(cell)
            if quarters and not inv.params.get("stock"):
                edits[cell] = _sum_over(quarters, cell.rsplit("!", 1)[0])
    elif c.kind == "scenario_leak":
        values = _base_scenario_values(state)
        for cell in c.cells:
            v = as_float(values.get(cell))
            if v is not None:
                edits[cell] = v
    if not edits:
        return
    patched = cached_patched_engine(state, edits)
    broken = _cells_broken_by(state, patched)
    if broken:
        # A fix that leaves #VALUE! (or text) where the model had numbers is worse than none, and its
        # impact cannot be measured; report the finding for review instead (final review H-4).
        ref, value = broken[0]
        more = f" and {len(broken) - 1} more" if len(broken) > 1 else ""
        c.evidence["fix_withheld"] = (f"The formula the pattern suggests would leave {ref} as {value}{more}, "
                                      "so no automatic fix is offered.")
        return
    culprit = c.culprit if c.culprit in edits else next(iter(edits))
    c.fix = Fix(ref=culprit, before=_content(state, culprit), after=edits[culprit],
                kind=FIX_KIND.get(c.kind, "other"), cells=list(edits), edits=edits)
    c.patched = patched


def _cells_broken_by(state: AuditState, patched: EngineBase) -> list[tuple[str, str]]:
    """Cells that held a number before the fix and hold an error, text, a TRUE/FALSE or a blank after it,
    worst first: under the saved state and under every scenario value (second review L2)."""
    states = [(state.engine.baseline, patched.baseline)]
    mm = state.model_map
    if mm.scenario_selector:
        saved = scenario_label(state.book.constants.get(mm.scenario_selector))
        for label in mm.scenario_values:
            if label == saved:
                continue
            pert = {mm.scenario_selector: selector_value(state.book, mm.scenario_selector, label)}
            try:
                states.append((state.engine.run(pert), patched.run(pert)))
            except Exception:  # noqa: BLE001 - this scenario cannot be recalculated: judged on the others
                continue
    found: dict[str, str] = {}
    for before_values, after_values in states:
        for ref, before in before_values.items():
            if ref in found or not isinstance(before, (int, float)) or isinstance(before, bool):
                continue
            after = after_values.get(ref)
            if isinstance(after, XLError):
                found[ref] = after.code
            elif isinstance(after, str) and as_float(after) is None:
                found[ref] = f'the text "{after[:30]}"'
            elif isinstance(after, bool):
                found[ref] = str(after).upper()
            elif after is None and ref in after_values:
                found[ref] = "blank"
    return sorted(found.items(), key=lambda rv: coords(rv[0]))


def base_scenario(state: AuditState) -> str | None:
    mm = state.model_map
    if not mm.scenario_selector:
        return None
    named = next((v for v in mm.scenario_values if v.strip().lower() == "base"), None)
    return named or scenario_label(state.book.constants.get(mm.scenario_selector))


def _base_scenario_values(state: AuditState) -> dict:
    mm, base = state.model_map, base_scenario(state)
    saved = state.book.constants.get(mm.scenario_selector)
    if base is None or scenario_label(saved) == base:
        return state.engine.baseline
    return state.engine.run({mm.scenario_selector: selector_value(state.book, mm.scenario_selector, base)})


def _describe(state: AuditState, c: Candidate) -> None:
    label = _label(state, c.culprit)
    periods = _periods_text(state, c.cells)
    ev: dict[str, Any] = {"kind": c.kind, "culprit": c.culprit, "cells": c.cells, "line_item": label,
                          "periods": periods, "rules": sorted({h.inv.type.value for h in c.hits})}
    if c.fix:
        ev["formula_before"] = c.fix.before
        ev["formula_after"] = c.fix.after
    if "fix_withheld" in c.evidence:
        ev["fix_withheld"] = c.evidence["fix_withheld"]
    if c.kind == "short_range":
        children = next(h.inv.params["children"] for h in c.hits if h.inv.type == T.RANGE_COMPLETENESS)
        col = coords(c.culprit)[2]
        kids = [state.ctx.cell_in_row(k, col) for k in children]
        covered = set()
        for r in state.graph.ranges_read(c.culprit):
            covered |= {cell for cell in r.cells()}
        covered |= set(state.graph.precedents(c.culprit))
        missing = [k for k in kids if k not in covered and state.ctx.exists(k)]
        ev["missing_children"] = missing
        ev["missing_labels"] = [_label(state, m) for m in missing]
        c.title = f"{label} leaves out {_join(ev['missing_labels'])} ({periods})"
    elif c.kind in ("invisible_hardcode", "hardcode"):
        ev["typed_value"] = as_float(state.book.constants.get(c.culprit))
        if c.patched:
            ev["formula_value"] = as_float(c.patched.baseline.get(c.culprit))
        what = "a typed number equal to its formula's result" if c.kind == "invisible_hardcode" else "a typed number"
        c.title = f"{label} {periods} is {what}, not a formula"
    elif c.kind == "scenario_leak":
        ev["scenario_selector"] = state.model_map.scenario_selector
        c.title = f"{label} actuals ({periods}) move with the scenario switch"
    elif c.kind == "pattern_break":
        c.title = f"{label} {periods} breaks the row's formula pattern"
    elif c.kind == "broken_link":
        c.title = f"{label} {periods} does not respond to its drivers"
    elif c.kind == "incomplete_total":
        c.title = f"{label} ({periods}) does not add up its lines"
    elif c.kind == "rollup_range":
        c.title = f"{label} {periods} does not roll up all four quarters"
    elif c.kind == "sign_violation":
        c.title = f"{label} ({periods}) breaks its sign or range limit"
    elif c.kind == "wrong_direction":
        c.title = f"{label} ({periods}) moves the wrong way when a driver changes"
    elif c.kind == "balance_break":
        c.title = f"The balance sheet does not balance ({periods})"
    elif c.kind == "declared_break":
        ev["typed_values"] = [as_float(state.book.constants.get(x)) for x in c.cells]
        c.title = f"{label}: one-time item in {periods}, exempt from pattern rules"
    else:
        c.title = f"{label} {periods} fails {_join(ev['rules']) if ev['rules'] else 'a rule'}"
    c.evidence = ev


# ----------------------------------------------------------------------------- trace


def _pick_experiment(state: AuditState, c: Candidate):
    dynamic = [h for h in c.hits if h.experiment is not None]
    if not dynamic:
        return None, None
    key_cells = {x for cells in state.model_map.key_metrics.values() for x in cells}
    for pick in (lambda h: h.ref == c.culprit, lambda h: h.ref in c.cells, lambda h: h.ref in key_cells, lambda h: True):
        h = next((h for h in dynamic if pick(h)), None)
        if h:
            return h.experiment, h.ref
    return None, None


def _downstream_target(state: AuditState, c: Candidate, hit_ref: str | None) -> str | None:
    desc = state.graph.descendants(c.culprit)
    period = state.layout.period(c.culprit)
    for name in ("EBITDA", "Revenue", "Gross Profit", "Net Income", "ARR"):
        for cell in state.model_map.key_metrics.get(name, []):
            if cell in desc and (period is None or state.layout.period(cell) == period):
                return cell
    return hit_ref if hit_ref and hit_ref in desc else None


def build_trace(state: AuditState, c: Candidate) -> list[TraceStep]:
    exp, hit_ref = _pick_experiment(state, c)
    pert = dict(exp.perturbation) if exp else {}
    base = state.engine.baseline
    cur = state.engine.run(pert) if pert else base
    fixed_base = c.patched.baseline if c.patched else None
    fixed = (c.patched.run(pert) if pert else fixed_base) if c.patched else None

    path_in: list[str] = []
    for i in pert:
        p = state.graph.shortest_path(i, c.culprit)
        if p is None and c.patched is not None:  # a pasted value has no precedents; its formula does
            p = c.patched.graph.shortest_path(i, c.culprit)  # type: ignore[attr-defined]
        if p and (not path_in or len(p) < len(path_in)):
            path_in = p
    if len(path_in) > TRACE_MAX:
        path_in = [path_in[0]] + path_in[-(TRACE_MAX - 1):]
    path_in = path_in[:-1] if path_in else []
    target = _downstream_target(state, c, hit_ref)
    path_out = (state.graph.shortest_path(c.culprit, target) or [c.culprit])[1:] if target else []

    steps: list[TraceStep] = []
    for ref in path_in + [c.culprit] + path_out:
        b, p = as_float(base.get(ref)), as_float(cur.get(ref))
        step = TraceStep(ref=ref, label=state.layout.describe(ref), formula=state.book.formulas.get(ref),
                         base_value=b, perturbed_value=p,
                         observed_delta=None if b is None or p is None else p - b,
                         status="diverged" if ref == c.culprit else ("ok" if ref in path_in else "context"))
        if ref not in state.book.formulas and isinstance(base.get(ref), str):
            step.formula = f"{base.get(ref)} → {cur.get(ref)}"  # the scenario switch, as text
        if fixed is not None and fixed_base is not None:
            fb, fp = as_float(fixed_base.get(ref)), as_float(fixed.get(ref))
            if fb is not None and fp is not None:
                step.expected_delta = fp - fb
        steps.append(step)
    return steps


def kind_words(kind: str) -> str:
    return re.sub("_", " ", kind)
