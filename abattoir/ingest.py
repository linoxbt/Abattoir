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
from xml.etree import ElementTree

import openpyxl
from openpyxl.styles.numbers import is_date_format
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from abattoir.formula import ParseContext, function_names
from abattoir.refs import qualify

MAX_BYTES = 5 * 1024 * 1024
MAX_CELLS = 20_000
MAX_FORMULA_CELLS = 5_000
MAX_SHEETS = 12
# Sum over sheets of (last used row x last used column). The formulas library walks this whole box,
# so it bounds the reference engine's time and memory (about 5 s and 250 MB at the limit).
MAX_USED_AREA = 150_000
# Guards applied before openpyxl parses anything: an .xlsx is a zip, so a small upload can expand to
# gigabytes of XML. Python's zipfile stops decompressing at the size declared in the header (and then
# fails the CRC check), so the declared sizes are a hard upper bound on what parsing can see.
MAX_UNCOMPRESSED_BYTES = 60 * 1024 * 1024
MAX_PART_BYTES = 30 * 1024 * 1024
MAX_ZIP_MEMBERS = 2_000
# <c> elements per workbook, including empty styled cells that openpyxl still turns into objects.
MAX_CELL_ELEMENTS = 200_000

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
    dates: set[str] = field(default_factory=set)  # cells holding or formatted as dates (stored as serials)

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
    members = _check_zip(path)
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
    dates: set[str] = set()
    n_cells = 0

    for ws in wb_f.worksheets:
        ws_v = wb_v[ws.title]
        max_row = max_col = 1
        # Only cells that exist in the file. ``ws.iter_rows()`` would build a cell object for every
        # coordinate in the bounding box, so one styled cell at XFD1048576 would allocate billions.
        for (r, col), c in sorted(_existing_cells(ws)):
            v = c.value
            if v is None:
                continue
            n_cells += 1
            if n_cells > MAX_CELLS:
                raise TooLarge([f"more than {MAX_CELLS:,} non-empty cells; the limit is {MAX_CELLS:,}"])
            max_row, max_col = max(max_row, r), max(max_col, col)
            ref = qualify(ws.title, c.coordinate)
            # Dates are stored as serial numbers (so arithmetic matches Excel); remember which cells they
            # were, so date headers can still be read as periods. A formula's own data type is "f", so its
            # number format is what says it shows a date.
            if isinstance(v, (dt.date, dt.datetime)) or (
                    isinstance(v, (int, float, str)) and not isinstance(v, bool) and is_date_format(c.number_format)):
                dates.add(ref)
            if isinstance(v, (ArrayFormula, DataTableFormula)):
                array_cells.append(ref)
                continue
            if isinstance(v, str) and v.startswith("=") and len(v) > 1:
                formulas[ref] = v
                if len(formulas) > MAX_FORMULA_CELLS:
                    raise TooLarge([f"more than {MAX_FORMULA_CELLS:,} formula cells; "
                                    f"the limit is {MAX_FORMULA_CELLS:,}"])
                cached_cell = _existing_cell(ws_v, r, col)
                cached[ref] = _normalize(cached_cell.value if cached_cell is not None else None)
                for fn in function_names(v):
                    if fn in REFUSED_FUNCTIONS or fn.startswith(REFUSED_PREFIXES):
                        refused.setdefault(fn, []).append(ref)
                if "[" in v and any(seg.lstrip("'").startswith("[") for seg in _ref_segments(v)):
                    reasons.append(f"{ref} references an external workbook")
            else:
                constants[ref] = _normalize(v)
        # The used range: non-empty cells only, so whole-column references and validation lists
        # expand over the data, not over formatting that reaches the edge of the sheet.
        dims[ws.title] = (max_row, max_col)
        # The used-area limit is checked here, before validation lists are expanded over the area: a file
        # with one value at XFD1 and one at A1048576 must be refused before anything walks its box (S-1).
        _check_area(dims)
        for dv in ws.data_validations.dataValidation:
            if dv.type != "list":
                continue
            values = _list_validation_values(dv.formula1)
            if values is None:
                continue
            for cell_range in dv.sqref.ranges:
                for r in range(cell_range.min_row, min(cell_range.max_row, max_row) + 1):
                    for col in range(cell_range.min_col, min(cell_range.max_col, max_col) + 1):
                        validations[qualify(ws.title, f"{openpyxl.utils.get_column_letter(col)}{r}")] = values
    _check_area(dims)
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

    # Ranges written far past the data (SUM(A1:XFD1048576), $B$1:$B$65536) are trimmed to the used area:
    # the cells beyond are empty, so every supported function gives the same result, and nothing
    # downstream (dependency graph, engine, the formulas cross-check) walks a million empty cells (S-1).
    rows = max((r for r, _ in dims.values()), default=1)
    cols = max((c for _, c in dims.values()), default=1)
    trimmed: list[str] = []
    for ref in list(formulas):
        if ":" in formulas[ref]:
            formulas[ref] = clip_ranges(formulas[ref], rows, cols, trimmed)
    for scopes in names.values():
        for scope, target in list(scopes.items()):
            if target and ":" in target:
                scopes[scope] = clip_ranges("=" + target, rows, cols, trimmed)[1:]

    if reasons:
        raise UnsupportedWorkbook(sorted(set(reasons), key=reasons.index))

    data = WorkbookData(
        path=path, file_name=name, sha256=sha256_file(path), sheets=sheets, dims=dims,
        constants=constants, formulas=formulas, cached=cached, names=names, validations=validations,
        dates=dates,
    )
    if trimmed:
        more = f" (+{len(trimmed) - 2} more)" if len(trimmed) > 2 else ""
        data.warnings.append(f"{len(trimmed)} range reference{'s' if len(trimmed) != 1 else ''} reached past the "
                             f"used area and {'were' if len(trimmed) != 1 else 'was'} trimmed to it "
                             f"(e.g. {', '.join(trimmed[:2])}){more}")
    if not data.has_cached_values:
        data.warnings.append("the file has no cached values (never opened in Excel); "
                             "baseline values were computed by the engine")
    return data


