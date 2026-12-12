"""Correct models that once drew High findings with harmful fixes (final review H-3, H-4).

Each workbook is ordinary modelling practice. The audit must not call it a High error, and must never
offer a fix that deletes a price rise, overwrites history or points at the label column.
"""

from __future__ import annotations

import dataclasses

import pytest
from openpyxl import Workbook
from openpyxl.utils import get_column_letter as L

from abattoir.audit import run_audit
from abattoir.config import Settings


@pytest.fixture()
def audit(tmp_path):
    settings = dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path / "data")

    def run(wb: Workbook):
        path = tmp_path / "m.xlsx"
        wb.save(path)
        return run_audit(path, settings=settings, use_llm=False).report

    return run


QUARTERS = [f"Q{q} {y}{'A' if y == 2025 else 'F'}" for y in (2025, 2026, 2027) for q in (1, 2, 3, 4)]


def _quarterly(ws, rows: dict[str, callable], start_row: int = 5):
    """Write a header of quarters in row 3 and one formula row per label (f(col_index) -> formula)."""
    for j, h in enumerate(QUARTERS, start=2):
        ws.cell(3, j, h)
    for i, (label, fn) in enumerate(rows.items(), start=start_row):
        ws.cell(i, 1, label)
        for j in range(2, 2 + len(QUARTERS)):
            ws.cell(i, j, fn(j))


def _cells(report, row: int) -> set[str]:
    return {c for f in report.findings for c in f.cells if c.endswith(str(row)) and c.startswith("Model!")}


def test_a_price_rise_each_q1_is_not_a_pattern_break(audit):
    wb = Workbook()
    a = wb.active
    a.title = "Inputs"
    a["A3"], a["B3"], a["A4"], a["B4"] = "ARPU", 500, "Price increase per year", 0.05
    m = wb.create_sheet("Model")
    _quarterly(m, {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        "ARPU": lambda j: "=Inputs!$B$3" if j == 2 else (f"={L(j - 1)}6*(1+Inputs!$B$4)" if j in (6, 10)
                                                          else f"={L(j - 1)}6"),
        "Revenue": lambda j: f"={L(j)}5*{L(j)}6*3",
    })
    report = audit(wb)
    assert not _cells(report, 6), [f.title for f in report.findings]


def test_a_single_year_start_step_that_extends_the_pattern_is_intentional(audit):
    wb = Workbook()
    a = wb.active
    a.title = "Inputs"
    a["A3"], a["B3"], a["A4"], a["B4"] = "ARPU", 500, "Price increase", 0.05
    m = wb.create_sheet("Model")
    _quarterly(m, {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        "ARPU": lambda j: "=Inputs!$B$3" if j == 2 else (f"={L(j - 1)}6*(1+Inputs!$B$4)" if j == 10
                                                          else f"={L(j - 1)}6"),
        "Revenue": lambda j: f"={L(j)}5*{L(j)}6*3",
    })
    assert not _cells(audit(wb), 6)


def test_opening_balance_reading_an_input_is_not_flagged_and_never_fixed_to_the_label(audit):
    wb = Workbook()
    a = wb.active
    a.title = "Inputs"
    a["A3"], a["B3"], a["A4"], a["B4"] = "Opening customers", 200, "New per quarter", 20
    m = wb.create_sheet("Model")
    _quarterly(m, {
        "Opening customers": lambda j: "=Inputs!$B$3" if j == 2 else f"={L(j - 1)}8",
        "New customers": lambda j: "=Inputs!$B$4",
        "Churned customers": lambda j: f"=-ROUND({L(j)}5*0.03,0)",
        "Closing customers": lambda j: f"=SUM({L(j)}5:{L(j)}7)",
    })
    report = audit(wb)
    assert not _cells(report, 5)
    for f in report.findings:
        for formula in (f.fix.edits.values() if f.fix else []):
            assert "A" not in str(formula).replace("$A$", "").split("!")[-1][:2], formula


