"""Audit M-7 / S-7: uploads, corrected copies and cached Gemini answers expire."""

from __future__ import annotations

import dataclasses
import os
import time

import pytest

from abattoir.config import Settings
from abattoir.orchestrator import AuditManager
from abattoir.retention import sweep_audits, sweep_cache


@pytest.fixture()
def settings(tmp_path):
    return dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path)


def _age(path, hours):
    t = time.time() - hours * 3600
    os.utime(path, (t, t))


def test_old_audits_are_deleted_and_running_ones_kept(tmp_path):
    root = tmp_path / "audits"
    for name, age in (("old", 100), ("fresh", 1), ("running", 100)):
        d = root / name
        d.mkdir(parents=True)
        (d / "source.xlsx").write_bytes(b"x")
        (d / "status.json").write_text("{}")
        _age(d / "status.json", age)
        _age(d, age)
    removed = sweep_audits(root, 72 * 3600, keep={"running"})
    assert removed == ["old"]
    assert sorted(p.name for p in root.iterdir()) == ["fresh", "running"]


def test_cache_is_trimmed_by_age_and_size(tmp_path):
    for i in range(5):
        p = tmp_path / f"k{i}.json"
        p.write_bytes(b"x" * 1000)
        _age(p, 5 - i)  # k0 oldest
    _age(tmp_path / "k0.json", 100)  # expired
    (tmp_path / "k9.abc.tmp").write_bytes(b"partial")
    _age(tmp_path / "k9.abc.tmp", 2)
    sweep_cache(tmp_path, 72 * 3600, max_bytes=2500)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["k3.json", "k4.json"]


def test_manager_sweeps_expired_audits_but_keeps_new_ones(settings):
    manager = AuditManager(dataclasses.replace(settings, retention_hours=1), use_llm=False)
    job = manager.submit_demo("buggy")
    manager.wait(job.id, timeout=60)
    old_id, old_dir = manager.new_dir()
    (old_dir / "status.json").write_text("{}")
    _age(old_dir / "status.json", 5)
    _age(old_dir, 5)
    assert manager.sweep(force=True) == [old_id]
    assert job.dir.is_dir() and not old_dir.exists()


def test_fix_subset_files_are_capped(settings):
    manager = AuditManager(settings, use_llm=False)
    job = manager.submit_demo("buggy")
    manager.wait(job.id, timeout=60)
    fixable = [f.id for f in job.report.findings if f.fix and f.fix.edits]
    subsets = [[a] for a in fixable] + [[a, b] for a in fixable for b in fixable if a < b]
    from abattoir import orchestrator

    orig, orchestrator.MAX_SUBSET_FILES = orchestrator.MAX_SUBSET_FILES, 2
    try:
        for ids in subsets:
            manager.apply_fix(job.id, ids)
    finally:
        orchestrator.MAX_SUBSET_FILES = orig
    files = list(job.dir.glob("*_abattoir_*.xlsx"))
    assert len(files) <= 2 and (job.dir / job.report.corrected_file).is_file()


def test_concurrent_fixes_on_one_audit_do_not_trip_over_pruning(settings, monkeypatch):
    # Second review M5: one request pruning old subset files while another sorted them by mtime gave a 500.
    from concurrent.futures import ThreadPoolExecutor

    from abattoir import orchestrator

    manager = AuditManager(settings, use_llm=False)
    job = manager.submit_demo("buggy")
    manager.wait(job.id, timeout=60)
    fixable = [f.id for f in job.report.findings if f.fix and f.fix.edits]
    subsets = [[a] for a in fixable] + [[a, b] for a in fixable for b in fixable if a < b]
    monkeypatch.setattr(orchestrator, "MAX_SUBSET_FILES", 1)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda ids: manager.apply_fix(job.id, ids), subsets * 6))
    assert len(results) == len(subsets) * 6
    assert (job.dir / job.report.corrected_file).is_file()


def test_explain_after_the_state_is_dropped_uses_the_audits_engine(settings, tmp_path, monkeypatch):
    # Second review M4: the rebuilt context used the compiled engine even when the audit had used the
    # formulas library, so explain_cell could show values the report was not built on.
    import openpyxl

    from abattoir import orchestrator

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "M"
    for j, h in enumerate(["FY2023", "FY2024", "FY2025", "FY2026"], start=2):
        ws.cell(1, j, h)
        ws.cell(2, j, 100 + 10 * j)
        ws.cell(3, j, f"={openpyxl.utils.get_column_letter(j)}2*0.5")
    ws["A2"], ws["A3"] = "Revenue", "Cost"
    wb.create_sheet("O")["B1"] = "=ROWS(M!$B$1:$B$100)"  # not in the compiled subset: formulas is used
    path = tmp_path / "rows.xlsx"
    wb.save(path)
    manager = AuditManager(settings, use_llm=False)
    job = manager.submit_file(path, "rows.xlsx")
    manager.wait(job.id, timeout=120)
    assert job.report.engine["recalc"] == "formulas"
    job.outcome = None
    monkeypatch.setattr(orchestrator, "select_engine", lambda *a, **k: pytest.fail("compiled engine rebuilt"))
    assert manager.explain_cell(job.id, "O!B1").value == 100
