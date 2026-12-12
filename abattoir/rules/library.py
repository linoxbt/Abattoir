"""The invariant library (spec §8.4): how each rule type is checked.

Each checker may implement
  static(inv, ctx)                    -> violations found without recalculating
  plan(inv, ctx, rng, n)              -> up to n perturbations {cell: new value}
  natural(inv, ctx)                   -> how many distinct experiments the rule has
  outputs(inv, ctx)                   -> cells the engine must compute for this rule
  evaluate(inv, ctx, pert, values)    -> violations for one experiment

Tolerances (§8.4): relative 1e-6 with an absolute floor of 0.005 currency units.
Checkers never invent numbers: observed values come from the engine, expected
values from the rule applied to engine values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Protocol

import numpy as np

from abattoir.engine import EngineBase, Value, as_float
from abattoir.formula import Call, CellRef, RangeRef
from abattoir.graph import DependencyGraph
from abattoir.ingest import WorkbookData
from abattoir.layout import Layout, granularity
from abattoir.models import Invariant, InvariantType, ModelMap, Violation
from abattoir.refs import coords, make

ABS_FLOOR = 0.005
REL_TOL = 1e-6
REPEATS = 3  # random magnitudes per (input, target) combination: exercises IF thresholds and nonlinear paths


RATIO_FLOOR = 1e-9


def close(a: float, b: float, rel: float = REL_TOL, floor: float = ABS_FLOOR) -> bool:
    return abs(a - b) <= max(rel * max(abs(a), abs(b)), floor)


def moved(a: float, b: float, floor: float = ABS_FLOOR) -> bool:
    return not close(a, b, floor=floor)


@dataclass
class RuleContext:
    book: WorkbookData
    graph: DependencyGraph
    layout: Layout
    mm: ModelMap
    engine: EngineBase
    _row_cache: dict[str, list[str]] = field(default_factory=dict)
    _units: dict[tuple[str, int], str] | None = None

    def base(self, ref: str) -> float | None:
        return as_float(self.engine.baseline.get(ref))

    def exists(self, ref: str) -> bool:
        return ref in self.book.formulas or ref in self.book.constants

    def item_cells(self, item_id: str) -> list[str]:
        """Filled cells of a line item's row in period columns, left to right."""
        if item_id not in self._row_cache:
            sheet, row = item_id.rsplit("!", 1)
            self._row_cache[item_id] = [c for c in self.layout.row_cells(sheet, int(row)) if self.exists(c)]
        return self._row_cache[item_id]

    def cell_in_row(self, item_id: str, col: int) -> str:
        sheet, row = item_id.rsplit("!", 1)
        from abattoir.refs import make

        return make(sheet, int(row), col)

    def floor(self, ref: str) -> float:
        """Absolute tolerance for a cell: 0.005 currency units, but tiny for ratios and percentages."""
        if self._units is None:
            self._units = {(li.sheet, li.row): li.unit for li in self.mm.line_items}
        sheet, row, _ = coords(ref)
        unit = self._units.get((sheet, row))
        if unit == "percent":
            return RATIO_FLOOR
        if unit is None:
            b = self.base(ref)
            return RATIO_FLOOR if b is not None and abs(b) < 1 else ABS_FLOOR
        return ABS_FLOOR

    def close(self, ref: str, a: float, b: float) -> bool:
        return close(a, b, floor=self.floor(ref))

    def perturbable(self, ref: str) -> bool:
        v = self.book.constants.get(ref)
        return as_float(v) is not None and not isinstance(v, bool)


def _num(values: Mapping[str, Value], ref: str) -> float | None:
    return as_float(values.get(ref))


def _bump(rng: np.random.Generator, base: float, lo: float = 0.01, hi: float = 0.25, signed: bool = True) -> float:
    """A relative step in [lo, hi] (random sign) with a floor for zero bases."""
    frac = float(rng.uniform(lo, hi))
    sign = -1.0 if signed and rng.random() < 0.5 else 1.0
    step = abs(base) * frac if abs(base) > ABS_FLOOR else float(rng.uniform(1.0, 100.0))
    return base + sign * step


