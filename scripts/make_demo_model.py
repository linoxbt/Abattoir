"""Generate the Helio Analytics demo operating model (spec §9).

    python scripts/make_demo_model.py --out demo/            # buggy + clean + demo_expected.json
    python scripts/make_demo_model.py --out demo/ --clean    # clean variant only

Outputs
  helio_model.xlsx        three planted bugs (B1-B3) and one decoy
  helio_model_clean.xlsx  same model, bugs fixed, decoy kept (negative control)
  demo_expected.json      exact culprit refs for the golden test; nothing else
                          hardcodes addresses

The generator is deterministic: same code -> byte-identical files (fixed
document properties and zip timestamps), so the file SHA-256 used as the LLM
cache key is stable across Docker builds.

Every planted property is verified after writing by recalculating the files
with the `formulas` library (the reference engine), e.g. that B2's typed
constant equals what the formula returns in Base and differs under Upside.
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BUGGY_NAME = "helio_model.xlsx"
CLEAN_NAME = "helio_model_clean.xlsx"
EXPECTED_NAME = "demo_expected.json"
FIXED_TIME = dt.datetime(2026, 12, 12, 9, 0, 0)

# --------------------------------------------------------------------------- inputs (§9.1)

COMPANY = "Helio Analytics"
SCENARIOS = [("Base", 1.00), ("Upside", 1.15), ("Downside", 0.85)]


@dataclass(frozen=True)
class Plan:
    name: str
    price: float  # monthly
    customers: int  # opening, Q1 2025
    growth: float  # per quarter


PLANS = [
    Plan("Starter", 49, 400, 0.06),
    Plan("Growth", 199, 150, 0.08),
    Plan("Enterprise", 1500, 20, 0.10),
    Plan("API Add-on", 99, 80, 0.09),
    Plan("Services", 2000, 10, 0.05),
]
HOSTING_PCT = 0.14
SUPPORT_PER_CUSTOMER = 30
OPEX_BASE = [("S&M", 180_000), ("R&D", 220_000), ("G&A", 90_000)]
OPEX_GROWTH = 0.04
OFFICE_MOVE = 250_000

YEARS = (2025, 2026, 2027)
QUARTERS = [f"Q{q} {y}" for y in YEARS for q in (1, 2, 3, 4)]
ACTUAL_YEAR = 2025
FIRST_COL = 2  # column B
COLS = [get_column_letter(FIRST_COL + i) for i in range(len(QUARTERS))]  # B..M
ACTUAL_COLS = [c for c, q in zip(COLS, QUARTERS) if q.endswith(str(ACTUAL_YEAR))]  # B..E
FORECAST_COLS = [c for c in COLS if c not in ACTUAL_COLS]  # F..M
OFFICE_MOVE_COL = COLS[QUARTERS.index("Q2 2026")]  # G
HARDCODE_COL = COLS[QUARTERS.index("Q3 2026")]  # H

# --------------------------------------------------------------------------- layout


class A:  # Assumptions rows
    title, scenario, scen_header, scen_first, mult = 1, 3, 4, 5, 9
    plan_header, plan_first = 11, 12
    hosting, support = 18, 19
    opex_header, opex_first = 21, 22
    opex_growth = 26


class R:  # Revenue rows
    title, header, flags = 1, 2, 3
    cust_label, cust_first = 4, 5
    rev_label, rev_first = 10, 11
    total = 16


class P:  # P&L rows
    title, header, flags = 1, 2, 3
    revenue, hosting, support, gross_profit, gross_margin = 5, 6, 7, 8, 9
    opex_label = 10
    sm, rd, ga, office = 11, 12, 13, 14
    total_opex = 15
    ebitda, ebitda_margin = 17, 18


class S:  # Summary rows
    title, header, flags = 1, 2, 3
    revenue, gross_profit, ebitda, arr, ebitda_margin = 5, 6, 7, 8, 9


PL = "'P&L'"  # quoted sheet name for formulas

# --------------------------------------------------------------------------- styles

INK = "1F2937"
F_TITLE = Font(name="Calibri", size=14, bold=True, color=INK)
F_BOLD = Font(name="Calibri", bold=True, color=INK)
F_HEAD = Font(name="Calibri", bold=True, color="FFFFFF")
F_INPUT = Font(name="Calibri", color="0000FF")  # finance convention: blue = typed input
F_FORMULA = Font(name="Calibri", color="000000")
F_NOTE = Font(name="Calibri", italic=True, color="6B7280")
FILL_HEAD = PatternFill("solid", fgColor="1F2937")
FILL_INPUT = PatternFill("solid", fgColor="FFF7E6")
FILL_ACTUAL = PatternFill("solid", fgColor="F3F4F6")
TOP = Border(top=Side(style="thin", color="9CA3AF"))
USD = '#,##0;(#,##0);"-"'
USD2 = '#,##0.00;(#,##0.00);"-"'
PCT = "0.0%"
NUM = '#,##0;(#,##0);"-"'
MULT = '0.00"x"'


def _input(cell, value, fmt=None):
    cell.value = value
    cell.font = F_INPUT
    cell.fill = FILL_INPUT
    if fmt:
        cell.number_format = fmt


def _formula(cell, value, fmt=None, bold=False):
    cell.value = value
    cell.font = F_BOLD if bold else F_FORMULA
    if fmt:
        cell.number_format = fmt


def _period_header(ws, title: str, labels: list[str], flags: list[str], cols: list[str]) -> None:
    ws["A1"].value, ws["A1"].font = title, F_TITLE
    ws.cell(row=2, column=1, value="USD").font = F_HEAD
    ws.cell(row=2, column=1).fill = FILL_HEAD
    for c, label, flag in zip(cols, labels, flags):
        h = ws[f"{c}2"]
        h.value, h.font, h.fill = label, F_HEAD, FILL_HEAD
        h.alignment = Alignment(horizontal="right")
        f = ws[f"{c}3"]
        f.value, f.font = flag, F_NOTE
        f.alignment = Alignment(horizontal="right")
    ws.cell(row=3, column=1, value="A = actual, F = forecast").font = F_NOTE
    ws.column_dimensions["A"].width = 34
    for c in cols:
        ws.column_dimensions[c].width = 13
    ws.freeze_panes = "B4"


def _label(ws, row: int, text: str, bold: bool = False, indent: int = 0) -> None:
    cell = ws.cell(row=row, column=1, value=text)
    cell.font = F_BOLD if bold else F_FORMULA
    if indent:
        cell.alignment = Alignment(indent=indent)


def _shade_actuals(ws, rows: list[int]) -> None:
    for r in rows:
        for c in ACTUAL_COLS:
            ws[f"{c}{r}"].fill = FILL_ACTUAL


def _prev(col: str) -> str:
    return COLS[COLS.index(col) - 1]


# --------------------------------------------------------------------------- sheets


def build_assumptions(wb: Workbook) -> None:
    ws = wb.active
    ws.title = "Assumptions"
    ws["A1"].value, ws["A1"].font = f"{COMPANY} — Operating Model FY2025A–FY2027F", F_TITLE
    ws["A2"].value, ws["A2"].font = "Blue cells are inputs. All figures USD.", F_NOTE

    ws[f"A{A.scenario}"].value, ws[f"A{A.scenario}"].font = "Scenario", F_BOLD
    _input(ws[f"B{A.scenario}"], "Base")
    dv = DataValidation(type="list", formula1='"Base,Upside,Downside"', allow_blank=False,
                        showErrorMessage=True, errorTitle="Scenario", error="Choose Base, Upside or Downside")
    ws.add_data_validation(dv)
    dv.add(f"B{A.scenario}")
    ws.cell(row=A.scen_header, column=1, value="Scenario growth multiplier").font = F_BOLD
    for i, (name, mult) in enumerate(SCENARIOS):
        ws.cell(row=A.scen_first + i, column=1, value=name).alignment = Alignment(indent=1)
        _input(ws.cell(row=A.scen_first + i, column=2), mult, MULT)
    base_r, up_r, down_r = A.scen_first, A.scen_first + 1, A.scen_first + 2
    ws.cell(row=A.mult, column=1, value="Active scenario multiplier").font = F_BOLD
    _formula(ws.cell(row=A.mult, column=2),
             f'=IF(B{A.scenario}="Upside",B{up_r},IF(B{A.scenario}="Downside",B{down_r},B{base_r}))', MULT, bold=True)

    heads = ["Plan", "Monthly price", "Opening customers (Q1 2025)", "Quarterly growth"]
    for j, h in enumerate(heads):
        cell = ws.cell(row=A.plan_header, column=1 + j, value=h)
        cell.font, cell.fill = F_HEAD, FILL_HEAD
    for i, plan in enumerate(PLANS):
        r = A.plan_first + i
        ws.cell(row=r, column=1, value=plan.name).alignment = Alignment(indent=1)
        _input(ws.cell(row=r, column=2), plan.price, USD)
        _input(ws.cell(row=r, column=3), plan.customers, NUM)
        _input(ws.cell(row=r, column=4), plan.growth, PCT)

    ws.cell(row=A.hosting, column=1, value="Hosting cost (% of revenue)")
    _input(ws.cell(row=A.hosting, column=2), HOSTING_PCT, PCT)
    ws.cell(row=A.support, column=1, value="Support cost per customer per quarter")
    _input(ws.cell(row=A.support, column=2), SUPPORT_PER_CUSTOMER, USD)

    ws.cell(row=A.opex_header, column=1, value="Quarterly opex base (2025)").font = F_BOLD
    for i, (name, amount) in enumerate(OPEX_BASE):
        ws.cell(row=A.opex_first + i, column=1, value=name).alignment = Alignment(indent=1)
        _input(ws.cell(row=A.opex_first + i, column=2), amount, USD)
    ws.cell(row=A.opex_growth, column=1, value="Forecast opex growth per quarter")
    _input(ws.cell(row=A.opex_growth, column=2), OPEX_GROWTH, PCT)

    ws.column_dimensions["A"].width = 38
    for c in "BCD":
        ws.column_dimensions[c].width = 16
    ws.column_dimensions["C"].width = 28

    wb.defined_names["Scenario"] = DefinedName("Scenario", attr_text=f"Assumptions!$B${A.scenario}")
    wb.defined_names["ScenarioMult"] = DefinedName("ScenarioMult", attr_text=f"Assumptions!$B${A.mult}")


def build_revenue(wb: Workbook, bugs: bool) -> None:
    ws = wb.create_sheet("Revenue")
    flags = ["A" if q.endswith(str(ACTUAL_YEAR)) else "F" for q in QUARTERS]
    _period_header(ws, "Revenue build", QUARTERS, flags, COLS)

    _label(ws, R.cust_label, "Customers (end of quarter)", bold=True)
    for i, plan in enumerate(PLANS):
        r, ar = R.cust_first + i, A.plan_first + i
        _label(ws, r, f"{plan.name} customers", indent=1)
        for k, c in enumerate(COLS):
            if c in ACTUAL_COLS:
                _input(ws[f"{c}{r}"], round(plan.customers * (1 + plan.growth) ** k), NUM)
            else:
                _formula(ws[f"{c}{r}"], f"={_prev(c)}{r}*(1+Assumptions!$D${ar}*ScenarioMult)", NUM)

    _label(ws, R.rev_label, "Revenue", bold=True)
    for i, plan in enumerate(PLANS):
        r, cr, ar = R.rev_first + i, R.cust_first + i, A.plan_first + i
        _label(ws, r, f"{plan.name} revenue", indent=1)
        for c in COLS:
            _formula(ws[f"{c}{r}"], f"={c}{cr}*Assumptions!$B${ar}*3", USD)

    last_child = R.rev_first + len(PLANS) - 1
    _label(ws, R.total, "Total Revenue", bold=True)
    for c in COLS:
        # B1: in forecast columns the SUM stops at Enterprise, dropping API Add-on and Services.
        end = R.rev_first + 2 if (bugs and c in FORECAST_COLS) else last_child
        _formula(ws[f"{c}{R.total}"], f"=SUM({c}{R.rev_first}:{c}{end})", USD, bold=True)
        ws[f"{c}{R.total}"].border = TOP
    _shade_actuals(ws, list(range(R.cust_first, R.cust_first + len(PLANS))))


def build_pnl(wb: Workbook, bugs: bool, hosting_hardcode: float | None) -> None:
    ws = wb.create_sheet("P&L")
    flags = ["A" if q.endswith(str(ACTUAL_YEAR)) else "F" for q in QUARTERS]
    _period_header(ws, "Profit and loss", QUARTERS, flags, COLS)
    cust_first, cust_last = R.cust_first, R.cust_first + len(PLANS) - 1

    rows = [
        (P.revenue, "Revenue", True), (P.hosting, "Hosting COGS", False), (P.support, "Support COGS", False),
        (P.gross_profit, "Gross Profit", True), (P.gross_margin, "Gross Margin %", False),
        (P.opex_label, "Operating expenses", True),
        (P.sm, "S&M", False), (P.rd, "R&D", False), (P.ga, "G&A", False),
        (P.office, "One-time: office move", False), (P.total_opex, "Total Opex", True),
        (P.ebitda, "EBITDA", True), (P.ebitda_margin, "EBITDA Margin %", False),
    ]
    for r, text, bold in rows:
        _label(ws, r, text, bold=bold, indent=0 if bold else 1)

    for c in COLS:
        _formula(ws[f"{c}{P.revenue}"], f"=Revenue!{c}{R.total}", USD, bold=True)
        if bugs and c == HARDCODE_COL and hosting_hardcode is not None:
            # B2: a pasted value that equals the formula's Base result: invisible today.
            # (hosting_hardcode=None builds the probe used to compute that value.)
            _formula(ws[f"{c}{P.hosting}"], hosting_hardcode, USD)
        else:
            _formula(ws[f"{c}{P.hosting}"], f"={c}{P.revenue}*Assumptions!$B${A.hosting}", USD)
        _formula(ws[f"{c}{P.support}"],
                 f"=SUM(Revenue!{c}{cust_first}:{c}{cust_last})*Assumptions!$B${A.support}", USD)
        _formula(ws[f"{c}{P.gross_profit}"], f"={c}{P.revenue}-{c}{P.hosting}-{c}{P.support}", USD, bold=True)
        _formula(ws[f"{c}{P.gross_margin}"], f"={c}{P.gross_profit}/{c}{P.revenue}", PCT)

        for i, (name, base) in enumerate(OPEX_BASE):
            r = (P.sm, P.rd, P.ga)[i]
            ar = A.opex_first + i
            if c in ACTUAL_COLS:
                if bugs and name == "S&M":
                    # B3: "actuals" that are really a formula driven by the scenario switch.
                    _formula(ws[f"{c}{r}"], f"=Assumptions!$B${ar}*ScenarioMult", USD)
                else:
                    _input(ws[f"{c}{r}"], base, USD)
            else:
                _formula(ws[f"{c}{r}"], f"={_prev(c)}{r}*(1+Assumptions!$B${A.opex_growth})", USD)

        # Decoy: a legitimate one-time cost, typed as constants (zeros elsewhere).
        _input(ws[f"{c}{P.office}"], OFFICE_MOVE if c == OFFICE_MOVE_COL else 0, USD)
        _formula(ws[f"{c}{P.total_opex}"], f"=SUM({c}{P.sm}:{c}{P.office})", USD, bold=True)
        ws[f"{c}{P.total_opex}"].border = TOP
        _formula(ws[f"{c}{P.ebitda}"], f"={c}{P.gross_profit}-{c}{P.total_opex}", USD, bold=True)
        ws[f"{c}{P.ebitda}"].border = TOP
        _formula(ws[f"{c}{P.ebitda_margin}"], f"={c}{P.ebitda}/{c}{P.revenue}", PCT)
    _shade_actuals(ws, [P.sm, P.rd, P.ga])


def build_summary(wb: Workbook) -> None:
    ws = wb.create_sheet("Summary")
    years = [f"FY{y}" for y in YEARS]
    cols = [get_column_letter(FIRST_COL + j) for j in range(len(YEARS))]
    _period_header(ws, "Annual summary", years, ["A" if y == ACTUAL_YEAR else "F" for y in YEARS], cols)
    for r, text in [(S.revenue, "Revenue"), (S.gross_profit, "Gross Profit"), (S.ebitda, "EBITDA"),
                    (S.arr, "Ending ARR"), (S.ebitda_margin, "EBITDA margin")]:
        _label(ws, r, text, bold=r in (S.revenue, S.ebitda))
    for j, c in enumerate(cols):
        q1, q4 = COLS[4 * j], COLS[4 * j + 3]
        _formula(ws[f"{c}{S.revenue}"], f"=SUM({PL}!{q1}{P.revenue}:{q4}{P.revenue})", USD, bold=True)
        _formula(ws[f"{c}{S.gross_profit}"], f"=SUM({PL}!{q1}{P.gross_profit}:{q4}{P.gross_profit})", USD)
        _formula(ws[f"{c}{S.ebitda}"], f"=SUM({PL}!{q1}{P.ebitda}:{q4}{P.ebitda})", USD, bold=True)
        _formula(ws[f"{c}{S.arr}"], f"={PL}!{q4}{P.revenue}*4", USD)
        _formula(ws[f"{c}{S.ebitda_margin}"], f"={c}{S.ebitda}/{c}{S.revenue}", PCT)


def build_workbook(bugs: bool, hosting_hardcode: float | None = None) -> Workbook:
    wb = Workbook()
    build_assumptions(wb)
    build_revenue(wb, bugs)
    build_pnl(wb, bugs, hosting_hardcode)
    build_summary(wb)
    wb.active = 0
    props = wb.properties
    props.creator = props.lastModifiedBy = "Helio Analytics FP&A"
    props.title = f"{COMPANY} Operating Model"
    props.created = props.modified = FIXED_TIME
    wb.calculation.fullCalcOnLoad = True  # openpyxl stores no cached values
    return wb


# --------------------------------------------------------------------------- deterministic save


def save_deterministic(wb: Workbook, path: Path) -> None:
    """Save with fixed zip entry timestamps so identical content gives identical bytes."""
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in sorted(zin.infolist(), key=lambda i: i.filename):
            info = zipfile.ZipInfo(item.filename, date_time=FIXED_TIME.timetuple()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            data = zin.read(item.filename)
            if item.filename == "docProps/core.xml":
                # openpyxl stamps dcterms:modified with the wall clock on every save.
                data = re.sub(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                              rb"\g<1>" + FIXED_TIME.strftime("%Y-%m-%dT%H:%M:%SZ").encode() + rb"\g<2>", data)
            zout.writestr(info, data)
    path.write_bytes(out.getvalue())


# --------------------------------------------------------------------------- engine-backed values


class Recalc:
    """Thin wrapper over the reference engine (formulas) for the generator's own checks."""

    def __init__(self, path: Path):
        from abattoir.formulas_compat import formulas

        self.xl = formulas.ExcelModel().loads(str(path)).finish()
        self.base = self.xl.calculate()
        self.keys: dict[str, str] = {}
        for k in self.base:
            sheet_part, cell = k.rsplit("!", 1)
            if ":" in cell:
                continue
            sheet = sheet_part.strip("'").split("]", 1)[-1]
            self.keys[f"{sheet.upper()}!{cell.upper()}"] = k

    def key(self, ref: str) -> str:
        sheet, cell = ref.rsplit("!", 1)
        return self.keys[f"{sheet.strip(chr(39)).upper()}!{cell.upper()}"]

    @staticmethod
    def _scalar(v):
        val = getattr(v, "value", v)
        try:
            val = val[0][0]
        except (TypeError, IndexError, KeyError):
            pass
        return val.item() if hasattr(val, "item") else val

    def values(self, refs: list[str], scenario: str = "Base") -> dict[str, float]:
        keys = [self.key(r) for r in refs]
        if scenario == "Base":
            sol = self.base
        else:
            sol = self.xl.calculate(inputs={self.key(f"Assumptions!B{A.scenario}"): scenario}, outputs=keys)
        return {r: float(self._scalar(sol[k])) for r, k in zip(refs, keys)}


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-9 * max(abs(a), abs(b)), 1e-9)


