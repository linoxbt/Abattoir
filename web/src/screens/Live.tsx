import { useEffect, useRef, useState } from "react";
import { Button, ErrorBox, Panel, SeverityPill, Tag, TopBar } from "../components/ui";
import { count, KIND_LABEL, money, seconds, shortRef, TYPE_LABEL } from "../format";
import { STEPS, stepStatus, type AuditView, type RuleRow } from "../useAudit";
import { go } from "../App";

function stepNote(key: string, view: AuditView, extra: Record<string, unknown>): string | null {
  switch (key) {
    case "parse":
      return extra.formulas !== undefined ? `${count(Number(extra.formulas))} formulas${extra.engine ? ` · ${String(extra.engine).replace("abattoir-", "")} engine` : ""}` : null;
    case "map":
      return view.map ? `${view.map.line_items} lines · ${view.map.source === "llm" ? "Gemini" : "heuristic"}` : null;
    case "rules":
      return view.rules.length ? `${view.rules.length} rules` : null;
    case "experiment":
      return view.progress.experiments ? `${count(view.progress.experiments)} recalcs` : null;
    case "localize":
    case "price":
      return extra.findings !== undefined ? `${extra.findings} findings` : null;
    case "narrate":
      return extra.llm !== undefined ? `${extra.llm} by Gemini` : null;
    case "fix":
      return extra.fixes !== undefined ? `${extra.fixes} fixes written` : null;
  }
  return null;
}