class Checker(Protocol):
    def static(self, inv: Invariant, ctx: RuleContext) -> list[Violation]: ...
    def natural(self, inv: Invariant, ctx: RuleContext) -> int: ...
    def plan(self, inv: Invariant, ctx: RuleContext, rng: np.random.Generator, n: int) -> list[dict[str, Value]]: ...
    def outputs(self, inv: Invariant, ctx: RuleContext) -> list[str]: ...
    def evaluate(self, inv: Invariant, ctx: RuleContext, pert: Mapping[str, Value],
                 values: Mapping[str, Value]) -> list[Violation]: ...


class _Base:
    def static(self, inv, ctx):
        return []

    def natural(self, inv, ctx):
        return 0

    def plan(self, inv, ctx, rng, n):
        return []

    def outputs(self, inv, ctx):
        return list(inv.targets)

    def evaluate(self, inv, ctx, pert, values):
        return []


def _repeat(items: list) -> list:
    return [x for x in items for _ in range(REPEATS)]


def _sample(items: list, rng: np.random.Generator, n: int) -> list:
    """Deterministic sample without replacement (all items when n >= len)."""
    if n >= len(items):
        order = rng.permutation(len(items))
        return [items[i] for i in order]
    idx = rng.choice(len(items), size=n, replace=False)
    return [items[i] for i in sorted(idx)]


# --------------------------------------------------------------------------- I1 additivity


class Additivity(_Base):
    """Total T with children C_j: T = sum C_j each period, and dT = dC_j when only C_j moves."""

    def _columns(self, inv, ctx) -> list[tuple[str, list[str]]]:
        total = inv.params["total"]
        out = []
        for t in ctx.item_cells(total):
            if t not in ctx.book.formulas:
                continue
            col = coords(t)[2]
            kids = [ctx.cell_in_row(c, col) for c in inv.params["children"]]
            out.append((t, [k for k in kids if ctx.exists(k)]))
        return out

    def static(self, inv, ctx):
        out = []
        for t, kids in self._columns(inv, ctx):
            tv = ctx.base(t)
            kv = [ctx.base(k) for k in kids]
            if tv is None or any(v is None for v in kv):
                continue
            expected = float(np.sum(kv))  # type: ignore[arg-type]
            if not ctx.close(t, tv, expected):
                out.append(Violation(ref=t, observed=tv, expected=expected,
                                     detail=f"total differs from the sum of its {len(kids)} lines"))
        return out

    def _pairs(self, inv, ctx):
        return [(t, k) for t, kids in self._columns(inv, ctx) for k in kids if ctx.base(k) is not None]

    def natural(self, inv, ctx):
        return REPEATS * len(self._pairs(inv, ctx))

    def plan(self, inv, ctx, rng, n):
        plans = []
        for t, k in _sample(_repeat(self._pairs(inv, ctx)), rng, n):
            plans.append({k: _bump(rng, ctx.base(k), signed=False)})
        return plans

    def outputs(self, inv, ctx):
        # The lines are read too: one line can be computed from another (services as a share of product
        # revenue), so moving one line can move its siblings, and the total must follow all of them.
        return [c for t, kids in self._columns(inv, ctx) for c in (t, *kids)]

    def evaluate(self, inv, ctx, pert, values):
        (k, new), = pert.items()
        col = coords(k)[2]
        t = ctx.cell_in_row(inv.params["total"], col)
        kids = next((kids for tt, kids in self._columns(inv, ctx) if tt == t), [k])
        obs = _num(values, t)
        if obs is None:
            return []
        d_lines = 0.0
        for kid in kids:
            now = float(new) if kid == k else _num(values, kid)
            if now is None or ctx.base(kid) is None:
                return []  # a line without a number: nothing to compare
            d_lines += now - ctx.base(kid)  # type: ignore[operator]
        d_total = obs - ctx.base(t)  # type: ignore[operator]
        if ctx.close(t, d_total, d_lines):
            return []
        return [Violation(ref=t, observed=d_total, expected=d_lines,
                          detail=f"moving {k} moved its lines by {d_lines:.6g} in total but the total by {d_total:.6g}")]


# --------------------------------------------------------------------------- I8 range completeness


