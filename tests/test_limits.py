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


def test_whole_sheet_validation_reaches_only_typed_cells(tmp_path):
    def dv(ws):
        v = DataValidation(type="list", formula1='"Base,Upside"')
        v.add("A1:XFD1048576")
        ws.add_data_validation(v)
    book, _ = _timed_load(_small(tmp_path / "dv.xlsx", dv))
    # A scenario switch is a typed value; the formula in C1 is not one.
    assert sorted(book.validations) == ["S!A1", "S!B1"]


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


# --- final review: ranges written far past the data (S-1 follow-up) ---------------------------------

def _range_book(path: Path, ref: str, n: int) -> Path:
    wb = openpyxl.Workbook()
    data = wb.active
    data.title = "Data"
    data["A1"], data["B1"], data["C1"] = "Revenue", 10, 20
    calc = wb.create_sheet("Calc")
    for i in range(1, n + 1):
        calc.cell(i, 1, f"Line {i}")
        calc.cell(i, 2, f"=SUM({ref})")
    wb.save(path)
    return path


def test_ranges_past_the_used_area_are_read_up_to_it_with_a_warning(tmp_path):
    from abattoir.graph import build_graph

    book, _ = _timed_load(_range_book(tmp_path / "r.xlsx", "Data!$B$1:$B$65536", 300))
    assert book.formulas["Calc!B1"] == "=SUM(Data!$B$1:$B$65536)"  # the formula stays as written
    assert any("read up to it" in w and "$B$65536" in w for w in book.warnings)
    graph = build_graph(book)
    assert [r.text for r in graph.reads["Calc!B1"]] == ["Data!$B$1:$B$65536"]


def test_trimmed_ranges_give_the_same_values(tmp_path):
    from abattoir.engine import CompiledEngine
    from abattoir.graph import build_graph

    book, _ = _timed_load(_range_book(tmp_path / "r.xlsx", "Data!A1:XFD1048576", 3))
    engine = CompiledEngine(book, build_graph(book))
    assert engine.run({})["Calc!B1"] == 30


