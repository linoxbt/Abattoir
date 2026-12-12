"""Stage 4 (deterministic half) — template rules generated from the ModelMap (spec §8.3).

Every total gets additivity (I1) and, when SUM-style, range completeness (I8);
every forecast formula row gets row consistency (I7) and sensitivity propagation
(I5); the scenario selector gets isolation (I6); price/cost inputs get
monotonicity (I3); volume inputs get homogeneity (I4); revenue/count/ratio rows
get sign/range checks (I9); annual summaries get roll-up checks (I2); a balance
sheet gets the balance identity (I10). Declared breaks (one-time rows) are
exempt from I5 and I7.
"""

from __future__ import annotations

import re

from abattoir.engine import as_float
from abattoir.formula import Binary, Call, CellRef, Postfix, RangeRef, Unary
from abattoir.mapper import is_revenue_item, is_stock_label
from abattoir.models import Invariant, InvariantType, LineItem
from abattoir.refs import coords
from abattoir.rules.library import RuleContext

def _among_proportional(ctx: RuleContext, ref: str, degree: dict) -> bool:
    sheet, row, _ = coords(ref)
    row_formulas = [c for c in ctx.layout.row_cells(sheet, row) if c in degree]
    return bool(row_formulas) and sum(1 for c in row_formulas if degree[c] == 1) * 2 > len(row_formulas)


def volume_degrees(ctx: RuleContext, vol_set: set[str]) -> dict[str, int | None]:
    """For every formula: 0 if it does not depend on volume, 1 if it scales exactly with it, None otherwise.

    One pass in dependency order. A fixed part (=base+rate*customers), a rounding or clamp, a product of
    two volumes, or a typed number in the chain (an opening balance carried from typed actuals) all give
    None: such a cell does not double when every volume doubles, and that is not an error (M-7).
    """
    deg: dict[str, int | None] = {}

    def cell(ref: str) -> int | None:
        if ref in vol_set:
            return 1
        if ref in deg:
            return deg[ref]
        return 0  # a typed number or a blank: fixed

    def add(parts: list[int | None]) -> int | None:
        if any(p is None for p in parts):
            return None
        moving = {p for p in parts if p}
        if not moving:
            return 0
        return 1 if all(p == 1 for p in parts) else None

    def node(n) -> int | None:
        if isinstance(n, CellRef):
            return cell(n.ref)
        if isinstance(n, RangeRef):
            return add([cell(c) for c in n.cells() if ctx.exists(c) or c in vol_set])
        if isinstance(n, (Unary, Postfix)):
            return node(n.operand)
        if isinstance(n, Binary):
            a, b = node(n.left), node(n.right)
            if a is None or b is None:
                return None
            if n.op in "+-":
                return add([a, b])
            if n.op == "*":
                return a + b if a + b <= 1 else None
            if n.op == "/":
                return a if b == 0 else None
            return 0 if a == b == 0 else None
        if isinstance(n, Call):
            parts = [node(x) for x in n.args]
            if n.name.upper() == "SUM":
                return add(parts)
            return 0 if all(p == 0 for p in parts) else None
        return 0  # numbers, text, booleans

    for ref in ctx.graph.order:
        ast = ctx.graph.asts.get(ref)
        if ast is not None and ref not in vol_set:
            deg[ref] = node(ast)
    return deg


# Only words that name a signed quantity. "Adjusted revenue", "net of returns" or "discounted price" are
# still never negative; a row that is negative by convention is caught by its values instead (second review M3).
SIGNED_LABEL = re.compile(r"\bchange in\b|\bchurn|\bdecrease|\bmovement|\bvariance|\bdelta\b", re.I)

MAX_RULES = 120  # rules that run experiments (they share the experiment budget)
MAX_STATIC_RULES = 200  # static checks (row patterns, SUM ranges) cost no recalculation
STATIC_TYPES = {InvariantType.ROW_CONSISTENCY, InvariantType.RANGE_COMPLETENESS}
# Whole-model rules first: one each, and each catches a class of error nothing else does.
_PRIORITY = [InvariantType.SCENARIO_ISOLATION, InvariantType.BALANCE, InvariantType.ROLLUP,
             InvariantType.MONOTONIC, InvariantType.HOMOGENEITY]