def compute_hardcode(tmp_dir: Path) -> float:
    """B2's typed value: what the Hosting COGS formula returns in Base *in the buggy model*.

    It depends on B1 (the short revenue total), so it is computed on a probe of
    the buggy model that still has the formula in place, by the reference engine.
    """
    probe = tmp_dir / "_probe.xlsx"
    save_deterministic(build_workbook(bugs=True, hosting_hardcode=None), probe)
    ref = f"P&L!{HARDCODE_COL}{P.hosting}"
    try:
        return Recalc(probe).values([ref])[ref]
    finally:
        probe.unlink()


# --------------------------------------------------------------------------- expected results


def expected_json(hardcode: float) -> dict:
    forecast_total = [f"Revenue!{c}{R.total}" for c in FORECAST_COLS]
    missing = [f"Revenue!{FORECAST_COLS[0]}{r}" for r in (R.rev_first + 3, R.rev_first + 4)]
    return {
        "generator": "scripts/make_demo_model.py",
        "workbook": BUGGY_NAME,
        "clean_workbook": CLEAN_NAME,
        "key_metrics": {
            "Revenue": f"P&L!B{P.revenue}:M{P.revenue}",
            "Gross Profit": f"P&L!B{P.gross_profit}:M{P.gross_profit}",
            "EBITDA": f"P&L!B{P.ebitda}:M{P.ebitda}",
            "ARR": f"Summary!B{S.arr}:D{S.arr}",
        },
        "scenario_selector": f"Assumptions!B{A.scenario}",
        "scenario_values": [s for s, _ in SCENARIOS],
        "periods": QUARTERS,
        "actual_periods": [q for q in QUARTERS if q.endswith(str(ACTUAL_YEAR))],
        "bugs": [
            {
                "id": "B1",
                "kind": "short_range",
                "title": "Forecast Total Revenue drops API Add-on and Services",
                "culprit": forecast_total[0],
                "cells": forecast_total,
                "missing_children": missing,
                "missing_labels": ["API Add-on revenue", "Services revenue"],
                "severity": "high",
                "caught_by": ["range_completeness", "additivity", "row_consistency"],
            },
            {
                "id": "B2",
                "kind": "invisible_hardcode",
                "title": "Hosting COGS Q3 2026 is a typed constant",
                "culprit": f"P&L!{HARDCODE_COL}{P.hosting}",
                "cells": [f"P&L!{HARDCODE_COL}{P.hosting}"],
                "typed_value": hardcode,
                "severity": "medium",
                "latent": True,
                "worst_scenario": "Upside",
                "caught_by": ["sensitivity_propagation", "homogeneity"],
            },
            {
                "id": "B3",
                "kind": "scenario_leak",
                "title": "2025 actual S&M moves with the scenario switch",
                "culprit": f"P&L!{ACTUAL_COLS[0]}{P.sm}",
                "cells": [f"P&L!{c}{P.sm}" for c in ACTUAL_COLS],
                "severity": "high",
                "reported_scenario": "Downside",
                "caught_by": ["scenario_isolation"],
            },
        ],
        "decoy": {
            "ref": f"P&L!{OFFICE_MOVE_COL}{P.office}",
            "row": f"P&L!{P.office}",
            "label": "One-time: office move",
            "value": OFFICE_MOVE,
            "max_severity": "info",
        },
        "clean_variant": {"max_high_or_medium": 0},
    }