class RangeCompleteness(_Base):
    """A SUM-style total's range covers every child row in its block (static)."""

    def static(self, inv, ctx):
        out = []
        child_rows = {int(c.rsplit("!", 1)[1]) for c in inv.params["children"]}
        total_id = inv.params["total"]
        sheet = total_id.rsplit("!", 1)[0]
        for t in ctx.item_cells(total_id):
            ast = ctx.graph.asts.get(t)
            if not (isinstance(ast, Call) and ast.name == "SUM" and ast.args
                    and all(isinstance(a, (RangeRef, CellRef)) for a in ast.args)):
                continue
            col = coords(t)[2]
            covered: set[int] = set()
            same_column = True
            for a in ast.args:  # a 1x1 range such as F6:F6 parses as a CellRef
                a_sheet, r1, c1, r2, c2 = ((a.sheet, a.r1, a.c1, a.r2, a.c2) if isinstance(a, RangeRef)
                                           else (coords(a.ref)[0], coords(a.ref)[1], coords(a.ref)[2],
                                                 coords(a.ref)[1], coords(a.ref)[2]))
                if a_sheet != sheet or c1 != col or c2 != col:
                    same_column = False
                covered |= set(range(r1, r2 + 1))
            if not same_column:
                continue
            missing = sorted(r for r in child_rows if r not in covered
                             and ctx.exists(ctx.cell_in_row(f"{sheet}!{r}", col)))
            if missing:
                written = ",".join(a.text for a in ast.args)
                out.append(Violation(
                    ref=t, observed=written, expected=f"rows {min(child_rows)}-{max(child_rows)}",
                    detail="range omits rows " + ", ".join(str(r) for r in missing)))
        return out


# --------------------------------------------------------------------------- I7 row consistency


class RowConsistency(_Base):
    """Every formula in a row follows the row's pattern, within each period kind (static).

    The pattern is the most common relative (R1C1) formula in the group, not the first cell's, so a
    single odd cell is the one reported wherever it sits. The row's first period is exempt when the
    pattern rolls forward (reads the same row's previous period): that cell has no previous period and
    legitimately reads an opening value instead.
    """

    MIN_CELLS = 4

    def static(self, inv, ctx):
        out = []
        item = inv.params["row"]
        cells = ctx.item_cells(item)
        first_period = cells[0] if cells else None
        for kind in ("forecast", "actual", None):  # None: a sheet without Actual/Forecast markers
            # A formula whose pattern could not be computed (r1c1 None) is left out rather than guessed at.
            group = [c for c in cells if ctx.layout.period_kind(c) == kind and c in ctx.book.formulas
                     and ctx.layout.cells[c].r1c1 is not None]
            if len(group) < self.MIN_CELLS:
                continue
            counts: dict[str, int] = {}
            for c in group:
                counts[ctx.layout.cells[c].r1c1] = counts.get(ctx.layout.cells[c].r1c1, 0) + 1
            pattern, n = max(counts.items(), key=lambda kv: (kv[1], -group.index(_first(group, ctx, kv[0]))))
            if n * 2 <= len(group):
                continue  # no majority pattern: nothing to be consistent with
            exemplar = _first(group, ctx, pattern)
            rolls = _reads_previous_period(exemplar, ctx)
            differ = [c for c in group if ctx.layout.cells[c].r1c1 != pattern]
            odd = [c for c in differ if not (c == first_period and _opening_ok(c, rolls, ctx))]
            odd = [c for c in odd if c not in _intentional(differ, exemplar, cells, kind, ctx)]
            for c in odd:
                out.append(Violation(ref=c, observed=ctx.book.formulas[c],
                                     expected=_translate(ctx.book.formulas[exemplar], exemplar, c, ctx.layout),
                                     detail=f"formula differs from the row's pattern (as in {exemplar}, "
                                            f"{n} of {len(group)} {kind or 'period'} cells)"))
        return out


YEAR_LENGTH = {"Q": 4, "M": 12, "H": 2}


