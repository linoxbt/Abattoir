import type { Finding, Report } from "../api";
import { api } from "../api";
import { Button, ErrorBox, Panel, SeverityPill, Tag, TopBar } from "../components/ui";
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
  const muted = f.severity === "info" || f.severity === "low";
  return (
    <article
      className={`flex min-h-0 flex-col gap-2 overflow-hidden rounded-md border px-4 py-3 ${
        f.severity === "high" ? "border-blood/50 bg-panel" : "border-line bg-panel"
      } ${muted ? "opacity-80" : ""}`}
    >
      <div className="flex items-center gap-2">
        <SeverityPill severity={f.severity} />
        <span className="font-mono text-xs text-muted">{f.id}</span>
        <Tag>{KIND_LABEL[f.kind] ?? f.kind}</Tag>
        <span className="ml-auto font-mono text-sm text-text">{shortRef(f.culprit)}</span>
      </div>
      <h3 className="line-clamp-2 text-[15px] font-medium leading-snug text-white" title={f.title}>{f.title}</h3>
      {impact ? (
        <div>
          <p className={`font-mono text-sm font-semibold ${f.severity === "high" ? "text-red-300" : "text-text"}`}>{impact.text}</p>
          <p className="font-mono text-[11px] text-muted">{impact.sub}</p>
        </div>
      ) : (
        <p className="font-mono text-xs text-muted">
          {f.severity === "info" ? "Declared one-off: exempt from pattern rules" : f.fix ? "No measurable impact on key metrics" : "Not priced: no automatic fix"}
        </p>
      )}
      {rules.length > 0 && (
        <p className="line-clamp-1 text-xs leading-4 text-muted">
          <span className="text-text/80">Rule broken: </span>
          {rules[0]}
          {rules.length > 1 && <span className="text-muted/70"> (+{rules.length - 1} more)</span>}
        </p>
      )}
      <p className="line-clamp-3 text-[13px] leading-5 text-text/85" title={f.explanation}>{f.explanation}</p>
      <div className="mt-auto flex items-center gap-3">
        {f.trace.length > 0 || f.fix ? (
          <Button onClick={() => go(`/audit/${encodeURIComponent(id)}/finding/${encodeURIComponent(f.id)}`)}>
            Show trace →
          </Button>
        ) : null}
        {f.evidence.explanation_source && (
          <span className="font-mono text-[10px] text-muted/70">
            {f.evidence.explanation_source === "llm" ? "explained by Gemini, numbers checked" : "template explanation"}
          </span>
        )}
      </div>
    </article>
  );
}

export default function Findings({ id, view }: { id: string; view: AuditView }) {
  const report = view.report;
  if (!report) {
    return (
      <div className="flex h-full flex-col">
        <TopBar />
        <ConnectionBanner view={view} />
        <main className="p-6">
          <h1 className="sr-only">Findings</h1>
          {view.status === "failed" && view.error ? (
            <ErrorBox message={view.error.message} details={view.error.details} />
          ) : view.status === "done" ? (
            <p className="text-sm text-muted" role="status">Loading the report…</p>
          ) : (
            <p className="text-sm text-muted">
              Audit still running.{" "}
              <a className="underline" href={`#/audit/${encodeURIComponent(id)}`}>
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
    <div className="flex min-h-full flex-col lg:h-full lg:min-h-[680px]">
      <TopBar>
        <a className="text-xs hover:text-text" href={`#/audit/${encodeURIComponent(id)}`}>
          ← live view
        </a>
        <span className="truncate font-mono text-xs text-text">{report.file_name}</span>
      </TopBar>
      <h1 className="sr-only">Findings for {report.file_name}</h1>

      <div className="flex shrink-0 flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-line px-5 py-2.5">
        <dl className="flex min-w-0 flex-wrap gap-x-5 gap-y-1">
          {stats.map(([k, v]) => (
            <div key={k} className="flex items-baseline gap-1.5">
              <dt className="text-[10px] uppercase tracking-wider text-muted">{k}</dt>
              <dd className="font-mono text-sm text-text">{v}</dd>
            </div>
          ))}
        </dl>
        {report.corrected_file && fixable > 0 && (
          <Button kind="primary" href={api.downloadUrl(id)} download>
            Download corrected workbook
          </Button>
        )}
      </div>

      <main className="min-h-0 flex-1 overflow-y-auto p-3 scroll-thin">
        {empty ? (
          <NothingTestedBanner view={view} />
        ) : report.findings.length === 0 ? (
          <Panel>
            <div className="p-6">
              <h2 className="text-lg font-medium text-white">No rule failed.</h2>
              <p className="mt-2 max-w-2xl text-sm text-muted">
                {count(report.invariants.length)} rules held across {count(report.experiments_run)} recalculations. That is
                evidence, not proof: Abattoir only tests the rules it could infer from the labels.
              </p>
            </div>
          </Panel>
        ) : (
          <div
            className={`grid grid-cols-[minmax(0,1fr)] gap-3 md:grid-cols-2 ${
              report.findings.length <= 4 ? "md:h-full md:auto-rows-[minmax(0,1fr)]" : "md:auto-rows-[270px]"
            }`}
          >
            {report.findings.map((f) => (
              <FindingCard key={f.id} f={f} report={report} id={id} />
            ))}
          </div>
        )}
        {report.warnings.length > 0 && !empty && (
          <details className="mt-3 text-xs text-muted" open={report.findings.length === 0}>
            <summary className="cursor-pointer">Audit notes ({report.warnings.length})</summary>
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