def test_linked_history_without_markers_is_not_flagged_or_overwritten(audit):
    wb = Workbook()
    d = wb.active
    d.title = "Data"
    for j, y in enumerate((2022, 2023, 2024)):
        d.cell(2, 2 + j, y)
        d.cell(3, 2 + j, 1000 + 150 * j)
        d.cell(4, 2 + j, 600 + 80 * j)
    d["A3"], d["A4"] = "Revenue", "Costs"
    a = wb.create_sheet("Assumptions")
    a["A3"], a["B3"], a["A4"], a["B4"] = "Revenue growth rate", 0.08, "Cost ratio", 0.6
    m = wb.create_sheet("Model")
    years = list(range(2022, 2030))
    for j, y in enumerate(years):
        m.cell(3, 2 + j, y)
    m["A5"], m["A6"], m["A7"] = "Revenue", "Costs", "Profit"
    for j, y in enumerate(years):
        c, p = L(2 + j), L(1 + j)
        if y <= 2024:
            m[f"{c}5"], m[f"{c}6"] = f"=Data!{c}3", f"=Data!{c}4"
        else:
            m[f"{c}5"], m[f"{c}6"] = f"={p}5*(1+Assumptions!$B$3)", f"={c}5*Assumptions!$B$4"
        m[f"{c}7"] = f"={c}5-{c}6"
    report = audit(wb)
    assert not [f for f in report.findings if f.severity in ("high", "medium")], [f.title for f in report.findings]


def test_a_drifted_formula_on_an_unmarked_sheet_is_reported_but_not_high(audit):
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
    (finding,) = [f for f in report.findings if f.culprit == "PL!J7"]
    assert finding.severity == "medium"
    assert finding.fix and finding.fix.edits == {"PL!J7": "=J6*$B$3"}


def test_a_fix_that_would_create_errors_is_withheld(audit):
    wb = Workbook()
    ws = wb.active
    ws.title = "Model"
    ws["A1"], ws["B1"] = "Price", 10.0
    _quarterly(ws, {
        "Units": lambda j: "tbd" if j == 7 else 100 + j,
        "Revenue": lambda j: 999 if j == 7 else f"={L(j)}5*$B$1",
    })
    report = audit(wb)
    hits = [f for f in report.findings if "Model!G6" in f.cells]
    assert hits, [f.title for f in report.findings]
    for f in hits:
        assert f.fix is None
        assert "#VALUE!" in f.evidence.get("fix_withheld", "")


def test_untested_formulas_on_a_list_sheet_are_named(audit):
    wb = Workbook()
    m = wb.active
    m.title = "Model"
    years = list(range(2022, 2030))
    for j, y in enumerate(years):
        m.cell(3, 2 + j, y)
        m.cell(5, 2 + j, 100 + j if j == 0 else f"={L(1 + j)}5*1.05")
        m.cell(6, 2 + j, f"={L(2 + j)}5*0.4")
    m["A5"], m["A6"] = "Revenue", "Costs"
    v = wb.create_sheet("Valuation")
    v["A3"], v["B3"] = "Discount rate", 0.1
    for i in range(5):
        v.cell(5 + i, 1, f"PV {2025 + i}")
        v.cell(5 + i, 2, f"=Model!{L(5 + i)}6/(1+$B$3)^{i + 1}")
    v["A10"], v["B10"] = "Enterprise value", "=SUM(B5:B8)"
    report = audit(wb)
    assert any("'Valuation' (6 formulas)" in w for w in report.warnings), report.warnings


def test_input_formulas_that_feed_the_model_are_not_listed_as_untested(tmp_path):
    from pathlib import Path

    from abattoir.config import Settings as S

    root = Path(__file__).resolve().parent.parent
    report = run_audit(root / "demo" / "helio_model.xlsx", use_llm=False,
                       settings=dataclasses.replace(S(), gemini_api_key=None, data_dir=tmp_path)).report
    assert not any("were not tested" in w for w in report.warnings)


