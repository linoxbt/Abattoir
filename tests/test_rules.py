"""Each invariant type passes on a correct model and fails, on the planted cell, on a seeded bug."""

from __future__ import annotations

from pathlib import Path

import pytest

from abattoir.config import get_settings
from abattoir.pipeline import AuditState, run_stages_1_to_5
from fixtures import BUGS, EXPECTED, build_mini


def _audit(path: Path) -> AuditState:
    return run_stages_1_to_5(path, file_name=path.name, settings=get_settings())


def _failing_cells(state: AuditState) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for inv, res in state.failed_rules():
        cells = {v.ref for v in res.static_violations}
        cells |= {v.ref for e in res.failed_experiments for v in e.violations}
        out.setdefault(inv.type.value, set()).update(cells)
    return out


@pytest.fixture(scope="module")
def mini_dir(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("mini")


def test_correct_model_passes_every_rule(mini_dir: Path):
    state = _audit(build_mini(mini_dir / "clean.xlsx"))
    errors = [(i.id, r.error) for i, r in ((i, state.results[i.id]) for i in state.invariants) if r.error]
    assert not errors, errors
    assert state.stats.experiments_run > 200
    assert _failing_cells(state) == {}
    # Every invariant family the mini model supports was generated, so the passes above mean something.
    types = {i.type.value for i in state.invariants}
    assert {"additivity", "range_completeness", "row_consistency", "sensitivity_propagation", "monotonicity",
            "homogeneity", "scenario_isolation", "sign_range", "period_rollup", "balance_identity"} <= types


@pytest.mark.parametrize("bug", BUGS)
def test_seeded_bug_is_caught_on_its_cell(mini_dir: Path, bug: str):
    invariant, culprit = EXPECTED[bug]
    state = _audit(build_mini(mini_dir / f"{bug}.xlsx", bug))
    failing = _failing_cells(state)
    assert invariant in failing, f"{bug}: {invariant} did not fail; failing: {sorted(failing)}"
    assert culprit in failing[invariant], f"{bug}: {culprit} not among {sorted(failing[invariant])[:10]}"


def test_row_consistency_reports_the_odd_cell_not_its_neighbours(mini_dir: Path):
    failing = _failing_cells(_audit(build_mini(mini_dir / "drift2.xlsx", "drift")))
    assert failing.get("row_consistency") == {"Model!H5"}


def test_runs_are_deterministic(mini_dir: Path):
    path = build_mini(mini_dir / "det.xlsx", "hardcode")
    a, b = _audit(path), _audit(path)
    assert [i.model_dump() for i in a.invariants] == [i.model_dump() for i in b.invariants]
    assert a.stats.experiments_run == b.stats.experiments_run
    assert {k: (r.experiments_run, r.experiments_failed) for k, r in a.results.items()} == \
           {k: (r.experiments_run, r.experiments_failed) for k, r in b.results.items()}


def test_demo_model_failures_are_exactly_the_planted_bugs_and_their_consequences():
    root = Path(__file__).resolve().parent.parent
    state = _audit(root / "demo" / "helio_model.xlsx")
    failing = _failing_cells(state)
    b1 = {f"Revenue!{c}16" for c in "FGHIJKLM"}
    b2 = {"P&L!H6"}
    b3 = {f"P&L!{c}11" for c in "BCDE"}
    assert failing["additivity"] == b1 and failing["range_completeness"] == b1
    assert b2 <= failing["homogeneity"] and b2 <= failing["sensitivity_propagation"]
    assert b3 <= failing["scenario_isolation"]
    # Nothing else: every failing cell is a planted culprit or downstream of one (grouped in Phase 3).
    culprits = b1 | b2 | b3
    allowed = culprits.union(*(state.graph.descendants(c) for c in culprits))
    stray = set().union(*failing.values()) - allowed
    assert not stray, sorted(stray)


def test_clean_demo_model_has_no_failures():
    root = Path(__file__).resolve().parent.parent
    assert _failing_cells(_audit(root / "demo" / "helio_model_clean.xlsx")) == {}
