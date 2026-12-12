// Types mirror abattoir/models.py; only the fields the UI reads are declared.

export type Severity = "high" | "medium" | "low" | "info";

export interface Invariant {
  id: string;
  type: string;
  statement: string;
  targets: string[];
  source: "template" | "llm";
  rationale: string;
}

export interface TraceStep {
  ref: string;
  label: string | null;
  formula: string | null;
  base_value: number | null;
  perturbed_value: number | null;
  expected_delta: number | null;
  observed_delta: number | null;
  status: "ok" | "diverged" | "context";
}

export interface Impact {
  metric: string;
  period: string;
  scenario: string;
  current: number;
  corrected: number;
  delta: number;
  delta_pct: number | null;
}

export interface Fix {
  ref: string;
  before: string | number | null;
  after: string | number;
  kind: string;
  cells: string[];
  edits: Record<string, string | number>;
}

export interface Headline {
  metric: string;
  period: string;
  scenario: string;
  delta: number;
  direction: "overstated" | "understated";
  current_display: string;
  corrected_display: string;
  abs_delta_display: string;
  abs_pct_display: string | null;
}

export interface Finding {
  id: string;
  severity: Severity;
  title: string;
  invariant_ids: string[];
  culprit: string;
  cells: string[];
  kind: string;
  evidence: {
    headline?: Headline;
    problem?: string;
    fix_description?: string;
    fix_withheld?: string;
    line_item?: string;
    periods?: string;
    saved_scenario?: string;
    explanation_source?: string;
    [k: string]: unknown;
  };
  trace: TraceStep[];
  impacts: Impact[];
  fix: Fix | null;
  explanation: string;
  worst_scenario: string | null;
  latent: boolean;
}

export interface Report {
  audit_id: string;
  file_name: string;
  seed: number;
  model_map: {
    title: string;
    currency: string;
    periods: string[];
    scenario_selector: string | null;
    scenario_values: string[];
    source: string;
  };
  invariants: Invariant[];
  experiments_run: number;
  experiments_failed: number;
  duration_s: number;
  findings: Finding[];
  warnings: string[];
  engine: Record<string, string>;
  saved_scenario: string | null;
  corrected_file: string | null;
  llm_calls: { stage: string; model: string; cached: boolean; error: string | null }[];
}

export interface AuditSnapshot {
  audit_id: string;
  file_name: string;
  status: "queued" | "running" | "done" | "failed";
  stage: string | null;
  report: Report | null;
  error: { message: string; details: string[] } | null;
}

export interface CellLink {
  ref: string;
  label: string | null;
  value: number | string | boolean | null;
  formula: string | null;
}

export interface CellExplanation {
  ref: string;
  label: string | null;
  period: string | null;
  formula: string | null;
  value: number | string | boolean | null;
  precedents: CellLink[];
  dependents: CellLink[];
  row_neighbours: { ref: string; col_header: string | null; formula: string | null; value: number | string | boolean | null }[];
  rules: Invariant[];
  findings: string[];
}

export interface FixResult {
  applied: string[];
  skipped: Record<string, string>;
  file_name: string;
  download_url: string;
}

export interface Health {
  ok: boolean;
  version: string;
  model: string;
  llm_enabled: boolean;
}

export class ApiError extends Error {
  status: number;
  details: string[];
  constructor(status: number, message: string, details: string[] = []) {
    super(message);
    this.status = status;
    this.details = details;
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let r: Response;
  try {
    r = await fetch(path, init);
  } catch {
    throw new ApiError(0, "Cannot reach the Abattoir server. Check your connection and try again.");
  }
  if (!r.ok) {
    let body: { message?: string; details?: string[] } = {};
    try {
      body = await r.json();
    } catch {
      /* not JSON */
    }
    throw new ApiError(r.status, body.message ?? `${r.status} ${r.statusText}`, body.details ?? []);
  }
  return r.json() as Promise<T>;
}

const enc = encodeURIComponent;

export const api = {
  health: () => call<Health>("/api/health"),
  startDemo: (variant: "buggy" | "clean" = "buggy") =>
    call<{ audit_id: string }>("/api/audits", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ demo: true, variant }),
    }),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<{ audit_id: string }>("/api/audits", { method: "POST", body: form });
  },
  audit: (id: string) => call<AuditSnapshot>(`/api/audits/${enc(id)}`),
  cell: (id: string, ref: string) => call<CellExplanation>(`/api/audits/${enc(id)}/cells/${enc(ref)}`),
  fix: (id: string, findingIds: string[]) =>
    call<FixResult>(`/api/audits/${enc(id)}/fix`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ finding_ids: findingIds }),
    }),
  downloadUrl: (id: string, file?: string) =>
    `/api/audits/${enc(id)}/download${file ? `?file=${enc(file)}` : ""}`,
};