def _saas():
    # The reviewer's clean SaaS model: churn as a negative count, a change in deferred revenue, hosting
    # with a fixed part, typed actuals, a price rise each Q1 and an annual summary.
    wb = Workbook()
    a = wb.active
    a.title = "Assumptions"
    rows = [("Scenario", "Base"), ("New customers per quarter", 20), ("Churn rate per quarter", 0.03),
            ("ARPU per month", 500), ("Price increase per year", 0.05), ("Hosting base cost", 10000),
            ("Hosting cost per customer", 40), ("Salaries per FTE", 30000), ("Opening customers", 200),
            ("Upside multiplier", 1.2), ("Tax rate", 0.25)]
    for i, (k, v) in enumerate(rows, start=3):
        a.cell(i, 1, k)
        a.cell(i, 2, v)
    m = wb.create_sheet("Model")
    for j, h in enumerate(QUARTERS, start=2):
        m.cell(3, j, h)
    labels = ["Opening customers", "New customers", "Churned customers", "Closing customers", "", "ARPU",
              "Subscription revenue", "Services revenue", "Total revenue", "", "Hosting", "Support salaries",
              "Total cost of revenue", "", "Gross profit", "", "Change in deferred revenue"]
    r = {}
    for i, lab in enumerate(labels, start=5):
        if lab:
            m.cell(i, 1, lab)
            r[lab] = i
    for j in range(2, 2 + len(QUARTERS)):
        c, p, actual = L(j), L(j - 1), j <= 5
        m[f"{c}{r['Opening customers']}"] = "=Assumptions!$B$11" if j == 2 else f"={p}{r['Closing customers']}"
        m[f"{c}{r['New customers']}"] = (18 + j) if actual else "=Assumptions!$B$4"
        m[f"{c}{r['Churned customers']}"] = f"=-ROUND({c}{r['Opening customers']}*Assumptions!$B$5,0)"
        m[f"{c}{r['Closing customers']}"] = f"=SUM({c}{r['Opening customers']}:{c}{r['Churned customers']})"
        m[f"{c}{r['ARPU']}"] = "=Assumptions!$B$6" if j == 2 else (
            f"={p}{r['ARPU']}*(1+Assumptions!$B$7)" if j in (6, 10) else f"={p}{r['ARPU']}")
        m[f"{c}{r['Subscription revenue']}"] = f"={c}{r['Closing customers']}*{c}{r['ARPU']}*3"
        m[f"{c}{r['Services revenue']}"] = (5000 + 100 * j) if actual else f"=0.1*{c}{r['Subscription revenue']}"
        m[f"{c}{r['Total revenue']}"] = f"=SUM({c}{r['Subscription revenue']}:{c}{r['Services revenue']})"
        m[f"{c}{r['Hosting']}"] = f"=Assumptions!$B$8+Assumptions!$B$9*{c}{r['Closing customers']}"
        m[f"{c}{r['Support salaries']}"] = "=Assumptions!$B$10*2"
        m[f"{c}{r['Total cost of revenue']}"] = f"=SUM({c}{r['Hosting']}:{c}{r['Support salaries']})"
        m[f"{c}{r['Gross profit']}"] = f"={c}{r['Total revenue']}-{c}{r['Total cost of revenue']}"
        m[f"{c}{r['Change in deferred revenue']}"] = ((-3000 if j % 2 else 2500) if actual else
                                                      f"=({c}{r['Subscription revenue']}-{p}{r['Subscription revenue']})*0.25")
    return wb


def test_a_clean_saas_model_draws_no_high_or_medium_findings(audit):
    report = audit(_saas())
    assert not [f for f in report.findings if f.severity in ("high", "medium")], \
        [(f.severity, f.title) for f in report.findings]
    assert not [f for f in report.findings if f.kind == "sign_violation"]


def test_a_total_that_subtracts_is_not_checked_as_a_sum(audit):
    wb = Workbook()
    ws = wb.active
    ws.title = "PL"
    ws["A1"], ws["B1"] = "Discount rate", 0.1
    _quarterly(ws, {
        "Gross revenue": lambda j: 1000 + 10 * j,
        "Discounts": lambda j: f"={L(j)}5*$B$1",
        "Total net revenue": lambda j: f"={L(j)}5-{L(j)}6",
    })
    report = audit(wb)
    assert not [f for f in report.findings if f.kind in ("incomplete_total", "short_range")]


# --------------------------------------------------------------------------- second review: the exemptions
# above must not hide real errors that look like them (H1, L3, M3, L2).


def _inputs(wb):
    a = wb.active
    a.title = "Inputs"
    a["A3"], a["B3"], a["A4"], a["B4"], a["A5"], a["B5"] = "ARPU", 500, "Price increase", 0.05, "Hosting cost", 20
    return a


def _flagged(report, cells: list[str]) -> bool:
    return all(any(c == f.culprit or c in f.cells for f in report.findings) for c in cells)


def test_the_same_typo_one_year_apart_off_a_year_start_is_reported(audit):
    wb = Workbook()
    _inputs(wb)
    _quarterly(wb.create_sheet("Model"), {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        "Revenue": lambda j: f"={L(j)}5*Inputs!$B$3" + ("*1.1" if j in (8, 12) else ""),  # Q3 2026, Q3 2027
        "Hosting": lambda j: f"={L(j)}5*Inputs!$B$5",
    })
    assert _flagged(audit(wb), ["Model!H6", "Model!L6"])


@pytest.mark.parametrize("extra", ["+J7", "*Inputs!$B$5"])
def test_a_q1_cell_that_reads_more_is_reported_unless_it_is_a_small_input_adjustment(audit, extra):
    # +J7 adds another row of the model (double counting); *Inputs!$B$5 multiplies revenue by 20.
    wb = Workbook()
    _inputs(wb)
    _quarterly(wb.create_sheet("Model"), {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        "Revenue": lambda j: f"={L(j)}5*Inputs!$B$3" + (extra if j == 10 else ""),  # Q1 2027
        "Hosting": lambda j: f"={L(j)}5*Inputs!$B$5",
    })
    assert _flagged(audit(wb), ["Model!J6"])


