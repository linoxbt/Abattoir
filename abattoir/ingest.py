"""Stage 1 — load a workbook, enforce limits, refuse unsupported features (spec §5.2, §7.1, §7.3).

Refusal is loud and specific (§0.1 rule 5): every reason is collected and raised
together as ``UnsupportedWorkbook``, never a silent partial audit.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from abattoir.formula import ParseContext, function_names
from abattoir.refs import qualify

MAX_BYTES = 5 * 1024 * 1024
MAX_CELLS = 20_000
MAX_FORMULA_CELLS = 5_000
MAX_SHEETS = 12

# §7.3 refusal list (plus volatile functions, which break same-seed determinism).
REFUSED_FUNCTIONS = {
    "INDIRECT", "OFFSET",
    "FILTER", "SORT", "SORTBY", "UNIQUE", "SEQUENCE", "RANDARRAY",
    "LET", "LAMBDA", "MAP", "REDUCE", "SCAN", "MAKEARRAY", "BYROW", "BYCOL", "ISOMITTED",
    "WEBSERVICE", "FILTERXML", "RTD",
    "RAND", "RANDBETWEEN", "NOW", "TODAY",
}
REFUSED_PREFIXES = ("CUBE",)

Value = float | str | bool | None


class UnsupportedWorkbook(Exception):
    """The workbook is outside the supported subset. ``reasons`` lists every problem found."""

    def __init__(self, reasons: list[str]):
        self.reasons = reasons
        super().__init__("; ".join(reasons))


class TooLarge(UnsupportedWorkbook):
    """Over a size limit (the API maps this to HTTP 413)."""


@dataclass
class WorkbookData:
    path: Path
    file_name: str
    sha256: str
    sheets: list[str]
    dims: dict[str, tuple[int, int]]  # sheet -> (max_row, max_col)
    constants: dict[str, Value]  # ref -> typed value (non-formula, non-empty)
    formulas: dict[str, str]  # ref -> "=..."
    cached: dict[str, Value]  # ref -> cached value from the file (formula cells), may be empty
    names: dict[str, dict[str | None, str]]  # NAME -> {scope sheet or None: target}
    validations: dict[str, list[str]]  # ref -> allowed list values (data validation lists)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_cached_values(self) -> bool:
        return any(v is not None for v in self.cached.values())

    def parse_context(self) -> ParseContext:
        return ParseContext(sheets=self.sheets, names=self.names, dims=self.dims)

    def value(self, ref: str) -> Value:
        return self.constants.get(ref)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize(value: Any) -> Value:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dt.datetime):
        # Excel serial date (1900 system), so date arithmetic matches the spreadsheet.
        return (value - dt.datetime(1899, 12, 30)).total_seconds() / 86400.0
    if isinstance(value, dt.date):
        return float((value - dt.date(1899, 12, 30)).days)
    if isinstance(value, dt.time):
        return (value.hour * 3600 + value.minute * 60 + value.second) / 86400.0
    return str(value)


def _list_validation_values(formula1: str | None) -> list[str] | None:
    if not formula1 or not formula1.startswith('"'):
        return None
    return [v.strip() for v in formula1.strip('"').split(",") if v.strip()]


def load_workbook(path: str | Path, file_name: str | None = None) -> WorkbookData:
    path = Path(path)
    name = file_name or path.name
    reasons: list[str] = []

    lower = name.lower()
    if lower.endswith((".xlsm", ".xltm")):
        raise UnsupportedWorkbook(["macro-enabled workbooks (.xlsm) are not supported"])
    if not lower.endswith(".xlsx"):
        raise UnsupportedWorkbook([f"only .xlsx files are supported (got {name!r})"])
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise TooLarge([f"file is {size / 1e6:.1f} MB; the limit is {MAX_BYTES / 1e6:.0f} MB"])
    if not zipfile.is_zipfile(path):
        raise UnsupportedWorkbook(["file is not a valid .xlsx (zip) workbook"])
    with zipfile.ZipFile(path) as z:
        members = z.namelist()
    if any(m.lower().endswith("vbaproject.bin") for m in members):
        raise UnsupportedWorkbook(["workbook contains macros (vbaProject.bin)"])
    if any(m.startswith("xl/externalLinks/") for m in members):
        reasons.append("workbook links to external workbooks")

    try:
        wb_f = openpyxl.load_workbook(path, data_only=False)
        wb_v = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:  # noqa: BLE001 - openpyxl raises many types on corrupt files
        raise UnsupportedWorkbook([f"cannot read workbook: {type(e).__name__}: {e}"]) from e

    sheets = [ws.title for ws in wb_f.worksheets]
    if len(sheets) > MAX_SHEETS:
        raise TooLarge([f"{len(sheets)} sheets; the limit is {MAX_SHEETS}"])

    constants: dict[str, Value] = {}
    formulas: dict[str, str] = {}
    cached: dict[str, Value] = {}
    dims: dict[str, tuple[int, int]] = {}
    validations: dict[str, list[str]] = {}
    refused: dict[str, list[str]] = {}
    array_cells: list[str] = []
    n_cells = 0

    for ws in wb_f.worksheets:
        ws_v = wb_v[ws.title]
        max_row, max_col = ws.max_row or 1, ws.max_column or 1
        dims[ws.title] = (max_row, max_col)
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if v is None:
                    continue
                n_cells += 1
                ref = qualify(ws.title, c.coordinate)
                if isinstance(v, (ArrayFormula, DataTableFormula)):
                    array_cells.append(ref)
                    continue
                if isinstance(v, str) and v.startswith("=") and len(v) > 1:
                    formulas[ref] = v
                    cached[ref] = _normalize(ws_v[c.coordinate].value)
                    for fn in function_names(v):
                        if fn in REFUSED_FUNCTIONS or fn.startswith(REFUSED_PREFIXES):
                            refused.setdefault(fn, []).append(ref)
                    if "[" in v and any(seg.lstrip("'").startswith("[") for seg in _ref_segments(v)):
                        reasons.append(f"{ref} references an external workbook")
                else:
                    constants[ref] = _normalize(v)
        for dv in ws.data_validations.dataValidation:
            if dv.type != "list":
                continue
            values = _list_validation_values(dv.formula1)
            if values is None:
                continue
            for cell_range in dv.sqref.ranges:
                for (r, c) in cell_range.cells:
                    validations[qualify(ws.title, f"{openpyxl.utils.get_column_letter(c)}{r}")] = values

    if n_cells > MAX_CELLS:
        raise TooLarge([f"{n_cells:,} non-empty cells; the limit is {MAX_CELLS:,}"])
    if len(formulas) > MAX_FORMULA_CELLS:
        raise TooLarge([f"{len(formulas):,} formula cells; the limit is {MAX_FORMULA_CELLS:,}"])
    for fn, refs in sorted(refused.items()):
        more = f" (+{len(refs) - 3} more)" if len(refs) > 3 else ""
        reasons.append(f"{fn} is not supported: used in {', '.join(refs[:3])}{more}")
    if array_cells:
        reasons.append(f"array / data-table formulas are not supported: {', '.join(array_cells[:3])}")
    if not formulas:
        reasons.append("the workbook contains no formulas, so there is nothing to audit")

    names: dict[str, dict[str | None, str]] = {}
    for dn_name, dn in wb_f.defined_names.items():
        names.setdefault(dn_name.upper(), {})[None] = dn.attr_text
    for ws in wb_f.worksheets:
        for dn_name, dn in ws.defined_names.items():
            names.setdefault(dn_name.upper(), {})[ws.title] = dn.attr_text
    for upper, scopes in names.items():
        for target in scopes.values():
            if target and ("[" in target.split("!")[0] or target.startswith("#REF")):
                reasons.append(f"defined name {upper} points to an external or broken reference")

    if reasons:
        raise UnsupportedWorkbook(sorted(set(reasons), key=reasons.index))

    data = WorkbookData(
        path=path, file_name=name, sha256=sha256_file(path), sheets=sheets, dims=dims,
        constants=constants, formulas=formulas, cached=cached, names=names, validations=validations,
    )
    if not data.has_cached_values:
        data.warnings.append("the file has no cached values (never opened in Excel); "
                             "baseline values were computed by the engine")
    return data


def _ref_segments(formula: str) -> list[str]:
    """Text before each '!' outside string literals (sheet qualifiers)."""
    text = re.sub(r'"(?:[^"]|"")*"', '""', formula)
    return [m.group(1) for m in re.finditer(r"((?:'[^']*'|[^\s'(),=+\-*/&<>^!]+))!", text)]
