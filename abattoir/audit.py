"""The whole audit, stages 1-9, as one call shared by the CLI, the REST API and the MCP tools."""

from __future__ import annotations

import dataclasses
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from abattoir import fmt
from abattoir.config import Settings, engine_versions, get_settings
from abattoir.fixer import corrected_name, write_corrected
from abattoir.impact import Pricing, price
from abattoir.llm import LLM
from abattoir.llm_mapper import make_map_fn
from abattoir.llm_rules import make_rules_fn
from abattoir.localize import Candidate, base_scenario, localize
from abattoir.models import AuditReport, Finding
from abattoir.narrate import narrate_all
from abattoir.pipeline import POST_EXPERIMENT_RESERVE_S, AuditState, run_stages_1_to_5
from abattoir.refs import sort_key

LLM_EXPERIMENT_RESERVE_S = 10.0  # experiments get at least this long after the mapping and rule calls

Emit = Callable[[str, dict[str, Any]], None]
SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}


def _noop(event: str, data: dict[str, Any]) -> None:
    pass


@dataclass
class AuditOutcome:
    report: AuditReport
    state: AuditState
    corrected_path: Path | None
    candidates: list[Candidate]


def make_llm(settings: Settings, use_llm: bool = True) -> LLM | None:
    return LLM(settings) if use_llm and settings.gemini_api_key else None