def test_a_leading_run_with_arithmetic_on_an_unmarked_sheet_is_reported(audit):
    wb = Workbook()
    _inputs(wb)
    m = wb.create_sheet("Model")
    rows = {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        # B6 and C6 read the hosting row instead of customers; the rest of the row is right.
        "Revenue": lambda j: f"={L(j)}7*Inputs!$B$3" if j in (2, 3) else f"={L(j)}5*Inputs!$B$3",
        "Hosting": lambda j: f"={L(j)}5*Inputs!$B$5",
        "Gross profit": lambda j: f"={L(j)}6-{L(j)}7",
    }
    for j in range(2, 14):
        m.cell(3, j, f"Q{(j - 2) % 4 + 1} {2025 + (j - 2) // 4}")  # no A/F markers
    for i, (label, fn) in enumerate(rows.items(), start=5):
        m.cell(i, 1, label)
        for j in range(2, 14):
            m.cell(i, j, fn(j))
    assert _flagged(audit(wb), ["Model!B6"])


def test_a_first_period_units_error_on_a_roll_forward_row_is_reported(audit):
    # Interest = previous closing debt x quarterly rate; Q1 uses the opening debt but forgets the /4 (x4).
    wb = Workbook()
    a = _inputs(wb)
    a["A9"], a["B9"], a["A10"], a["B10"] = "Opening debt", 50000, "Quarterly interest rate", 0.02
    _quarterly(wb.create_sheet("Model"), {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        "Revenue": lambda j: f"={L(j)}5*Inputs!$B$3",
        "Debt drawdown": lambda j: 1000,
        "Closing debt": lambda j: "=Inputs!$B$9+B7" if j == 2 else f"={L(j - 1)}8+{L(j)}7",
        "Interest expense": lambda j: "=Inputs!$B$9*Inputs!$B$10*4" if j == 2 else f"={L(j - 1)}8*Inputs!$B$10",
        "Profit": lambda j: f"={L(j)}6-{L(j)}9",
    })
    assert _flagged(audit(wb), ["Model!B9"])


def test_adjusted_revenue_is_still_never_negative(audit):
    wb = Workbook()
    _inputs(wb)
    _quarterly(wb.create_sheet("Model"), {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        "Adjusted revenue": lambda j: 50000 - (j == 9) * 120000,  # a sign typo in Q4 2026
        "Hosting": lambda j: f"={L(j)}5*Inputs!$B$5",
        "Gross profit": lambda j: f"={L(j)}6-{L(j)}7",
    })
    report = audit(wb)
    assert any(f.kind == "sign_violation" and f.culprit == "Model!I6" for f in report.findings)


def test_a_total_that_sums_its_lines_and_subtracts_one_is_checked(audit):
    wb = Workbook()
    _inputs(wb)
    _quarterly(wb.create_sheet("Model"), {
        "Subscription revenue": lambda j: f"=1000+{j}*10",
        "Services revenue": lambda j: f"=200+{j}",
        # Every cell sums the lines and then takes one away again: a total that leaves out services.
        "Total revenue": lambda j: f"=SUM({L(j)}5:{L(j)}6)-{L(j)}6",
    })
    report = audit(wb)
    assert any(f.kind == "incomplete_total" for f in report.findings)


def test_a_fix_that_breaks_another_scenario_is_withheld(audit):
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    a = _inputs(wb)
    a["A2"], a["B2"], a["A7"], a["B7"] = "Scenario", "Base", "Downside price", "tbd"
    dv = DataValidation(type="list", formula1='"Base,Upside,Downside"')
    dv.add("B2")
    a.add_data_validation(dv)
    m = wb.create_sheet("Model")
    _quarterly(m, {
        "Customers": lambda j: 100 if j == 2 else f"={L(j - 1)}5+10",
        "Price": lambda j: '=IF(Inputs!$B$2="Downside",Inputs!$B$7,Inputs!$B$3)',
        "Revenue": lambda j: f"={L(j)}5*{L(j)}6",
        "Hosting": lambda j: f"={L(j)}5*Inputs!$B$5",
        "Gross profit": lambda j: f"={L(j)}7-{L(j)}8",
    })
    m["H7"] = (100 + 10 * 6) * 500  # typed, equal to =H5*H6 in Base; the formula is #VALUE! in Downside
    report = audit(wb)
    f = next(f for f in report.findings if f.culprit == "Model!H7")
    assert f.fix is None and "no automatic fix" in f.evidence.get("fix_withheld", "")
