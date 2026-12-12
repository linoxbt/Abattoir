"""Stages 1-3 on fixtures: ingest refusals, the dependency graph, layout roles and the heuristic map."""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import Workbook
from openpyxl.workbook.defined_name import DefinedName

from abattoir.formula import CellRef, ParseContext, RangeRef, parse, references
from abattoir.graph import build_graph
from abattoir.ingest import UnsupportedWorkbook, load_workbook
from abattoir.layout import detect_layout, parse_period
from abattoir.mapper import classify_label, heuristic_map, validate_map
from abattoir.models import CellRole
from fixtures import build_mini

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def mini(tmp_path_factory):
    path = build_mini(tmp_path_factory.mktemp("g") / "mini.xlsx")
    book = load_workbook(path)
    graph = build_graph(book)
    return book, graph, detect_layout(book, graph)


# ----------------------------------------------------------------------------- parsing and graph


def test_parser_resolves_cross_sheet_ranges_and_names():
    ctx = ParseContext(sheets=["P&L", "Inputs"], names={"RATE": {None: "Inputs!$B$4"}},
                       dims={"P&L": (40, 13), "Inputs": (10, 2)})
    node = parse("=SUM('P&L'!B5:B7)*Rate+Inputs!B2", "P&L", ctx)
    refs = list(references(node))
    ranges = [r for r in refs if isinstance(r, RangeRef)]
    cells = {r.ref for r in refs if isinstance(r, CellRef)}
    assert [(r.sheet, r.r1, r.r2, r.c1) for r in ranges] == [("P&L", 5, 7, 2)]
    assert cells == {"Inputs!B4", "Inputs!B2"}  # the defined name resolved to its target


def test_graph_edges_cross_sheets_and_names(mini):
    book, graph, _ = mini
    assert "Inputs!B4" in graph.precedents("Model!B6")  # direct cross-sheet reference
    assert "Inputs!B1" in graph.precedents("Inputs!B2")
    assert {"Model!B6", "Model!B7"} <= set(graph.precedents("Model!B8"))  # range expands to cells
    assert "Summary!C5" in graph.descendants("Inputs!B4")
    # Topological order: every precedent of a formula comes before it.
    pos = {r: i for i, r in enumerate(graph.order)}
    assert all(pos[p] < pos[r] for r in graph.order for p in graph.precedents(r) if p in pos)


def test_cycles_are_refused(tmp_path: Path):
    wb = Workbook()
    ws = wb.active
    ws["A1"], ws["A2"] = "=A2+1", "=A1+1"
    wb.save(tmp_path / "cycle.xlsx")
    with pytest.raises(UnsupportedWorkbook, match="(?i)circular|cycle"):
        build_graph(load_workbook(tmp_path / "cycle.xlsx"))


@pytest.mark.parametrize("formula, pattern", [
    ("=RAND()*2", "RAND"),
    ("=NOW()", "NOW"),
    ("=[1]Other!A1", "(?i)external"),
])
def test_unsupported_workbooks_fail_loudly(tmp_path: Path, formula: str, pattern: str):
    wb = Workbook()
    ws = wb.active
    ws["A1"], ws["A2"] = 1, formula
    wb.save(tmp_path / "bad.xlsx")
    with pytest.raises(UnsupportedWorkbook, match=pattern):
        build_graph(load_workbook(tmp_path / "bad.xlsx"))


def test_workbook_without_formulas_is_refused(tmp_path: Path):
    wb = Workbook()
    wb.active["A1"] = 1
    wb.save(tmp_path / "flat.xlsx")
    with pytest.raises(UnsupportedWorkbook):
        load_workbook(tmp_path / "flat.xlsx")


# ----------------------------------------------------------------------------- layout


@pytest.mark.parametrize("text, period, kind", [
    ("Q1 2025", "Q1 2025", None), ("2026 Q3", "Q3 2026", None), ("FY2027", "FY2027", None),
    ("FY2025A", "FY2025", "actual"), ("2026F", "FY2026", "forecast"),
])
def test_parse_period(text, period, kind):
    got = parse_period(text)
    assert got is not None and got[0] == period and got[1] == kind


def test_layout_roles_and_periods(mini):
    _, _, layout = mini
    assert layout.period("Model!B6") == "Q1 2025" and layout.period("Model!M6") == "Q4 2027"
    assert layout.period_kind("Model!E6") == "actual" and layout.period_kind("Model!F6") == "forecast"
    assert layout.row_label("Model!H8") == "Total Revenue"
    roles = {ref: layout.cells[ref].role for ref in ("Model!B5", "Model!F5", "Inputs!B4", "Model!A8", "Model!B2")}
    assert roles["Model!B5"] == CellRole.ACTUAL  # typed number in an actual period
    assert roles["Model!F5"] in (CellRole.FORMULA, CellRole.OUTPUT)
    assert roles["Inputs!B4"] == CellRole.INPUT
    assert roles["Model!A8"] == CellRole.LABEL and roles["Model!B2"] == CellRole.HEADER
    # Relative form: every forecast formula in a consistent row reads the same.
    assert len({layout.cells[f"Model!{c}6"].r1c1 for c in "FGHIJKLM"}) == 1


# ----------------------------------------------------------------------------- mapper


@pytest.mark.parametrize("label, kind, unit", [
    ("Total Revenue", "total", "currency"), ("Total customers", "total", "count"),
    ("Gross Margin %", "ratio", "percent"), ("Unit price", "driver", "price"),
    ("Customers", "count", "count"), ("Starter revenue", "revenue", "currency"),
])
def test_classify_label(label, kind, unit):
    assert classify_label(label)[:2] == (kind, unit)


def test_heuristic_map_of_mini_model(mini):
    book, graph, layout = mini
    mm = heuristic_map(book, graph, layout)
    assert validate_map(mm, book, layout) == []
    total = mm.item("Model!8")
    # "Units" sits directly above the revenue lines but is a driver, not part of Total Revenue.
    assert total.kind == "total" and total.children == ["Model!6", "Model!7"]
    assert mm.scenario_selector == "Inputs!B1" and mm.scenario_values == ["Base", "High", "Low"]
    assert "Inputs!B4" in mm.price_inputs
    assert set(mm.volume_inputs) == {f"Model!{c}5" for c in "BCDE"}
    assert mm.key_metrics["Revenue"][0] == "Model!B8"


def test_heuristic_map_of_demo_model():
    book = load_workbook(ROOT / "demo" / "helio_model.xlsx")
    graph = build_graph(book)
    layout = detect_layout(book, graph)
    mm = heuristic_map(book, graph, layout)
    assert validate_map(mm, book, layout) == []
    assert mm.item("Revenue!16").children == [f"Revenue!{r}" for r in range(11, 16)]
    assert mm.scenario_selector == "Assumptions!B3"
    assert mm.scenario_values == ["Base", "Upside", "Downside"]
    assert "P&L!H6" not in mm.cost_inputs  # B2's pasted value is a hardcode, not an assumption
    assert set(mm.key_metrics) >= {"Revenue", "EBITDA"}
