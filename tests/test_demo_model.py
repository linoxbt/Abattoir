"""Phase 1: the demo model generator (spec §9)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import openpyxl
import pytest

import make_demo_model as gen

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def generated(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("demo")
    res = subprocess.run([sys.executable, str(ROOT / "scripts" / "make_demo_model.py"), "--out", str(out)],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return out


def test_generator_self_verification_passes(generated: Path):
    assert (generated / gen.BUGGY_NAME).is_file()
    assert (generated / gen.CLEAN_NAME).is_file()


def test_committed_demo_files_are_current(generated: Path):
    """demo/ is committed for judges; it must be exactly what the generator produces."""
    for name in (gen.BUGGY_NAME, gen.CLEAN_NAME, gen.EXPECTED_NAME):
        assert _sha(DEMO / name) == _sha(generated / name), f"demo/{name} is stale: re-run make_demo_model.py"


def test_expected_refs_exist_and_match_layout(generated: Path):
    exp = json.loads((generated / gen.EXPECTED_NAME).read_text())
    wb = openpyxl.load_workbook(generated / gen.BUGGY_NAME)
    assert [b["id"] for b in exp["bugs"]] == ["B1", "B2", "B3"]
    for bug in exp["bugs"]:
        for ref in bug["cells"]:
            sheet, cell = ref.split("!")
            assert wb[sheet][cell].value is not None, ref
    b1, b2, b3 = exp["bugs"]
    assert b1["culprit"] == "Revenue!F16" and len(b1["cells"]) == 8
    assert all(wb["Revenue"][c.split("!")[1]].value.endswith("13)") for c in b1["cells"])
    assert not isinstance(wb["P&L"]["H6"].value, str)  # B2: a typed number
    assert b3["cells"] == ["P&L!B11", "P&L!C11", "P&L!D11", "P&L!E11"]
    assert all("ScenarioMult" in wb["P&L"][c.split("!")[1]].value for c in b3["cells"])
    sheet, cell = exp["decoy"]["ref"].split("!")
    assert wb[sheet][cell].value == 250_000


def test_clean_variant_has_no_planted_bugs(generated: Path):
    wb = openpyxl.load_workbook(generated / gen.CLEAN_NAME)
    assert all(wb["Revenue"][f"{c}16"].value.endswith("15)") for c in gen.COLS)
    assert isinstance(wb["P&L"]["H6"].value, str) and wb["P&L"]["H6"].value.startswith("=")
    assert all(wb["P&L"][f"{c}11"].value == 180_000 for c in gen.ACTUAL_COLS)
    assert wb["P&L"]["G14"].value == 250_000  # decoy kept


def test_layout_contract(generated: Path):
    """Spec §9.1 layout: what the ingest/layout stages will rely on."""
    wb = openpyxl.load_workbook(generated / gen.BUGGY_NAME)
    assert wb.sheetnames == ["Assumptions", "Revenue", "P&L", "Summary"]
    assert wb["Assumptions"]["B3"].value == "Base"
    assert set(wb.defined_names) >= {"Scenario", "ScenarioMult"}
    rev = wb["Revenue"]
    assert [rev[f"{c}2"].value for c in gen.COLS] == gen.QUARTERS
    assert [rev[f"{c}3"].value for c in gen.COLS] == ["A"] * 4 + ["F"] * 8
    assert rev["A16"].value == "Total Revenue"
    assert wb.calculation.fullCalcOnLoad


@pytest.mark.skipif(not (shutil.which("soffice") or shutil.which("libreoffice")), reason="LibreOffice not installed")
@pytest.mark.parametrize("name", [gen.BUGGY_NAME, gen.CLEAN_NAME])
def test_libreoffice_recalc_matches_reference_engine(generated: Path, name: str):
    """The model opens in a real spreadsheet app and recalculates to the same numbers as formulas."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    out = Path(tempfile.mkdtemp())
    subprocess.run([soffice, "--headless", "--calc", "--convert-to", "xlsx:Calc MS Excel 2007 XML",
                    "--outdir", str(out), str(generated / name)], check=True, capture_output=True, timeout=180)
    lo = openpyxl.load_workbook(out / name, data_only=True)
    src = openpyxl.load_workbook(generated / name)
    refs = [f"{ws.title}!{c.coordinate}" for ws in src for row in ws.iter_rows() for c in row
            if isinstance(c.value, str) and c.value.startswith("=")]
    assert len(refs) > 200  # 251 in the buggy model, 248 in the clean one
    ours = gen.Recalc(generated / name).values(refs)
    bad = []
    for ref in refs:
        sheet, cell = ref.split("!")
        theirs = lo[sheet][cell].value
        if theirs is None or abs(ours[ref] - float(theirs)) > 1e-6 * max(1.0, abs(ours[ref])):
            bad.append((ref, ours[ref], theirs))
    assert not bad, bad[:5]
