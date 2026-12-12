"""Stage 3 — semantic mapper (spec §8.2).

``heuristic_map`` is fully deterministic: label keywords, the dependency graph and
layout. It is the fallback when Gemini is unavailable or returns an invalid map
twice. The Gemini path (Phase 3) produces the same ``ModelMap`` and is checked by
``validate_map`` before it is trusted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from abattoir.engine import as_float
from abattoir.formula import Binary, Call, RangeRef, Unary
from abattoir.graph import DependencyGraph
from abattoir.ingest import WorkbookData
from abattoir.layout import Layout
from abattoir.models import CellRole, LineItem, ModelMap
from abattoir.refs import coords, row_id

# --------------------------------------------------------------------------- vocabulary


def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", text) for w in words)


DECLARED_BREAK = ("one-time", "one time", "one off", "one-off", "non-recurring", "nonrecurring", "adjustment",
                  "adjustments", "exceptional", "extraordinary")
# "growth" alone is not a ratio marker: plans and segments are often called "Growth".
RATIO = ("margin", "%", "rate", "ratio", "share", "mix", "churn", "conversion", "utilization", "yield",
         "growth rate", "growth %")
TOTAL = ("total", "sum", "subtotal")
REVENUE = ("revenue", "revenues", "sales", "arr", "mrr", "bookings", "billings", "turnover", "income from")
METRIC = ("gross profit", "ebitda", "ebit", "net income", "operating income", "operating profit", "net profit",
          "contribution", "profit", "cash flow", "free cash flow")
COUNT = ("customers", "customer", "users", "user", "subscribers", "accounts", "units", "seats", "orders",
         "clients", "logos", "licenses", "transactions", "volume", "headcount", "fte", "ftes")
VOLUME = ("customers", "customer", "users", "user", "subscribers", "accounts", "units", "seats", "orders",
          "clients", "logos", "licenses", "transactions", "volume")
# An input named after a change in volume ("Units growth", "Customer churn") is a rate, not a volume:
# doubling it does not double revenue, so it must not drive the homogeneity rule.
CHANGE = ("growth", "cagr", "increase", "decrease", "decline", "change", "uplift", "inflation", "escalator",
          "escalation", "churn", "attrition", "step-up", "step up")
PRICE = ("price", "pricing", "arpu", "arpa", "acv", "asp", "fee", "fees", "tariff", "rate card", "list price")
COST = ("cost", "costs", "cogs", "opex", "expense", "expenses", "s&m", "r&d", "g&a", "marketing", "salaries",
        "salary", "payroll", "rent", "hosting", "support", "wages", "overhead", "overheads", "spend")
STOCK = ("arr", "mrr", "cash", "balance", "ending", "closing", "headcount", "customers", "users", "subscribers",
         "debt", "inventory")
KEY_METRICS: dict[str, tuple[str, ...]] = {
    "Revenue": ("revenue", "total revenue", "net revenue", "revenues", "sales", "total sales", "net sales"),
    "Gross Profit": ("gross profit",),
    "EBITDA": ("ebitda",),
    "ARR": ("arr", "ending arr", "closing arr", "annual recurring revenue"),
    "Net Income": ("net income", "net profit"),
}


def classify_label(label: str) -> tuple[str, str, bool]:
    """Row label -> (kind, unit, declared_break)."""
    t = label.lower().strip()
    declared = _has(t, DECLARED_BREAK)
    if declared:
        return "cost", "currency", True
    if _has(t, TOTAL):
        # The unit of a total is the unit of what it adds up: "Total customers" counts, "Total revenue" is money.
        rest = _strip_words(t, TOTAL)
        _, unit, _ = classify_label(rest) if rest else ("", "currency", False)
        return "total", unit if unit in ("count", "currency") else "currency", False
    if _has(t, RATIO) or t.endswith("%"):
        return "ratio", "percent", False
    if _has(t, METRIC):
        return "metric", "currency", False
    if _has(t, PRICE):
        return "driver", "price", False
    if _has(t, COUNT):
        return "count", "count", False
    if _has(t, COST):
        return "cost", "currency", False
    if _has(t, REVENUE):
        return "revenue", "currency", False
    return "other", "other", False


def _strip_words(text: str, words) -> str:
    for w in sorted(words, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(w)}\b", " ", text)
    return " ".join(text.split())


def is_revenue_item(li: LineItem) -> bool:
    t = li.label.lower()
    return li.kind == "revenue" or (li.kind in ("total", "subtotal") and _has(t, REVENUE) and not _has(t, COST))


def is_stock_label(label: str) -> bool:
    return _has(label.lower(), STOCK)


# --------------------------------------------------------------------------- heuristic map


@dataclass
class _Row:
    sheet: str
    row: int
    label: str
    has_data: bool


def _rows(book: WorkbookData, layout: Layout) -> dict[str, list[_Row]]:
    """Labelled rows per period sheet, with whether they hold data in period columns."""
    out: dict[str, list[_Row]] = {}
    for sheet, sl in layout.sheets.items():
        if not sl.is_period_sheet:
            continue
        header_rows = {r for r in (sl.header_row, sl.flag_row) if r}
        rows = []
        for row, label in sorted(sl.row_labels.items()):
            if row in header_rows or (sl.header_row and row < sl.header_row):
                continue
            cells = layout.row_cells(sheet, row)
            has_data = any(c in book.formulas or as_float(book.constants.get(c)) is not None for c in cells)
            rows.append(_Row(sheet, row, label, has_data))
        out[sheet] = rows
    return out


def _children_of_total(rows: list[_Row], idx: int) -> list[int]:
    """Rows directly above a total, up to the previous total, a blank row or a section label.

    Only rows in the total's unit are children: a "Units" or "Unit price" row sitting above revenue
    lines is a driver, not part of Total Revenue. Ratio rows never are.
    """
    _, total_unit, _ = classify_label(rows[idx].label)
    children: list[int] = []
    prev_row = rows[idx].row
    for j in range(idx - 1, -1, -1):
        r = rows[j]
        if r.row != prev_row - 1 or not r.has_data:
            break  # blank row or section label ends the block
        kind, unit, _ = classify_label(r.label)
        if kind in ("total", "subtotal"):
            break
        if kind != "ratio" and (unit == total_unit or unit == "other"):
            children.append(r.row)
        prev_row = r.row
    return sorted(children)


def scenario_label(value) -> str:
    """How a scenario value is named in reports: 'Base', or '2' for a numeric switch holding 2.0."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def selector_value(book: WorkbookData, selector: str, label: str):
    """The value to write into the selector cell for a scenario label (a number for a numeric switch)."""
    if isinstance(book.constants.get(selector), float):
        try:
            return float(label)
        except ValueError:
            return label
    return label


