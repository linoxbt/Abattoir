import { useEffect, useReducer } from "react";
import { api, type AuditSnapshot, type Report, type Severity } from "./api";

// The UI state is a pure fold over the server's SSE events: nothing here advances on a timer, so
// every number on screen is one the engine reported (spec §12.2, "respect the demo's honesty").

export const STEPS = [
  { key: "parse", label: "Parse", stages: ["parse", "graph"] },
  { key: "map", label: "Map", stages: ["map"] },
  { key: "rules", label: "Rules", stages: ["rules"] },
  { key: "experiment", label: "Experiment", stages: ["experiment"] },
  { key: "localize", label: "Localize", stages: ["localize"] },
  { key: "price", label: "Price", stages: ["price"] },
  { key: "narrate", label: "Explain", stages: ["narrate"] },
  { key: "fix", label: "Fix", stages: ["fix"] },
] as const;

export type StageStatus = "pending" | "running" | "done";

export interface StageInfo {
  status: StageStatus;
  seconds: number;
  extra: Record<string, unknown>;
}

export interface RuleRow {
  id: string;
  type: string;
  statement: string;
  source: string;
  result?: { failed: boolean; error?: string | null; experiments: number; experiments_failed: number; static_violations: number };
}

export interface LiveFinding {
  id: string;
  severity: Severity;
  title: string;
  culprit: string;
  worst_delta: number | null;
  kind: string;
}

export interface AuditView {
  stages: Record<string, StageInfo>;
  rules: RuleRow[];
  ruleIndex: Record<string, number>;
  progress: { experiments: number; passed: number; failed: number; rate_per_s: number; rules_done: number; rules_total: number };
  map: { line_items: number; periods: number; scenario_selector: string | null; source: string } | null;
  findings: LiveFinding[];
  status: "connecting" | "queued" | "running" | "done" | "failed";
  /** True while the live connection is down and the server cannot be reached; cleared on recovery. */
  connectionLost: boolean;
  error: { message: string; details: string[] } | null;
  report: Report | null;
  fileName: string | null;
  elapsed: number;
}

const initial: AuditView = {
  stages: {},
  rules: [],
  ruleIndex: {},
  progress: { experiments: 0, passed: 0, failed: 0, rate_per_s: 0, rules_done: 0, rules_total: 0 },
  map: null,
  findings: [],
  status: "connecting",
  connectionLost: false,
  error: null,
  report: null,
  fileName: null,
  elapsed: 0,
};

type Action =
  | { type: "event"; event: string; data: Record<string, any> }
  | { type: "snapshot"; snap: AuditSnapshot }
  | { type: "connection"; lost: boolean }
  | { type: "reset" };

function reduce(s: AuditView, a: Action): AuditView {
  if (a.type === "reset") return initial;
  if (a.type === "connection") return s.connectionLost === a.lost ? s : { ...s, connectionLost: a.lost };
  if (a.type === "snapshot") {
    const { snap } = a;
    return {
      ...s,
      connectionLost: false,
      fileName: snap.file_name,
      report: snap.report ?? s.report,
      error: snap.error ?? s.error,
      status:
        snap.status === "done"
          ? "done"
          : snap.status === "failed"
            ? "failed"
            : snap.status === "queued" && s.status === "connecting"
              ? "queued"
              : s.status,
    };
  }
  const { event, data } = a;
  const elapsed = typeof data.t === "number" ? Math.max(s.elapsed, data.t) : s.elapsed;
  const base = { ...s, elapsed, connectionLost: false, status: s.status === "connecting" || s.status === "queued" ? ("running" as const) : s.status };
  switch (event) {
    case "stage": {
      const prev = s.stages[data.stage] ?? { status: "pending", seconds: 0, extra: {} };
      const { stage: _stage, status, seconds, t: _t, ...extra } = data;
      return {
        ...base,
        stages: {
          ...s.stages,
          [data.stage]: {
            status: status === "done" ? "done" : "running",
            seconds: typeof seconds === "number" ? seconds : prev.seconds,
            extra: { ...prev.extra, ...extra },
          },
        },
      };
    }
    case "map":
      return { ...base, map: data as AuditView["map"] };
    case "rule": {
      if (data.id in s.ruleIndex) return base;
      return {
        ...base,
        ruleIndex: { ...s.ruleIndex, [data.id]: s.rules.length },
        rules: [...s.rules, { id: data.id, type: data.type, statement: data.statement, source: data.source }],
      };
    }
    case "rule_result": {
      const i = s.ruleIndex[data.id];
      if (i === undefined) return base;
      const rules = s.rules.slice();
      rules[i] = { ...rules[i], result: data as RuleRow["result"] };
      return { ...base, rules };
    }
    case "progress":
      return { ...base, progress: data as AuditView["progress"] };
    case "finding":
      if (s.findings.some((f) => f.id === data.id)) return base;
      return { ...base, findings: [...s.findings, data as LiveFinding] };
    case "done":
      return { ...base, status: "done" };
    case "error":
      return { ...base, status: "failed", error: { message: data.message, details: data.details ?? [] } };
    default:
      return base;
  }
}

