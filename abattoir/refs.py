"""Cell-reference helpers. Internal form: ``Sheet!A1`` (no quotes, no ``$``)."""

from __future__ import annotations

import re
from functools import lru_cache

from openpyxl.utils.cell import column_index_from_string, get_column_letter

_CELL = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")


def qualify(sheet: str, cell: str) -> str:
    return f"{sheet}!{cell.replace('$', '').upper()}"


def split(ref: str) -> tuple[str, str]:
    sheet, cell = ref.rsplit("!", 1)
    if len(sheet) >= 2 and sheet[0] == "'" and sheet[-1] == "'":
        sheet = sheet[1:-1].replace("''", "'")
    return sheet, cell.replace("$", "").upper()


@lru_cache(maxsize=65536)
def parse_cell(cell: str) -> tuple[int, int]:
    """'B16' -> (row 16, col 2)."""
    m = _CELL.match(cell)
    if not m:
        raise ValueError(f"not a cell address: {cell!r}")
    return int(m.group(2)), column_index_from_string(m.group(1).upper())


def coords(ref: str) -> tuple[str, int, int]:
    """'P&L!H6' -> ('P&L', 6, 8)."""
    sheet, cell = split(ref)
    row, col = parse_cell(cell)
    return sheet, row, col


def make(sheet: str, row: int, col: int) -> str:
    return f"{sheet}!{get_column_letter(col)}{row}"


def col_letter(col: int) -> str:
    return get_column_letter(col)


def quote_sheet(sheet: str) -> str:
    """Sheet name as it must appear in a formula."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", sheet):
        return sheet
    return "'" + sheet.replace("'", "''") + "'"


def row_id(sheet: str, row: int) -> str:
    """Line-item id: 'Revenue!16'."""
    return f"{sheet}!{row}"


def sort_key(ref: str) -> tuple[str, int, int]:
    sheet, row, col = coords(ref)
    return sheet, row, col
