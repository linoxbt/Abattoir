import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type CellExplanation, type Finding, type Report, type TraceStep } from "../api";
import { Button, ErrorBox, Panel, SeverityPill, Tag, TopBar } from "../components/ui";
import { KIND_LABEL, money, num, pct, shortRef, signed } from "../format";
import type { AuditView } from "../useAudit";
import { impactLine, rulesBroken } from "./Findings";

function StepCard({ step, index, culprit, last }: { step: TraceStep; index: number; culprit: string; last: boolean }) {
  const isCulprit = step.ref === culprit || step.status === "diverged";
  const role = index === 0 ? "perturbed input" : isCulprit ? "culprit" : step.status === "context" ? "downstream" : "path";
  return (
    <li className="relative pl-6">
      <span
        className={`absolute left-0 top-4 h-2.5 w-2.5 rounded-full border-2 ${
          isCulprit ? "border-blood bg-blood" : "border-muted bg-ink"
        }`}
      />
      {!last && <span className="absolute bottom-[-12px] left-[4px] top-7 w-px bg-line" />}
      <div className={`rounded-md border p-3 ${isCulprit ? "border-blood bg-blood-deep/25" : "border-line bg-panel-2"}`}>
        <div className="flex items-center gap-2">
          <span className={`font-mono text-sm ${isCulprit ? "text-red-200" : "text-text"}`}>{shortRef(step.ref)}</span>
          <span className="truncate text-xs text-muted">{step.label}</span>
          <span className={`ml-auto font-mono text-[10px] uppercase tracking-wider ${isCulprit ? "text-blood" : "text-muted"}`}>
            {role}
          </span>
        </div>
        {step.formula && <p className="mt-1 truncate font-mono text-[11px] text-muted">{step.formula}</p>}
        <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-0.5 font-mono text-[11px]">
          {(step.base_value !== null || step.perturbed_value !== null) && (
            <>
              <span className="text-muted">base → perturbed</span>
              <span className="text-right text-text">
                {num(step.base_value)} → {num(step.perturbed_value)}
              </span>
            </>
          )}
          {index > 0 && (
            <>
              <span className="text-muted">Δ expected / observed</span>
              <span className={`text-right ${step.status === "diverged" ? "text-red-300" : "text-text"}`}>
                {signed(step.expected_delta)} / {signed(step.observed_delta)}
              </span>
            </>
          )}
        </div>
      </div>
    </li>
  );
}