function Stepper({ view }: { view: AuditView }) {
  return (
    <ol className="flex flex-col gap-1 p-3">
      {STEPS.map((step, i) => {
        const s = stepStatus(view, step.stages);
        const note = stepNote(step.key, view, s.extra);
        const failed = view.status === "failed" && s.status === "running";
        return (
          <li
            key={step.key}
            className={`flex items-start gap-3 rounded px-2 py-2 ${s.status === "running" && !failed ? "bg-panel-2" : ""}`}
          >
            <span
              className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full border font-mono text-[10px] ${
                failed
                  ? "border-blood text-blood"
                  : s.status === "done"
                    ? "border-muted bg-muted text-ink"
                    : s.status === "running"
                      ? "animate-pulse border-text text-text"
                      : "border-line text-muted/60"
              }`}
            >
              {failed ? "!" : s.status === "done" ? "✓" : i + 1}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-baseline justify-between gap-2">
                <span className={`text-sm ${s.status === "pending" ? "text-muted/60" : "text-text"}`}>{step.label}</span>
                {s.status === "done" && <span className="font-mono text-[10px] text-muted">{seconds(s.seconds)}</span>}
              </div>
              {note && <p className="truncate font-mono text-[10px] text-muted">{note}</p>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function RuleLine({ rule }: { rule: RuleRow }) {
  const r = rule.result;
  const failed = r?.failed;
  const errored = !failed && !!r?.error; // could not be evaluated: never shown as a pass
  return (
    <li
      className={`rise flex items-start gap-3 border-b border-line/60 px-3 py-2 text-sm ${
        failed ? "bg-blood-deep/20" : ""
      }`}
    >
      <span
        className={`mt-0.5 w-4 shrink-0 text-center font-mono text-xs ${
          failed ? "text-blood" : errored ? "text-amber-300" : r ? "text-muted" : "text-muted/30"
        }`}
        title={
          errored
            ? `not evaluated: ${r?.error}`
            : r
              ? `${r.experiments} experiments, ${r.experiments_failed} failed, ${r.static_violations} static violations`
              : "not yet tested"
        }
        aria-label={failed ? "failed" : errored ? "not evaluated" : r ? "passed" : "not yet tested"}
      >
        {failed ? "✕" : errored ? "!" : r ? "✓" : "·"}
      </span>
      <span className="w-16 shrink-0 font-mono text-[11px] leading-5 text-muted">{rule.id}</span>
      <span className={`min-w-0 flex-1 leading-5 ${failed ? "text-red-100" : "text-text/90"}`}>{rule.statement}</span>
      <span className="flex shrink-0 gap-1">
        {rule.source === "llm" && <Tag tone="llm">gemini</Tag>}
        <Tag tone={failed ? "accent" : "plain"}>{TYPE_LABEL[rule.type] ?? rule.type}</Tag>
      </span>
    </li>
  );
}

export default function Live({ id, view }: { id: string; view: AuditView }) {
  const list = useRef<HTMLOListElement>(null);
  const [failedOnly, setFailedOnly] = useState(false);
  const failedRules = view.rules.filter((r) => r.result?.failed).length;
  const testedRules = view.rules.filter((r) => r.result).length;
  const currency = view.report?.model_map.currency ?? "USD";

  // Follow the newest rule while rules are arriving; afterwards leave scrolling to the user.
  useEffect(() => {
    if (view.stages.rules?.status === "running" && list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [view.rules.length, view.stages.rules?.status]);

  return (
    <div className="flex h-full min-h-[680px] flex-col">
      <TopBar>
        <span className="truncate font-mono text-xs text-text">{view.fileName ?? id}</span>
        <span className="font-mono text-xs">
          {view.status === "done" ? "complete" : view.status === "failed" ? "failed" : "auditing…"}
        </span>
      </TopBar>

      <main className="grid min-h-0 flex-1 grid-cols-[220px_1fr_330px] gap-3 p-3">
        <Panel title="Pipeline">
          <Stepper view={view} />
        </Panel>

        <Panel
          title="Rules inferred from the labels"
          right={
            <span className="flex items-center gap-3 font-mono text-[11px] text-muted">
              <span>
                {testedRules}/{view.rules.length} tested · <span className={failedRules ? "text-blood" : ""}>{failedRules} failed</span>
              </span>
              {failedRules > 0 && (
                <button
                  type="button"
                  className={`rounded border px-1.5 leading-4 ${failedOnly ? "border-blood/60 text-red-300" : "border-line hover:text-text"}`}
                  onClick={() => setFailedOnly((v) => !v)}
                >
                  {failedOnly ? "show all" : "failed only"}
                </button>
              )}
            </span>
          }
        >
          {view.status === "failed" && view.error ? (
            <div className="p-4">
              <ErrorBox message={view.error.message} details={view.error.details} />
              <div className="mt-4">
                <Button onClick={() => go("/")}>Back</Button>
              </div>
            </div>
          ) : view.rules.length === 0 ? (
            <p className="p-4 text-sm text-muted">
              {view.stages.map?.status === "running" ? "Mapping the model's line items…" : "Reading the workbook…"}
            </p>
          ) : (
            <ol ref={list} className="scroll-thin min-h-0 flex-1 overflow-y-auto">
              {(failedOnly ? view.rules.filter((r) => r.result?.failed) : view.rules).map((r) => (
                <RuleLine key={r.id} rule={r} />
              ))}
            </ol>
          )}
        </Panel>

        <div className="flex min-h-0 flex-col gap-3">
          <Panel title="Experiments (real recalculations)">
            <div className="px-4 pb-4 pt-3">
              <div className="font-mono text-5xl font-semibold tabular-nums tracking-tight text-white">
                {count(view.progress.experiments)}
              </div>
              <div className="mt-1 font-mono text-xs text-muted">
                {view.progress.rate_per_s ? `${count(Math.round(view.progress.rate_per_s))} recalcs/s` : "waiting for the engine"}
              </div>
              <div className="mt-4 grid grid-cols-2 gap-2 font-mono text-sm">
                <div className="rounded border border-line px-3 py-2">
                  <div className="text-[10px] uppercase tracking-wider text-muted">passed</div>
                  <div className="tabular-nums text-text">{count(view.progress.passed)}</div>
                </div>
                <div className={`rounded border px-3 py-2 ${view.progress.failed ? "border-blood/60" : "border-line"}`}>
                  <div className="text-[10px] uppercase tracking-wider text-muted">failed</div>
                  <div className={`tabular-nums ${view.progress.failed ? "text-blood" : "text-text"}`}>{count(view.progress.failed)}</div>
                </div>
              </div>
              {view.map && (
                <p className="mt-3 font-mono text-[11px] leading-5 text-muted">
                  {view.map.line_items} line items · {view.map.periods} periods
                  {view.map.scenario_selector ? ` · scenarios at ${shortRef(view.map.scenario_selector)}` : ""}
                </p>
              )}
            </div>
          </Panel>

          <Panel title="Findings" className="min-h-0 flex-1">
            <ul className="scroll-thin min-h-0 flex-1 overflow-y-auto">
              {view.findings.length === 0 && (
                <li className="p-4 text-sm text-muted">
                  {view.status === "done" ? "No findings." : "Findings appear once failing rules are traced to a cell."}
                </li>
              )}
              {view.findings.map((f) => (
                <li key={f.id} className="rise border-b border-line/60 px-3 py-2">
                  <div className="flex items-center gap-2">
                    <SeverityPill severity={f.severity} />
                    <span className="font-mono text-xs text-text">{shortRef(f.culprit)}</span>
                    <span className="ml-auto font-mono text-xs text-muted">
                      {f.worst_delta !== null ? money(f.worst_delta, currency, true) : KIND_LABEL[f.kind] ?? f.kind}
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 text-xs leading-4 text-muted">{f.title}</p>
                </li>
              ))}
            </ul>
            <div className="border-t border-line p-3">
              <Button kind="primary" disabled={view.status !== "done"} onClick={() => go(`/audit/${id}/findings`)}>
                {view.status === "done" ? `View ${view.findings.length} findings →` : `Running · ${seconds(view.elapsed)}`}
              </Button>
            </div>
          </Panel>
        </div>
      </main>
    </div>
  );
}
