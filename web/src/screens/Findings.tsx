import type { Finding, Report } from "../api";
import { api } from "../api";
import { Button, Crosshairs, ErrorBox, Panel, SectionLabel, SeverityPill, Tag, TopBar } from "../components/ui";
import { count, KIND_LABEL, seconds, shortRef } from "../format";
import { nothingTested, type AuditView } from "../useAudit";
import { go } from "../App";
import { ConnectionBanner, NothingTestedBanner } from "./Live";

/** Findings with a fix that writes at least one cell: the only reason to offer the corrected file. */
export function fixableCount(report: Report): number {
  return report.findings.filter((f) => f.fix && Object.keys(f.fix.edits).length).length;
}

export function impactLine(f: Finding): { text: string; sub: string } | null {
  const h = f.evidence.headline;
  if (!h) return null;
  const pct = h.abs_pct_display ? ` (${h.abs_pct_display})` : "";
  const where = f.latent
    ? `only under ${h.scenario}: the saved scenario is unaffected`
    : `in ${h.scenario}${h.scenario === f.evidence.saved_scenario ? ", as saved" : ""}`;
  return { text: `${h.period} ${h.metric} ${h.direction} by ${h.abs_delta_display}${pct}`, sub: where };
}

export function rulesBroken(f: Finding, report: Report): string[] {
  const byId = new Map(report.invariants.map((i) => [i.id, i]));
  return f.invariant_ids.map((id) => byId.get(id)?.statement).filter((s): s is string => Boolean(s));
}

function FindingCard({ f, report, id }: { f: Finding; report: Report; id: string }) {
  const impact = impactLine(f);
  const rules = rulesBroken(f, report);
  const h = f.evidence.headline;
  const muted = f.severity === "info" || f.severity === "low";
  const tone = f.severity === "high" ? "text-mark" : f.severity === "medium" ? "text-ink" : "text-ink-2";
  return (
    <article
      className={`relative flex min-h-0 flex-col border bg-sheet ${
        f.severity === "high" ? "border-mark/60" : f.severity === "medium" ? "border-amber" : "border-rule"
      } ${muted ? "opacity-85" : ""}`}
    >
      <Crosshairs tone={f.severity === "high" ? "mark" : "cobalt"} />
      <header className="flex h-10 shrink-0 items-center gap-2 border-b border-rule px-3.5">
        <span className="label text-cobalt">FIG. {f.id}</span>
        <SeverityPill severity={f.severity} />
        <Tag>{KIND_LABEL[f.kind] ?? f.kind}</Tag>
        <span
          className={`ml-auto inline-flex items-center gap-1.5 px-1.5 py-0.5 font-mono text-[12px] font-medium ${
            f.severity === "high" ? "bg-mark text-white" : "border border-rule text-ink"
          }`}
        >
          {shortRef(f.culprit)}
        </span>
      </header>
      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden px-4 py-3.5">
        <h3 className="line-clamp-2 font-display text-[19px] font-medium leading-snug tracking-[-0.02em]" title={f.title}>
          {f.title}
        </h3>
        {impact && h ? (
          <div className="flex flex-wrap items-end gap-x-4 gap-y-1">
            <p className={`display text-[40px] tabular-nums ${tone}`}>{h.abs_delta_display}</p>
            <div className="pb-1">
              <p className="font-mono text-[12px] font-medium text-ink">
                {h.period} {h.metric} {h.direction}
                {h.abs_pct_display ? ` (${h.abs_pct_display})` : ""}
              </p>
              <p className="font-mono text-[11px] text-ink-2">{impact.sub}</p>
            </div>
            <p className="sr-only">{impact.text}</p>
          </div>
        ) : (
          <p className="font-mono text-xs text-ink-2">
            {f.severity === "info" ? "Declared one-off: exempt from pattern rules" : f.fix ? "No measurable impact on key metrics" : "Not priced: no automatic fix"}
          </p>
        )}
        {rules.length > 0 && (
          <dl className="border-y border-rule">
            <div className="flex items-baseline gap-3 py-1.5">
              <dt className="label shrink-0 text-faint">Rule broken</dt>
              <dd className="line-clamp-1 min-w-0 text-[13px] text-ink">
                {rules[0]}
                {rules.length > 1 && <span className="text-faint"> (+{rules.length - 1} more)</span>}
              </dd>
            </div>
          </dl>
        )}
        <p className="line-clamp-3 text-[13.5px] leading-5 text-ink-2" title={f.explanation}>{f.explanation}</p>
        <div className="mt-auto flex flex-wrap items-center gap-3 pt-1">
          {f.trace.length > 0 || f.fix ? (
            <Button kind={f.severity === "high" ? "primary" : "secondary"} onClick={() => go(`/audit/${encodeURIComponent(id)}/finding/${encodeURIComponent(f.id)}`)}>
              Show trace →
            </Button>
          ) : null}
          {f.evidence.explanation_source && (
            <span className="label text-[9.5px] text-faint">
              {f.evidence.explanation_source === "llm" ? "explained by Gemini, numbers checked" : "template explanation"}
            </span>
          )}
        </div>
      </div>
    </article>
  );
}

