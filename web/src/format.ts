// Display formatting only: every value formatted here was computed by the engine.

const moneyFormats = new Map<string, Intl.NumberFormat>();

export function money(v: number | null | undefined, currency = "USD", signed = false): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "n/a";
  let f = moneyFormats.get(currency);
  if (!f) {
    try {
      f = new Intl.NumberFormat("en-US", { style: "currency", currency, maximumFractionDigits: 0 });
    } catch {
      f = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
    }
    moneyFormats.set(currency, f);
  }
  const s = f.format(Math.abs(v));
  if (v < 0) return `-${s}`;
  return signed && v > 0 ? `+${s}` : s;
}

export function num(v: number | string | boolean | null | undefined, digits = 2): string {
  if (v === null || v === undefined) return "";
  if (typeof v !== "number") return String(v);
  if (!Number.isFinite(v)) return String(v);
  const abs = Math.abs(v);
  if (abs !== 0 && abs < 1) return v.toLocaleString("en-US", { maximumSignificantDigits: 4 });
  return v.toLocaleString("en-US", { maximumFractionDigits: abs >= 1000 ? 0 : digits });
}

export function signed(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "n/a";
  const s = num(v);
  return v > 0 ? `+${s}` : s;
}

export function pct(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "";
  return `${(v * 100).toFixed(1)}%`;
}

export function count(v: number): string {
  return v.toLocaleString("en-US");
}

export function seconds(v: number): string {
  return v < 10 ? `${v.toFixed(1)}s` : `${Math.round(v)}s`;
}

export function shortRef(ref: string): string {
  return ref.replace(/^'(.*)'!/, "$1!");
}

export const KIND_LABEL: Record<string, string> = {
  short_range: "Short SUM range",
  incomplete_total: "Incomplete total",
  invisible_hardcode: "Hard-coded value",
  hardcode: "Hard-coded value",
  scenario_leak: "Scenario leak",
  pattern_break: "Pattern break",
  rollup_range: "Roll-up range",
  sign_violation: "Sign violation",
  wrong_direction: "Wrong direction",
  broken_link: "Broken link",
  balance_break: "Balance break",
  declared_break: "Declared one-off",
  other: "Rule failure",
};

export const TYPE_LABEL: Record<string, string> = {
  additivity: "additivity",
  period_rollup: "roll-up",
  monotonicity: "monotonicity",
  homogeneity: "homogeneity",
  sensitivity_propagation: "propagation",
  scenario_isolation: "scenario",
  row_consistency: "row pattern",
  range_completeness: "range",
  sign_range: "sign",
  balance_identity: "balance",
};
