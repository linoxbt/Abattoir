"""Real-world layouts the demo model does not exercise (audit M-1, B-1, M-2, M-3, M-4, B-7 to B-12).

Each test builds a small workbook, audits it without Gemini and checks what a reviewer would: the
planted error is found, a clean layout raises nothing, and anything not checked is said out loud.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections import Counter

import pytest
from openpyxl import Workbook
from openpyxl.utils import get_column_letter as L
from openpyxl.worksheet.datavalidation import DataValidation

from abattoir.audit import run_audit
from abattoir.config import Settings
from abattoir.engine import CompiledEngine, _round_decimal, _round_half_away
from abattoir.graph import build_graph
from abattoir.ingest import UnsupportedWorkbook, load_workbook
from abattoir.layout import detect_layout
from abattoir.mapper import heuristic_map
from abattoir.pipeline import NOTHING_TESTED


@pytest.fixture()
def audit(tmp_path):
    settings = dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path / "data")

    def run(wb: Workbook, name: str = "m.xlsx"):
        path = tmp_path / name
        wb.save(path)
        return run_audit(path, settings=settings, use_llm=False).report

    return run


def high_or_medium(report):
    return [f for f in report.findings if f.severity in ("high", "medium")]


# --------------------------------------------------------------------------- M-1 date headers


def monthly(step_formulas: bool, broken: bool = True) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "PL"
    ws["A1"], ws["A3"], ws["B3"] = "Monthly model", "Price", 10.0
    for i in range(12):
        c = L(i + 2)
        if step_formulas and i:
            ws[f"{c}5"] = f"=EDATE({L(i + 1)}5,1)"
        else:
            ws[f"{c}5"] = dt.datetime(2026, i + 1, 1)
        ws[f"{c}5"].number_format = "mmm-yy"
        ws[f"{c}6"] = 100.0 + i
        ws[f"{c}7"] = f"={c}6*$B$3"
        ws[f"{c}8"] = f"={c}7*0.3"  # one line computed from another (B-7)
        ws[f"{c}9"] = f"=SUM({c}7:{c}{7 if broken and i == 6 else 8})"
    for r, label in ((6, "Customers"), (7, "Product revenue"), (8, "Services revenue"), (9, "Total revenue")):
        ws[f"A{r}"] = label
    return wb


@pytest.mark.parametrize("step_formulas", [False, True])
def test_date_headers_are_periods_and_the_short_sum_is_found(audit, step_formulas):
    report = audit(monthly(step_formulas))
    assert report.model_map.periods[:2] == ["Jan-26", "Feb-26"] and len(report.model_map.periods) == 12
    found = high_or_medium(report)
    assert [f.culprit for f in found] == ["PL!H9"]
    assert found[0].fix.edits == {"PL!H9": "=SUM(H7:H8)"}
    assert not [f for f in report.findings if f.kind == "other"]  # B-7: dependent lines are not a fault


def test_clean_monthly_model_raises_nothing(audit):
    report = audit(monthly(False, broken=False))
    assert report.findings == [] and report.invariants


# --------------------------------------------------------------------------- B-1 FY columns


def quarters_with_fy(hardcode: bool = False) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "PL"
    inp = wb.create_sheet("Inputs")
    for r, (label, v) in enumerate([("Price per unit", 100.0), ("Units growth", 0.05), ("Cost per unit", 40.0),
                                     ("Opening units", 1000.0)], start=3):
        inp[f"A{r}"], inp[f"B{r}"] = label, v
    cols, year = [], 2025
    c = 2
    for y in range(3):
        for q in range(4):
            cols.append((c, f"Q{q + 1} {year + y}", "q"))
            c += 1
        cols.append((c, f"FY{year + y}", "fy"))
        c += 1
    ws["A1"] = "Test Co P&L"
    for r, label in ((5, "Units"), (6, "Revenue"), (7, "COGS"), (8, "Gross Profit")):
        ws[f"A{r}"] = label
    prev = None
    quarter_cols: list[int] = []
    for col, header, kind in cols:
        x = L(col)
        ws[f"{x}2"] = header
        ws[f"{x}3"] = "A" if col < 7 else "F"
        if kind == "fy":
            first = L(quarter_cols[-4])
            ws[f"{x}5"] = f"={L(quarter_cols[-1])}5"
            for r in (6, 7, 8):
                ws[f"{x}{r}"] = f"=SUM({first}{r}:{L(quarter_cols[-1])}{r})"
            continue
        ws[f"{x}5"] = "=Inputs!$B$6" if prev is None else f"={prev}5*(1+Inputs!$B$4)"
        ws[f"{x}6"] = f"={x}5*Inputs!$B$3"
        ws[f"{x}7"] = f"={x}5*Inputs!$B$5"
        ws[f"{x}8"] = f"={x}6-{x}7"
        prev = x
        quarter_cols.append(col)
    if hardcode:
        ws["I6"] = 13400.0  # Q2 2026 revenue typed over
    return wb


def test_fy_total_columns_are_not_part_of_the_quarterly_series(audit):
    report = audit(quarters_with_fy())
    assert len(report.model_map.periods) == 12 and all(p.startswith("Q") for p in report.model_map.periods)
    assert report.findings == []  # B-1: no pattern break at the quarter after an FY column


def test_planted_hardcode_after_an_fy_column_gets_a_series_aware_fix(audit):
    report = audit(quarters_with_fy(hardcode=True))
    found = high_or_medium(report)
    assert [f.culprit for f in found] == ["PL!I6"]
    assert found[0].fix.edits == {"PL!I6": "=I5*Inputs!$B$3"}


def test_quarter_after_fy_reads_the_previous_quarter_in_the_series_translation(tmp_path):
    path = tmp_path / "fy.xlsx"
    quarters_with_fy().save(path)
    book = load_workbook(path)
    layout = detect_layout(book, build_graph(book))
    assert layout.sheets["PL"].summary_cols == {6: "FY2025", 11: "FY2026", 16: "FY2027"}
    # C5 (=B5*...) copied to G5 skips the FY column F: it reads E5, as the modeller wrote it.
    assert layout.translate("=B5*(1+Inputs!$B$4)", "PL!C5", "PL!G5") == "=E5*(1+Inputs!$B$4)"
    assert layout.cells["PL!G5"].r1c1 == layout.cells["PL!C5"].r1c1


def test_growth_rate_inputs_are_not_volumes(tmp_path):
    path = tmp_path / "fy.xlsx"
    quarters_with_fy().save(path)
    book = load_workbook(path)
    graph = build_graph(book)
    mm = heuristic_map(book, graph, detect_layout(book, graph))
    assert "Inputs!B4" not in mm.volume_inputs  # "Units growth" is a rate (B-8)


# --------------------------------------------------------------------------- M-2 no Actual/Forecast row


def test_row_patterns_are_checked_without_actual_forecast_markers(audit):
    wb = Workbook()
    ws = wb.active
    ws.title = "PL"
    ws["A3"], ws["B3"], ws["A4"], ws["B4"] = "Price", 10.0, "Growth", 0.05
    for i in range(12):
        c = L(i + 3)
        ws[f"{c}5"] = f"Q{i % 4 + 1} {2025 + i // 4}"
        ws[f"{c}6"] = 100.0 if i == 0 else f"={L(i + 2)}6*(1+$B$4)"
        ws[f"{c}7"] = f"={c}6*$B$3" + ("*1.1" if i == 7 else "")
    ws["A6"], ws["A7"] = "Customers", "Revenue"
    report = audit(wb)
    assert [f.culprit for f in high_or_medium(report)] == ["PL!J7"]
    assert any("no Actual/Forecast marker" in w for w in report.warnings)


# --------------------------------------------------------------------------- M-3 rule caps


def test_large_models_keep_every_rule_type_and_report_what_was_dropped(audit):
    wb = Workbook()
    inp = wb.active
    inp.title = "Inputs"
    ws = wb.create_sheet("Model")
    inp["A3"], inp["B3"] = "Scenario", "Base"
    dv = DataValidation(type="list", formula1='"Base,Upside"')
    inp.add_data_validation(dv)
    dv.add("B3")
    inp["A4"], inp["B4"] = "Growth", '=IF(B3="Upside",B6,B5)'
    inp["A5"], inp["B5"], inp["A6"], inp["B6"] = "Base growth", 0.05, "Upside growth", 0.1
    for c in range(2, 14):
        ws.cell(2, c, f"Q{(c - 2) % 4 + 1} {2025 + (c - 2) // 4}")
        ws.cell(3, c, "A" if c < 6 else "F")
    for r in range(5, 140):
        ws.cell(r, 1, f"Line {r}")
        for c in range(2, 14):
            ws.cell(r, c, 100.0 if c < 6 else f"={L(c - 1)}{r}*(1+Inputs!$B$4)")
    ws["C5"] = "=B5*(1+Inputs!$B$4)"  # an actual that moves with the scenario
    report = audit(wb)
    types = Counter(i.type.value for i in report.invariants)
    assert types["scenario_isolation"] == 1
    assert any(f.kind == "scenario_leak" and f.culprit == "Model!C5" for f in report.findings)
    assert any("were not run to stay within the time budget" in w for w in report.warnings)


# --------------------------------------------------------------------------- M-1 loud empty result, M-4


def test_a_workbook_without_periods_says_nothing_was_tested(audit):
    wb = Workbook()
    ws = wb.active
    ws["A1"], ws["A2"], ws["B2"], ws["A3"], ws["B3"] = "x", "a", 1.0, "b", "=B2*2"
    report = audit(wb)
    assert report.invariants == [] and NOTHING_TESTED in report.warnings
    assert any("no period header" in w for w in report.warnings)


def test_functions_no_engine_knows_are_refused(audit):
    wb = Workbook()
    ws = wb.active
    ws["B2"], ws["B3"], ws["C3"] = 3.0, '=CELL("row",B2)', "=B3+1"
    with pytest.raises(UnsupportedWorkbook) as e:
        audit(wb)
    assert "CELL is not supported" in str(e.value)


# --------------------------------------------------------------------------- B-10 engine semantics


def test_rounding_and_numeric_text_match_excel(tmp_path):
    assert _round_half_away(2.675, 2) == 2.68 and _round_half_away(-2.5, 0) == -3.0
    assert _round_decimal(2.0000001, 2, "ROUND_UP") == 2.01
    wb = Workbook()
    ws = wb.active
    ws["A1"] = 5.0
    cells = {"B1": "=ROUND(2.4999999999,0)", "B2": '=COUNT("5",A1)', "B3": '="1,000"+1', "B4": '="1_000"+1',
             "B5": '="inf"+0', "B6": "=COUNT(TRUE,A1)"}
    for ref, f in cells.items():
        ws[ref] = f
    path = tmp_path / "e.xlsx"
    wb.save(path)
    book = load_workbook(path)
    base = CompiledEngine(book, build_graph(book)).baseline
    got = {r: base[f"Sheet!{r}"] for r in cells}
    assert got["B1"] == 2.0 and got["B2"] == 2.0 and got["B3"] == 1001.0 and got["B6"] == 2.0
    assert str(got["B4"].code) == "#VALUE!" and str(got["B5"].code) == "#VALUE!"


# --------------------------------------------------------------------------- B-11 incomplete-total fix


def test_incomplete_total_fix_extends_a_pure_sum_only():
    from abattoir.localize import _summed_rows
    from abattoir.formula import ParseContext, parse

    ctx = ParseContext(sheets=["S", "Other"], names={}, dims={"S": (20, 5), "Other": (20, 5)})
    assert _summed_rows(parse("=SUM(B3:B5)", "S", ctx), "S", 2) == {3, 4, 5}
    assert _summed_rows(parse("=B3+B4+SUM(B6:B6)", "S", ctx), "S", 2) == {3, 4, 6}
    for other in ("=SUM(B3:B5)/1000", "=B3+B4-B5", "=B3+Other!B4", "=SUM(B3:C5)"):
        assert _summed_rows(parse(other, "S", ctx), "S", 2) is None, other


# --------------------------------------------------------------------------- B-12 scenario switch, key metrics


def switch_model(numeric: bool, compared: bool = True) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "M"
    ws["A1"], ws["B1"] = ("Case", 1.0) if numeric else ("Currency", "USD")
    if not numeric:
        dv = DataValidation(type="list", formula1='"USD,EUR"')
        ws.add_data_validation(dv)
        dv.add("B1")
    ws["A2"], ws["B2"] = "Growth", ("=CHOOSE(B1,0.05,0.1,0.02)" if numeric
                                    else ('=IF(B1="EUR",0.04,0.05)' if compared else '=B1&" view"'))
    ws["A3"], ws["B3"] = "Revenue", "=100*(1+B2)"
    ws["A4"], ws["B4"] = "Threshold check", "=IF(B3=105,1,0)"  # compares a number, but B3 is no switch
    return wb


def test_numeric_scenario_switches_are_found(tmp_path):
    path = tmp_path / "s.xlsx"
    switch_model(numeric=True).save(path)
    book = load_workbook(path)
    graph = build_graph(book)
    mm = heuristic_map(book, graph, detect_layout(book, graph))
    assert mm.scenario_selector == "M!B1" and mm.scenario_values == ["1", "2", "3"]


def test_a_drop_down_no_formula_branches_on_is_not_a_scenario(tmp_path):
    path = tmp_path / "s.xlsx"
    switch_model(numeric=False, compared=False).save(path)
    book = load_workbook(path)
    graph = build_graph(book)
    assert heuristic_map(book, graph, detect_layout(book, graph)).scenario_selector is None


def test_adjusted_metric_labels_are_key_metrics(tmp_path):
    from abattoir.mapper import _key_metrics, _loose_metric, _metric_label

    assert _metric_label("Adjusted EBITDA ($000)") == "ebitda"
    assert not _loose_metric("ebitda margin", ("ebitda",), "EBITDA")
    assert not _loose_metric("product revenue", ("revenue",), "Revenue")
    assert _loose_metric("total net revenue", ("revenue",), "Revenue")
    del _key_metrics


# --------------------------------------------------------------------------- B-9 errored rules


def test_a_rule_that_crashes_is_reported_not_counted_as_passed(audit, monkeypatch):
    from abattoir.rules.library import CHECKERS
    from abattoir.models import InvariantType

    def boom(*a, **k):
        raise RuntimeError("bad rule")

    monkeypatch.setattr(CHECKERS[InvariantType.ADDITIVITY], "evaluate", boom)
    report = audit(monthly(False, broken=False))
    errored = [r for r in report.rule_results if r.error]
    assert errored and all(not r.failed for r in errored)
    assert any("could not be evaluated" in w and "not counted as passed" in w for w in report.warnings)


def test_a_formula_that_cannot_be_copied_is_unknown_not_reused():
    """Audit B-17: a failed translation returned the formula unshifted, so cells written at different
    places compared as the same pattern and a fix could point at the wrong cells."""
    from abattoir.layout import _relative_form, series_translate

    assert _relative_form("=A1+B1", "B2", "A2") is None  # would need column A-1
    assert _relative_form("=B1*2", "C1", "D1") == "=C1*2"
    assert series_translate("=A1+B1", "S!B2", "S!A2", None) is None
