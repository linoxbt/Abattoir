"""Stage 6 on the mini fixture: one finding per planted bug, on the right cell, with the right fix."""

from __future__ import annotations

from pathlib import Path

import pytest

from abattoir.config import get_settings
from abattoir.localize import localize
from abattoir.pipeline import run_stages_1_to_5
from fixtures import build_mini

# bug -> (finding kind, culprit, number of cells grouped, culprit's fixed content or None)
CASES = {
    "short_sum": ("short_range", "Model!F8", 8, "=SUM(F6:F7)"),
    "hardcode": ("invisible_hardcode", "Model!H9", 1, "=H8*Inputs!$B$5"),
    "scenario_leak": ("scenario_leak", "Model!B10", 4, 100.0),
    "drift": ("pattern_break", "Model!H5", 1, "=G5*(1+Inputs!$B$6*Inputs!$B$2)"),
    "negative_revenue": ("sign_violation", "Model!B7", 4, None),
    "rollup": ("rollup_range", "Summary!C5", 1, "=SUM(Model!F8:I8)"),
    "monotonic": ("wrong_direction", "Model!B11", 12, None),
    "balance": ("pattern_break", "BS!J8", 1, "=J6-J7"),  # the balance identity at J6 is merged in as a symptom
}


@pytest.fixture(scope="module")
def mini_dir(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("loc")


def _findings(path: Path):
    return [c for c in localize(run_stages_1_to_5(path, settings=get_settings())) if not c.declared]


def test_clean_model_has_no_findings(mini_dir):
    assert _findings(build_mini(mini_dir / "clean.xlsx")) == []


@pytest.mark.parametrize("bug", sorted(CASES))
def test_each_bug_is_one_finding_on_its_culprit(mini_dir, bug):
    kind, culprit, n_cells, fixed = CASES[bug]
    found = _findings(build_mini(mini_dir / f"{bug}.xlsx", bug))
    assert [(c.kind, c.culprit) for c in found] == [(kind, culprit)]
    c = found[0]
    assert len(c.cells) == n_cells
    if fixed is None:
        assert c.fix is None
    else:
        assert c.fix is not None and c.fix.edits[culprit] == fixed


def test_balance_symptom_is_attached_to_the_culprit(mini_dir):
    c = _findings(build_mini(mini_dir / "balance2.xlsx", "balance"))[0]
    assert {"row_consistency", "balance_identity"} <= {h.inv.type.value for h in c.hits}


def test_trace_shows_where_behaviour_diverges(mini_dir):
    c = _findings(build_mini(mini_dir / "hardcode2.xlsx", "hardcode"))[0]
    steps = {s.ref: s for s in c.trace}
    culprit = steps["Model!H9"]
    assert culprit.status == "diverged"
    assert culprit.observed_delta == 0.0 and culprit.expected_delta not in (None, 0.0)  # it should have moved
    assert c.trace[0].status == "ok"  # the path starts at the perturbed input


def test_demo_consequences_are_attributed_to_the_right_bug():
    root = Path(__file__).resolve().parent.parent
    found = {c.kind: c for c in localize(run_stages_1_to_5(root / "demo" / "helio_model.xlsx", settings=get_settings()))}
    rules = {k: {h.inv.type.value for h in c.hits} for k, c in found.items()}
    assert rules["short_range"] == {"additivity", "range_completeness"}
    assert rules["invisible_hardcode"] == {"sensitivity_propagation", "homogeneity"}
    assert rules["scenario_leak"] == {"scenario_isolation"}
