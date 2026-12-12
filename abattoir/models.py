"""Pydantic v2 data models (spec §6).

Cell addresses are always fully qualified ``Sheet!A1`` (sheet name as written in
the workbook, column letters upper-case, no ``$``). ``abattoir.refs`` converts
to and from other forms.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class CellRole(str, Enum):
    INPUT = "input"  # constant referenced by at least one formula
    ACTUAL = "actual"  # constant in a period column flagged Actual
    FORMULA = "formula"
    OUTPUT = "output"  # formula with no dependents
    LABEL = "label"
    HEADER = "header"
    EMPTY = "empty"
    CONSTANT = "constant"


class Cell(BaseModel):
    ref: str  # "P&L!H7"
    sheet: str
    row: int
    col: int
    value: float | str | bool | None = None  # baseline value
    formula: str | None = None  # "=G7*(1+Assumptions!$C$20)"
    r1c1: str | None = None  # normalized relative form for row-consistency checks
    role: CellRole = CellRole.EMPTY
    row_label: str | None = None
    col_header: str | None = None  # period header, e.g. "Q3 2026"
    period_kind: Literal["actual", "forecast"] | None = None


LineItemKind = Literal["driver", "revenue", "cost", "subtotal", "total", "metric", "ratio", "count", "other"]
Unit = Literal["currency", "percent", "count", "price", "other"]


class LineItem(BaseModel):
    id: str  # "Revenue!16"
    label: str
    sheet: str
    row: int
    kind: LineItemKind
    unit: Unit = "other"
    children: list[str] = Field(default_factory=list)  # line-item ids that should sum into this one
    declared_break: bool = False  # one-time / adjustment rows: exempt from pattern rules (§8.4)


class ModelMap(BaseModel):
    title: str
    currency: str = "USD"
    periods: list[str] = Field(default_factory=list)  # ordered headers
    period_columns: dict[str, list[int]] = Field(default_factory=dict)  # sheet -> column indices
    actual_periods: list[str] = Field(default_factory=list)
    forecast_periods: list[str] = Field(default_factory=list)
    line_items: list[LineItem] = Field(default_factory=list)
    scenario_selector: str | None = None  # "Assumptions!B3"
    scenario_values: list[str] = Field(default_factory=list)  # ["Base","Upside","Downside"]
    volume_inputs: list[str] = Field(default_factory=list)  # cell refs that represent volumes/counts
    price_inputs: list[str] = Field(default_factory=list)
    cost_inputs: list[str] = Field(default_factory=list)
    key_metrics: dict[str, list[str]] = Field(default_factory=dict)  # "Revenue" -> ["P&L!B5", ...]
    source: Literal["llm", "heuristic"] = "heuristic"

    def item(self, item_id: str) -> LineItem | None:
        return next((li for li in self.line_items if li.id == item_id), None)


class InvariantType(str, Enum):
    ADDITIVITY = "additivity"
    ROLLUP = "period_rollup"
    MONOTONIC = "monotonicity"
    HOMOGENEITY = "homogeneity"
    PROPAGATION = "sensitivity_propagation"
    SCENARIO_ISOLATION = "scenario_isolation"
    ROW_CONSISTENCY = "row_consistency"
    RANGE_COMPLETENESS = "range_completeness"
    SIGN_RANGE = "sign_range"
    BALANCE = "balance_identity"


INVARIANT_CODES: dict[InvariantType, str] = {
    InvariantType.ADDITIVITY: "I1",
    InvariantType.ROLLUP: "I2",
    InvariantType.MONOTONIC: "I3",
    InvariantType.HOMOGENEITY: "I4",
    InvariantType.PROPAGATION: "I5",
    InvariantType.SCENARIO_ISOLATION: "I6",
    InvariantType.ROW_CONSISTENCY: "I7",
    InvariantType.RANGE_COMPLETENESS: "I8",
    InvariantType.SIGN_RANGE: "I9",
    InvariantType.BALANCE: "I10",
}


class Invariant(BaseModel):
    id: str  # "INV-012"
    type: InvariantType
    statement: str  # plain English, shown in the UI
    targets: list[str]  # cells or line-item ids the rule is about
    params: dict[str, Any] = Field(default_factory=dict)  # e.g. {"direction": "+", "k": [0.5, 2, 3]}
    tolerance: float = 1e-6  # relative
    source: Literal["template", "llm"] = "template"
    rationale: str = ""  # why the agent believes the rule must hold

    @property
    def code(self) -> str:
        return INVARIANT_CODES[self.type]


class Violation(BaseModel):
    """One target cell where reality departed from the rule."""

    ref: str
    observed: float | str | None = None
    expected: float | str | None = None
    detail: str = ""


class Experiment(BaseModel):
    invariant_id: str
    seed: int
    perturbation: dict[str, float | str]  # cell -> new value
    observed: dict[str, float]  # violating targets only (kept small)
    expected: dict[str, float]
    passed: bool
    violations: list[Violation] = Field(default_factory=list)


class RuleResult(BaseModel):
    """Outcome of one invariant across its static check and all its experiments."""

    invariant_id: str
    static_checked: bool = False
    static_violations: list[Violation] = Field(default_factory=list)
    experiments_run: int = 0
    experiments_failed: int = 0
    failed_experiments: list[Experiment] = Field(default_factory=list)  # capped sample
    error: str | None = None

    @property
    def failed(self) -> bool:
        return bool(self.static_violations) or self.experiments_failed > 0


class TraceStep(BaseModel):
    ref: str
    label: str | None = None
    formula: str | None = None
    base_value: float | None = None
    perturbed_value: float | None = None
    expected_delta: float | None = None
    observed_delta: float | None = None
    status: Literal["ok", "diverged", "context"] = "context"


class Impact(BaseModel):
    metric: str
    period: str
    scenario: str
    current: float
    corrected: float
    delta: float
    delta_pct: float | None = None


class Fix(BaseModel):
    ref: str  # the culprit
    before: str | float | None = None  # culprit content as found
    after: str | float  # culprit content after the fix
    kind: Literal["extend_range", "restore_formula", "remove_scenario_link", "other"]
    cells: list[str] = Field(default_factory=list)  # every cell the fix writes, culprit first
    edits: dict[str, str | float] = Field(default_factory=dict)  # cell -> new formula ("=...") or constant


class Finding(BaseModel):
    id: str
    severity: Literal["high", "medium", "low", "info"]
    title: str
    invariant_ids: list[str]
    culprit: str
    cells: list[str] = Field(default_factory=list)  # all cells in the group, culprit first
    kind: str = "other"  # short_range | invisible_hardcode | scenario_leak | ...
    evidence: dict[str, Any] = Field(default_factory=dict)  # raw numbers the narration may cite
    trace: list[TraceStep] = Field(default_factory=list)
    impacts: list[Impact] = Field(default_factory=list)
    fix: Fix | None = None
    explanation: str = ""  # validated narration
    worst_scenario: str | None = None
    latent: bool = False


class AuditReport(BaseModel):
    audit_id: str
    file_name: str
    file_sha256: str
    seed: int
    model_map: ModelMap
    invariants: list[Invariant]
    rule_results: list[RuleResult] = Field(default_factory=list)
    experiments_run: int
    experiments_failed: int
    duration_s: float
    findings: list[Finding]
    warnings: list[str] = Field(default_factory=list)
    engine: dict[str, str] = Field(default_factory=dict)  # library versions + model id
    saved_scenario: str | None = None  # the scenario the file was saved in ("current" for severity)
    llm_calls: list[dict[str, Any]] = Field(default_factory=list)  # stage, model, cached, seconds, error
    timings: dict[str, float] = Field(default_factory=dict)  # seconds per stage
    corrected_file: str | None = None  # file name of the corrected workbook
    created_at: str = ""  # ISO timestamp (excluded from determinism checks)

    def deterministic_dump(self) -> str:
        """Report JSON without the fields that legitimately differ between identical runs (§9.4)."""
        data = self.model_dump(mode="json", exclude={"audit_id", "created_at", "duration_s", "timings"})
        for call in data.get("llm_calls", []):
            call.pop("seconds", None)
        import json

        return json.dumps(data, sort_keys=True, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Service payloads shared by the REST API and the MCP tools (§10, §11)
# ---------------------------------------------------------------------------


class CellNeighbour(BaseModel):
    ref: str
    col_header: str | None = None
    formula: str | None = None
    value: float | str | bool | None = None


class LinkedCell(BaseModel):
    ref: str
    label: str | None = None
    value: float | str | bool | None = None
    formula: str | None = None


class CellExplanation(BaseModel):
    """Everything the agent knows about one cell (MCP explain_cell and GET /api/audits/{id}/cells/{ref})."""

    audit_id: str
    ref: str
    label: str | None = None
    period: str | None = None
    period_kind: Literal["actual", "forecast"] | None = None
    role: str = "empty"
    formula: str | None = None
    value: float | str | bool | None = None  # baseline value computed by the engine
    precedents: list[LinkedCell] = Field(default_factory=list)
    dependents: list[LinkedCell] = Field(default_factory=list)
    row_neighbours: list[CellNeighbour] = Field(default_factory=list)  # same row, nearby period columns
    rules: list[Invariant] = Field(default_factory=list)  # invariants whose targets touch the cell or its row
    findings: list[str] = Field(default_factory=list)  # ids of findings whose culprit group or trace includes it


class FindingSummary(BaseModel):
    id: str
    severity: str
    title: str
    culprit: str
    kind: str
    impact: str | None = None  # engine-computed headline, formatted
    explanation: str = ""
    fixable: bool = False


class AuditSummary(BaseModel):
    """Compact result for agents (MCP audit_workbook)."""

    audit_id: str
    file_name: str
    status: Literal["done", "failed", "running"]
    rules: int = 0
    experiments_run: int = 0
    experiments_failed: int = 0
    duration_s: float = 0.0
    findings: list[FindingSummary] = Field(default_factory=list)
    report_uri: str | None = None  # abattoir://audits/{id}/report
    download_url: str | None = None
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


class FixResult(BaseModel):
    audit_id: str
    applied: list[str]  # finding ids whose fixes were written
    skipped: dict[str, str] = Field(default_factory=dict)  # finding id -> reason
    file_name: str
    download_url: str
    impacts: list[Impact] = Field(default_factory=list)  # engine-computed impacts of the applied fixes
    impacts_basis: Literal["combined", "per_finding", "none"] = "none"  # recalculated together, or per finding