export default function Findings({ id, view }: { id: string; view: AuditView }) {
  const report = view.report;
  if (!report) {
    return (
      <div className="grid-paper flex min-h-full flex-col">
        <TopBar />
        <ConnectionBanner view={view} />
        <main className="p-6">
          <h1 className="sr-only">Findings</h1>
          {view.status === "failed" && view.error ? (
            <ErrorBox message={view.error.message} details={view.error.details} />
          ) : view.status === "done" ? (
            <p className="text-sm text-ink-2" role="status">Loading the report…</p>
          ) : (
            <p className="text-sm text-ink-2">
              Audit still running.{" "}
              <a className="text-cobalt underline" href={`#/audit/${encodeURIComponent(id)}`}>
                Watch it live
              </a>
              .
            </p>
          )}
        </main>
      </div>
    );
  }

  const highs = report.findings.filter((f) => f.severity === "high").length;
  const fixable = fixableCount(report);
  const empty = nothingTested(report);
  const llm = report.engine?.llm ?? "none";
  const stats: [string, string][] = [
    ["rules", count(report.invariants.length)],
    ["recalculations", count(report.experiments_run)],
    ["failed", count(report.experiments_failed)],
    ["findings", `${report.findings.length} (${highs} high)`],
    ["time", seconds(report.duration_s)],
    ["explained by", llm === "none" ? "templates" : llm.replace(" → ", "→")],
  ];

  return (
    <div className="grid-paper flex min-h-full flex-col">
      <TopBar>
        <a className="label text-ink-2 hover:text-cobalt" href={`#/audit/${encodeURIComponent(id)}`}>
          ← live view
        </a>
        <span className="hidden truncate font-mono text-xs text-ink sm:inline">{report.file_name}</span>
      </TopBar>
      <div className="border-b border-rule">
        <div className="mx-auto flex w-full max-w-7xl flex-wrap items-end justify-between gap-6 px-5 pb-6 pt-7">
          <div className="min-w-0">
            <SectionLabel n="03">Findings · {report.file_name}</SectionLabel>
            <h1 className="display mt-3 text-[36px] sm:text-[52px]">
              {empty ? (
                <>
                  Nothing could be tested. <span className="text-amber">No verdict.</span>
                </>
              ) : report.findings.length === 0 ? (
                <>
                  No rule failed. <span className="text-cobalt">Evidence, not proof.</span>
                </>
              ) : (
                <>
                  {report.findings.length} {report.findings.length === 1 ? "finding" : "findings"}.{" "}
                  <span className={highs ? "text-mark" : "text-cobalt"}>
                    {highs ? `${highs} high, traced to the cell.` : "Each traced to the cell."}
                  </span>
                </>
              )}
            </h1>
          </div>
          {report.corrected_file && fixable > 0 && (
            <Button kind="primary" href={api.downloadUrl(id)} download>
              Download corrected workbook
            </Button>
          )}
        </div>
        <dl className="mx-auto grid w-full max-w-7xl grid-cols-2 border-t border-rule sm:grid-cols-3 lg:grid-cols-6">
          {stats.map(([k, v]) => (
            <div key={k} className="border-b border-r border-rule px-5 py-3 lg:border-b-0">
              <dt className="label text-faint">{k}</dt>
              <dd className="mt-1 truncate font-mono text-[15px] font-medium text-ink">{v}</dd>
            </div>
          ))}
        </dl>
      </div>

      <main className="mx-auto w-full max-w-7xl flex-1 p-5">
        {empty ? (
          <NothingTestedBanner view={view} />
        ) : report.findings.length === 0 ? (
          <Panel>
            <div className="p-6">
              <h2 className="font-display text-[22px] font-medium tracking-[-0.02em]">No rule failed.</h2>
              <p className="mt-2 max-w-2xl text-sm text-ink-2">
                {count(report.invariants.length)} rules held across {count(report.experiments_run)} recalculations. That is
                evidence, not proof: Abattoir only tests the rules it could infer from the labels.
              </p>
            </div>
          </Panel>
        ) : (
          <div className="grid grid-cols-[minmax(0,1fr)] gap-5 md:grid-cols-2 xl:grid-cols-3">
            {report.findings.map((f) => (
              <FindingCard key={f.id} f={f} report={report} id={id} />
            ))}
          </div>
        )}
        {report.warnings.length > 0 && !empty && (
          <details className="mt-5 text-xs text-ink-2" open={report.findings.length === 0}>
            <summary className="label cursor-pointer text-ink-2 hover:text-cobalt">Audit notes ({report.warnings.length})</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5 font-mono">
              {report.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </details>
        )}
      </main>
    </div>
  );
}