def _switch_values(ref: str, graph: DependencyGraph) -> list[str]:
    """Values the model's formulas test the cell against: ``=IF(B3="Upside",...)``, ``=IF(B3=2,...)``,
    ``CHOOSE(B3,...)`` (1..n), ``SWITCH(B3,"Base",...)``. Empty when no formula uses it as a switch."""
    from abattoir.formula import Binary, Call, CellRef, Num, Str

    found: list[str] = []

    def add(v) -> None:
        label = scenario_label(float(v.value)) if isinstance(v, Num) else v.value
        if label not in found:
            found.append(label)

    def is_ref(node) -> bool:
        return isinstance(node, CellRef) and node.ref == ref

    def walk(node):
        if isinstance(node, Binary):
            if node.op == "=":
                for a, b in ((node.left, node.right), (node.right, node.left)):
                    if is_ref(a) and isinstance(b, (Str, Num)):
                        add(b)
            walk(node.left)
            walk(node.right)
            return
        if isinstance(node, Call):
            if node.name == "CHOOSE" and node.args and is_ref(node.args[0]):
                for i in range(1, len(node.args)):
                    label = str(i)
                    if label not in found:
                        found.append(label)
            if node.name == "SWITCH" and node.args and is_ref(node.args[0]):
                for i in range(1, len(node.args) - 1, 2):
                    if isinstance(node.args[i], (Str, Num)):
                        add(node.args[i])
            for x in node.args:
                walk(x)
            return
        if hasattr(node, "operand"):
            walk(node.operand)

    for dep in graph.dependents(ref):
        if dep in graph.asts:
            walk(graph.asts[dep])
    return found


