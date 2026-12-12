"""Stage 8 — write the corrected workbook (spec §8.8).

The fixes go into a copy of the uploaded file with openpyxl (styles kept), Excel is told to recalculate
on open, and an "Abattoir Audit" sheet lists every finding. The uploaded file is never modified.
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from abattoir import fmt
from abattoir.models import Finding

AUDIT_SHEET = "Abattoir Audit"
HEADERS = ["ID", "Severity", "Finding", "Culprit", "Cells", "Rules broken", "Before", "After",
           "Worst-case impact", "Fixed in this file"]
SEVERITY_FILL = {"high": "F8D7DA", "medium": "FFF3CD", "low": "E2E3E5", "info": "D1ECF1"}


def corrected_name(file_name: str) -> str:
    stem = Path(file_name).stem
    return f"{stem}_abattoir.xlsx"


def write_corrected(src: Path, findings: list[Finding], dest: Path, selected: set[str] | None = None,
                    currency: str = "USD") -> list[str]:
    """Write fixes for ``selected`` finding ids (all fixable ones when None). Returns the ids applied."""
    if dest.resolve() == Path(src).resolve():
        raise ValueError("refusing to overwrite the uploaded workbook")
    wb = load_workbook(src)
    applied: list[str] = []
    for f in findings:
        if f.fix is None or not f.fix.edits or (selected is not None and f.id not in selected):
            continue
        for ref, new in f.fix.edits.items():
            sheet, cell = ref.rsplit("!", 1)
            wb[sheet][cell].value = new
        applied.append(f.id)

    if AUDIT_SHEET in wb.sheetnames:
        del wb[AUDIT_SHEET]
    ws = wb.create_sheet(AUDIT_SHEET)
    ws.append(HEADERS)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F2937")
    for f in findings:
        h = f.impacts and _headline(f)
        ws.append([
            f.id, f.severity.upper(), f.title, f.culprit, ", ".join(_short(f.cells)), ", ".join(f.evidence.get("rules", [])),
            _text(f.fix.before) if f.fix else "", _text(f.fix.after) if f.fix else "",
            h or ("none measured" if f.fix else "not priced (no automatic fix)"),
            "yes" if f.id in applied else "no",
        ])
        ws.cell(ws.max_row, 2).fill = PatternFill("solid", fgColor=SEVERITY_FILL.get(f.severity, "FFFFFF"))
    widths = [7, 10, 60, 14, 28, 34, 30, 30, 48, 10]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            _as_text(cell)
    ws.freeze_panes = "A2"

    wb.calculation.fullCalcOnLoad = True  # openpyxl writes no recalculated values
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dest)
    return applied


def _headline(f: Finding) -> str:
    h = f.evidence.get("headline")
    if not h:
        return ""
    return (f"{h['metric']} {h['period']} ({h['scenario']}): {h['direction']} by {h['abs_delta_display']} "
            f"({h['abs_pct_display']}); {h['current_display']} vs {h['corrected_display']} corrected")


def _short(cells: list[str]) -> list[str]:
    return cells if len(cells) <= 4 else cells[:2] + ["…"] + cells[-1:]


def _as_text(cell) -> None:
    """Keep audit-sheet text as text. openpyxl saves any string that starts with "=" as a formula, so a
    "before" formula such as =SUM(F11:F13), or a label from the uploaded file, would otherwise be evaluated
    on the audit sheet. The quote prefix keeps Excel from re-reading it as a formula when the cell is edited."""
    if isinstance(cell.value, str):
        cell.data_type = "s"
        if cell.value[:1] in ("=", "+", "-", "@"):
            cell.quotePrefix = True


def _text(v) -> str:
    return fmt.number(v) if isinstance(v, float) else ("" if v is None else str(v))
