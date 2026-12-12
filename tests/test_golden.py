"""Golden test (spec §9.4): the demo model yields exactly the planted findings, priced correctly."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook as xl_load

from abattoir.fixer import HEADERS
from abattoir.audit import run_audit
from abattoir.config import get_settings
from abattoir.engine import FormulasEngine, values_match
from abattoir.ingest import load_workbook
from abattoir.patch import write_edits

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo" / "helio_model.xlsx"
CLEAN = ROOT / "demo" / "helio_model_clean.xlsx"
EXPECTED = json.loads((ROOT / "demo" / "demo_expected.json").read_text())
BUGS = {b["id"]: b for b in EXPECTED["bugs"]}


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    return run_audit(DEMO, settings=get_settings(), use_llm=False, out_dir=tmp_path_factory.mktemp("golden"))


def _by_kind(outcome, kind):
    found = [f for f in outcome.report.findings if f.kind == kind]
    assert len(found) == 1, [(f.kind, f.culprit) for f in outcome.report.findings]
    return found[0]


def test_exactly_three_high_or_medium_findings(outcome):
    serious = [(f.kind, f.severity) for f in outcome.report.findings if f.severity in ("high", "medium")]
    assert sorted(serious) == sorted([("short_range", "high"), ("invisible_hardcode", "medium"),
                                      ("scenario_leak", "high")])


def test_b1_short_range(outcome):
    f, b = _by_kind(outcome, "short_range"), BUGS["B1"]
    assert f.culprit == b["culprit"] and f.cells == b["cells"]
    assert f.evidence["missing_children"] == b["missing_children"]
    assert f.evidence["missing_labels"] == b["missing_labels"]
    assert {"range_completeness", "additivity"} <= set(f.evidence["rules"])
    assert f.fix.edits["Revenue!F16"] == "=SUM(F11:F15)" and len(f.fix.edits) == 8
    h = f.evidence["headline"]
    assert h["scenario"] == "Base" and h["metric"] == "Revenue" and h["delta"] < 0  # understated as saved


def test_b2_invisible_hardcode_is_latent_and_worst_under_upside(outcome):
    f, b = _by_kind(outcome, "invisible_hardcode"), BUGS["B2"]
    assert f.culprit == b["culprit"] and f.severity == "medium" and f.latent
    assert f.worst_scenario == b["worst_scenario"] == "Upside"
    assert f.evidence["typed_value"] == pytest.approx(b["typed_value"])
    assert not [i for i in f.impacts if i.scenario == "Base"]  # harmless as saved
    assert {"sensitivity_propagation", "homogeneity"} <= set(f.evidence["rules"])
    assert f.fix.edits == {"P&L!H6": "=H5*Assumptions!$B$18"}


def test_b3_scenario_leak_grouped_and_reported_under_downside(outcome):
    f, b = _by_kind(outcome, "scenario_leak"), BUGS["B3"]
    assert f.culprit == b["culprit"] and f.cells == b["cells"]  # four cells, one finding
    assert f.severity == "high" and f.evidence["actual_cells_changed"] > 0
    h = f.evidence["headline"]
    assert h["scenario"] == b["reported_scenario"] == "Downside"
    assert h["metric"] == "EBITDA" and h["period"] == "FY2025" and h["delta"] > 0  # flatters 2025 EBITDA
    assert all(v == 180000.0 for v in f.fix.edits.values())


def test_decoy_is_at_most_info(outcome):
    decoy = EXPECTED["decoy"]
    on_decoy = [f for f in outcome.report.findings if decoy["ref"] in f.cells]
    assert all(f.severity == "info" for f in on_decoy)


@pytest.mark.parametrize("kind", ["short_range", "invisible_hardcode", "scenario_leak"])
def test_impacts_match_an_independent_recomputation(outcome, kind, tmp_path):
    """Apply the fix with openpyxl, recalculate with `formulas`, diff — independent of the compiled engine."""
    f = _by_kind(outcome, kind)
    fixed = load_workbook(write_edits(DEMO, f.fix.edits, tmp_path / "fixed.xlsx"))
    oracle_fixed, oracle_now = FormulasEngine(fixed), FormulasEngine(load_workbook(DEMO))
    mm, layout = outcome.report.model_map, outcome.state.layout
    checked = 0
    for scenario in {i.scenario for i in f.impacts}:
        pert = {mm.scenario_selector: scenario}
        fixed_vals, now_vals = oracle_fixed.run(pert), oracle_now.run(pert)
        for i in (i for i in f.impacts if i.scenario == scenario and not i.period.startswith("FY")):
            cell = next(c for c in mm.key_metrics[i.metric] if layout.period(c) == i.period)
            assert values_match(i.corrected, fixed_vals[cell], rel=1e-9), (i, fixed_vals[cell])
            assert values_match(i.current, now_vals[cell], rel=1e-9), (i, now_vals[cell])
            assert i.delta != 0
            checked += 1
    assert checked > 0


def test_corrected_workbook(outcome):
    path = outcome.corrected_path
    assert path.name == "helio_model_abattoir.xlsx"
    wb = xl_load(path)
    assert "Abattoir Audit" in wb.sheetnames
    assert wb["Revenue"]["F16"].value == "=SUM(F11:F15)"
    assert wb["P&L"]["H6"].value == "=H5*Assumptions!$B$18"
    assert wb["P&L"]["B11"].value == 180000
    assert wb.calculation.fullCalcOnLoad
    audit_rows = list(wb["Abattoir Audit"].iter_rows(min_row=2, values_only=True))
    assert len(audit_rows) == len(outcome.report.findings)
    # Formula text on the audit sheet is stored as text, never as a live formula (it would be evaluated
    # on the audit sheet: =SUM(F11:F13) showed as 0 in LibreOffice).
    audit = wb["Abattoir Audit"]
    assert not [c.coordinate for row in audit.iter_rows() for c in row if c.data_type == "f"]
    before = {r[0]: r[HEADERS.index("Before")] for r in audit_rows}
    after = {r[0]: r[HEADERS.index("After")] for r in audit_rows}
    f1 = next(f for f in outcome.report.findings if f.culprit == "Revenue!F16")
    assert before[f1.id] == "=SUM(F11:F13)" and after[f1.id] == "=SUM(F11:F15)"
    assert all(c.quotePrefix for row in audit.iter_rows(min_row=2) for c in row
               if isinstance(c.value, str) and c.value.startswith("="))
    # The uploaded file is untouched.
    assert hashlib.sha256(DEMO.read_bytes()).hexdigest() == outcome.report.file_sha256


def test_corrected_workbook_audits_clean(outcome, tmp_path):
    again = run_audit(outcome.corrected_path, settings=get_settings(), use_llm=False, out_dir=tmp_path)
    assert not [f for f in again.report.findings if f.severity in ("high", "medium")]


def test_clean_variant_has_no_high_or_medium(tmp_path):
    out = run_audit(CLEAN, settings=get_settings(), use_llm=False, out_dir=tmp_path)
    assert not [(f.kind, f.culprit) for f in out.report.findings if f.severity in ("high", "medium")]


def test_two_runs_give_byte_identical_reports(outcome, tmp_path):
    again = run_audit(DEMO, settings=get_settings(), use_llm=False, out_dir=tmp_path)
    assert again.report.deterministic_dump() == outcome.report.deterministic_dump()


def test_every_explanation_number_comes_from_the_evidence(outcome):
    from abattoir.narrate import unsupported_numbers

    for f in outcome.report.findings:
        assert f.explanation
        assert unsupported_numbers(f.explanation, f.evidence) == [], (f.id, f.explanation)
