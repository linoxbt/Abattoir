"""Deterministic layout detection and cell roles (spec §7.2 roles, §7.4).

Per sheet: the label column, the period header row, actual/forecast flags, row
labels and column headers. Per formula cell in a period column: a normalized
relative form (the formula translated to the row's first period column), so the
row-consistency rule (I7) is a string comparison.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Literal

from openpyxl.formula.translate import Translator

from abattoir.graph import DependencyGraph
from abattoir.ingest import WorkbookData
from abattoir.models import Cell, CellRole
from abattoir.refs import col_letter, coords, make

PeriodKind = Literal["actual", "forecast"]

_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_PERIOD_PATTERNS = [
    (re.compile(r"^q([1-4])\s*[-'’ ]?\s*(?:fy)?\s*'?(\d{2}|\d{4})\s*([afeb])?$", re.I), lambda m: f"Q{m[1]} {_year(m[2])}"),
    (re.compile(r"^(?:fy)?\s*(\d{4})\s*[-' ]?\s*q([1-4])\s*([afeb])?$", re.I), lambda m: f"Q{m[2]} {m[1]}"),
    (re.compile(r"^h([12])\s*[-' ]?\s*(\d{2}|\d{4})\s*([afeb])?$", re.I), lambda m: f"H{m[1]} {_year(m[2])}"),
    (re.compile(r"^fy\s*[-' ]?\s*(\d{2}|\d{4})\s*([afeb])?$", re.I), lambda m: f"FY{_year(m[1])}"),
    (re.compile(r"^(\d{4})\s*([afeb])$", re.I), lambda m: f"FY{m[1]}"),
    (re.compile(rf"^({_MONTHS})[a-z]*\.?\s*[-' ]?\s*(\d{{2}}|\d{{4}})$", re.I),
     lambda m: f"{m[1].title()}-{str(_year(m[2]))[2:]}"),
]
_SUFFIX_KIND = {"a": "actual", "f": "forecast", "e": "forecast", "b": "forecast"}
_ACTUAL_FLAGS = {"a", "act", "actual", "actuals", "hist", "historical"}
_FORECAST_FLAGS = {"f", "fc", "fcst", "forecast", "e", "est", "estimate", "b", "bud", "budget", "plan", "proj", "projected"}


def _year(text: str) -> int:
    y = int(text)
    return 2000 + y if y < 100 else y


def parse_period(value) -> tuple[str, PeriodKind | None] | None:
    """A header cell value -> (normalized period label, kind from a suffix like 'FY2025A')."""
    if isinstance(value, (dt.datetime, dt.date)):
        return value.strftime("%b-%y"), None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if float(value).is_integer() and 1990 <= value <= 2100:
            return str(int(value)), None
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    for pattern, fmt in _PERIOD_PATTERNS:
        m = pattern.match(text)
        if m:
            suffix = (m.groups()[-1] or "").lower() if m.groups() else ""
            return fmt(m), _SUFFIX_KIND.get(suffix)
    return None


_EXCEL_EPOCH = dt.datetime(1899, 12, 30)
_DATE_STEP = [
    (re.compile(r"^=\s*EDATE\(\s*\$?([A-Z]{1,3})\$?(\d+)\s*,\s*(-?\d+)\s*\)$", re.I), "months"),
    (re.compile(r"^=\s*EOMONTH\(\s*\$?([A-Z]{1,3})\$?(\d+)\s*,\s*(-?\d+)\s*\)$", re.I), "eomonth"),
    (re.compile(r"^=\s*\$?([A-Z]{1,3})\$?(\d+)\s*\+\s*(\d+)$", re.I), "days"),
]


def _add_months(d: dt.date, n: int, end_of_month: bool = False) -> dt.date:
    import calendar

    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    last = calendar.monthrange(y, m)[1]
    return dt.date(y, m, last if end_of_month else min(d.day, last))


def _date_value(sheet: str, row: int, col: int, book: WorkbookData, depth: int = 0) -> dt.date | None:
    """The date in a date-formatted header cell: a typed date, a cached value, or a simple step formula
    (``=EDATE(B5,1)``, ``=EOMONTH(B5,1)``, ``=B5+31``) resolved from the cell it steps from."""
    ref = make(sheet, row, col)
    if ref not in book.dates or depth > 400:
        return None
    serial = book.constants.get(ref)
    if not isinstance(serial, float):
        serial = book.cached.get(ref) if isinstance(book.cached.get(ref), float) else None
    if isinstance(serial, float):
        try:
            return (_EXCEL_EPOCH + dt.timedelta(days=serial)).date()
        except OverflowError:
            return None
    formula = book.formulas.get(ref, "")
    for pattern, how in _DATE_STEP:
        m = pattern.match(formula.replace(" ", ""))
        if not m:
            continue
        from openpyxl.utils import column_index_from_string

        prev = _date_value(sheet, int(m[2]), column_index_from_string(m[1].upper()), book, depth + 1)
        if prev is None:
            return None
        n = int(m[3])
        if how == "days":
            return prev + dt.timedelta(days=n)
        return _add_months(prev, n, end_of_month=how == "eomonth")
    return None


def granularity(label: str) -> str:
    """'Q' quarter, 'H' half, 'Y' year, 'M' month: the size of the period a header names."""
    if label.startswith("Q"):
        return "Q"
    if label.startswith("H"):
        return "H"
    if label.startswith("FY") or label.isdigit():
        return "Y"
    return "M"


def _flag_kind(value) -> PeriodKind | None:
    if not isinstance(value, str):
        return None
    v = value.strip().lower().rstrip(".")
    if v in _ACTUAL_FLAGS:
        return "actual"
    if v in _FORECAST_FLAGS:
        return "forecast"
    return None


@dataclass
class SheetLayout:
    sheet: str
    label_col: int | None = None
    header_row: int | None = None
    flag_row: int | None = None
    period_cols: dict[int, str] = field(default_factory=dict)  # col -> period label
    period_kind: dict[int, PeriodKind | None] = field(default_factory=dict)
    row_labels: dict[int, str] = field(default_factory=dict)
    # Summary columns inside the header run that name a longer period than the series (an FY total
    # between quarters). They are not part of the time series, so row rules do not compare them.
    summary_cols: dict[int, str] = field(default_factory=dict)

    @property
    def is_period_sheet(self) -> bool:
        return len(self.period_cols) >= 3

    @property
    def first_period_col(self) -> int | None:
        return min(self.period_cols) if self.period_cols else None


@dataclass
class Layout:
    sheets: dict[str, SheetLayout]
    cells: dict[str, Cell]

    def cell(self, ref: str) -> Cell | None:
        return self.cells.get(ref)

    def row_label(self, ref: str) -> str | None:
        c = self.cells.get(ref)
        if c is not None:
            return c.row_label
        sheet, row, _ = coords(ref)
        return self.sheets[sheet].row_labels.get(row) if sheet in self.sheets else None

    def period_kind(self, ref: str) -> PeriodKind | None:
        sheet, _, col = coords(ref)
        sl = self.sheets.get(sheet)
        return sl.period_kind.get(col) if sl else None

    def period(self, ref: str) -> str | None:
        sheet, _, col = coords(ref)
        sl = self.sheets.get(sheet)
        return sl.period_cols.get(col) if sl else None

    def translate(self, formula: str, origin: str, dest: str) -> str | None:
        """``formula`` as written at ``origin``, copied to ``dest`` (see ``series_translate``); None if it
        cannot be copied there."""
        return series_translate(formula, origin, dest, self.sheets.get(origin.split("!")[0]))

    def row_cells(self, sheet: str, row: int) -> list[str]:
        """Cells of a row in period columns (left to right), whether filled or not."""
        sl = self.sheets[sheet]
        return [make(sheet, row, c) for c in sorted(sl.period_cols)]

    def describe(self, ref: str) -> str:
        """'Hosting COGS, Q3 2026' style label for UI and narration."""
        label = self.row_label(ref) or ref
        period = self.period(ref)
        if period:
            return f"{label}, {period}"
        header = self.cells[ref].col_header if ref in self.cells else None
        return f"{label} ({header})" if header else label


def _grid(book: WorkbookData) -> dict[str, dict[tuple[int, int], object]]:
    grid: dict[str, dict[tuple[int, int], object]] = {s: {} for s in book.sheets}
    for ref, v in book.constants.items():
        sheet, row, col = coords(ref)
        grid[sheet][(row, col)] = v
    for ref, f in book.formulas.items():
        sheet, row, col = coords(ref)
        grid[sheet][(row, col)] = f
    return grid


def _detect_sheet(sheet: str, cells: dict[tuple[int, int], object], book: WorkbookData) -> SheetLayout:
    sl = SheetLayout(sheet)
    if not cells:
        return sl
    max_col = max(c for _, c in cells)
    max_row = max(r for r, _ in cells)

    # Label column: leftmost column where >= 60% of non-empty cells are text (and at least 3 texts).
    for col in range(1, max_col + 1):
        vals = [v for (r, c), v in cells.items() if c == col]
        texts = [v for v in vals if isinstance(v, str) and not v.startswith("=")]
        if len(texts) >= 3 and len(texts) >= 0.6 * len(vals):
            sl.label_col = col
            break

    # Period header row: first row with >= 3 consecutive columns that parse as periods.
    raw_header = {}
    for row in range(1, min(max_row, 40) + 1):
        parsed = {}
        for col in range(1, max_col + 1):
            v = cells.get((row, col))
            date = _date_value(sheet, row, col, book)
            if date is not None:
                v = date  # a date header, typed or stepped by formula (stored as a serial number)
            elif isinstance(v, str) and v.startswith("="):
                v = None  # other formula headers are not read (their text is not known statically)
            elif isinstance(v, float) and make(sheet, row, col) in book.dates:
                v = None
            p = parse_period(v)
            if p:
                parsed[col] = p
        run, best = [], []
        for col in range(1, max_col + 2):
            if col in parsed:
                run.append(col)
            else:
                if len(run) > len(best):
                    best = run
                run = []
        if len(best) >= 3:
            # Split the run by period size: the most common size is the series; longer periods mixed in
            # (FY totals between quarters, H1/H2 columns) are summaries of it.
            sizes: dict[str, list[int]] = {}
            for c in best:
                sizes.setdefault(granularity(parsed[c][0]), []).append(c)
            series_size = max(sizes, key=lambda k: (len(sizes[k]), -"MQHY".index(k)))
            series = sizes[series_size]
            if len(series) < 3:
                continue
            sl.header_row = row
            sl.period_cols = {c: parsed[c][0] for c in series}
            sl.summary_cols = {c: parsed[c][0] for c in best if c not in sl.period_cols}
            raw_header = {c: parsed[c][1] for c in best}
            break

    # Actual / forecast flags: the row directly under the header, else suffixes like "FY2025A".
    if sl.header_row:
        flag_row = sl.header_row + 1
        flags = {c: _flag_kind(cells.get((flag_row, c))) for c in sl.period_cols}
        if sum(1 for f in flags.values() if f) >= len(flags) / 2:
            sl.flag_row = flag_row
            sl.period_kind = flags
        else:
            sl.period_kind = {c: raw_header.get(c) for c in sl.period_cols}

    if sl.label_col:
        for (r, c), v in cells.items():
            if c == sl.label_col and isinstance(v, str) and not v.startswith("=") and v.strip():
                sl.row_labels[r] = v.strip()
    return sl


def _is_text(v: object) -> bool:
    return isinstance(v, str) and not v.startswith("=")


def _col_header(cells: dict[tuple[int, int], object], row_texts: dict[int, int], row: int, col: int,
                label_col: int | None) -> str | None:
    """Nearest text above in the same column, from a header-like row (>= 2 text cells off the label column).

    Scans up through the numbers of a table; a blank cell ends the table.
    """
    for r in range(row - 1, max(row - 40, 0), -1):
        v = cells.get((r, col))
        if v is None:
            return None
        if _is_text(v):
            return v.strip() if row_texts.get(r, 0) >= 2 else None
    return None


def _relative_form(formula: str, origin: str, canonical: str) -> str | None:
    """The formula as it would read if written at ``canonical``; None when it cannot be copied there.

    Returning the untranslated text instead (as before) compared formulas written at different cells as
    if they were the same pattern, and could write a formula pointing at the wrong cells into a fix
    (audit B-17).
    """
    if origin == canonical:
        return formula
    try:
        return Translator(formula, origin=origin).translate_formula(canonical)
    except Exception:  # noqa: BLE001 - Translator raises on refs it cannot shift (e.g. past column A)
        return None


_CELL = re.compile(r"(\$?)([A-Z]{1,3})(\$?)(\d+)")


def _shift_columns(formula: str, sheet: str, mapping) -> str | None:
    """Rewrite the column of every reference to ``sheet`` (unqualified or qualified with it) through
    ``mapping``; None if a reference has no image (it points at a summary column)."""
    from openpyxl.formula.tokenizer import Token, Tokenizer
    from openpyxl.utils import column_index_from_string

    try:
        tokens = Tokenizer(formula).items
    except Exception:  # noqa: BLE001
        return None
    out = ["="]
    for tok in tokens:
        text = tok.value
        if tok.type == Token.OPERAND and tok.subtype == Token.RANGE:
            prefix, _, local = text.rpartition("!")
            if not prefix or prefix.strip("'").replace("''", "'") == sheet:
                failed = False

                def repl(m):
                    nonlocal failed
                    col = mapping(column_index_from_string(m[2]))
                    if col is None:
                        failed = True
                        return m[0]
                    return f"{m[1]}{col_letter(col)}{m[3]}{m[4]}"

                local = _CELL.sub(repl, local)
                if failed:
                    return None
                text = f"{prefix}!{local}" if prefix else local
        out.append(text)
    return "".join(out)


def series_translate(formula: str, origin: str, dest: str, sl: SheetLayout | None) -> str | None:
    """``formula`` as written at ``origin``, copied to ``dest`` the way the row's series runs.

    On a sheet with summary columns (an FY total between quarters) the series skips them, so the copy
    is done in series coordinates: the formula after an FY column still reads the previous quarter,
    not the FY total.
    """
    sheet = origin.split("!")[0]
    o, d = origin.split("!")[1], dest.split("!")[1]
    summary = sorted(sl.summary_cols) if sl else []
    if summary:
        def squeeze(c):
            return None if c in sl.summary_cols else c - sum(1 for x in summary if x < c)

        def unsqueeze(v):
            c = v
            while squeeze(c) != v:
                c += 1
            return c

        virtual = _shift_columns(formula, sheet, squeeze)
        _, orow, ocol = coords(origin)
        _, drow, dcol = coords(dest)
        if virtual is not None and squeeze(ocol) and squeeze(dcol):
            moved = _relative_form(virtual, f"{col_letter(squeeze(ocol))}{orow}",
                                   f"{col_letter(squeeze(dcol))}{drow}")
            back = _shift_columns(moved, sheet, unsqueeze) if moved is not None else None
            if back is not None:
                return back
    return _relative_form(formula, o, d)


def detect_layout(book: WorkbookData, graph: DependencyGraph) -> Layout:
    grid = _grid(book)
    sheets = {s: _detect_sheet(s, grid[s], book) for s in book.sheets}
    cells: dict[str, Cell] = {}
    for sheet, sl in sheets.items():
        header_rows = {r for r in (sl.header_row, sl.flag_row) if r}
        row_texts: dict[int, int] = {}
        for (r, c), v in grid[sheet].items():
            if c != sl.label_col and _is_text(v):
                row_texts[r] = row_texts.get(r, 0) + 1
        for (row, col), v in grid[sheet].items():
            ref = make(sheet, row, col)
            is_formula = ref in book.formulas
            period = sl.period_cols.get(col)
            kind = sl.period_kind.get(col) if period else None
            summary = sl.summary_cols.get(col)
            if is_formula:
                role = CellRole.FORMULA if graph.dependents(ref) else CellRole.OUTPUT
            elif row in header_rows and col != sl.label_col:
                role = CellRole.HEADER
            elif col == sl.label_col and isinstance(v, str):
                role = CellRole.LABEL
            elif period and kind == "actual" and not isinstance(v, str):
                role = CellRole.ACTUAL
            elif graph.dependents(ref):
                role = CellRole.INPUT
            else:
                role = CellRole.CONSTANT
            r1c1 = None
            if is_formula and period and sl.first_period_col:
                r1c1 = series_translate(book.formulas[ref], ref, make(sheet, row, sl.first_period_col), sl)
            cells[ref] = Cell(
                ref=ref, sheet=sheet, row=row, col=col,
                value=v if not is_formula else None,
                formula=book.formulas.get(ref), r1c1=r1c1, role=role,
                row_label=sl.row_labels.get(row),
                col_header=period or summary or _col_header(grid[sheet], row_texts, row, col, sl.label_col),
                period_kind=kind,
            )
    return Layout(sheets=sheets, cells=cells)
