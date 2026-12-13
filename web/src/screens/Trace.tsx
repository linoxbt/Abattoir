import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type CellExplanation, type Finding, type Report, type TraceStep } from "../api";
import { Button, ErrorBox, Panel, SectionLabel, SeverityPill, Tag, TopBar } from "../components/ui";
import { KIND_LABEL, money, num, pct, shortRef, signed } from "../format";
import type { AuditView } from "../useAudit";
import { fixableCount, impactLine, rulesBroken } from "./Findings";
import { ConnectionBanner } from "./Live";

// A whole-year or total column: "FY2025", "FY 25", "2025", "Total". Shown by default when the model has
// them; a model without any (dates, quarters only, months) shows every period instead (audit B-14).
const ANNUAL = /^(fy|cy)?\s*'?\d{2}(\d{2})?$|^(fy|cy)\b|total|annual|year/i;
const isAnnual = (period: string) => ANNUAL.test(period.trim());

function StepCard({ step, index, culprit, last }: { step: TraceStep; index: number; culprit: string; last: boolean }) {
  const isCulprit = step.ref === culprit || step.status === "diverged";
  const role = index === 0 ? "perturbed input" : isCulprit ? "culprit" : step.status === "context" ? "downstream" : "path";
  return (
    <li className="relative pl-6">
      <span
        className={`absolute left-0 top-4 h-2.5 w-2.5 border-2 ${
          isCulprit ? "border-mark bg-mark" : index === 0 ? "border-cobalt bg-cobalt" : "border-cobalt bg-sheet"
        }`}
      />
      {!last && <span className="absolute bottom-[-12px] left-[4px] top-7 w-px border-l border-dashed border-cobalt/50" />}
      <div className={`border p-3 ${isCulprit ? "border-mark bg-mark-wash" : "border-rule bg-sheet"}`}>
        <div className="flex items-center gap-2">
          <span className={`font-mono text-sm font-medium ${isCulprit ? "text-mark-deep" : "text-ink"}`}>{shortRef(step.ref)}</span>
          <span className="truncate text-xs text-ink-2">{step.label}</span>
          <span className={`label ml-auto shrink-0 ${isCulprit ? "bg-mark px-1.5 py-0.5 text-white" : "text-cobalt"}`}>
            {role}
          </span>
        </div>
        {step.formula && <p className="mt-1 truncate font-mono text-[11px] text-ink-2">{step.formula}</p>}
        <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-0.5 font-mono text-[11px]">
          {(step.base_value !== null || step.perturbed_value !== null) && (
            <>
              <span className="text-faint">base → perturbed</span>
              <span className="text-right text-ink">
                {num(step.base_value)} → {num(step.perturbed_value)}
              </span>
            </>
          )}
          {index > 0 && (
            <>
              <span className="text-faint">Δ expected / observed</span>
              <span className={`text-right ${step.status === "diverged" ? "font-semibold text-mark" : "text-ink"}`}>
                {signed(step.expected_delta)} / {signed(step.observed_delta)}
              </span>
            </>
          )}
        </div>
      </div>
    </li>
  );
}

