import { useEffect, useRef, useState, type DragEvent } from "react";
import { api, ApiError, type Health } from "../api";
import { Button, Crosshairs, ErrorBox, SectionLabel, Spec, TopBar } from "../components/ui";
import { go } from "../App";

const MAX_UPLOAD_BYTES = 5 * 1024 * 1024; // matches abattoir/ingest.py MAX_BYTES

// Revenue!F11:I16 of the Helio demo model as saved (Base scenario), from the formula engine. Total Revenue
// sums rows 11-13 only: API Add-on and Services revenue (rows 14-15) are left out. This is finding F-1.
const FIG_COLS = ["Q1 2026", "Q2 2026", "Q3 2026", "Q4 2026"];
const FIG_ROWS: { row: number; label: string; values: number[]; kind: "in" | "out" | "total" }[] = [
  { row: 11, label: "Starter revenue", values: [74170, 78621, 83338, 88338], kind: "in" },
  { row: 12, label: "Growth revenue", values: [121860, 131608, 142137, 153508], kind: "in" },
  { row: 13, label: "Enterprise revenue", values: [133650, 147015, 161717, 177888], kind: "in" },
  { row: 14, label: "API Add-on revenue", values: [33668, 36698, 40001, 43601], kind: "out" },
  { row: 15, label: "Services revenue", values: [75600, 79380, 83349, 87516], kind: "out" },
  { row: 16, label: "Total Revenue", values: [329680, 357244, 387191, 419734], kind: "total" },
];