def _intentional(odd: list[str], exemplar: str, cells: list[str], kind, ctx) -> set[str]:
    # ``odd``: every cell of the group whose formula differs from the pattern, first period included.
    """Cells that differ from the row's pattern by design, not by mistake (final review H-3).

    - A step at the start of every year (a price rise each Q1): the same odd formula recurring exactly
      one year apart, or sitting on a year's first period while still reading what the pattern reads
      (the pattern plus an adjustment).
    - Linked history on a sheet without Actual/Forecast markers: a run of two or more cells at the
      start of the row, all with one formula of their own (=Data!B3, =Data!C3, ...), followed by the
      forecast pattern. Without the markers the history cannot be told from a mistake, so it is not
      reported, and no fix ever overwrites it.
    """
    keep: set[str] = set()
    position = {c: i for i, c in enumerate(cells)}
    by_pattern: dict[str, list[str]] = {}
    for c in odd:
        by_pattern.setdefault(ctx.layout.cells[c].r1c1, []).append(c)
    for pattern_cells in by_pattern.values():
        labels = [ctx.layout.period(c) or "" for c in pattern_cells]
        step = YEAR_LENGTH.get(granularity(labels[0])) if labels[0] else None
        if step is None:
            continue
        idx = sorted(position[c] for c in pattern_cells)
        # Exactly one year apart and on the first period of each year: Q3 2026 and Q3 2027 are not a
        # yearly step, they are the same mistake twice (second review H1a).
        if (len(idx) >= 2 and all(b - a == step for a, b in zip(idx, idx[1:]))
                and all(_year_start(label) for label in labels)):
            keep.update(pattern_cells)
            continue
        for c, label in zip(pattern_cells, labels):
            if _year_start(label) and _extends(exemplar, c, ctx):
                keep.add(c)
    if kind is None:
        leading = [c for c in cells if c in ctx.book.formulas][: len(odd)]
        run = []
        for c in leading:
            if c not in odd:
                break
            run.append(c)
        # Only plain links to another sheet (=Data!B3) count as linked history; any arithmetic in them is a
        # formula that can be wrong, and is reported (second review H1c).
        if (len(run) >= 2 and len({ctx.layout.cells[c].r1c1 for c in run}) == 1
                and all(_links_elsewhere(c, ctx) for c in run)):
            keep.update(run)
    return keep


def _year_start(label: str) -> bool:
    text = label.strip().lower()
    return text.startswith(("q1", "h1", "jan"))


def _extends(exemplar: str, cell: str, ctx) -> bool:
    """``cell`` is the pattern plus an adjustment: it reads everything the pattern cell reads (moved to its
    column), the extra cells it reads are typed inputs (not other rows of the model), and its value stays
    within a factor of two of what the pattern formula gives there (second review H1b/H1e)."""
    _, _, ecol = coords(exemplar)
    _, _, col = coords(cell)
    mine = set(ctx.graph.precedents(cell))
    theirs = set(ctx.graph.precedents(exemplar))
    if not theirs or len(mine) <= len(theirs):
        return False
    moved_theirs = set()
    for p in theirs:
        sheet, row, pcol = coords(p)
        shifted = make(sheet, row, pcol + col - ecol)
        if p in mine:
            moved_theirs.add(p)
        elif shifted in mine:
            moved_theirs.add(shifted)
        else:
            return False
    if any(p not in ctx.book.constants for p in mine - moved_theirs):
        return False
    evaluate = getattr(ctx.engine, "evaluate_formula", None)
    translated = _translate(ctx.book.formulas[exemplar], exemplar, cell, ctx.layout)
    if evaluate is None or translated is None:
        return False
    from abattoir.formula import parse

    sheet = cell.split("!")[0]
    try:
        expected = as_float(evaluate(parse(translated, sheet, ctx.book.parse_context())))
    except Exception:  # noqa: BLE001 - cannot be evaluated here: not shown to be a small adjustment
        return False
    actual = ctx.base(cell)
    if expected is None or actual is None or expected == 0 or actual == 0 or (expected > 0) != (actual > 0):
        return False
    return 0.5 <= actual / expected <= 2.0


def _links_elsewhere(ref: str, ctx) -> bool:
    """The formula is a single reference to a cell on another sheet."""
    node = ctx.graph.asts.get(ref)
    return isinstance(node, CellRef) and node.ref.split("!")[0] != ref.split("!")[0]


