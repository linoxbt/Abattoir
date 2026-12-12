"""Performance budget (spec §14): the demo audit must leave most of the 90 s budget to Gemini."""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from abattoir.audit import run_audit
from abattoir.config import Settings

DEMO = Path(__file__).resolve().parent.parent / "demo" / "helio_model.xlsx"


def test_demo_audit_without_llm_is_fast(tmp_path):
    settings = dataclasses.replace(Settings(), gemini_api_key=None, data_dir=tmp_path)
    t0 = time.perf_counter()
    out = run_audit(DEMO, settings=settings, use_llm=False, out_dir=tmp_path / "a")
    elapsed = time.perf_counter() - t0
    stats = out.state.stats
    assert out.report.experiments_run >= 1000
    # Generous bounds for slow CI machines; measured ~2 s and ~10-50k recalcs/s locally.
    assert elapsed < 20, f"deterministic stages took {elapsed:.1f}s"
    assert out.state.timings["experiment"] < 10
    assert stats.experiments_run / max(out.state.timings["experiment"], 1e-6) > 500