def select_rules(rules: list[Invariant], warnings: list[str] | None = None) -> list[Invariant]:
    """Keep every rule type when a large model produces more rules than the caps.

    Whole-model rules are always kept. Row rules of the same type take turns (one additivity, one
    propagation, one sign check, ...), so a model with hundreds of rows cannot crowd out a type. Static
    checks have their own, larger cap. What is dropped is reported, never silent.
    """
    static = [r for r in rules if r.type in STATIC_TYPES]
    dynamic = [r for r in rules if r.type not in STATIC_TYPES]
    head = [r for r in dynamic if r.type in _PRIORITY]
    head.sort(key=lambda r: _PRIORITY.index(r.type))
    by_type: dict[InvariantType, list[Invariant]] = {}
    for r in dynamic:
        if r.type not in _PRIORITY:
            by_type.setdefault(r.type, []).append(r)
    rest: list[Invariant] = []
    queues = list(by_type.values())
    while any(queues):
        for q in queues:
            if q:
                rest.append(q.pop(0))
    keep_dynamic = (head + rest)[:MAX_RULES]
    keep_static = static[:MAX_STATIC_RULES]
    dropped = len(rules) - len(keep_dynamic) - len(keep_static)
    if dropped and warnings is not None:
        kept_ids = {id(r) for r in keep_dynamic + keep_static}
        lost: dict[str, int] = {}
        for r in rules:
            if id(r) not in kept_ids:
                lost[r.type.value] = lost.get(r.type.value, 0) + 1
        warnings.append(f"the model produced {len(rules)} rules; {dropped} were not run to stay within the "
                        f"time budget (" + ", ".join(f"{n} {t}" for t, n in sorted(lost.items())) + ")")
    kept = {id(r) for r in keep_dynamic + keep_static}
    return [r for r in rules if id(r) in kept]  # original order: grouped by row, as generated


def _labels(items: list[LineItem], limit: int = 4) -> str:
    names = [li.label for li in items]
    if len(names) <= limit:
        return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1]
    return ", ".join(names[:limit]) + f" and {len(names) - limit} more"


def _period_invariant_inputs(ctx: RuleContext, cells: list[str]) -> list[str]:
    """Numeric inputs upstream of ``cells`` that sit outside period columns (assumptions)."""
    found: set[str] = set()
    for c in cells:
        for a in ctx.graph.ancestors(c):
            if a in ctx.book.constants and ctx.perturbable(a) and ctx.layout.period(a) is None:
                found.add(a)
    if ctx.mm.scenario_selector:
        found.discard(ctx.mm.scenario_selector)
    return sorted(found, key=coords)