def test_audit_of_many_whole_column_sums_stays_small_and_fast(tmp_path):
    import dataclasses
    import resource

    from abattoir.audit import run_audit
    from abattoir.config import Settings

    settings = dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.perf_counter()
    run_audit(_range_book(tmp_path / "r.xlsx", "Data!$B$1:$B$65536", 300), settings=settings, use_llm=False)
    assert time.perf_counter() - t0 < 10
    assert (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024 < 400  # MB


def test_total_range_reads_are_capped(tmp_path):
    from abattoir.graph import build_graph

    # Outside SUM-like aggregates nothing is trimmed: a huge range there is refused, not changed.
    book, _ = _timed_load(_range_book(tmp_path / "r.xlsx", "Data!A1:A1048576)+SUMPRODUCT(Data!A1:B1048576", 1))
    with pytest.raises(UnsupportedWorkbook, match="through ranges"):
        build_graph(book)


def test_validation_over_a_huge_box_is_refused_before_it_is_expanded(tmp_path):
    def huge(ws):
        ws["XFD1048576"] = 1
        v = DataValidation(type="list", formula1='"Base,Upside"')
        v.add("A1:XFD1048576")
        ws.add_data_validation(v)
    with pytest.raises(TooLarge, match="used range"):
        _timed_load(_small(tmp_path / "dvbig.xlsx", huge))


def test_cells_in_a_sheet_stored_outside_xl_worksheets_are_counted(tmp_path):
    src = _small(tmp_path / "src.xlsx")
    dst = tmp_path / "moved.xlsx"
    filler = b"".join(b'<c r="A%d"/>' % i for i in range(1, 210_001))
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            name = item.filename
            if name == "xl/worksheets/sheet1.xml":
                name = "xl/elsewhere/sheet1.xml"
                data = data.replace(b"</sheetData>", b'<row r="99">' + filler + b"</row></sheetData>", 1)
            elif name in ("xl/_rels/workbook.xml.rels", "[Content_Types].xml"):
                data = data.replace(b"worksheets/sheet1.xml", b"elsewhere/sheet1.xml")
            zout.writestr(name, data)
    with pytest.raises(TooLarge, match="cell entries"):
        _timed_load(dst)


def _values(tmp_path, formulas: dict[str, str]):
    """Audit-free check: the fast engine and the formulas library on a 3 x 5 sheet with extra formulas."""
    from abattoir.engine import CompiledEngine, FormulasEngine
    from abattoir.graph import build_graph

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "O"
    for r in range(1, 4):
        for c in range(1, 6):
            ws.cell(r, c, r * 10 + c)
    out_ws = wb.create_sheet("R")  # results on their own sheet, so no range includes its own formula
    for ref, f in formulas.items():
        out_ws[ref] = f
    path = tmp_path / "v.xlsx"
    wb.save(path)
    book = load_workbook(path, "v.xlsx")
    graph = build_graph(book)
    out = {}
    for engine in (FormulasEngine(book), ):
        out["formulas"] = {ref: engine.baseline.get(f"R!{ref}") for ref in formulas}
    try:
        compiled = CompiledEngine(book, graph)
        out["compiled"] = {ref: compiled.baseline.get(f"R!{ref}") for ref in formulas}
    except Exception:  # noqa: BLE001 - a function the fast engine does not have
        pass
    return out


def test_only_blank_skipping_aggregates_are_trimmed(tmp_path):
    vals = _values(tmp_path, {"G1": "=ROWS(O!$B$1:$B$100)", "G2": "=COLUMNS(O!$A$1:$Z$1)",
                              "G3": "=SUMPRODUCT(O!$B$2:$B$1000,O!$C$3:$C$1001)",
                              "G4": "=SUM(O!$A$1:$XFD$1048576)", "G5": "=COUNT(O!$A$1:$E$100000)",
                              "G6": "=AVERAGE(O!B1:B70000)"})
    f = vals["formulas"]
    assert f["G1"] == 100 and f["G2"] == 26
    assert f["G3"] == 22 * 33  # (B2, C3); B3 pairs with the blank C4
    assert f["G4"] == sum(r * 10 + c for r in range(1, 4) for c in range(1, 6))
    assert f["G5"] == 15 and f["G6"] == 22
    assert vals.get("compiled", {}).get("G4", f["G4"]) == f["G4"]


def test_whole_rows_and_columns_agree_in_both_engines(tmp_path):
    # Second review L5: the formulas library reads SUM(1:3) as #REF!, so the audit fell back to it.
    vals = _values(tmp_path, {"G1": "=SUM(O!1:1048576)", "G2": "=SUM(O!B:C)", "G3": "=COUNT(O!2:2)"})
    expected = {"G1": sum(r * 10 + c for r in range(1, 4) for c in range(1, 6)),
                "G2": sum(r * 10 + c for r in range(1, 4) for c in (2, 3)), "G3": 5}
    assert vals["formulas"] == expected and vals["compiled"] == expected


def test_a_tall_sheet_does_not_widen_ranges_on_another_sheet(tmp_path):
    import resource

    wb = openpyxl.Workbook()
    m = wb.active
    m.title = "M"
    m["A1"] = 1
    wb.create_sheet("S")["A1"] = "=SUM(M!A1:XFD1048576)"
    wb.create_sheet("T")["A140"] = 1
    wb.create_sheet("W").cell(1, 10000, 1)
    path = tmp_path / "tw.xlsx"
    wb.save(path)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.perf_counter()
    from abattoir.engine import select_engine
    from abattoir.graph import build_graph

    book = load_workbook(path, "tw.xlsx")
    graph = build_graph(book)
    choice = select_engine(book, graph, verify=True)
    assert choice.engine.baseline["S!A1"] == 1
    assert time.perf_counter() - t0 < 5
    assert (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024 < 300
