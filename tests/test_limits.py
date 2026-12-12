"""Hostile workbooks are refused quickly and cheaply, before any stage can use much memory (audit S-1)."""

from __future__ import annotations

import time
import zipfile
from pathlib import Path

import openpyxl
import pytest
from openpyxl.worksheet.datavalidation import DataValidation

from abattoir.ingest import MAX_USED_AREA, TooLarge, UnsupportedWorkbook, load_workbook


def _small(path: Path, extra=None) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    ws["A1"], ws["B1"], ws["C1"] = "Revenue", 10, "=B1*2"
    if extra:
        extra(ws)
    wb.save(path)
    return path


def _timed_load(path: Path):
    t0 = time.perf_counter()
    try:
        return load_workbook(path, "x.xlsx"), time.perf_counter() - t0
    finally:
        assert time.perf_counter() - t0 < 5, "loading must stay fast"


def test_far_value_is_refused_by_used_area(tmp_path):
    def far(ws):
        ws.cell(200_000, 200, 5)
    with pytest.raises(TooLarge, match="used range"):
        _timed_load(_small(tmp_path / "far.xlsx", far))


def test_value_in_the_last_cell_of_the_sheet_is_refused(tmp_path):
    def last(ws):
        ws["XFD1048576"] = 1
    with pytest.raises(TooLarge, match="used range"):
        _timed_load(_small(tmp_path / "last.xlsx", last))


def test_formatted_empty_cell_far_away_is_ignored(tmp_path):
    def styled(ws):
        ws["XFD1048576"].font = openpyxl.styles.Font(bold=True)
    book, _ = _timed_load(_small(tmp_path / "styled.xlsx", styled))
    assert book.dims["S"] == (1, 3)


def test_whole_sheet_validation_is_clipped_to_the_used_range(tmp_path):
    def dv(ws):
        v = DataValidation(type="list", formula1='"Base,Upside"')
        v.add("A1:XFD1048576")
        ws.add_data_validation(v)
    book, _ = _timed_load(_small(tmp_path / "dv.xlsx", dv))
    assert len(book.validations) == 3


def test_zip_bomb_is_refused_before_parsing(tmp_path):
    src = _small(tmp_path / "src.xlsx")
    dst = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b"<sheetData>", b"<sheetData>" + b" " * (80 * 1024 * 1024), 1)
            zout.writestr(item, data)
    assert dst.stat().st_size < 1_000_000
    with pytest.raises(TooLarge, match="expands to"):
        _timed_load(dst)


def test_entity_expansion_is_refused(tmp_path):
    src = _small(tmp_path / "src.xlsx")
    dst = tmp_path / "laughs.xlsx"
    ents = '<!ENTITY a0 "AAAAAAAAAA">' + "".join(f'<!ENTITY a{i} "{"&a%d;" % (i - 1) * 10}">' for i in range(1, 10))
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b"<worksheet", f"<!DOCTYPE worksheet [{ents}]><worksheet".encode(), 1)
            zout.writestr(item, data)
    with pytest.raises(UnsupportedWorkbook):
        _timed_load(dst)


def test_used_area_limit_is_generous_for_real_models(tmp_path):
    def wide(ws):
        ws.cell(300, 120, 1)  # 36,000 cells of box: a large but ordinary operating model
    book, _ = _timed_load(_small(tmp_path / "wide.xlsx", wide))
    assert book.dims["S"][0] * book.dims["S"][1] < MAX_USED_AREA
