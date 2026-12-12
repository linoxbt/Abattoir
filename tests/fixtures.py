"""A small, controllable operating model for rule tests: one planted bug per invariant type."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.utils import get_column_letter as L
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

QUARTERS = [f"Q{q} {y}" for y in (2025, 2026, 2027) for q in (1, 2, 3, 4)]
COLS = [L(2 + i) for i in range(len(QUARTERS))]  # B..M
ACTUAL = COLS[:4]
FORECAST = COLS[4:]
YEARS = ("FY2025", "FY2026", "FY2027")

BUGS = ("short_sum", "hardcode", "scenario_leak", "drift", "negative_revenue", "rollup", "monotonic", "balance")


def build_mini(path: Path, bug: str | None = None) -> Path:
    assert bug is None or bug in BUGS, bug
    wb = Workbook()
    a = wb.active
    a.title = "Inputs"
    a["A1"], a["B1"] = "Scenario", "Base"
    dv = DataValidation(type="list", formula1='"Base,High,Low"')
    a.add_data_validation(dv)
    dv.add("B1")
    a["A2"], a["B2"] = "Scenario multiplier", '=IF(B1="High",1.2,IF(B1="Low",0.8,1))'
    a["A4"], a["B4"] = "Unit price", 10
    a["A5"], a["B5"] = "COGS cost %", 0.3
    a["A6"], a["B6"] = "Unit growth rate", 0.1
    a["A7"], a["B7"] = "Opex cost base", 100
    a["A8"], a["B8"] = "Opening liabilities", 500
    wb.defined_names["Scenario"] = DefinedName("Scenario", attr_text="Inputs!$B$1")

    m = wb.create_sheet("Model")
    m["A1"] = "Mini model"
    m["A2"] = "USD"
    labels = {5: "Units", 6: "Product A revenue", 7: "Product B revenue", 8: "Total Revenue",
              9: "COGS", 10: "Opex", 11: "EBITDA", 12: "Gross Margin %"}
    for r, text in labels.items():
        m[f"A{r}"] = text
    for i, (c, q) in enumerate(zip(COLS, QUARTERS)):
        m[f"{c}2"], m[f"{c}3"] = q, "A" if c in ACTUAL else "F"
        prev = COLS[i - 1] if i else None
        # Units
        if c in ACTUAL:
            m[f"{c}5"] = 100 + 10 * i
        elif bug == "drift" and c == "H":
            m[f"{c}5"] = f"={prev}5*(1+Inputs!$B$6)"  # drops the scenario multiplier (equal in Base)
        else:
            m[f"{c}5"] = f"={prev}5*(1+Inputs!$B$6*Inputs!$B$2)"
        m[f"{c}6"] = f"={c}5*Inputs!$B$4"
        m[f"{c}7"] = f"=-{c}5*2" if (bug == "negative_revenue" and c in ACTUAL) else f"={c}5*2"
        m[f"{c}8"] = f"=SUM({c}6:{c}6)" if (bug == "short_sum" and c in FORECAST) else f"=SUM({c}6:{c}7)"
        m[f"{c}9"] = f"={c}8*Inputs!$B$5"
        if c in ACTUAL:
            m[f"{c}10"] = "=Inputs!$B$7*Inputs!$B$2" if bug == "scenario_leak" else 100
        else:
            m[f"{c}10"] = f"={prev}10*1.02"
        m[f"{c}11"] = f"={c}8-{c}9+{c}10" if bug == "monotonic" else f"={c}8-{c}9-{c}10"
        m[f"{c}12"] = f"=({c}8-{c}9)/{c}8"

    s = wb.create_sheet("Summary")
    s["A1"], s["A2"], s["A5"] = "Summary", "USD", "Total Revenue"
    s["A6"] = "EBITDA"
    for j, (y, c) in enumerate(zip(YEARS, "BCD")):
        s[f"{c}2"], s[f"{c}3"] = y, "A" if j == 0 else "F"
        q1, q4 = COLS[4 * j], COLS[4 * j + 3]
        last = COLS[4 * j + 2] if (bug == "rollup" and j == 1) else q4
        s[f"{c}5"] = f"=SUM(Model!{q1}8:{last}8)"
        s[f"{c}6"] = f"=SUM(Model!{q1}11:{q4}11)"

    bs = wb.create_sheet("BS")
    bs["A1"], bs["A2"] = "Balance sheet", "USD"
    for r, text in {5: "Cash", 6: "Total assets", 7: "Total liabilities", 8: "Total equity"}.items():
        bs[f"A{r}"] = text
    for i, (c, q) in enumerate(zip(COLS, QUARTERS)):
        bs[f"{c}2"], bs[f"{c}3"] = q, "A" if c in ACTUAL else "F"
        bs[f"{c}5"] = f"=1000+Model!{c}11" if i == 0 else f"={COLS[i - 1]}5+Model!{c}11"
        bs[f"{c}6"] = f"={c}5"
        bs[f"{c}7"] = "=Inputs!$B$8"
        bs[f"{c}8"] = f"={c}6-{c}7+1" if (bug == "balance" and c == "J") else f"={c}6-{c}7"
    if bug == "hardcode":
        wb.save(path)
        from abattoir.engine import FormulasEngine
        from abattoir.ingest import load_workbook

        value = FormulasEngine(load_workbook(path)).baseline["Model!H9"]
        m["H9"] = value  # a pasted value equal to the formula's current result
    wb.save(path)
    return path


# bug -> (invariant type expected to fail, culprit cell)
EXPECTED = {
    "short_sum": ("range_completeness", "Model!F8"),
    "hardcode": ("sensitivity_propagation", "Model!H9"),
    "scenario_leak": ("scenario_isolation", "Model!B10"),
    "drift": ("row_consistency", "Model!H5"),
    "negative_revenue": ("sign_range", "Model!B7"),
    "rollup": ("period_rollup", "Summary!C5"),
    "monotonic": ("monotonicity", "Model!B11"),
    "balance": ("balance_identity", "BS!J6"),
}
