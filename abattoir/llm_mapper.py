"""Stage 3 with Gemini — the semantic mapper (spec §8.2).

A compact summary of each sheet goes to Gemini (labels, period headers, role counts, the first formula
of each row; never every cell). The reply is a schema-enforced classification that is validated against
the workbook: every row and cell must exist, a total's children must share its unit and sheet (or be
read by its formula), and the scenario selector must be a typed cell. Invalid output is sent back once
with the errors; a second failure, or no Gemini at all, falls back to the heuristic map.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from abattoir.engine import as_float
from abattoir.graph import DependencyGraph
from abattoir.ingest import WorkbookData
from abattoir.layout import Layout
from abattoir.llm import LLM
from abattoir.narrate import safe_label
from abattoir.mapper import heuristic_map, validate_map
from abattoir.models import LineItem, ModelMap
from abattoir.refs import col_letter, coords, make, sort_key

MetricName = Literal["Revenue", "Gross Profit", "EBITDA", "Net Income", "ARR", "Cash"]


class MapRow(BaseModel):
    row: str = Field(description='Row id exactly as in the input, e.g. "P&L!17"')
    kind: Literal["revenue", "cost", "total", "subtotal", "ratio", "metric", "driver", "count", "other"]
    unit: Literal["currency", "count", "percent", "price", "other"]
    children: list[str] = Field(default_factory=list, description="Row ids that add up to this total")
    declared_break: bool = False


class KeyMetric(BaseModel):
    name: MetricName
    row: str


class LLMModelMap(BaseModel):
    title: str
    currency: str = "USD"
    rows: list[MapRow]
    scenario_selector: str | None = None
    scenario_values: list[str] = Field(default_factory=list)
    volume_inputs: list[str] = Field(default_factory=list, description="Cell refs or row ids")
    price_inputs: list[str] = Field(default_factory=list, description="Cell refs or row ids")
    cost_inputs: list[str] = Field(default_factory=list, description="Cell refs or row ids")
    key_metrics: list[KeyMetric] = Field(default_factory=list)


# ----------------------------------------------------------------------------- summary


def summarize(book: WorkbookData, layout: Layout) -> dict:
    """What Gemini sees: structure and labels, no computed values."""
    sheets = []
    for sheet in book.sheets:
        sl = layout.sheets.get(sheet)
        if sl is None:
            continue
        entry: dict = {"name": sheet, "label_column": col_letter(sl.label_col) if sl.label_col else None}
        rows = []
        if sl.is_period_sheet:
            entry["periods"] = [{"col": col_letter(c), "period": p, "kind": sl.period_kind.get(c)}
                                for c, p in sorted(sl.period_cols.items())]
            for row, label in sorted(sl.row_labels.items()):
                cells = layout.row_cells(sheet, row)
                formulas = [c for c in cells if c in book.formulas]
                constants = [c for c in cells if c in book.constants and as_float(book.constants[c]) is not None]
                if not formulas and not constants:
                    continue
                item = {"row": f"{sheet}!{row}", "label": label, "formulas": len(formulas), "constants": len(constants)}
                if formulas:
                    item["first_formula"] = layout.cells[formulas[0]].r1c1
                rows.append(item)
        else:
            by_row: dict[int, list[str]] = {}
            for ref in list(book.constants) + list(book.formulas):
                s, r, _ = coords(ref)
                if s == sheet and (sl.label_col is None or coords(ref)[2] != sl.label_col):
                    by_row.setdefault(r, []).append(ref)
            for row, refs in sorted(by_row.items()):
                label = sl.row_labels.get(row)
                if not label:
                    continue
                cells = []
                for ref in sorted(refs, key=sort_key):
                    v = book.constants.get(ref)
                    kind = "formula" if ref in book.formulas else ("number" if as_float(v) is not None else "text")
                    cell = {"ref": ref, "type": kind}
                    header = layout.cells[ref].col_header if ref in layout.cells else None
                    if header:
                        cell["column_header"] = header
                    if kind == "text":
                        cell["text"] = str(v)[:40]  # labels and scenario names, never numbers
                    cells.append(cell)
                rows.append({"row": f"{sheet}!{row}", "label": label, "cells": cells[:8]})
        entry["rows"] = rows
        sheets.append(entry)
    return {
        "file": book.file_name,
        "sheets": sheets,
        "validation_lists": [{"cell": ref, "values": vals} for ref, vals in sorted(book.validations.items())],
        "defined_names": {name: targets.get(None) or next(iter(targets.values()))
                          for name, targets in sorted(book.names.items())},
    }


# ----------------------------------------------------------------------------- validation


def _row_cells(book: WorkbookData, layout: Layout, row_id: str) -> list[str]:
    sheet, row = row_id.rsplit("!", 1)
    sl = layout.sheets.get(sheet)
    if sl is None or not row.isdigit():
        return []
    if sl.is_period_sheet:
        return [c for c in layout.row_cells(sheet, int(row)) if c in book.formulas or c in book.constants]
    return sorted([c for c in list(book.constants) + list(book.formulas)
                   if coords(c)[0] == sheet and coords(c)[1] == int(row)
                   and (sl.label_col is None or coords(c)[2] != sl.label_col)], key=sort_key)


def _input_cells(book: WorkbookData, graph: DependencyGraph, layout: Layout, ref: str) -> list[str]:
    """Typed numbers something depends on: the cell itself, or every such cell of a row id."""
    candidates = [ref] if not ref.rsplit("!", 1)[1].isdigit() else _row_cells(book, layout, ref)
    return [c for c in candidates
            if c in book.constants and as_float(book.constants[c]) is not None and graph.dependents(c)]


def _adds_up_somewhere(book: WorkbookData, layout: Layout, baseline: dict, total: str, children: list[str]) -> bool:
    """True when, in at least one period column, the total equals the sum of the children on the baseline.

    A real total adds up wherever its formula is right (B1's Total Revenue does in every actual quarter);
    a hierarchy that never adds up anywhere (Gross Profit as the sum of its COGS lines) is not one.
    """
    sheet, row = total.rsplit("!", 1)
    sl = layout.sheets.get(sheet)
    if sl is None or not sl.is_period_sheet:
        return True  # nothing to compare per period
    for col in sl.period_cols:
        t = as_float(baseline.get(make(sheet, int(row), col)))
        parts = [as_float(baseline.get(make(c.rsplit("!", 1)[0], int(c.rsplit("!", 1)[1]), col))) for c in children]
        if t is None or any(v is None for v in parts):
            continue
        if abs(t - sum(parts)) <= max(1e-6 * abs(t), 0.005):  # type: ignore[arg-type]
            return True
    return False


def _same_periods(layout: Layout, a: str, b: str) -> bool:
    sa, sb = layout.sheets.get(a.rsplit("!", 1)[0]), layout.sheets.get(b.rsplit("!", 1)[0])
    return bool(sa and sb and set(sa.period_cols.values()) & set(sb.period_cols.values()))


def validate(m: LLMModelMap, book: WorkbookData, graph: DependencyGraph, layout: Layout,
             baseline: dict | None = None) -> list[str]:
    errors: list[str] = []
    known = {f"{s}!{r}" for s, sl in layout.sheets.items() for r in sl.row_labels}
    rows = {r.row: r for r in m.rows}
    for r in m.rows:
        if r.row not in known:
            errors.append(f"row {r.row} is not a labelled row of the workbook")
            continue
        parent_cells = _row_cells(book, layout, r.row)
        reads = {p for c in parent_cells for p in graph.precedents(c)}
        for child in r.children:
            if child not in known:
                errors.append(f"child {child} of {r.row} is not a labelled row")
                continue
            if child == r.row:
                errors.append(f"{r.row} lists itself as a child")
            same_sheet = child.rsplit("!", 1)[0] == r.row.rsplit("!", 1)[0]
            if not same_sheet and not _same_periods(layout, r.row, child):
                errors.append(f"child {child} of {r.row} has different periods: a yearly figure built from quarters "
                              f"is a roll-up, which is checked separately, not a total; give {r.row} no children")
                continue
            if not same_sheet and not (set(_row_cells(book, layout, child)) & reads):
                errors.append(f"child {child} of {r.row} is on another sheet and not read by its formula")
            c = rows.get(child)
            if c and r.unit == "currency" and c.unit in ("percent", "count", "price"):
                errors.append(f"{child} ({c.unit}) cannot be a child of the currency total {r.row}")
        if (baseline is not None and r.kind in ("total", "subtotal") and r.children
                and all(ch in known for ch in r.children)
                and not _adds_up_somewhere(book, layout, baseline, r.row, r.children)):
            errors.append(f"{r.row} never equals the sum of {', '.join(r.children)} in any period, so it is not "
                          f"their total: classify it as a metric (e.g. gross profit = revenue - costs) or fix its children")
    if m.scenario_selector:
        sel = m.scenario_selector
        if sel not in book.constants:
            errors.append(f"scenario selector {sel} is not a typed cell")
        elif not m.scenario_values:
            errors.append("scenario_values is empty")
        elif sel in book.validations and not set(m.scenario_values) <= set(book.validations[sel]):
            errors.append(f"scenario values {m.scenario_values} are not all in the list {book.validations[sel]}")
    for field_name in ("volume_inputs", "price_inputs", "cost_inputs"):
        for ref in getattr(m, field_name):
            if "!" not in ref:
                errors.append(f"{field_name}: {ref} is neither a row id nor a cell")
            elif ref.rsplit("!", 1)[1].isdigit() and ref not in known:
                errors.append(f"{field_name}: {ref} is not a labelled row")
            elif not _input_cells(book, graph, layout, ref):
                errors.append(f"{field_name}: {ref} holds no typed number that the model uses")
    for km in m.key_metrics:
        if km.row not in known or not _row_cells(book, layout, km.row):
            errors.append(f"key metric {km.name}: {km.row} has no cells")
    return errors


# ----------------------------------------------------------------------------- conversion


def to_model_map(m: LLMModelMap, base: ModelMap, book: WorkbookData, graph: DependencyGraph,
                 layout: Layout) -> ModelMap:
    """Gemini's classification on top of the layout-derived skeleton (periods come from the layout)."""
    items: dict[str, LineItem] = {li.id: li for li in base.line_items}  # rows Gemini skipped keep theirs
    for r in m.rows:
        sheet, row = r.row.rsplit("!", 1)
        label = layout.sheets[sheet].row_labels.get(int(row), r.row)
        kind = "metric" if r.kind in ("total", "subtotal") and not r.children else r.kind  # a total of nothing
        items[r.row] = LineItem(id=r.row, label=label, sheet=sheet, row=int(row), kind=kind, unit=r.unit,
                                children=sorted(set(r.children), key=lambda x: int(x.rsplit("!", 1)[1]))
                                if r.kind in ("total", "subtotal") else [],
                                declared_break=r.declared_break)

    def cells(rows: list[str]) -> list[str]:
        out: list[str] = []
        for row_id in rows:
            out += [c for c in _input_cells(book, graph, layout, row_id) if c != m.scenario_selector]
        return sorted(set(out), key=sort_key)

    # A key metric uses the row with that label holding the most periods (the quarterly P&L row rather
    # than its annual summary), the same rule as the heuristic map: impacts are then priced per quarter.
    key_metrics = {km.name: _widest_row(book, layout, km.row) for km in m.key_metrics}
    return base.model_copy(update={
        # The title is shown on every screen: Gemini's must be one plain line whose numbers come from
        # the workbook's own text, else the heuristic title is used.
        "title": safe_label(m.title, [str(v) for v in book.constants.values() if isinstance(v, str)]
                            + list(book.sheets) + list(base.periods), max_len=80) or base.title,
        "currency": m.currency or base.currency,
        "line_items": sorted(items.values(), key=lambda li: (book.sheets.index(li.sheet), li.row)),
        "scenario_selector": m.scenario_selector,
        "scenario_values": list(m.scenario_values) if m.scenario_selector else [],
        # An empty class falls back to the heuristic's list: no volume inputs would silently drop the
        # homogeneity rule, and an empty answer is more often an omission than a judgement.
        "volume_inputs": cells(m.volume_inputs) or list(base.volume_inputs),
        "price_inputs": cells(m.price_inputs) or list(base.price_inputs),
        "cost_inputs": cells(m.cost_inputs) or list(base.cost_inputs),
        "key_metrics": {k: v for k, v in key_metrics.items() if v} or base.key_metrics,
        "source": "llm",
    })


def _widest_row(book: WorkbookData, layout: Layout, row_id: str) -> list[str]:
    sheet, row = row_id.rsplit("!", 1)
    label = (layout.sheets[sheet].row_labels.get(int(row)) or "").strip().lower()
    best = _row_cells(book, layout, row_id)
    for s, sl in layout.sheets.items():
        if not sl.is_period_sheet:
            continue
        for r, text in sl.row_labels.items():
            if text.strip().lower() == label:
                cells = _row_cells(book, layout, f"{s}!{r}")
                if len(cells) > len(best):
                    best = cells
    return best


def llm_map(llm: LLM, book: WorkbookData, graph: DependencyGraph, layout: Layout,
            baseline: dict | None = None) -> tuple[ModelMap, list[str]]:
    base = heuristic_map(book, graph, layout)
    payload = summarize(book, layout)
    feedback = None
    previous: list[str] = []
    for attempt in range(2):
        res = llm.generate(stage="map", prompt="mapper", payload=payload, schema=LLMModelMap,
                           file_sha=book.sha256, feedback=feedback)
        if res.data is None:
            return base, [f"Gemini map unavailable ({res.error}); used the heuristic map"]
        errors = validate(res.data, book, graph, layout, baseline)
        if not errors:
            mm = to_model_map(res.data, base, book, graph, layout)
            problems = validate_map(mm, book, layout)
            if not problems:
                note = [] if attempt == 0 else [f"Gemini map accepted after one correction round "
                                                 f"({len(previous)} problems, e.g. {previous[0]})"]
                return mm, note
            errors = problems
        previous = errors
        feedback = "\n".join(f"- {e}" for e in errors[:30])
    return base, [f"Gemini map failed validation twice ({len(errors)} problems, e.g. {errors[0]}); used the heuristic map"]


def make_map_fn(llm: LLM):
    """Stage-3 hook for the pipeline. The baseline values come from a throwaway compiled engine: the
    adds-up check needs numbers, and Gemini never sees them."""
    def fn(book, graph, layout):
        from abattoir.engine import CompiledEngine, FormulasEngine, Unsupported

        try:
            baseline = CompiledEngine(book, graph).baseline
        except Unsupported:
            baseline = FormulasEngine(book).baseline
        return llm_map(llm, book, graph, layout, baseline)
    return fn


__all__ = ["LLMModelMap", "llm_map", "make_map_fn", "summarize", "validate", "make", "to_model_map"]