# --------------------------------------------------------------------------- self-verification


def verify(out_dir: Path, exp: dict) -> list[str]:
    """Recalculate both files with the reference engine and assert every planted property."""
    problems: list[str] = []
    buggy, clean = Recalc(out_dir / BUGGY_NAME), Recalc(out_dir / CLEAN_NAME)
    b1, b2, b3 = exp["bugs"]

    # B1: forecast totals != sum of their five children; actual-period totals are right.
    for model, should_fail in ((buggy, True), (clean, False)):
        for c in COLS:
            kids = [f"Revenue!{c}{r}" for r in range(R.rev_first, R.rev_first + len(PLANS))]
            v = model.values(kids + [f"Revenue!{c}{R.total}"])
            ok = _close(v[f"Revenue!{c}{R.total}"], sum(v[k] for k in kids))
            if should_fail and c in FORECAST_COLS and ok:
                problems.append(f"B1 not planted in Revenue!{c}{R.total}")
            if (not should_fail or c in ACTUAL_COLS) and not ok:
                problems.append(f"unexpected additivity break in Revenue!{c}{R.total} ({'buggy' if should_fail else 'clean'})")

    # B2: typed value == formula result in Base; differs under Upside and Downside, Upside worse.
    h = b2["culprit"]
    rev_ref = f"P&L!{HARDCODE_COL}{P.revenue}"
    deltas = {}
    for scen in ("Base", "Upside", "Downside"):
        v = buggy.values([h, rev_ref], scen)
        formula_value = v[rev_ref] * HOSTING_PCT
        deltas[scen] = abs(v[h] - formula_value)
    if not deltas["Base"] <= 1e-6:
        problems.append(f"B2 hardcode does not equal the Base formula value (delta {deltas['Base']})")
    if not (deltas["Upside"] > 1 and deltas["Downside"] > 1):
        problems.append(f"B2 not latent under other scenarios: {deltas}")
    if not deltas["Upside"] > deltas["Downside"]:
        problems.append(f"B2 worst case is not Upside: {deltas}")

    # B3: 2025 S&M moves under Downside in buggy, never in clean; Base values equal the base.
    sm_cells = b3["cells"]
    for model, name in ((buggy, "buggy"), (clean, "clean")):
        base = model.values(sm_cells)
        down = model.values(sm_cells, "Downside")
        moved = any(not _close(base[c], down[c]) for c in sm_cells)
        if name == "buggy" and not moved:
            problems.append("B3 not planted: 2025 S&M does not move under Downside")
        if name == "clean" and moved:
            problems.append("clean model: 2025 S&M moves with the scenario")
        if any(not _close(base[c], OPEX_BASE[0][1]) for c in sm_cells):
            problems.append(f"{name}: 2025 S&M Base values are not {OPEX_BASE[0][1]}")

    # Clean model: no actual-period cell on any sheet moves with the scenario.
    data_rows = {
        "Revenue": [*range(R.cust_first, R.cust_first + len(PLANS)), *range(R.rev_first, R.total + 1)],
        "P&L": [P.revenue, P.hosting, P.support, P.gross_profit, P.gross_margin,
                P.sm, P.rd, P.ga, P.office, P.total_opex, P.ebitda, P.ebitda_margin],
    }
    actual_refs = [f"{sh}!{c}{r}" for sh, rows in data_rows.items() for r in rows for c in ACTUAL_COLS]
    base_vals = clean.values(actual_refs)
    for scen in ("Upside", "Downside"):
        other = clean.values(actual_refs, scen)
        moved = [r for r in actual_refs if not _close(base_vals[r], other[r])]
        if moved:
            problems.append(f"clean model: actual cells move under {scen}: {moved[:4]}")

    # Decoy is present in both variants.
    for model in (buggy, clean):
        if not _close(model.values([exp["decoy"]["ref"]])[exp["decoy"]["ref"]], OFFICE_MOVE):
            problems.append("decoy value missing")
    return problems


# --------------------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "demo", help="output directory (default: demo/)")
    parser.add_argument("--clean", action="store_true", help="write only the clean variant")
    parser.add_argument("--no-verify", action="store_true", help="skip the recalculation checks")
    args = parser.parse_args()
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    save_deterministic(build_workbook(bugs=False), out / CLEAN_NAME)
    print(f"wrote {out / CLEAN_NAME}")
    if args.clean:
        return 0

    hardcode = compute_hardcode(out)
    save_deterministic(build_workbook(bugs=True, hosting_hardcode=hardcode), out / BUGGY_NAME)
    exp = expected_json(hardcode)
    (out / EXPECTED_NAME).write_text(json.dumps(exp, indent=2) + "\n")
    print(f"wrote {out / BUGGY_NAME}\nwrote {out / EXPECTED_NAME}")

    if args.no_verify:
        return 0
    problems = verify(out, exp)
    if problems:
        print("VERIFY FAILED:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    print("verified: B1 short range, B2 invisible hardcode (latent, worst Upside), "
          "B3 scenario leak, decoy present, clean variant has stable actuals")
    return 0


if __name__ == "__main__":
    sys.exit(main())