def _scenario(book: WorkbookData, graph: DependencyGraph, layout: Layout | None = None) -> tuple[str | None, list[str]]:
    """The scenario switch: a cell the formulas branch on (compared with literals, CHOOSE, SWITCH).

    A drop-down alone is not enough (a currency or units picker is not a scenario switch), and a numeric
    1/2/3 switch counts as much as a text one (audit B-12). Cells named or labelled as a scenario or
    case rank first.
    """
    named: list[str] = []
    for name, scopes in book.names.items():
        if ("SCENARIO" in name or name in ("CASE", "SCEN")) and "MULT" not in name:
            for target in scopes.values():
                ref = target.replace("$", "")
                if "!" in ref and ":" not in ref:
                    sheet, cell = ref.rsplit("!", 1)
                    named.append(f"{sheet.strip(chr(39))}!{cell.upper()}")
    pool = named + sorted(book.validations) + sorted(r for r in book.constants if graph.dependents(r))

    def labelled(ref: str) -> bool:
        label = (layout.row_label(ref) if layout is not None else None) or ""
        return _has(label.lower(), ("scenario", "case", "scenario switch", "case selector"))

    seen: set[str] = set()
    ranked: list[tuple[int, str]] = []
    for ref in pool:
        if ref in seen:
            continue
        seen.add(ref)
        current = book.constants.get(ref)
        if not isinstance(current, (str, float)) or isinstance(current, bool) or not graph.dependents(ref):
            continue
        rank = 0 if ref in named else 1 if labelled(ref) else 2 if ref in book.validations else 3
        if rank == 3 and not isinstance(current, str):
            continue  # an unlabelled number compared with literals is usually a threshold, not a scenario
        ranked.append((rank, ref))
    for _, ref in sorted(ranked, key=lambda t: (t[0], coords(t[1]))):
        tested = _switch_values(ref, graph)
        if not tested:
            continue
        values = [str(v) for v in book.validations.get(ref, [])] or tested
        if isinstance(book.constants[ref], float):
            values = [scenario_label(float(v)) if re.fullmatch(r"-?\d+(\.0+)?", str(v).strip()) else str(v)
                      for v in values]
        current = scenario_label(book.constants[ref])
        if current not in values:
            values.insert(0, current)
        if len(values) < 2:
            continue
        return ref, values
    return None, []


def _literals_compared_with(ref: str, graph: DependencyGraph) -> list[str]:
    from abattoir.formula import Binary, CellRef, Str

    found: list[str] = []

    def walk(node):
        if isinstance(node, Binary):
            if node.op == "=":
                for a, b in ((node.left, node.right), (node.right, node.left)):
                    if isinstance(a, CellRef) and a.ref == ref and isinstance(b, Str) and b.value not in found:
                        found.append(b.value)
            walk(node.left)
            walk(node.right)
        elif hasattr(node, "args"):
            for x in node.args:
                walk(x)
        elif hasattr(node, "operand"):
            walk(node.operand)

    for dep in graph.dependents(ref):
        if dep in graph.asts:
            walk(graph.asts[dep])
    return found


def _first_at(text: str, words: tuple[str, ...]) -> int | None:
    hits = [m.start() for w in words for m in re.finditer(rf"(?<![a-z]){re.escape(w)}(?![a-z])", text)]
    return min(hits) if hits else None


def _is_change_of_volume(text: str) -> bool:
    """'Units growth', 'customer churn': a change word after the volume word. 'Growth customers' is a
    plan called Growth, not a growth rate."""
    vol, change = _first_at(text, VOLUME), _first_at(text, CHANGE)
    return change is not None and vol is not None and change > vol


def _classify_inputs(book: WorkbookData, graph: DependencyGraph, layout: Layout, selector: str | None):
    volume, price, cost = [], [], []
    for ref, cell in layout.cells.items():
        if cell.role not in (CellRole.INPUT, CellRole.ACTUAL) or ref == selector:
            continue
        if as_float(book.constants.get(ref)) is None or not graph.dependents(ref):
            continue
        if _embedded_in_formula_row(ref, book, layout):
            continue  # a typed number inside a row of formulas is a suspect, never a driver
        text =f"{cell.row_label or ''} {cell.col_header or ''}".lower()
        if _has(text, ("multiplier", "scenario")):
            continue
        if _has(text, PRICE):
            price.append(ref)
        elif _has(text, COST):  # before volume: "support cost per customer" is a cost
            cost.append(ref)
        elif _has(text, VOLUME) and not _has(text, RATIO) and not _is_change_of_volume(text):
            volume.append(ref)
    key = lambda r: coords(r)  # noqa: E731
    return sorted(volume, key=key), sorted(price, key=key), sorted(cost, key=key)