function MiniGrid({ cell, finding }: { cell: CellExplanation | null; finding: Finding }) {
  if (!cell) return <p className="p-3 text-xs text-muted">Loading cell…</p>;
  const group = new Set(finding.cells);
  if (cell.row_neighbours.length === 0) {
    return (
      <div className="p-3 font-mono text-xs">
        <p className="text-muted">{cell.label}</p>
        <p className="mt-1 text-text">
          {shortRef(cell.ref)} = {cell.formula ?? num(cell.value)}
        </p>
        {cell.precedents.length > 0 && (
          <p className="mt-2 text-muted">reads {cell.precedents.map((p) => shortRef(p.ref)).join(", ")}</p>
        )}
      </div>
    );
  }
  return (
    <div className="scroll-thin overflow-x-auto p-3">
      <p className="mb-2 text-xs text-muted">{cell.label}</p>
      <table className="w-full border-collapse font-mono text-[11px]">
        <thead>
          <tr>
            {cell.row_neighbours.map((n) => (
              <th key={n.ref} className="border border-line px-2 py-1 text-left font-normal text-muted">
                {n.col_header ?? shortRef(n.ref)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            {cell.row_neighbours.map((n) => (
              <td
                key={n.ref}
                title={n.formula ?? "typed value"}
                className={`border px-2 py-1.5 text-right ${
                  n.ref === cell.ref
                    ? "border-blood bg-blood-deep/40 text-red-100"
                    : group.has(n.ref)
                      ? "border-blood/40 bg-blood-deep/15 text-text"
                      : "border-line text-text"
                }`}
              >
                {num(n.value)}
              </td>
            ))}
          </tr>
          <tr>
            {cell.row_neighbours.map((n) => (
              <td key={n.ref} className="max-w-[120px] truncate border border-line px-2 py-1 text-[10px] text-muted">
                {n.formula ?? "typed"}
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

function FormulaDiff({ finding }: { finding: Finding }) {
  const fix = finding.fix;
  if (!fix) {
    return <p className="p-3 text-xs text-muted">No automatic fix for a {KIND_LABEL[finding.kind]?.toLowerCase() ?? finding.kind}; the finding is reported for review.</p>;
  }
  const edits = Object.entries(fix.edits);
  const shown = edits.slice(0, 4);
  return (
    <div className="space-y-2 p-3 font-mono text-[12px]">
      <div className="rounded border border-line">
        <div className="flex gap-2 border-b border-line bg-blood-deep/20 px-2 py-1 text-red-200">
          <span className="select-none text-blood">−</span>
          <span className="text-muted">{shortRef(fix.ref)}</span>
          <span className="truncate">{typeof fix.before === "number" ? `${num(fix.before)} (typed)` : String(fix.before ?? "")}</span>
        </div>
        <div className="flex gap-2 px-2 py-1 text-text">
          <span className="select-none text-muted">+</span>
          <span className="text-muted">{shortRef(fix.ref)}</span>
          <span className="truncate">{typeof fix.after === "number" ? num(fix.after) : fix.after}</span>
        </div>
      </div>
      {edits.length > 1 && (
        <p className="text-[11px] text-muted">
          The fix writes {edits.length} cells: {shown.map(([r]) => shortRef(r)).join(", ")}
          {edits.length > shown.length ? ` and ${edits.length - shown.length} more` : ""}.
        </p>
      )}
      {finding.evidence.fix_description && <p className="font-sans text-xs leading-5 text-muted">{finding.evidence.fix_description}</p>}
    </div>
  );
}

function ImpactTable({ finding, report }: { finding: Finding; report: Report }) {
  const [all, setAll] = useState(false);
  const currency = report.model_map.currency;
  const scenarios = useMemo(() => {
    const declared = report.model_map.scenario_values;
    return declared.length ? declared : [...new Set(finding.impacts.map((i) => i.scenario))];
  }, [finding, report]);
  const rows = useMemo(() => {
    const out = new Map<string, { metric: string; period: string; cells: Record<string, (typeof finding.impacts)[number]> }>();
    for (const i of finding.impacts) {
      if (!all && !i.period.startsWith("FY")) continue;
      const key = `${i.metric}|${i.period}`;
      if (!out.has(key)) out.set(key, { metric: i.metric, period: i.period, cells: {} });
      out.get(key)!.cells[i.scenario] = i;
    }
    return [...out.values()];
  }, [finding, all]);

  if (finding.impacts.length === 0) return <p className="p-3 text-xs text-muted">No key metric changes when the fix is applied.</p>;
  return (
    <div className="flex min-h-0 flex-col">
      <div className="scroll-thin min-h-0 flex-1 overflow-auto px-3 pt-2">
        <table className="w-full border-collapse font-mono text-[11px]">
          <thead className="sticky top-0 bg-panel">
            <tr className="text-muted">
              <th className="py-1 pr-2 text-left font-normal">metric</th>
              <th className="py-1 pr-2 text-left font-normal">period</th>
              {scenarios.map((s) => (
                <th key={s} className="py-1 pl-2 text-right font-normal">
                  {s}
                  {s === report.saved_scenario ? " (saved)" : ""}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.metric}|${r.period}`} className="border-t border-line/60">
                <td className="py-1 pr-2 text-text">{r.metric}</td>
                <td className="py-1 pr-2 text-muted">{r.period}</td>
                {scenarios.map((s) => {
                  const c = r.cells[s];
                  return (
                    <td
                      key={s}
                      className={`py-1 pl-2 text-right tabular-nums ${c ? "text-text" : "text-muted/40"}`}
                      title={c ? `current ${money(c.current, currency)} → corrected ${money(c.corrected, currency)} (${pct(c.delta_pct)})` : "unchanged"}
                    >
                      {c ? money(c.delta, currency, true) : "—"}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex items-center justify-between gap-2 px-3 py-2 text-[10px] text-muted">
        <span>Current minus corrected. Negative: the model understates the metric.</span>
        <button type="button" className="underline-offset-2 hover:text-text hover:underline" onClick={() => setAll((v) => !v)}>
          {all ? "fiscal years only" : "show quarters"}
        </button>
      </div>
    </div>
  );
}

export default function Trace({ id, fid, view }: { id: string; fid: string; view: AuditView }) {
  const report = view.report;
  const finding = report?.findings.find((f) => f.id === fid) ?? null;
  const [cell, setCell] = useState<CellExplanation | null>(null);
  const [fixError, setFixError] = useState<ApiError | null>(null);
  const [fixing, setFixing] = useState(false);

  useEffect(() => {
    setCell(null);
    if (finding) api.cell(id, finding.culprit).then(setCell).catch(() => setCell(null));
  }, [id, finding?.culprit]);

  if (!report || !finding) {
    return (
      <div className="flex h-full flex-col">
        <TopBar />
        <main className="p-6 text-sm text-muted">
          {view.status === "failed" && view.error ? <ErrorBox message={view.error.message} details={view.error.details} /> : report ? `No finding ${fid}.` : "Loading…"}
        </main>
      </div>
    );
  }

  const impact = impactLine(finding);
  const rules = rulesBroken(finding, report);
  const index = report.findings.findIndex((f) => f.id === fid);
  const prev = report.findings[index - 1];
  const next = report.findings[index + 1];

  const downloadOnly = async () => {
    setFixing(true);
    setFixError(null);
    try {
      const r = await api.fix(id, [finding.id]);
      window.location.href = api.downloadUrl(id, r.file_name);
    } catch (e) {
      setFixError(e instanceof ApiError ? e : new ApiError(0, (e as Error).message));
    } finally {
      setFixing(false);
    }
  };

  return (
    <div className="flex h-full min-h-[680px] flex-col">
      <TopBar>
        <a className="text-xs hover:text-text" href={`#/audit/${id}/findings`}>
          ← all findings
        </a>
        {prev && (
          <a className="font-mono text-xs hover:text-text" href={`#/audit/${id}/finding/${prev.id}`}>
            ‹ {prev.id}
          </a>
        )}
        {next && (
          <a className="font-mono text-xs hover:text-text" href={`#/audit/${id}/finding/${next.id}`}>
            {next.id} ›
          </a>
        )}
      </TopBar>

      <div className="flex shrink-0 items-start justify-between gap-6 border-b border-line px-5 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <SeverityPill severity={finding.severity} />
            <span className="font-mono text-xs text-muted">{finding.id}</span>
            <Tag>{KIND_LABEL[finding.kind] ?? finding.kind}</Tag>
            <span className="font-mono text-xs text-text">{shortRef(finding.culprit)}</span>
          </div>
          <h1 className="mt-1.5 truncate text-lg font-medium text-white">{finding.title}</h1>
          {impact && (
            <p className="font-mono text-sm text-red-300">
              {impact.text} <span className="text-xs text-muted">· {impact.sub}</span>
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-col items-end gap-2">
          <div className="flex gap-2">
            {finding.fix && Object.keys(finding.fix.edits).length > 0 && (
              <Button onClick={downloadOnly} disabled={fixing}>
                {fixing ? "Writing…" : "Only this fix"}
              </Button>
            )}
            {report.corrected_file && (
              <Button kind="primary" href={api.downloadUrl(id)} download>
                Download corrected workbook
              </Button>
            )}
          </div>
          {fixError && <span className="text-xs text-red-300">{fixError.message}</span>}
        </div>
      </div>

      <main className="grid min-h-0 flex-1 grid-cols-[minmax(400px,2fr)_minmax(0,3fr)] gap-3 p-3">
        <Panel title="Trace: input → culprit → output">
          <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-3">
            {finding.trace.length ? (
              <ol className="flex flex-col gap-3">
                {finding.trace.map((s, i) => (
                  <StepCard key={s.ref} step={s} index={i} culprit={finding.culprit} last={i === finding.trace.length - 1} />
                ))}
              </ol>
            ) : (
              <p className="text-xs text-muted">This finding comes from a static check; no experiment trace.</p>
            )}
            <div className="mt-4 space-y-2 border-t border-line pt-3 text-[13px] leading-5">
              <p className="text-text/90">{finding.explanation}</p>
              {rules.length > 0 && (
                <ul className="space-y-1 text-xs text-muted">
                  {rules.map((r) => (
                    <li key={r}>
                      <span className="text-blood">✕</span> {r}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </Panel>

        <div className="grid min-h-0 min-w-0 grid-rows-[auto_auto_minmax(0,1fr)] gap-3">
          <Panel title="Around the culprit">
            <MiniGrid cell={cell} finding={finding} />
          </Panel>
          <Panel title="Formula diff">
            <FormulaDiff finding={finding} />
          </Panel>
          <Panel title="Impact by metric × period × scenario">
            <ImpactTable finding={finding} report={report} />
          </Panel>
        </div>
      </main>
    </div>
  );
}