def generate(ctx: RuleContext, warnings: list[str] | None = None) -> list[Invariant]:
    mm, layout, book = ctx.mm, ctx.layout, ctx.book
    rules: list[Invariant] = []

    def add(type_: InvariantType, statement: str, targets: list[str], rationale: str, **params) -> None:
        rules.append(Invariant(id="", type=type_, statement=statement, targets=targets, params=params,
                               rationale=rationale, source="template"))

    items = {li.id: li for li in mm.line_items}

    # I1 + I8: totals.
    for li in mm.line_items:
        if li.kind not in ("total", "subtotal") or not li.children:
            continue
        kids = [items[c] for c in li.children if c in items]
        targets = ctx.item_cells(li.id)
        if not targets or not kids:
            continue
        add(InvariantType.ADDITIVITY,
            f"{li.label} equals the sum of {_labels(kids)} in every period.",
            targets, f"'{li.label}' is labelled as a total of the {len(kids)} rows directly above it.",
            total=li.id, children=[k.id for k in kids])
        if any(c in book.formulas and book.formulas[c].upper().startswith("=SUM(") for c in targets):
            add(InvariantType.RANGE_COMPLETENESS,
                f"Every SUM in {li.label} covers all {len(kids)} lines of its block.",
                targets, "A SUM that stops short silently drops lines from the total.",
                total=li.id, children=[k.id for k in kids])

    # I7 + I5: formula rows.
    for li in mm.line_items:
        if li.declared_break:
            continue
        cells = ctx.item_cells(li.id)
        formula_cells = [c for c in cells if c in book.formulas]
        # Periods without an Actual/Forecast marker (kind None) are compared with each other: with no
        # marker there is no reason to expect two different formulas in the row.
        forecast_formulas = [c for c in formula_cells if layout.period_kind(c) in ("forecast", None)]
        unmarked = all(layout.period_kind(c) is None for c in cells)
        if len(forecast_formulas) >= 4:
            add(InvariantType.ROW_CONSISTENCY,
                f"Every {'' if unmarked else 'forecast '}formula in {li.label} follows the same pattern.",
                cells, "Forecast rows are built by copying one formula across; a different cell is a drift or a partial edit.",
                row=li.id)
        if len(formula_cells) >= 3:
            inputs = _period_invariant_inputs(ctx, cells)
            if inputs:
                add(InvariantType.PROPAGATION,
                    f"When an assumption moves {li.label} in some periods, it moves it in every period of the same kind.",
                    cells, "Siblings computed the same way respond together; a silent cell is a typed-over value.",
                    row=li.id, inputs=inputs)

    # I6: scenario isolation.
    if mm.scenario_selector and len(mm.scenario_values) > 1:
        targets = sorted((c for c in (set(book.constants) | set(book.formulas))
                          if layout.period_kind(c) == "actual" and as_float(ctx.engine.baseline.get(c)) is not None),
                         key=coords)
        if targets:
            add(InvariantType.SCENARIO_ISOLATION,
                f"Switching the scenario ({', '.join(mm.scenario_values)}) never changes an actual-period number.",
                targets, "Actuals are history; a scenario switch may only move forecasts.",
                selector=mm.scenario_selector, values=list(mm.scenario_values))

    # I3: monotonicity.
    revenue = mm.key_metrics.get("Revenue", [])
    ebitda = mm.key_metrics.get("EBITDA", []) or mm.key_metrics.get("Net Income", [])
    price_in = [i for i in mm.price_inputs if ctx.perturbable(i)]
    cost_in = [i for i in mm.cost_inputs if ctx.perturbable(i)]
    if price_in and revenue:
        add(InvariantType.MONOTONIC, "Raising any price never lowers revenue in any period.",
            revenue, "Revenue is price times volume; a higher price cannot reduce it.",
            inputs=price_in, direction="+", metric="Revenue")
    if cost_in and ebitda:
        add(InvariantType.MONOTONIC, "Raising any cost assumption never raises EBITDA in any period.",
            ebitda, "Costs are subtracted on the way to EBITDA.",
            inputs=cost_in, direction="-", metric="EBITDA")

    # I4: homogeneity.
    volume = [i for i in mm.volume_inputs if ctx.perturbable(i) and not close_to_zero(ctx, i)]
    if volume:
        vol_set = set(volume)
        linear: list[LineItem] = []
        for li in mm.line_items:
            if li.declared_break or li.kind in ("ratio", "metric", "driver"):
                continue
            cells = ctx.item_cells(li.id)
            dependent = [c for c in cells if c in vol_set or (ctx.graph.ancestors(c) & vol_set)]
            if not cells or len(dependent) < len(cells) / 2:
                continue
            if is_revenue_item(li) or li.kind == "count" or li.kind == "cost":
                linear.append(li)
        # Typed actuals respond to nothing by design, and a fixed cost plus a per-unit cost, a rounded
        # count or a total with a fixed line scale only partly: none of them is an error (M-7).
        degree = volume_degrees(ctx, vol_set)
        targets = [c for li in linear for c in ctx.item_cells(li.id)
                   if degree.get(c) == 1  # formulas that should scale exactly
                   or (c in ctx.book.constants and ctx.layout.period_kind(c) != "actual"
                       and _among_proportional(ctx, c, degree))]  # a typed forecast number amid them
        if targets:
            add(InvariantType.HOMOGENEITY,
                "Doubling every volume (customers, units) doubles revenue and variable costs; "
                "the same holds for any scale factor.",
                targets, f"{_labels(linear, 3)} are volume times a rate, so they scale linearly with volume.",
                inputs=volume, k=[0.5, 2.0, 3.0])

    # I9: sign / range. (SIGNED_LABEL: rows that are negative by convention.)
    for li in mm.line_items:
        cells = [c for c in ctx.item_cells(li.id) if as_float(ctx.engine.baseline.get(c)) is not None]
        if not cells:
            continue
        rule = None
        values = [as_float(ctx.engine.baseline.get(c)) for c in cells]
        negative_by_design = (SIGNED_LABEL.search(li.label) is not None
                              or sum(1 for v in values if v is not None and v < 0) * 2 >= len(values))
        if (is_revenue_item(li) or li.kind == "count" or li.unit == "price") and not negative_by_design:
            # Churn shown as a negative count, a change in deferred revenue, discounts: signed by convention,
            # so "never negative" would only produce false alarms (final review M-7).
            rule = "nonneg"
        elif li.kind == "ratio" and re.search(r"gross margin|churn|conversion|utili[sz]ation|share", li.label, re.I):
            rule = "unit_interval"
        if rule:
            inputs = _period_invariant_inputs(ctx, cells)[:12]
            add(InvariantType.SIGN_RANGE,
                f"{li.label} is never negative." if rule == "nonneg" else f"{li.label} stays between 0% and 100%.",
                cells, "A negative revenue or count, or a share above 100%, means a broken driver or unit error.",
                rule=rule, inputs=inputs)

    # I2: period roll-ups (annual sheets matched to quarterly rows by label).
    for annual in mm.line_items:
        a_cells = ctx.item_cells(annual.id)
        a_periods = [layout.period(c) for c in a_cells]
        if not a_cells or not all(p and p.startswith("FY") for p in a_periods) or annual.kind == "ratio":
            continue
        source = next((li for li in mm.line_items if li.sheet != annual.sheet
                       and li.label.strip().lower() == annual.label.strip().lower()
                       and any(layout.period(c) and layout.period(c).startswith("Q") for c in ctx.item_cells(li.id))),
                      None)
        if source is None:
            continue
        q_cells = ctx.item_cells(source.id)
        mapping = {}
        for a in a_cells:
            year = layout.period(a)[2:]  # "FY2026" -> "2026"
            qs = [q for q in q_cells if (layout.period(q) or "").endswith(year)]
            if len(qs) == 4:
                mapping[a] = qs
        if mapping:
            stock = is_stock_label(annual.label)
            add(InvariantType.ROLLUP,
                f"Each year's {annual.label} equals the {'last quarter' if stock else 'sum of its four quarters'} "
                f"of {source.label} on {source.sheet}.",
                list(mapping), "Annual figures are built from the quarterly model.",
                map=mapping, stock=stock, source=source.id)

    # I10: balance identity.
    def find(label_pattern: str) -> LineItem | None:
        return next((li for li in mm.line_items if re.search(label_pattern, li.label, re.I)), None)

    assets, liabilities = find(r"^total assets$"), find(r"^total liabilities$")
    equity = find(r"^total (shareholders'? )?equity$")
    l_and_e = find(r"liabilities (and|&) (shareholders'? )?equity")
    if assets and (l_and_e or liabilities):
        add(InvariantType.BALANCE, "Total assets equal total liabilities plus equity in every period.",
            ctx.item_cells(assets.id), "The balance sheet must balance.",
            assets=assets.id, liabilities=(l_and_e or liabilities).id, equity=None if l_and_e else (equity.id if equity else None),
            inputs=_period_invariant_inputs(ctx, ctx.item_cells(assets.id))[:12])

    rules = select_rules(rules, warnings)
    for n, r in enumerate(rules, start=1):
        r.id = f"INV-{n:03d}"
    return rules


def close_to_zero(ctx: RuleContext, ref: str) -> bool:
    v = ctx.base(ref)
    return v is None or abs(v) < 1e-12