def _embedded_in_formula_row(ref: str, book: WorkbookData, layout: Layout) -> bool:
    sheet, row, col = coords(ref)
    sl = layout.sheets.get(sheet)
    if not sl or col not in sl.period_cols:
        return False
    kind = sl.period_kind.get(col)
    # Compare with siblings of the same period kind: typed actuals next to forecast formulas are normal.
    cells = [c for c in layout.row_cells(sheet, row)
             if c != ref and sl.period_kind.get(coords(c)[2]) == kind and (c in book.formulas or c in book.constants)]
    formulas = sum(1 for c in cells if c in book.formulas)
    return formulas >= 2 and formulas >= 0.75 * len(cells)


_METRIC_MODIFIERS = ("adjusted", "adj", "reported", "normalised", "normalized", "underlying", "group",
                     "consolidated", "pro forma", "proforma", "recurring")


def _metric_label(label: str) -> str:
    """'Adjusted EBITDA ($000)' -> 'ebitda': lower case, units and modifiers removed."""
    t = re.sub(r"\([^)]*\)", " ", label.lower())
    t = re.sub(r"[^a-z&% ]+", " ", t)
    for w in _METRIC_MODIFIERS:
        t = re.sub(rf"(?<![a-z]){re.escape(w)}(?![a-z])", " ", t)
    return " ".join(t.split())


def _loose_metric(label: str, names: tuple[str, ...], metric: str) -> bool:
    """The metric's name as whole words, not as a ratio of it ('EBITDA margin', 'Revenue growth %')."""
    if _has(label, RATIO) or _has(label, ("growth", "per", "%", "cagr", "yoy", "mix")):
        return False
    core = names[0] if metric != "ARR" else "arr"
    if not _has(label, (core,)):
        return False
    # Only words that do not narrow the metric may remain: "Product revenue" is a line, not Revenue.
    rest = set(re.sub(rf"(?<![a-z]){re.escape(core)}(?![a-z])", " ", label).split())
    return rest <= {"total", "net", "company", "business", "operating", "annual", "ending", "closing", "&", "and"}


def _key_metrics(items: list[LineItem], layout: Layout, book: WorkbookData) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for metric, names in KEY_METRICS.items():
        best: tuple[int, int, LineItem] | None = None
        for li in items:
            label = _metric_label(li.label)
            exact = label in names
            if not exact and not _loose_metric(label, names, metric):
                continue
            cells = [c for c in layout.row_cells(li.sheet, li.row) if c in book.formulas or c in book.constants]
            # More periods first, then exact names in preference order ("Revenue" before "Total Revenue").
            score = (len(cells), -names.index(label) if exact else -len(names))
            if best is None or score > best[:2]:
                best = (*score, li)
        if best is not None:
            li = best[2]
            out[metric] = [c for c in layout.row_cells(li.sheet, li.row) if c in book.formulas or c in book.constants]
    return out


def _subtracts(graph: DependencyGraph, layout: Layout, sheet: str, row: int) -> bool:
    """Most of the row's formulas are a difference at the top level (=A-B, =A-B-C)."""
    asts = [graph.asts[c] for c in layout.row_cells(sheet, row) if c in graph.asts]
    if not asts:
        return False
    return sum(1 for a in asts if isinstance(a, Binary) and a.op == "-" and not _sums(a)) * 2 > len(asts)


def _sums(node) -> bool:
    """The formula adds a block of rows (a SUM call or any range): =SUM(B5:B9)-B10 is still a total of
    the rows above, so its additivity is tested (second review M3)."""
    if isinstance(node, RangeRef) or (isinstance(node, Call) and node.name == "SUM"):
        return True
    if isinstance(node, Binary):
        return _sums(node.left) or _sums(node.right)
    if isinstance(node, Unary):
        return _sums(node.operand)
    if isinstance(node, Call):
        return any(_sums(a) for a in node.args)
    return False