function BlueprintFigure() {
  return (
    <figure className="relative w-full min-w-0 border border-white/30 bg-white/[0.04] p-4 sm:p-5">
      <Crosshairs tone="white" />
      <div className="mb-3 flex items-center justify-between gap-3">
        <span className="label text-white/70">Revenue sheet · Helio demo model</span>
        <span className="label hidden text-white/50 sm:inline">Base · as saved</span>
      </div>
      <div className="scroll-thin overflow-x-auto">
        <table className="w-full min-w-[420px] border-collapse font-mono text-[11.5px] text-white">
          <thead>
            <tr>
              <th className="w-7 border-b border-white/25 py-1.5 text-left font-normal text-white/40" />
              <th className="border-b border-white/25 py-1.5 text-left font-normal text-white/60">line</th>
              {FIG_COLS.map((c, i) => (
                <th key={c} className="border-b border-white/25 py-1.5 pl-2 text-right font-normal text-white/60">
                  <span className="text-white/35">{"FGHI"[i]} </span>
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {FIG_ROWS.map((r) => (
              <tr key={r.row} className={r.kind === "total" ? "border-t-2 border-white/60" : "border-t border-white/12"}>
                <td className="py-1.5 text-white/35">{r.row}</td>
                <td className={`whitespace-nowrap py-1.5 pr-2 font-sans text-[12.5px] ${r.kind === "out" ? "text-amber" : r.kind === "total" ? "font-semibold" : "text-white/85"}`}>
                  {r.label}
                  {r.kind === "out" && <span className="label ml-2 hidden whitespace-nowrap text-[9px] text-amber/90 xl:inline">not in total</span>}
                </td>
                {r.values.map((v, i) => (
                  <td key={i} className="py-1.5 pl-2 text-right tabular-nums">
                    {r.kind === "total" && i === 0 ? (
                      <span className="relative inline-block">
                        <span aria-hidden className="absolute -inset-x-2 -inset-y-1.5 rounded-full border-2 border-mark shadow-[0_0_0_3px_rgba(212,41,28,0.25)]" />
                        <span className="relative font-semibold">{v.toLocaleString("en-US")}</span>
                      </span>
                    ) : (
                      <span className={r.kind === "out" ? "text-amber" : r.kind === "total" ? "font-semibold" : "text-white/85"}>
                        {v.toLocaleString("en-US")}
                      </span>
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <figcaption className="mt-4 grid gap-3 border-t border-white/25 pt-3 sm:grid-cols-[auto_1fr] sm:items-start">
        <span className="inline-flex w-fit items-center gap-2 bg-mark px-2 py-1 font-mono text-[11px] text-white">
          <span className="h-1.5 w-1.5 rounded-full bg-white" /> Revenue!F16
        </span>
        <div className="font-mono text-[11.5px] leading-5 text-white/85">
          <p>
            <span className="text-white/50">formula </span>=SUM(F11:F13) <span className="text-white/50">· should be </span>=SUM(F11:F15)
          </p>
          <p className="text-white">
            FY2026 revenue understated by <span className="font-semibold text-amber">$479,813</span> (24.3%)
          </p>
        </div>
      </figcaption>
    </figure>
  );
}

const STAGES: { n: string; title: string; text: string; input: string; output: string; by: string }[] = [
  {
    n: "01",
    title: "Map",
    text: "Gemini reads the row labels and layout: line items, totals, periods, actuals and the scenario switch.",
    input: "Labels, layout",
    output: "Model map",
    by: "Gemini, checked",
  },
  {
    n: "02",
    title: "Rules",
    text: "Each label becomes a rule the numbers must obey: totals add up, actuals don't move with the scenario.",
    input: "Model map",
    output: "Testable rules",
    by: "Gemini + templates",
  },
  {
    n: "03",
    title: "Experiment",
    text: "Inputs are perturbed and the whole workbook recalculated, hundreds of times, to test every rule.",
    input: "Rules",
    output: "Pass / fail",
    by: "Formula engine",
  },
  {
    n: "04",
    title: "Trace & price",
    text: "Each failure is traced to one cell and priced by metric, period and scenario, with a corrected copy.",
    input: "Failures",
    output: "Findings, fixed .xlsx",
    by: "Engine; Gemini explains",
  },
];

export default function Start() {
  const [health, setHealth] = useState<Health | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [drag, setDrag] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth(null));
  }, []);

  const start = async (run: () => Promise<{ audit_id: string }>, label: string) => {
    if (busy !== null) return; // one submission at a time: a double click must not start two audits
    setBusy(label);
    setError(null);
    try {
      const { audit_id } = await run();
      go(`/audit/${encodeURIComponent(audit_id)}`);
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, (e as Error).message));
      setBusy(null);
    }
  };

  const onFile = (file: File | undefined) => {
    if (input.current) input.current.value = ""; // so choosing the same file again fires onChange
    if (!file) return;
    if (file.size > MAX_UPLOAD_BYTES) {
      setError(new ApiError(413, `${file.name} is ${(file.size / 1048576).toFixed(1)} MB; the limit is 5 MB.`));
      return;
    }
    void start(() => api.upload(file), "upload");
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDrag(false);
    onFile(e.dataTransfer.files?.[0]);
  };

  return (
    <div className="flex min-h-full flex-col">
      {/* 01 · Hero on the cobalt sheet */}
      <section className="grid-cobalt text-white">
        <TopBar inverse>
          {health && (
            <span className="label hidden text-white/75 sm:inline">
              {health.llm_enabled ? `Gemini · ${health.model}` : "Gemini off · heuristic mode"}
            </span>
          )}
          <button
            type="button"
            onClick={() => document.getElementById("mcp")?.scrollIntoView({ behavior: "smooth" })}
            className="label rounded-[3px] border border-white/40 px-2 py-1 text-white/85 hover:border-white"
          >
            MCP
          </button>
        </TopBar>
        <div className="mx-auto grid w-full max-w-6xl gap-10 px-5 pb-14 pt-10 sm:px-8 lg:grid-cols-[1fr_1.1fr] lg:items-center lg:gap-12 lg:pb-20 lg:pt-16">
          <div className="min-w-0">
            <SectionLabel n="01" tone="white">
              Spreadsheet audit by experiment
            </SectionLabel>
            <h1 className="display mt-5 text-[44px] text-white sm:text-[60px] xl:text-[70px]">
              We don&rsquo;t read your spreadsheet. <span className="text-amber">We interrogate it.</span>
            </h1>
            <p className="mt-6 max-w-xl text-[16px] leading-relaxed text-white/80">
              Abattoir turns your model&rsquo;s labels into rules, tests them with real recalculations, traces every
              broken rule to the one cell that caused it and prices the error in dollars. Then it writes the fix.
            </p>
            <div className="mt-8 flex flex-wrap items-center gap-3">
              <Button kind="accent" onClick={() => start(() => api.startDemo("buggy"), "demo")} disabled={busy !== null}>
                {busy === "demo" ? "Starting…" : "Audit the demo model"}
              </Button>
              <a
                className="inline-flex h-10 items-center rounded-[4px] border border-white/45 px-4 text-[14px] font-medium text-white hover:border-white hover:bg-white/10"
                href="/api/demo-model?variant=buggy"
                download
              >
                Download demo .xlsx
              </a>
              <a className="text-[13px] text-white/75 underline decoration-white/40 underline-offset-4 hover:text-white" href="/api/demo-model?variant=clean" download>
                clean version
              </a>
            </div>
            <p className="label mt-6 text-white/55">12-quarter SaaS model · 3 scenarios · 4 sheets · 3 planted errors</p>
          </div>
          <BlueprintFigure />
        </div>
      </section>

      {/* 02 · Method */}
      <section className="grid-paper border-b border-rule">
        <div className="mx-auto w-full max-w-6xl px-5 py-16 sm:px-8 lg:py-20">
          <div className="flex flex-wrap items-end justify-between gap-6">
            <div>
              <SectionLabel n="02">Method</SectionLabel>
              <h2 className="display mt-4 text-[40px] sm:text-[56px]">
                Four stages. <span className="text-cobalt">Every number recalculated.</span>
              </h2>
            </div>
            <p className="max-w-sm text-[15px] leading-relaxed text-ink-2">
              The language model never produces a number. Every figure is the difference between two recalculations,
              and an explanation that cites a number the engine did not compute is rejected.
            </p>
          </div>
          <ol className="mt-12 grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
            {STAGES.map((s) => (
              <li key={s.n} className="relative flex flex-col border border-rule bg-sheet p-5">
                <Crosshairs />
                <span className="label text-cobalt">ST-{s.n}</span>
                <h3 className="mt-6 font-display text-[24px] font-medium tracking-[-0.03em]">{s.title}</h3>
                <p className="mt-2 flex-1 text-[14px] leading-relaxed text-ink-2">{s.text}</p>
                <dl className="mt-5 border-t border-rule pt-1">
                  <Spec k="Input">{s.input}</Spec>
                  <Spec k="Output">{s.output}</Spec>
                  <Spec k="By" tone="cobalt">{s.by}</Spec>
                </dl>
              </li>
            ))}
          </ol>
        </div>
      </section>

      {/* 03 · Your model */}
      <section className="grid-paper border-b border-rule">
        <div className="mx-auto grid w-full max-w-6xl gap-10 px-5 py-16 sm:px-8 lg:grid-cols-[1fr_1.15fr] lg:py-20">
          <div>
            <SectionLabel n="03">Your model</SectionLabel>
            <h2 className="display mt-4 text-[40px] sm:text-[56px]">
              Bring your own. <span className="text-cobalt">Get the cell and the dollar figure.</span>
            </h2>
            <dl className="mt-8 border-t border-rule">
              <div className="border-b border-rule py-3">
                <dt className="label text-cobalt">Supported</dt>
                <dd className="mt-1 text-[14px] leading-relaxed text-ink-2">
                  SUM, AVERAGE, MIN, MAX, IF, IFERROR, AND/OR, ROUND, SUMPRODUCT, arithmetic, cross-sheet references, named
                  ranges, data-validation scenario switches.
                </dd>
              </div>
              <div className="border-b border-rule py-3">
                <dt className="label text-faint">Not supported</dt>
                <dd className="mt-1 text-[14px] leading-relaxed text-ink-2">
                  Macros, INDIRECT, OFFSET, dynamic arrays, LET/LAMBDA, volatile functions (RAND, NOW, TODAY), external
                  links. Unsupported workbooks are refused with every reason listed, never guessed at.
                </dd>
              </div>
            </dl>
          </div>
          <div className="flex min-w-0 flex-col gap-4">
            <div
              role="button"
              tabIndex={0}
              aria-disabled={busy !== null}
              aria-label="Upload an .xlsx workbook"
              onClick={() => busy === null && input.current?.click()}
              onKeyDown={(e) => {
                if (e.key !== "Enter" && e.key !== " ") return;
                e.preventDefault(); // Space would otherwise scroll the page
                if (busy === null) input.current?.click();
              }}
              onDragOver={(e) => {
                e.preventDefault();
                setDrag(true);
              }}
              onDragLeave={() => setDrag(false)}
              onDrop={onDrop}
              className={`relative flex min-h-[260px] cursor-pointer flex-col items-center justify-center gap-4 border-2 border-dashed p-8 text-center transition-colors ${
                drag ? "border-cobalt bg-cobalt-wash" : "border-cobalt/35 bg-sheet hover:border-cobalt hover:bg-cobalt-wash/50"
              }`}
            >
              <Crosshairs />
              <input
                ref={input}
                type="file"
                accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                className="hidden"
                onChange={(e) => onFile(e.target.files?.[0])}
              />
              <span className="grid h-12 w-12 place-items-center border border-cobalt text-cobalt">
                <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden>
                  <path d="M10 15V4M5 9l5-5 5 5M3 17h14" fill="none" stroke="currentColor" strokeWidth="1.6" />
                </svg>
              </span>
              <div>
                <p className="font-display text-[24px] font-medium tracking-[-0.03em]">
                  {busy === "upload" ? "Checking workbook…" : "Upload .xlsx"}
                </p>
                <p className="mt-1 text-[14px] text-ink-2">Drop a financial model here, or click to choose. Up to 5 MB.</p>
              </div>
              <span className="label text-faint">Stored for the audit only · deleted after the retention period</span>
            </div>
            <div aria-live="polite">{error && <ErrorBox message={error.message} details={error.details} />}</div>
          </div>
        </div>
      </section>

      {/* 04 · For agents */}
      <section id="mcp" className="grid-cobalt text-white">
        <div className="mx-auto grid w-full max-w-6xl gap-10 px-5 py-16 sm:px-8 lg:grid-cols-[1fr_1fr] lg:items-center lg:py-20">
          <div>
            <SectionLabel n="04" tone="white">
              For agents
            </SectionLabel>
            <h2 className="display mt-4 text-[40px] text-white sm:text-[56px]">
              The same audit. <span className="text-amber">One tool call away.</span>
            </h2>
            <p className="mt-5 max-w-md text-[15px] leading-relaxed text-white/80">
              Abattoir is also an MCP server on this URL. Claude, Cursor or any agent can audit a workbook, explain a cell
              and apply fixes without opening this page.
            </p>
          </div>
          <div className="relative border border-white/30 bg-white/[0.05] p-5">
            <Crosshairs tone="white" />
            <p className="label text-white/60">Streamable HTTP endpoint</p>
            <p className="mt-1 break-all font-mono text-[15px] text-white">{`${window.location.origin}/mcp`}</p>
            <dl className="mt-5 border-t border-white/25 font-mono text-[12.5px]">
              {[
                ["audit_workbook", "audit an upload, a URL or the demo"],
                ["explain_cell", "formula, inputs, dependents, rules"],
                ["apply_fix", "write chosen fixes, return the file"],
                ["list_rules", "every rule the audit tested"],
              ].map(([k, v]) => (
                <div key={k} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 border-b border-white/15 py-2">
                  <dt className="text-amber">{k}</dt>
                  <dd className="text-white/70">{v}</dd>
                </div>
              ))}
            </dl>
          </div>
        </div>
      </section>

      <footer className="grid-paper border-t border-rule">
        <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-4 px-5 py-6 text-[13px] text-ink-2 sm:px-8">
          <span className="flex items-center gap-2">
            <span className="label text-cobalt">FIG. 00</span> We don&rsquo;t read your spreadsheet. We interrogate it.
          </span>
          <a className="label text-ink-2 hover:text-cobalt" href="https://github.com/linoxbt/Abattoir" rel="noreferrer" target="_blank">
            Source · MIT
          </a>
        </div>
      </footer>
    </div>
  );
}