def _opening_ok(first: str, rolls: str | None, ctx) -> bool:
    """The row's first period may differ when the pattern rolls forward: it has no previous period. When the
    pattern reads its own row's previous period, any first formula is accepted (an opening value); when it
    reads another row's previous period, the first formula must not read period cells of its own sheet
    (second review L3: =B9*rate*4 in Q1 of an interest row is a formula, not an opening value)."""
    if rolls is None:
        return False
    if rolls == "same":
        return True
    sheet, row, col = coords(first)
    if any(coords(p)[0] == sheet and coords(p)[2] in ctx.layout.sheets[sheet].period_cols
           for p in ctx.graph.precedents(first)):
        return False
    # An opening value is on the scale of the periods that follow it (Q1 interest on the opening debt is close
    # to Q2 interest on the Q1 closing debt); one four times larger is a units mistake, not an opening value.
    later = [c for c in ctx.layout.row_cells(sheet, row) if coords(c)[2] > col and c in ctx.book.formulas][:1]
    a, b = ctx.base(first), ctx.base(later[0]) if later else None
    if a is None or b is None or a == 0 or b == 0:
        return a == b == 0 or (a is not None and b is None)
    return (a > 0) == (b > 0) and 0.5 <= a / b <= 2.0


def _first(group: list[str], ctx, pattern: str) -> str:
    return next(c for c in group if ctx.layout.cells[c].r1c1 == pattern)


def _reads_previous_period(ref: str, ctx) -> str | None:
    """Whether the pattern reads an earlier period of its own row ("same"), of another row on its sheet
    ("other": =prev closing balance), or neither (None)."""
    sheet, row, col = coords(ref)
    found = None
    for p in ctx.graph.precedents(ref):
        psheet, prow, pcol = coords(p)
        if psheet == sheet and pcol < col and pcol in ctx.layout.sheets[sheet].period_cols:
            if prow == row:
                return "same"
            found = "other"
    return found


def _translate(formula: str, origin: str, dest: str, layout=None) -> str | None:
    if layout is not None:
        return layout.translate(formula, origin, dest)
    from openpyxl.formula.translate import Translator

    try:
        return Translator(formula, origin=origin.split("!")[1]).translate_formula(dest.split("!")[1])
    except Exception:  # noqa: BLE001 - cannot be copied there: say so rather than reuse the text unshifted
        return None


# --------------------------------------------------------------------------- I5 sensitivity propagation


class Propagation(_Base):
    """If siblings in a row respond to an upstream change, every sibling of the same period type responds."""

    def _inputs(self, inv, ctx) -> list[str]:
        return list(inv.params["inputs"])

    def natural(self, inv, ctx):
        return REPEATS * len(self._inputs(inv, ctx))

    def plan(self, inv, ctx, rng, n):
        return [{i: _bump(rng, ctx.base(i), 0.05, 0.25)} for i in _sample(_repeat(self._inputs(inv, ctx)), rng, n)]

    def outputs(self, inv, ctx):
        return ctx.item_cells(inv.params["row"])

    def evaluate(self, inv, ctx, pert, values):
        cells = ctx.item_cells(inv.params["row"])
        out = []
        for kind in ("actual", "forecast", None):
            group = [c for c in cells if ctx.layout.period_kind(c) == kind]
            deltas = {}
            for c in group:
                b, v = ctx.base(c), _num(values, c)
                if b is not None and v is not None:
                    deltas[c] = v - b
            responders = [c for c, d in deltas.items() if not ctx.close(c, d, 0.0)]
            if len(responders) < 2 or len(responders) == len(deltas):
                continue
            # Only flag the silent cells that sit among responders (not before the first or after the last).
            cols = sorted(coords(c)[2] for c in responders)
            for c, d in deltas.items():
                if ctx.close(c, d, 0.0) and cols[0] < coords(c)[2] < cols[-1]:
                    out.append(Violation(ref=c, observed=0.0, expected=None,
                                         detail=f"did not respond while {len(responders)} siblings did"))
        return out


# --------------------------------------------------------------------------- I3 monotonicity