def run_audit(path: str | Path, *, file_name: str | None = None, settings: Settings | None = None,
              emit: Emit = _noop, llm: LLM | None = None, use_llm: bool = True, audit_id: str | None = None,
              out_dir: Path | None = None, seed: int | None = None,
              max_experiments: int | None = None) -> AuditOutcome:
    settings = settings or get_settings()
    overrides = {k: v for k, v in (("seed", seed), ("max_experiments", max_experiments)) if v is not None}
    if overrides:
        settings = dataclasses.replace(settings, **overrides)
    llm = llm if llm is not None else make_llm(settings, use_llm)
    audit_id = audit_id or uuid.uuid4().hex[:12]
    t_start = time.perf_counter()
    deadline = t_start + settings.audit_budget_s if settings.audit_budget_s > 0 else None
    if llm is not None and deadline is not None:
        # Mapping and rule calls must leave the experiments and the later stages their share.
        llm.stop_at = deadline - POST_EXPERIMENT_RESERVE_S - LLM_EXPERIMENT_RESERVE_S

    state = run_stages_1_to_5(path, file_name=file_name, settings=settings, emit=emit,
                              map_fn=make_map_fn(llm) if llm else None,
                              extra_rules_fn=make_rules_fn(llm) if llm else None, deadline=deadline)
    timings = dict(state.timings)

    def stage(name: str) -> float:
        emit("stage", {"stage": name, "status": "started"})
        return time.perf_counter()

    def done(name: str, t: float, **extra) -> None:
        timings[name] = round(time.perf_counter() - t, 3)
        emit("stage", {"stage": name, "status": "done", "seconds": timings[name], **extra})

    t = stage("localize")
    candidates = localize(state)
    done("localize", t, findings=len(candidates))

    t = stage("price")
    priced = [(c, price(state, c)) for c in candidates]
    # Most severe first; within a severity, the largest measured impact first.
    priced.sort(key=lambda cp: (SEVERITY_RANK[cp[1].severity], -abs(cp[1].headline.delta) if cp[1].headline else 0.0,
                                sort_key(cp[0].culprit)))
    findings = [_finding(state, f"F-{n}", c, p) for n, (c, p) in enumerate(priced, start=1)]
    done("price", t)

    t = stage("narrate")
    if llm is not None and deadline is not None:
        llm.stop_at = deadline - 5.0  # a narration call in flight may not run past this either
    # Narration stops asking Gemini a few seconds before the deadline, leaving time to write the fix file.
    texts = narrate_all(llm, [f.evidence for f in findings], state.book.sha256,
                        deadline=deadline - 5.0 if deadline is not None else None)
    if deadline is not None and time.perf_counter() > deadline - 5.0 and llm is not None:
        state.note("time budget reached during narration: some findings use template sentences")
    for f, (text, source) in zip(findings, texts):
        f.explanation = text
        f.evidence["explanation_source"] = source
    done("narrate", t, llm=sum(1 for _, s in texts if s == "llm"))
    for f in findings:
        h = f.evidence.get("headline")
        emit("finding", {"id": f.id, "severity": f.severity, "title": f.title, "culprit": f.culprit,
                         "worst_delta": h["delta"] if h else None, "kind": f.kind})

    t = stage("fix")
    out_dir = out_dir or _audit_dir(settings, audit_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    corrected_path = out_dir / corrected_name(state.book.file_name)
    write_corrected(state.book.path, findings, corrected_path, currency=state.model_map.currency)
    done("fix", t, fixes=sum(1 for f in findings if f.fix))

    mm = state.model_map
    warnings = list(state.warnings)
    if llm is None:
        warnings.append("Gemini not configured: heuristic map, template rules and template sentences were used")
    report = AuditReport(
        audit_id=audit_id, file_name=state.book.file_name, file_sha256=state.book.sha256, seed=settings.seed,
        model_map=mm, invariants=state.invariants,
        rule_results=[state.results[i.id] for i in state.invariants],
        experiments_run=state.stats.experiments_run, experiments_failed=state.stats.experiments_failed,
        duration_s=round(time.perf_counter() - t_start, 3), findings=findings, warnings=warnings,
        engine={**engine_versions(), "recalc": state.engine.name, "llm": llm.model_label if llm else "none"},
        saved_scenario=_saved(state), llm_calls=[c.__dict__ for c in llm.calls] if llm else [],
        timings=timings, corrected_file=corrected_path.name,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    (out_dir / "report.json").write_text(report.model_dump_json(indent=1), encoding="utf-8")
    emit("done", {"audit_id": audit_id, "findings": len(findings), "duration_s": report.duration_s})
    return AuditOutcome(report=report, state=state, corrected_path=corrected_path, candidates=candidates)


def _audit_dir(settings: Settings, audit_id: str) -> Path:
    for base in (settings.data_dir, Path(__file__).resolve().parent.parent / "data"):
        try:
            d = base / "audits" / audit_id
            d.mkdir(parents=True, exist_ok=True)
            return d
        except OSError:
            continue
    raise OSError("no writable data directory")


def _saved(state: AuditState) -> str | None:
    sel = state.model_map.scenario_selector
    return str(state.book.constants.get(sel)) if sel else None


def _impact_display(i, currency: str) -> dict:
    """An impact with display strings. Narration uses the direction word and absolute amounts, so prose
    never says "understated by -$480k"."""
    return {"metric": i.metric, "period": i.period, "scenario": i.scenario,
            "current": i.current, "corrected": i.corrected, "delta": i.delta, "delta_pct": i.delta_pct,
            "direction": "overstated" if i.delta > 0 else "understated",
            "current_display": fmt.money(i.current, currency), "corrected_display": fmt.money(i.corrected, currency),
            "abs_delta_display": fmt.money(abs(i.delta), currency),
            "abs_pct_display": fmt.pct(abs(i.delta_pct) if i.delta_pct is not None else None)}


def _finding(state: AuditState, fid: str, c: Candidate, p: Pricing) -> Finding:
    currency = state.model_map.currency
    ev = dict(c.evidence)
    ev.update({"title": c.title, "severity": p.severity, "saved_scenario": _saved(state),
               "base_scenario": base_scenario(state), "worst_scenario": p.worst_scenario, "latent": p.latent,
               "cell_count": len(c.cells)})
    if p.headline:
        ev["headline"] = _impact_display(p.headline, currency)
    if p.actual_changes:
        ev["actual_cells_changed"] = len(p.actual_changes)
    for key in ("typed_value", "formula_value"):
        if ev.get(key) is not None:
            ev[key.replace("_value", "_display")] = fmt.money(ev[key], currency)
    if c.kind == "short_range":
        ev["missing_rows"] = [int(m.rsplit("!", 1)[1].lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) for m in ev.get("missing_children", [])]
    from abattoir.narrate import fix_sentence, problem_sentence

    ev["problem"] = problem_sentence(ev)
    ev["fix_description"] = fix_sentence(ev)
    fy = [i for i in p.impacts if i.period.startswith("FY")]
    ev["impacts_by_scenario"] = {s: [_impact_display(i, currency) for i in fy if i.scenario == s][:8]
                                 for s in p.scenarios if any(i.scenario == s for i in fy)}
    return Finding(id=fid, severity=p.severity, title=c.title, invariant_ids=c.invariant_ids, culprit=c.culprit,
                   cells=c.cells, kind=c.kind, evidence=ev, trace=c.trace, impacts=p.impacts, fix=c.fix,
                   worst_scenario=p.worst_scenario, latent=p.latent)