/** True when a finished audit tested nothing: "no findings" would then be a false all-clear (audit H2). */
export function nothingTested(report: Report | null): boolean {
  return !!report && (report.invariants.length === 0 || report.experiments_run === 0);
}

export function stepStatus(view: AuditView, stages: readonly string[]): StageInfo {
  const infos = stages.map((k) => view.stages[k]).filter(Boolean) as StageInfo[];
  if (infos.length === 0) return { status: "pending", seconds: 0, extra: {} };
  const allDone = infos.length === stages.length && infos.every((i) => i.status === "done");
  return {
    status: allDone ? "done" : "running",
    seconds: infos.reduce((a, i) => a + i.seconds, 0),
    extra: Object.assign({}, ...infos.map((i) => i.extra)),
  };
}

const EVENTS = ["stage", "map", "rule", "rule_result", "progress", "finding", "done", "error"];

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export function useAudit(id: string | null): AuditView {
  const [view, dispatch] = useReducer(reduce, initial);

  useEffect(() => {
    dispatch({ type: "reset" });
    if (!id) return;
    // `alive` turns false when the audit id changes or the screen unmounts: nothing from the old
    // stream, or from a request still in flight for it, may touch the new view (audit B-5).
    let alive = true;
    let closed = false;
    const send = (a: Action) => {
      if (alive) dispatch(a);
    };
    const es = new EventSource(`/api/audits/${encodeURIComponent(id)}/events`);

    const finish = async () => {
      if (closed) return;
      closed = true;
      es.close();
      // "done" arrives after the report is stored, but retry briefly anyway so a slow disk or a
      // proxy-buffered response never leaves the screen with "done" and no report (audit B-4).
      for (let attempt = 0; attempt < 5 && alive; attempt++) {
        try {
          const snap = await api.audit(id);
          send({ type: "snapshot", snap });
          if (snap.status !== "done" || snap.report) return;
        } catch (e) {
          if ((e as { status?: number }).status === 404 || attempt === 4) {
            send({ type: "event", event: "error", data: { message: (e as Error).message, details: [] } });
            return;
          }
        }
        await sleep(400 * 2 ** attempt);
      }
    };

    for (const name of EVENTS) {
      es.addEventListener(name, (ev) => {
        // The browser also fires a plain "error" Event on connection problems; ours carry data.
        if (!(ev instanceof MessageEvent) || !ev.data) return;
        let data: Record<string, any>;
        try {
          data = JSON.parse(ev.data);
        } catch {
          return;
        }
        send({ type: "event", event: name, data });
        if (name === "done" || name === "error") void finish();
      });
    }
    es.onerror = () => {
      if (closed) return;
      // The server closes the stream after done/error; if the audit is over, stop reconnecting.
      // Otherwise the browser keeps retrying, and the screen says the connection is lost (B-6).
      api
        .audit(id)
        .then((snap) => {
          send({ type: "snapshot", snap });
          if (snap.status === "done" || snap.status === "failed") void finish();
        })
        .catch((e: Error) => {
          if ((e as { status?: number }).status === 404) {
            closed = true;
            es.close();
            send({ type: "event", event: "error", data: { message: "This audit does not exist.", details: [] } });
          } else {
            send({ type: "connection", lost: true });
          }
        });
    };
    api
      .audit(id)
      .then((snap) => send({ type: "snapshot", snap }))
      .catch(() => undefined);
    return () => {
      alive = false;
      closed = true;
      es.close();
    };
  }, [id]);

  return view;
}
