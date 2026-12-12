import { useEffect, useRef, useState, type DragEvent } from "react";
import { api, ApiError, type Health } from "../api";
import { Button, ErrorBox, TopBar } from "../components/ui";
import { go } from "../App";

const MAX_UPLOAD_BYTES = 5 * 1024 * 1024; // matches abattoir/ingest.py MAX_BYTES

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
      <TopBar>
        {health && (
          <span className="font-mono text-xs">
            {health.llm_enabled ? `Gemini ${health.model}` : "Gemini off: heuristic mode"}
          </span>
        )}
      </TopBar>

      <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col justify-center gap-10 px-6 py-12">
        <div className="max-w-3xl">
          <p className="mb-4 font-mono text-xs uppercase tracking-[0.2em] text-blood">Spreadsheet audit by experiment</p>
          <h1 className="text-4xl font-semibold leading-tight tracking-tight text-white sm:text-5xl">
            Your spreadsheet has a bug. We&rsquo;ll find the cell and the dollar figure.
          </h1>
          <p className="mt-5 max-w-2xl text-base leading-relaxed text-muted">
            Abattoir reads your model&rsquo;s labels, infers the rules it must obey, then perturbs inputs and
            recalculates the workbook hundreds of times. When a rule breaks, it traces the cell, prices the error in
            your model&rsquo;s currency and writes a corrected copy.
          </p>
        </div>

        <div className="grid gap-4 md:grid-cols-[1fr_1.2fr]">
          <div className="flex flex-col justify-between gap-6 rounded-md border border-line bg-panel p-6">
            <div>
              <h2 className="text-lg font-medium text-white">Helio Analytics demo model</h2>
              <p className="mt-2 text-sm leading-relaxed text-muted">
                A 12-quarter SaaS operating model with three scenarios, four sheets and planted errors. Download it and
                inspect it before you run the audit.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <Button kind="primary" onClick={() => start(() => api.startDemo("buggy"), "demo")} disabled={busy !== null}>
                {busy === "demo" ? "Starting…" : "Audit the demo model"}
              </Button>
              <a className="text-sm text-muted underline-offset-4 hover:text-text hover:underline" href="/api/demo-model?variant=buggy" download>
                Download demo .xlsx
              </a>
              <a className="text-sm text-muted underline-offset-4 hover:text-text hover:underline" href="/api/demo-model?variant=clean" download>
                clean version
              </a>
            </div>
          </div>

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
            className={`flex cursor-pointer flex-col items-center justify-center gap-3 rounded-md border border-dashed p-8 text-center transition-colors ${
              drag ? "border-blood bg-blood-deep/10" : "border-line bg-panel/40 hover:border-muted"
            }`}
          >
            <input
              ref={input}
              type="file"
              accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              className="hidden"
              onChange={(e) => onFile(e.target.files?.[0])}
            />
            <span className="grid h-10 w-10 place-items-center rounded-md border border-line font-mono text-muted">↑</span>
            <div>
              <p className="font-medium text-white">{busy === "upload" ? "Checking workbook…" : "Upload .xlsx"}</p>
              <p className="mt-1 text-sm text-muted">Drop a financial model here, or click to choose. Up to 5 MB.</p>
            </div>
          </div>
        </div>

        <div aria-live="polite">{error && <ErrorBox message={error.message} details={error.details} />}</div>

        <div className="grid gap-4 border-t border-line pt-6 text-xs leading-relaxed text-muted md:grid-cols-3">
          <p>
            <span className="text-text">Supported:</span> SUM, AVERAGE, MIN, MAX, IF, IFERROR, AND/OR, ROUND, SUMPRODUCT,
            arithmetic, cross-sheet references, named ranges, data-validation scenario switches.
          </p>
          <p>
            <span className="text-text">Not supported:</span> macros, INDIRECT, OFFSET, dynamic arrays, LET/LAMBDA,
            volatile functions (RAND, NOW, TODAY), external links. Unsupported workbooks are refused with every reason
            listed, never guessed at.
          </p>
          <p>
            <span className="text-text">For agents:</span> the same audit is an MCP server at{" "}
            <span className="font-mono text-text">/mcp</span> (audit_workbook, explain_cell, apply_fix, list_rules).
          </p>
        </div>
      </main>
    </div>
  );
}