class Monotonicity(_Base):
    """sign(d output) follows the declared direction: price up => revenue not down; cost up => EBITDA not up."""

    def natural(self, inv, ctx):
        return REPEATS * 2 * len(inv.params["inputs"])

    def plan(self, inv, ctx, rng, n):
        combos = _repeat([(i, s) for i in inv.params["inputs"] for s in (+1, -1)])
        plans = []
        for i, s in _sample(combos, rng, n):
            b = ctx.base(i)
            frac = float(rng.uniform(0.05, 0.25))
            step = abs(b) * frac if abs(b) > ABS_FLOOR else 1.0
            plans.append({i: b + s * step})
        return plans

    def outputs(self, inv, ctx):
        return list(inv.targets)

    def evaluate(self, inv, ctx, pert, values):
        (i, new), = pert.items()
        up = float(new) > ctx.base(i)  # type: ignore[operator]
        want = 1 if inv.params["direction"] == "+" else -1  # sign of d target when the input goes up
        if not up:
            want = -want
        out = []
        for t in inv.targets:
            b, v = ctx.base(t), _num(values, t)
            if b is None or v is None:
                continue
            d = v - b
            tol = max(REL_TOL * abs(b), ctx.floor(t))
            if want > 0 and d < -tol:
                out.append(Violation(ref=t, observed=d, expected=None, detail=f"moved down when {i} moved {'up' if up else 'down'}"))
            elif want < 0 and d > tol:
                out.append(Violation(ref=t, observed=d, expected=None, detail=f"moved up when {i} moved {'up' if up else 'down'}"))
        return out


# --------------------------------------------------------------------------- I4 homogeneity


class Homogeneity(_Base):
    """Scaling every volume input by k scales linear outputs (revenue, variable costs, counts) by k."""

    def natural(self, inv, ctx):
        return len(inv.params["k"])

    def plan(self, inv, ctx, rng, n):
        ks = list(inv.params["k"])[: max(n, 1)]
        return [{i: ctx.base(i) * k for i in inv.params["inputs"]} for k in ks]

    def evaluate(self, inv, ctx, pert, values):
        i0 = inv.params["inputs"][0]
        k = float(pert[i0]) / ctx.base(i0) if ctx.base(i0) else None  # type: ignore[arg-type]
        if k is None:
            return []
        out = []
        for t in inv.targets:
            b, v = ctx.base(t), _num(values, t)
            if b is None or v is None or ctx.close(t, b, 0.0):
                continue
            if not ctx.close(t, v, k * b):
                out.append(Violation(ref=t, observed=v, expected=k * b,
                                     detail=f"scaled by {v / b:.4g} instead of {k:g}"))
        return out


# --------------------------------------------------------------------------- I6 scenario isolation


class ScenarioIsolation(_Base):
    """Changing the scenario selector does not change any cell in actual periods."""

    def _values(self, inv, ctx):
        from abattoir.mapper import scenario_label, selector_value

        sel = inv.params["selector"]
        current = scenario_label(ctx.book.constants.get(sel))
        return [selector_value(ctx.book, sel, v) for v in inv.params["values"] if v != current]

    def natural(self, inv, ctx):
        return len(self._values(inv, ctx))

    def plan(self, inv, ctx, rng, n):
        return [{inv.params["selector"]: v} for v in self._values(inv, ctx)[: max(n, 1)]]

    def evaluate(self, inv, ctx, pert, values):
        out = []
        for t in inv.targets:
            b, v = ctx.base(t), _num(values, t)
            if b is not None and v is not None and not ctx.close(t, b, v):
                out.append(Violation(ref=t, observed=v, expected=b,
                                     detail=f"actual-period value changed under scenario {pert[inv.params['selector']]}"))
        return out


# --------------------------------------------------------------------------- I9 sign / range


class SignRange(_Base):
    """Revenue, counts and prices are non-negative; bounded ratios stay in range (baseline and experiments)."""

    def _bad(self, rule: str, v: float) -> bool:
        if rule == "nonneg":
            return v < -ABS_FLOOR
        if rule == "unit_interval":
            return v < -REL_TOL or v > 1 + REL_TOL
        if rule == "le1":
            return v > 1 + REL_TOL
        return False

    def static(self, inv, ctx):
        rule = inv.params["rule"]
        return [Violation(ref=t, observed=ctx.base(t), detail=f"violates {rule} on the baseline")
                for t in inv.targets if ctx.base(t) is not None and self._bad(rule, ctx.base(t))]

    def natural(self, inv, ctx):
        return REPEATS * len(inv.params.get("inputs", []))

    def plan(self, inv, ctx, rng, n):
        return [{i: _bump(rng, ctx.base(i), 0.05, 0.25)}
                for i in _sample(_repeat(list(inv.params.get("inputs", []))), rng, n)]

    def evaluate(self, inv, ctx, pert, values):
        rule = inv.params["rule"]
        return [Violation(ref=t, observed=_num(values, t), detail=f"violates {rule} after perturbing {next(iter(pert))}")
                for t in inv.targets if _num(values, t) is not None and self._bad(rule, _num(values, t))
                and not self._bad(rule, ctx.base(t) or 0.0)]


