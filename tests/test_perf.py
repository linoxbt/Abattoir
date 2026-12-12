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


def test_one_deadline_covers_the_whole_audit(monkeypatch):
    """Audit M-6: past the overall deadline, later stages degrade (and say so) instead of running over."""
    import dataclasses

    from abattoir.audit import run_audit
    from abattoir.config import get_settings
    from abattoir.orchestrator import demo_path

    settings = dataclasses.replace(get_settings(), gemini_api_key=None, audit_budget_s=0.001)
    out = run_audit(demo_path("buggy"), settings=settings, use_llm=False)
    assert out.report.findings, "an out-of-time audit still reports what it found"
    assert any("time budget reached" in w for w in out.report.warnings)


def test_narration_stops_asking_gemini_after_the_deadline():
    import dataclasses
    import time

    from abattoir.audit import run_audit
    from abattoir.config import get_settings
    from abattoir.narrate import narrate_all
    from abattoir.orchestrator import demo_path

    class Exploding:
        def __getattr__(self, name):
            raise AssertionError("Gemini must not be called after the deadline")

    out = run_audit(demo_path("buggy"), settings=dataclasses.replace(get_settings(), gemini_api_key=None),
                    use_llm=False)
    evidences = [f.evidence for f in out.report.findings]
    texts = narrate_all(Exploding(), evidences, "sha", deadline=time.perf_counter() - 1)
    assert len(texts) == len(evidences) and all(source == "template" for _, source in texts)


def test_experiment_budget_leaves_room_for_later_stages():
    import dataclasses
    import time

    from abattoir.config import get_settings
    from abattoir.pipeline import POST_EXPERIMENT_RESERVE_S, _experiment_budget

    s = dataclasses.replace(get_settings(), time_budget_s=60.0)
    assert _experiment_budget(s, None) == 60.0
    assert _experiment_budget(s, time.perf_counter() + 30) <= 30 - POST_EXPERIMENT_RESERVE_S + 0.1
    assert _experiment_budget(s, time.perf_counter() - 100) == 5.0  # never zero: some testing always happens