function MiniGrid({ cell, error, finding }: { cell: CellExplanation | null; error: string | null; finding: Finding }) {
  if (error) return <p className="p-3 text-xs text-mark" role="alert">Could not load {shortRef(finding.culprit)}: {error}</p>;
  if (!cell) return <p className="p-3 text-xs text-ink-2" role="status">Loading cell…</p>;
  const group = new Set(finding.cells);
  if (cell.row_neighbours.length === 0) {
    return (
      <div className="p-3 font-mono text-xs">
        <p className="text-ink-2">{cell.label}</p>
        <p className="mt-1 text-ink">
          {shortRef(cell.ref)} = {cell.formula ?? num(cell.value)}
        </p>
        {cell.precedents.length > 0 && (
          <p className="mt-2 text-ink-2">reads {cell.precedents.map((p) => shortRef(p.ref)).join(", ")}</p>
        )}
      </div>
    );
  }
  return (
    <div className="scroll-thin overflow-x-auto p-3">
      <p className="label mb-2 text-ink-2">{cell.label}</p>
      <table className="w-full border-collapse font-mono text-[11px]">
        <thead>
          <tr>
            {cell.row_neighbours.map((n) => (
              <th key={n.ref} className="border border-rule bg-cobalt-wash px-2 py-1 text-left font-normal text-cobalt">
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
                    ? "border-2 border-mark bg-mark-wash font-semibold text-mark-deep"
                    : group.has(n.ref)
                      ? "border-mark/40 bg-mark-wash/60 text-ink"
                      : "border-rule text-ink"
                }`}
              >
                {num(n.value)}
              </td>
            ))}
          </tr>
          <tr>
            {cell.row_neighbours.map((n) => (
              <td key={n.ref} className="max-w-[120px] truncate border border-rule px-2 py-1 text-[10px] text-ink-2">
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
    const withheld = typeof finding.evidence.fix_withheld === "string" ? finding.evidence.fix_withheld : null;
    return (
      <p className="p-3 text-xs text-ink-2">
        {withheld ?? `No automatic fix for a ${KIND_LABEL[finding.kind]?.toLowerCase() ?? finding.kind}.`} The finding is reported for review.
      </p>
    );
  }
  const edits = Object.entries(fix.edits);
  const shown = edits.slice(0, 4);
  return (
    <div className="space-y-2 p-3 font-mono text-[12px]">
      <div className="border border-rule">
        <div className="flex gap-2 border-b border-rule bg-mark-wash px-2 py-1.5 text-mark-deep">
          <span className="select-none font-semibold text-mark">−</span>
          <span className="text-faint">{shortRef(fix.ref)}</span>
          <span className="truncate line-through decoration-mark/60">{typeof fix.before === "number" ? `${num(fix.before)} (typed)` : String(fix.before ?? "")}</span>
        </div>
        <div className="flex gap-2 bg-cobalt-wash px-2 py-1.5 font-medium text-cobalt-deep">
          <span className="select-none font-semibold text-cobalt">+</span>
          <span className="font-normal text-faint">{shortRef(fix.ref)}</span>
          <span className="truncate">{typeof fix.after === "number" ? num(fix.after) : fix.after}</span>
        </div>
      </div>
      {edits.length > 1 && (
        <p className="text-[11px] text-ink-2">
          The fix writes {edits.length} cells: {shown.map(([r]) => shortRef(r)).join(", ")}
          {edits.length > shown.length ? ` and ${edits.length - shown.length} more` : ""}.
        </p>
      )}
      {finding.evidence.fix_description && <p className="font-sans text-xs leading-5 text-ink-2">{finding.evidence.fix_description}</p>}
    </div>
  );
}

function ImpactTable({ finding, report }: { finding: Finding; report: Report }) {
  const hasAnnual = useMemo(() => finding.impacts.some((i) => isAnnual(i.period)), [finding]);
  const hasOther = useMemo(() => finding.impacts.some((i) => !isAnnual(i.period)), [finding]);
  const [allChosen, setAll] = useState(false);
  const all = allChosen || !hasAnnual;
  const currency = report.model_map.currency;
  const scenarios = useMemo(() => {
    const declared = report.model_map.scenario_values;
    return declared.length ? declared : [...new Set(finding.impacts.map((i) => i.scenario))];
  }, [finding, report]);
  const rows = useMemo(() => {
    const out = new Map<string, { metric: string; period: string; cells: Record<string, (typeof finding.impacts)[number]> }>();
    for (const i of finding.impacts) {
      if (!all && !isAnnual(i.period)) continue;
      const key = `${i.metric}|${i.period}`;
      if (!out.has(key)) out.set(key, { metric: i.metric, period: i.period, cells: {} });
      out.get(key)!.cells[i.scenario] = i;
    }
    return [...out.values()];
  }, [finding, all]);

  if (finding.impacts.length === 0) return <p className="p-3 text-xs text-ink-2">No key metric changes when the fix is applied.</p>;
  return (
    <div className="flex min-h-0 flex-col">
      <div className="scroll-thin min-h-0 flex-1 overflow-auto px-3 pt-2">
        <table className="w-full border-collapse font-mono text-[11px]">
          <thead className="sticky top-0 bg-sheet">
            <tr className="label text-faint">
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
              <tr key={`${r.metric}|${r.period}`} className="border-t border-rule-2">
                <td className="py-1 pr-2 text-ink">{r.metric}</td>
                <td className="py-1 pr-2 text-ink-2">{r.period}</td>
                {scenarios.map((s) => {
                  const c = r.cells[s];
                  return (
                    <td
                      key={s}
                      className={`py-1 pl-2 text-right tabular-nums ${c ? (c.delta < 0 ? "font-medium text-mark" : "font-medium text-ink") : "text-faint/50"}`}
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
      <div className="flex items-center justify-between gap-2 border-t border-rule-2 px-3 py-2 text-[10.5px] text-ink-2">
        <span>Current minus corrected. Negative: the model understates the metric.</span>
        {hasAnnual && hasOther && (
          <button
            type="button"
            aria-pressed={allChosen}
            className="label shrink-0 text-cobalt underline-offset-2 hover:underline"
            onClick={() => setAll((v) => !v)}
          >
            {allChosen ? "years and totals only" : "show every period"}
          </button>
        )}
      </div>
    </div>
  );
}

export default function Trace({ id, fid, view }: { id: string; fid: string; view: AuditView }) {
  const report = view.report;
  const finding = report?.findings.find((f) => f.id === fid) ?? null;
  const [cell, setCell] = useState<CellExplanation | null>(null);
  const [cellError, setCellError] = useState<string | null>(null);
  const [fixError, setFixError] = useState<ApiError | null>(null);
  const [fixing, setFixing] = useState(false);
  const culprit = finding?.culprit;

  useEffect(() => {
    setCell(null);
    setCellError(null);
    setFixError(null);
    if (!culprit) return;
    let alive = true; // a late answer for the previous finding must not land on this one
    api
      .cell(id, culprit)
      .then((c) => alive && setCell(c))
      .catch((e: Error) => alive && setCellError(e.message));
    return () => {
      alive = false;
    };
  }, [id, culprit]);

  if (!report || !finding) {
    return (
      <div className="grid-paper flex min-h-full flex-col">
        <TopBar />
        <ConnectionBanner view={view} />
        <main className="p-6 text-sm text-ink-2">
          <h1 className="sr-only">Finding {fid}</h1>
          {view.status === "failed" && view.error ? (
            <ErrorBox message={view.error.message} details={view.error.details} />
          ) : report ? (
            <p>
              No finding {fid}. <a className="text-cobalt underline" href={`#/audit/${encodeURIComponent(id)}/findings`}>All findings</a>
            </p>
          ) : (
            <p role="status">Loading…</p>
          )}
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
      if (!r.applied.includes(finding.id)) {
        // The server declined this fix (for example it conflicts with the model); say why, download nothing.
        throw new ApiError(409, r.skipped[finding.id] ?? "This fix could not be applied.");
      }
      window.location.href = api.downloadUrl(id, r.file_name);
    } catch (e) {
      setFixError(e instanceof ApiError ? e : new ApiError(0, (e as Error).message));
    } finally {
      setFixing(false);
    }
  };

  return (
    <div className="grid-paper flex min-h-full flex-col lg:h-full lg:min-h-[760px]">
      <TopBar>
        <a className="label text-ink-2 hover:text-cobalt" href={`#/audit/${encodeURIComponent(id)}/findings`}>
          ← all findings
        </a>
        {prev && (
          <a
            className="font-mono text-xs text-ink-2 hover:text-cobalt"
            href={`#/audit/${encodeURIComponent(id)}/finding/${encodeURIComponent(prev.id)}`}
            aria-label={`Previous finding, ${prev.id}`}
          >
            ‹ {prev.id}
          </a>
        )}
        {next && (
          <a
            className="font-mono text-xs text-ink-2 hover:text-cobalt"
            href={`#/audit/${encodeURIComponent(id)}/finding/${encodeURIComponent(next.id)}`}
            aria-label={`Next finding, ${next.id}`}
          >
            {next.id} ›
          </a>
        )}
      </TopBar>
      <ConnectionBanner view={view} />

      <div className="flex shrink-0 flex-wrap items-end justify-between gap-x-6 gap-y-4 border-b border-rule px-5 pb-5 pt-6">
        <div className="min-w-0 max-w-4xl">
          <div className="flex flex-wrap items-center gap-2">
            <SectionLabel n="04">Trace · FIG. {finding.id}</SectionLabel>
            <SeverityPill severity={finding.severity} />
            <Tag>{KIND_LABEL[finding.kind] ?? finding.kind}</Tag>
            <span className={`px-1.5 py-0.5 font-mono text-[12px] font-medium ${finding.severity === "high" ? "bg-mark text-white" : "border border-rule text-ink"}`}>
              {shortRef(finding.culprit)}
            </span>
          </div>
          <h1 className="display mt-3 text-[28px] sm:text-[38px]" title={finding.title}>
            {finding.title}
          </h1>
          {impact && (
            <p className={`mt-2 font-mono text-[14px] font-medium ${finding.severity === "high" ? "text-mark" : "text-ink"}`}>
              {impact.text} <span className="text-xs font-normal text-ink-2">· {impact.sub}</span>
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-col items-start gap-2 sm:items-end">
          <div className="flex flex-wrap gap-2">
            {finding.fix && Object.keys(finding.fix.edits).length > 0 && (
              <Button onClick={downloadOnly} disabled={fixing}>
                {fixing ? "Writing…" : "Only this fix"}
              </Button>
            )}
            {report.corrected_file && fixableCount(report) > 0 && (
              <Button kind="primary" href={api.downloadUrl(id)} download>
                Download corrected workbook
              </Button>
            )}
          </div>
          <span className="text-xs text-mark" role="alert">
            {fixError?.message}
          </span>
        </div>
      </div>

      <main className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)] gap-4 p-4 lg:grid-cols-[minmax(400px,2fr)_minmax(0,3fr)]">
        <Panel title="Trace: input → culprit → output" fig="FIG. A">
          <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-3">
            {finding.trace.length ? (
              <ol className="flex flex-col gap-3">
                {finding.trace.map((s, i) => (
                  <StepCard key={s.ref} step={s} index={i} culprit={finding.culprit} last={i === finding.trace.length - 1} />
                ))}
              </ol>
            ) : (
              <p className="text-xs text-ink-2">This finding comes from a static check; no experiment trace.</p>
            )}
            <div className="mt-4 space-y-2 border-t border-rule pt-3 text-[13.5px] leading-5">
              <p className="text-ink">{finding.explanation}</p>
              {rules.length > 0 && (
                <ul className="space-y-1 text-xs text-ink-2">
                  {rules.map((r) => (
                    <li key={r}>
                      <span className="font-semibold text-mark">✕</span> {r}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </Panel>

        <div className="grid min-h-0 min-w-0 grid-cols-[minmax(0,1fr)] grid-rows-[auto_auto_minmax(0,1fr)] gap-4">
          <Panel title="Around the culprit" fig="FIG. B">
            <MiniGrid cell={cell} error={cellError} finding={finding} />
          </Panel>
          <Panel title="Formula diff" fig="FIG. C">
            <FormulaDiff finding={finding} />
          </Panel>
          <Panel title="Impact by metric × period × scenario" fig="FIG. D">
            <ImpactTable finding={finding} report={report} />
          </Panel>
        </div>
      </main>
    </div>
  );
}
