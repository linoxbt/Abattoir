"""Stage 4 with Gemini — extra domain rules from the invariant library (spec §8.3).

Gemini may propose monotonicity and sign/range rules only, over rows that exist. Each proposal is
type-checked, de-duplicated against the template rules, and dry-run once on the baseline (static check
plus one experiment); a rule that cannot be evaluated is dropped and logged. Gemini states the rule; the
engine decides whether the model obeys it.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from abattoir.llm import LLM
from abattoir.llm_mapper import _input_cells
from abattoir.models import Invariant, InvariantType
from abattoir.rules.library import CHECKERS, RuleContext
from abattoir.narrate import safe_label
from abattoir.rules.templates import MAX_RULES, STATIC_TYPES, _period_invariant_inputs

MAX_LLM_RULES = 10


class ProposedRule(BaseModel):
    type: Literal["monotonicity", "sign_range"]
    target_row: str = Field(description='Line item id, e.g. "Revenue!10"')
    statement: str
    rationale: str
    driver_rows: list[str] = Field(default_factory=list, description="Monotonicity: input cells or row ids")
    direction: Literal["up", "down"] | None = None
    limit: Literal["nonneg", "unit_interval", "le1"] | None = None


class ProposedRules(BaseModel):
    rules: list[ProposedRule] = Field(default_factory=list)


def _payload(ctx: RuleContext, templates: list[Invariant]) -> dict:
    mm = ctx.mm
    return {
        "line_items": [{"id": li.id, "label": li.label, "kind": li.kind, "unit": li.unit} for li in mm.line_items],
        "inputs": {"volume": mm.volume_inputs, "price": mm.price_inputs, "cost": mm.cost_inputs},
        "input_labels": {c: ctx.layout.describe(c) for c in mm.volume_inputs + mm.price_inputs + mm.cost_inputs},
        "template_rules": [{"type": t.type.value, "statement": t.statement} for t in templates],
    }


def _signature(inv: Invariant) -> tuple:
    p = inv.params
    return (inv.type, tuple(sorted(inv.targets)), p.get("direction"), p.get("rule"),
            tuple(sorted(p.get("inputs", []))) if inv.type == InvariantType.MONOTONIC else ())


def _workbook_strings(ctx: RuleContext) -> list[str]:
    return [li.label for li in ctx.mm.line_items] + list(ctx.mm.periods) + list(ctx.book.sheets)


def _plain(ctx: RuleContext, r: ProposedRule) -> ProposedRule:
    """Gemini's statement and rationale, checked like narration: a number not in the workbook's own
    labels replaces the text with a deterministic description of the rule (audit B-2)."""
    label = ctx.mm.item(r.target_row).label
    limits = {"nonneg": "is never negative", "unit_interval": "stays between 0% and 100%",
              "le1": "never exceeds 100%"}
    default = (f"{label} moves {'up' if r.direction == 'up' else 'down'} when its drivers rise."
               if r.type == "monotonicity" else f"{label} {limits.get(r.limit or '', 'stays within its limit')}.")
    sources = _workbook_strings(ctx) + ["0 1 0% 100% 0.0 1.0"]  # the rule limits themselves
    statement = safe_label(r.statement, sources, max_len=160, must_mention=label) or default
    rationale = (safe_label(r.rationale, sources, max_len=300, max_sentences=2)
                 or "Proposed by Gemini from the model's labels.")
    return r.model_copy(update={"statement": statement, "rationale": rationale})


def to_invariant(ctx: RuleContext, r: ProposedRule) -> tuple[Invariant | None, str | None]:
    if ctx.mm.item(r.target_row) is None:
        return None, f"unknown target row {r.target_row}"
    r = _plain(ctx, r)
    targets = ctx.item_cells(r.target_row)
    if not targets:
        return None, f"{r.target_row} has no cells"
    if r.type == "monotonicity":
        if r.direction is None:
            return None, "monotonicity rule without a direction"
        inputs = sorted({c for d in r.driver_rows if "!" in d
                         for c in _input_cells(ctx.book, ctx.graph, ctx.layout, d) if ctx.perturbable(c)})
        inputs = [i for i in inputs if any(t in ctx.graph.descendants(i) for t in targets)]
        if not inputs:
            return None, "no perturbable driver upstream of the target"
        return Invariant(id="", type=InvariantType.MONOTONIC, statement=r.statement, targets=targets,
                         params={"inputs": inputs, "direction": "+" if r.direction == "up" else "-",
                                 "metric": ctx.mm.item(r.target_row).label},
                         source="llm", rationale=r.rationale), None
    if r.limit is None:
        return None, "sign_range rule without a limit"
    return Invariant(id="", type=InvariantType.SIGN_RANGE, statement=r.statement, targets=targets,
                     params={"rule": r.limit, "inputs": _period_invariant_inputs(ctx, targets)[:12]},
                     source="llm", rationale=r.rationale), None


def dry_run(ctx: RuleContext, inv: Invariant) -> str | None:
    """None when the rule can be evaluated on this model and plausibly holds; otherwise why not.

    A rule that already fails on most of its targets as saved is a wrong belief about this model
    (an EBITDA margin "between 0% and 100%" in a loss-making startup), not evidence: real errors are
    local, a cell or a row slice. Such a rule is dropped instead of turned into findings.
    """
    checker = CHECKERS[inv.type]
    try:
        violations = checker.static(inv, ctx)
        if inv.targets and len({v.ref for v in violations}) * 2 > len(inv.targets):
            return f"already violated on {len({v.ref for v in violations})} of {len(inv.targets)} targets as saved"
        plan = checker.plan(inv, ctx, np.random.default_rng(0), 1)
        if plan:
            values = ctx.engine.run(plan[0], outputs=checker.outputs(inv, ctx))
            checker.evaluate(inv, ctx, plan[0], values)
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
    return None


def llm_rules(llm: LLM, ctx: RuleContext, templates: list[Invariant]) -> tuple[list[Invariant], list[str]]:
    res = llm.generate(stage="rules", prompt="rules", payload=_payload(ctx, templates), schema=ProposedRules,
                       file_sha=ctx.book.sha256)
    if res.data is None:
        return [], [f"Gemini rules unavailable ({res.error}); template rules only"]
    seen = {_signature(t) for t in templates}
    accepted: list[Invariant] = []
    dropped: list[str] = []
    room = max(0, MAX_RULES - sum(1 for t in templates if t.type not in STATIC_TYPES))
    for r in res.data.rules[:MAX_LLM_RULES]:
        inv, why = to_invariant(ctx, r)
        if inv is not None and _signature(inv) in seen:
            why = "duplicates a template rule"
        if inv is not None and why is None:
            why = dry_run(ctx, inv)
        if why or inv is None:
            dropped.append(f"{r.type} on {r.target_row}: {why}")
            continue
        if len(accepted) >= room:
            dropped.append(f"{r.type} on {r.target_row}: rule cap reached")
            continue
        seen.add(_signature(inv))
        accepted.append(inv)
    for n, inv in enumerate(accepted, start=len(templates) + 1):
        inv.id = f"INV-{n:03d}"
    notes = [f"Gemini proposed {len(res.data.rules)} rules: {len(accepted)} added, {len(dropped)} dropped"]
    notes += [f"dropped rule — {d}" for d in dropped[:10]]
    return accepted, notes


def make_rules_fn(llm: LLM):
    return lambda ctx, templates: llm_rules(llm, ctx, templates)