def heuristic_map(book: WorkbookData, graph: DependencyGraph, layout: Layout) -> ModelMap:
    items: list[LineItem] = []
    rows_by_sheet = _rows(book, layout)
    for sheet, rows in rows_by_sheet.items():
        for i, r in enumerate(rows):
            if not r.has_data:
                continue
            kind, unit, declared = classify_label(r.label)
            children = []
            if kind == "total" and _subtracts(graph, layout, sheet, r.row):
                # "Total net revenue = Gross revenue - Discounts": a difference, not a sum of the rows above,
                # so the additivity and range rules do not apply (final review M-7).
                kind = "metric" if _has(r.label.lower(), METRIC + REVENUE) else "other"
            if kind == "total":
                children = [row_id(sheet, c) for c in _children_of_total(rows, i)]
                if not children:
                    kind = "metric" if _has(r.label.lower(), METRIC + REVENUE) else "other"
            items.append(LineItem(id=row_id(sheet, r.row), label=r.label, sheet=sheet, row=r.row, kind=kind,
                                  unit=unit, children=children, declared_break=declared))

    periods: list[str] = []
    actual: list[str] = []
    forecast: list[str] = []
    period_columns: dict[str, list[int]] = {}
    for sheet, sl in layout.sheets.items():
        if not sl.is_period_sheet:
            continue
        period_columns[sheet] = sorted(sl.period_cols)
        for col in sorted(sl.period_cols):
            p = sl.period_cols[col]
            if p not in periods:
                periods.append(p)
                kind = sl.period_kind.get(col)
                (actual if kind == "actual" else forecast if kind == "forecast" else []).append(p)

    selector, scenario_values = _scenario(book, graph, layout)
    volume, price, cost = _classify_inputs(book, graph, layout, selector)
    title = next((v for s in book.sheets for ref, v in book.constants.items()
                  if ref == f"{s}!A1" and isinstance(v, str)), book.file_name)
    currency = "USD"
    if any(isinstance(v, str) and v.strip().upper() in ("EUR", "GBP", "NGN") for v in book.constants.values()):
        currency = next(v.strip().upper() for v in book.constants.values()
                        if isinstance(v, str) and v.strip().upper() in ("EUR", "GBP", "NGN"))
    return ModelMap(
        title=str(title), currency=currency, periods=periods, period_columns=period_columns,
        actual_periods=actual, forecast_periods=forecast, line_items=items,
        scenario_selector=selector, scenario_values=scenario_values,
        volume_inputs=volume, price_inputs=price, cost_inputs=cost,
        key_metrics=_key_metrics(items, layout, book), source="heuristic",
    )


# --------------------------------------------------------------------------- validation (§8.2)


def validate_map(mm: ModelMap, book: WorkbookData, layout: Layout) -> list[str]:
    """Problems that make a map unusable. Empty list = valid."""
    problems: list[str] = []
    existing = set(book.constants) | set(book.formulas)
    ids = {li.id for li in mm.line_items}
    for li in mm.line_items:
        if li.sheet not in layout.sheets:
            problems.append(f"line item {li.id}: unknown sheet {li.sheet!r}")
            continue
        if li.id != row_id(li.sheet, li.row):
            problems.append(f"line item {li.id}: id must be '{row_id(li.sheet, li.row)}'")
        for child in li.children:
            if child not in ids:
                problems.append(f"line item {li.id}: child {child} is not a line item")
                continue
            ch = mm.item(child)
            if ch and ch.unit == "percent" and li.unit == "currency":
                problems.append(f"line item {li.id}: percentage row {child} cannot be a child of a currency total")
            if ch and ch.sheet != li.sheet:
                problems.append(f"line item {li.id}: child {child} is on another sheet")
    for ref in [mm.scenario_selector] if mm.scenario_selector else []:
        if ref not in existing:
            problems.append(f"scenario selector {ref} does not exist")
    for field_name in ("volume_inputs", "price_inputs", "cost_inputs"):
        for ref in getattr(mm, field_name):
            if ref not in book.constants:
                problems.append(f"{field_name}: {ref} is not an input cell")
    for metric, refs in mm.key_metrics.items():
        for ref in refs:
            if ref not in existing:
                problems.append(f"key metric {metric}: {ref} does not exist")
    return problems
