"""Differential tests: the compiled engine must agree with the `formulas` library (D-004)."""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import Workbook
from openpyxl.workbook.defined_name import DefinedName

from abattoir.engine import DIV0, CompiledEngine, FormulasEngine, XLError, select_engine, values_match
from abattoir.graph import build_graph
from abattoir.ingest import load_workbook

CASES = {
    # arithmetic and precedence
    "=-2^2": 4.0, "=2^3^2": 64.0, "=1+2*3": 7.0, "=(1+2)*3": 9.0, "=50%": 0.5, "=-B2%": -0.05,
    "=10/4": 2.5, "=B2*B3": 50.0, "=B2-B9": 5.0,  # B9 blank -> 0
    # text, comparison, logic
    '="a"&"b"&1': "ab1", '=B4&"x"': "Basex", '=IF(B4="base",1,2)': 1.0, '=IF(B4="Upside",1,2)': 2.0,
    "=B2>B3": False, '=B9=""': True, "=B9=0": True, '="b">"A"': True, "=1<\"a\"": True,
    "=AND(B2>1,B3>1)": True, "=OR(B2<1,B3<1)": False, "=NOT(B2=5)": False,
    "=IF(B2>4,\"big\")": "big", "=IF(B2>40,\"big\")": False, "=IF(B2>4,,1)": 0.0,
    # aggregates
    "=SUM(B2:B5)": 15.0, "=SUM(B2:B3,1,TRUE)": 17.0, "=AVERAGE(B2:B3)": 7.5, "=MIN(B2:B5)": 5.0,
    "=MAX(B2:B5,20)": 20.0, "=COUNT(B2:B5)": 2.0, "=COUNTA(B2:B5)": 3.0, "=PRODUCT(B2:B3)": 50.0,
    "=SUMPRODUCT(B2:B3,C2:C3)": 5 * 2 + 10 * 3.0,
    # rounding and math
    "=ROUND(2.5,0)": 3.0, "=ROUND(-2.5,0)": -3.0, "=ROUND(1.005,2)": 1.01, "=ROUNDUP(1.21,1)": 1.3,
    "=ROUNDDOWN(-1.29,1)": -1.2, "=ABS(-3)": 3.0, "=INT(-1.5)": -2.0, "=MOD(-7,3)": 2.0, "=POWER(2,10)": 1024.0,
    # errors
    "=1/0": DIV0, "=IFERROR(1/0,7)": 7.0, '=IFERROR("x"*1,8)': 8.0, "=ISERROR(1/0)": True,
    # defined names
    "=Rate*100": 25.0, "=SUM(Block)": 15.0,
}


@pytest.fixture(scope="module")
def workbook(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("eng") / "cases.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "S"
    ws["B2"], ws["B3"], ws["B4"] = 5, 10, "Base"  # B5 blank, B9 blank
    ws["C2"], ws["C3"] = 2, 3
    ws["D1"] = 0.25
    wb.defined_names["Rate"] = DefinedName("Rate", attr_text="S!$D$1")
    wb.defined_names["Block"] = DefinedName("Block", attr_text="S!$B$2:$B$5")
    for i, f in enumerate(CASES, start=1):
        ws[f"F{i}"] = f
    wb.save(path)
    return path


def _compiled_and_oracle(path: Path):
    book = load_workbook(path)
    graph = build_graph(book)
    return CompiledEngine(book, graph), FormulasEngine(book)


def test_compiled_matches_expected_excel_semantics(workbook: Path):
    compiled, _ = _compiled_and_oracle(workbook)
    bad = []
    for i, (formula, want) in enumerate(CASES.items(), start=1):
        got = compiled.baseline[f"S!F{i}"]
        ok = (got is want) if isinstance(want, XLError) else (type(got) is type(want) and values_match(got, want))
        if not ok:
            bad.append((formula, got, want))
    assert not bad, bad


def test_compiled_agrees_with_formulas_oracle(workbook: Path):
    compiled, oracle = _compiled_and_oracle(workbook)
    known_oracle_gaps = {"=ROUND(1.005,2)"}  # binary-float edge: Excel shows 1.01
    bad = [(f, compiled.baseline[f"S!F{i}"], oracle.baseline.get(f"S!F{i}"))
           for i, f in enumerate(CASES, start=1)
           if f not in known_oracle_gaps and not values_match(compiled.baseline[f"S!F{i}"], oracle.baseline.get(f"S!F{i}"))]
    assert not bad, bad


@pytest.mark.parametrize("name", ["helio_model.xlsx", "helio_model_clean.xlsx"])
def test_demo_model_selects_compiled_engine_with_full_oracle_check(name: str):
    root = Path(__file__).resolve().parent.parent
    book = load_workbook(root / "demo" / name)
    sel = select_engine(book, build_graph(book))
    assert sel.engine.name == "abattoir-compiled"
    assert sel.oracle_checked == len(book.formulas)
    assert not [w for w in sel.warnings if "disagreed" in w]


def test_incremental_run_equals_full_recalc_and_counts():
    root = Path(__file__).resolve().parent.parent
    book = load_workbook(root / "demo" / "helio_model.xlsx")
    graph = build_graph(book)
    eng = CompiledEngine(book, graph)
    oracle = FormulasEngine(book)
    pert = {"Assumptions!B3": "Upside", "Assumptions!B12": 59.0}
    fast = eng.run(pert)
    slow = oracle.run(pert)
    assert eng.recalcs == 1
    mismatched = [r for r in graph.order if not values_match(fast[r], slow[r])]
    assert not mismatched, mismatched[:5]
    # Restricted outputs: the requested cells are still exact.
    restricted = eng.run(pert, outputs=["Summary!D7"])
    assert values_match(restricted["Summary!D7"], slow["Summary!D7"])
    assert eng.recalcs == 2


def test_formulas_engine_rejects_unknown_keys():
    """D-005: a misspelled input must raise, never be silently ignored."""
    root = Path(__file__).resolve().parent.parent
    oracle = FormulasEngine(load_workbook(root / "demo" / "helio_model.xlsx"))
    with pytest.raises(KeyError):
        oracle.run({"NoSuchSheet!B3": "Upside"})