_SML_CELL = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c"


def _check_zip(path: Path) -> list[str]:
    """Refuse zip bombs and oversized sheets before openpyxl parses anything; return member names."""
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                raise TooLarge([f"the workbook has {len(infos):,} parts; the limit is {MAX_ZIP_MEMBERS:,}"])
            total = sum(i.file_size for i in infos)
            if total > MAX_UNCOMPRESSED_BYTES:
                raise TooLarge([f"the workbook expands to {total / 1e6:.0f} MB of XML; "
                                f"the limit is {MAX_UNCOMPRESSED_BYTES / 1e6:.0f} MB"])
            big = [i.filename for i in infos if i.file_size > MAX_PART_BYTES]
            if big:
                raise TooLarge([f"{big[0]} expands to more than {MAX_PART_BYTES / 1e6:.0f} MB"])
            for info in infos:  # Office files never carry a DTD; one is only useful for entity attacks
                if info.filename.endswith((".xml", ".rels")):
                    with z.open(info) as f:
                        if b"<!doctype" in f.read(4096).lower():
                            raise UnsupportedWorkbook([f"{info.filename} declares a DTD, which .xlsx files never do"])
            elements = 0
            # Every XML part is scanned, not only xl/worksheets/: the package relationships may place a
            # sheet anywhere, and openpyxl follows them. Only SpreadsheetML <c> elements are counted.
            for info in infos:
                if not info.filename.endswith(".xml"):
                    continue
                with z.open(info) as f:
                    for _event, el in ElementTree.iterparse(f, events=("end",)):
                        if el.tag == _SML_CELL or el.tag == "c":
                            elements += 1
                            if elements > MAX_CELL_ELEMENTS:
                                raise TooLarge([f"the sheets hold more than {MAX_CELL_ELEMENTS:,} cell entries "
                                                "(including formatted empty cells)"])
                        if el.tag.endswith("}row") or el.tag.endswith("}c"):
                            el.clear()
            return [i.filename for i in infos]
    except (zipfile.BadZipFile, ElementTree.ParseError, EOFError) as e:
        raise UnsupportedWorkbook([f"cannot read workbook: the file is damaged ({type(e).__name__})"]) from e


def _check_area(dims: dict[str, tuple[int, int]]) -> None:
    area = sum(r * c for r, c in dims.values())
    if area > MAX_USED_AREA:
        widest = max(dims, key=lambda k: dims[k][0] * dims[k][1])
        r, c = dims[widest]
        raise TooLarge([f"the used range spans {area:,} cells (sheet {widest!r} reaches row {r:,}, "
                        f"column {openpyxl.utils.get_column_letter(c)}); the limit is {MAX_USED_AREA:,}"])


_AREA_REF = re.compile(r"^(?P<pre>.*!)?(?P<c1>\$?[A-Za-z]{1,3})(?P<r1>\$?\d+):(?P<c2>\$?[A-Za-z]{1,3})(?P<r2>\$?\d+)$")


def clip_ranges(formula: str, rows: int, cols: int, trimmed: list[str] | None = None) -> str:
    """``formula`` with every A1:B2-style range cut back to ``rows`` x ``cols`` (never below its first cell).

    The bound is the largest used extent over all sheets, so two ranges of the same size on different
    sheets stay the same size (SUMPRODUCT needs equal shapes).
    """
    from openpyxl.formula.tokenizer import Token, Tokenizer
    from openpyxl.utils import column_index_from_string, get_column_letter

    try:
        tokens = Tokenizer(formula).items
    except Exception:  # noqa: BLE001 - not tokenizable: leave it to the parser, which will say why
        return formula
    changed = False
    out = []
    for t in tokens:
        text = t.value
        m = _AREA_REF.match(text) if t.type == Token.OPERAND and t.subtype == Token.RANGE else None
        if m:
            r1, r2 = int(m["r1"].lstrip("$")), int(m["r2"].lstrip("$"))
            c1, c2 = (column_index_from_string(m[k].lstrip("$").upper()) for k in ("c1", "c2"))
            if r1 <= r2 and c1 <= c2 and (r2 > rows or c2 > cols):
                nr2, nc2 = max(min(r2, rows), r1), max(min(c2, cols), c1)
                c2_text = ("$" if m["c2"].startswith("$") else "") + get_column_letter(nc2)
                r2_text = ("$" if m["r2"].startswith("$") else "") + str(nr2)
                new = f"{m['pre'] or ''}{m['c1']}{m['r1']}:{c2_text}{r2_text}"
                if trimmed is not None:
                    trimmed.append(f"{text} → {new}")
                text, changed = new, True
        out.append(text)
    return "=" + "".join(out) if changed else formula


def _existing_cells(ws) -> list[tuple[tuple[int, int], Any]]:
    """The cells stored for a worksheet, without materialising empty coordinates.

    openpyxl keeps them in ``ws._cells`` keyed by (row, column); there is no public accessor that
    avoids building the bounding box.
    """
    return list(ws._cells.items())  # noqa: SLF001


def _existing_cell(ws, row: int, col: int):
    return ws._cells.get((row, col))  # noqa: SLF001


def _ref_segments(formula: str) -> list[str]:
    """Text before each '!' outside string literals (sheet qualifiers)."""
    text = re.sub(r'"(?:[^"]|"")*"', '""', formula)
    return [m.group(1) for m in re.finditer(r"((?:'[^']*'|[^\s'(),=+\-*/&<>^!]+))!", text)]