# --------------------------------------------------------------------------- I2 period roll-up


class PeriodRollup(_Base):
    """Annual = sum of its quarters for flow items; = last quarter for stock items."""

    def _expected(self, inv, values: Mapping[str, Value] | None, ctx) -> dict[str, float]:
        get = (lambda r: _num(values, r)) if values is not None else ctx.base
        out = {}
        for annual, quarters in inv.params["map"].items():
            vals = [get(q) for q in quarters]
            if any(v is None for v in vals) or not vals:
                continue
            out[annual] = vals[-1] if inv.params.get("stock") else float(np.sum(vals))  # type: ignore[arg-type]
        return out

    def static(self, inv, ctx):
        out = []
        for annual, exp in self._expected(inv, None, ctx).items():
            obs = ctx.base(annual)
            if obs is not None and not ctx.close(annual, obs, exp):
                out.append(Violation(ref=annual, observed=obs, expected=exp, detail="annual value does not roll up its quarters"))
        return out

    def _quarters(self, inv):
        return [q for qs in inv.params["map"].values() for q in qs]

    def natural(self, inv, ctx):
        return REPEATS * len(self._quarters(inv))

    def plan(self, inv, ctx, rng, n):
        qs = [q for q in self._quarters(inv) if ctx.base(q) is not None]
        return [{q: _bump(rng, ctx.base(q), signed=False)} for q in _sample(_repeat(qs), rng, n)]

    def outputs(self, inv, ctx):
        return list(inv.params["map"]) + self._quarters(inv)

    def evaluate(self, inv, ctx, pert, values):
        out = []
        for annual, exp in self._expected(inv, values, ctx).items():
            obs = _num(values, annual)
            if obs is not None and not ctx.close(annual, obs, exp):
                out.append(Violation(ref=annual, observed=obs, expected=exp,
                                     detail=f"after moving {next(iter(pert))} the annual value no longer rolls up"))
        return out


# --------------------------------------------------------------------------- I10 balance identity


class Balance(_Base):
    """Assets = Liabilities + Equity in every period (only when a balance sheet is detected)."""

    def _triples(self, inv, ctx):
        a, l, e = inv.params["assets"], inv.params["liabilities"], inv.params["equity"]
        out = []
        for ac in ctx.item_cells(a):
            col = coords(ac)[2]
            out.append((ac, ctx.cell_in_row(l, col), ctx.cell_in_row(e, col) if e else None))
        return out

    def _check(self, inv, ctx, get) -> list[Violation]:
        out = []
        for a, l, e in self._triples(inv, ctx):
            av, lv = get(a), get(l)
            ev = get(e) if e else 0.0
            if None in (av, lv, ev):
                continue
            if not ctx.close(a, av, lv + ev):
                out.append(Violation(ref=a, observed=av, expected=lv + ev, detail="assets differ from liabilities + equity"))
        return out

    def static(self, inv, ctx):
        return self._check(inv, ctx, ctx.base)

    def natural(self, inv, ctx):
        return REPEATS * len(inv.params.get("inputs", []))

    def plan(self, inv, ctx, rng, n):
        return [{i: _bump(rng, ctx.base(i), 0.05, 0.25)}
                for i in _sample(_repeat(list(inv.params.get("inputs", []))), rng, n)]

    def outputs(self, inv, ctx):
        return [c for t in self._triples(inv, ctx) for c in t if c]

    def evaluate(self, inv, ctx, pert, values):
        return self._check(inv, ctx, lambda r: _num(values, r))


CHECKERS: dict[InvariantType, Checker] = {
    InvariantType.ADDITIVITY: Additivity(),
    InvariantType.RANGE_COMPLETENESS: RangeCompleteness(),
    InvariantType.ROW_CONSISTENCY: RowConsistency(),
    InvariantType.PROPAGATION: Propagation(),
    InvariantType.MONOTONIC: Monotonicity(),
    InvariantType.HOMOGENEITY: Homogeneity(),
    InvariantType.SCENARIO_ISOLATION: ScenarioIsolation(),
    InvariantType.SIGN_RANGE: SignRange(),
    InvariantType.ROLLUP: PeriodRollup(),
    InvariantType.BALANCE: Balance(),
}
