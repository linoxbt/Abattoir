import type { ReactNode } from "react";
import type { Severity } from "../api";

/** Registration marks at a box's four corners, as on a drawing sheet. The parent must be `relative`. */
export function Crosshairs({ tone = "cobalt" }: { tone?: "cobalt" | "white" | "mark" }) {
  const color = tone === "white" ? "text-white/50" : tone === "mark" ? "text-mark/70" : "text-cobalt/45";
  const at = ["-left-[5px] -top-[7px]", "-right-[5px] -top-[7px]", "-left-[5px] -bottom-[7px]", "-right-[5px] -bottom-[7px]"];
  return (
    <>
      {at.map((pos) => (
        <span key={pos} aria-hidden className={`pointer-events-none absolute ${pos} select-none font-mono text-[12px] leading-none ${color}`}>
          +
        </span>
      ))}
    </>
  );
}

export function SeverityPill({ severity }: { severity: Severity }) {
  const styles: Record<Severity, string> = {
    high: "bg-mark text-white border-mark",
    medium: "bg-amber text-ink border-amber",
    low: "bg-transparent text-ink-2 border-rule",
    info: "bg-transparent text-faint border-rule",
  };
  return (
    <span className={`inline-flex items-center rounded-[3px] border px-1.5 py-px font-mono text-[10px] font-medium uppercase tracking-[0.08em] ${styles[severity]}`}>
      {severity}
    </span>
  );
}

export function Tag({ children, tone = "plain" }: { children: ReactNode; tone?: "plain" | "accent" | "llm" }) {
  const tones = {
    plain: "border-rule text-ink-2",
    accent: "border-mark/50 text-mark",
    llm: "border-cobalt/40 bg-cobalt-wash text-cobalt",
  };
  return (
    <span className={`inline-flex shrink-0 items-center rounded-[3px] border px-1.5 font-mono text-[10px] leading-4 ${tones[tone]}`}>
      {children}
    </span>
  );
}

/** A numbered section marker: a small square with the number, then the label, in cobalt mono caps. */
export function SectionLabel({ n, children, tone = "cobalt" }: { n?: string; children: ReactNode; tone?: "cobalt" | "white" }) {
  const c = tone === "white" ? "text-white/80 border-white/50" : "text-cobalt border-cobalt/50";
  return (
    <p className={`label flex items-center gap-2 ${tone === "white" ? "text-white/80" : "text-cobalt"}`}>
      {n && <span className={`grid h-5 min-w-5 place-items-center border px-1 text-[10px] ${c}`}>{n}</span>}
      <span>{children}</span>
    </p>
  );
}

/** One key/value line of a spec table: mono caps key on the left, value on the right. */
export function Spec({ k, children, tone }: { k: string; children: ReactNode; tone?: "mark" | "cobalt" }) {
  const v = tone === "mark" ? "text-mark" : tone === "cobalt" ? "text-cobalt" : "text-ink";
  return (
    <div className="flex items-baseline justify-between gap-4 border-t border-rule-2 py-1.5 first:border-t-0">
      <dt className="label shrink-0 text-faint">{k}</dt>
      <dd className={`min-w-0 truncate text-right text-[13px] font-medium ${v}`}>{children}</dd>
    </div>
  );
}

export function Panel({
  title,
  right,
  children,
  className = "",
  fig,
}: {
  title?: ReactNode;
  right?: ReactNode;
  children: ReactNode;
  className?: string;
  fig?: string;
}) {
  return (
    <section className={`relative flex min-h-0 flex-col border border-rule bg-sheet ${className}`}>
      <Crosshairs />
      {title !== undefined && (
        <header className="flex h-10 shrink-0 items-center justify-between gap-3 border-b border-rule px-3.5">
          <h2 className="label flex min-w-0 items-center gap-2 text-ink">
            {fig && <span className="text-cobalt">{fig}</span>}
            <span className="truncate">{title}</span>
          </h2>
          {right}
        </header>
      )}
      {children}
    </section>
  );
}

export function Button({
  children,
  onClick,
  href,
  kind = "secondary",
  disabled,
  download,
}: {
  children: ReactNode;
  onClick?: () => void;
  href?: string;
  kind?: "primary" | "secondary" | "ghost" | "accent" | "inverse";
  disabled?: boolean;
  download?: boolean;
}) {
  const kinds = {
    primary: "bg-cobalt text-white border-cobalt hover:bg-cobalt-deep hover:border-cobalt-deep",
    secondary: "bg-sheet text-ink border-rule hover:border-cobalt hover:text-cobalt",
    ghost: "bg-transparent text-ink-2 border-transparent hover:text-cobalt",
    accent: "bg-amber text-ink border-amber hover:brightness-95",
    inverse: "bg-transparent text-white border-white/50 hover:border-white hover:bg-white/10",
  };
  const cls = `inline-flex h-10 shrink-0 items-center justify-center gap-2 whitespace-nowrap rounded-[4px] border px-4 text-[14px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${kinds[kind]}`;
  if (href) {
    return (
      <a className={cls} href={href} download={download}>
        {children}
      </a>
    );
  }
  return (
    <button type="button" className={cls} onClick={onClick} disabled={disabled}>
      {children}
    </button>
  );
}

/** The mark: a cobalt registration square with a red point inside: the one cell that is wrong. */
export function Mark({ size = 26, inverse = false }: { size?: number; inverse?: boolean }) {
  const line = inverse ? "#ffffff" : "#1e3fe0";
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden>
      <rect x="3" y="3" width="26" height="26" fill="none" stroke={line} strokeWidth="2" />
      <path d="M16 0v7M16 25v7M0 16h7M25 16h7" stroke={line} strokeWidth="2" />
      <rect x="12" y="12" width="8" height="8" fill="#d4291c" />
    </svg>
  );
}

export function Logo({ inverse = false }: { inverse?: boolean }) {
  return (
    <a href="#/" className="flex items-center gap-2.5" aria-label="Abattoir home">
      <Mark inverse={inverse} />
      <span className={`font-display text-[19px] font-semibold tracking-[-0.03em] ${inverse ? "text-white" : "text-ink"}`}>Abattoir</span>
    </a>
  );
}

export function TopBar({ children, inverse = false }: { children?: ReactNode; inverse?: boolean }) {
  return (
    <header
      className={`flex h-14 shrink-0 items-center justify-between gap-4 border-b px-5 ${
        inverse ? "border-white/20 text-white/80" : "border-rule bg-paper/90 text-ink-2"
      }`}
    >
      <Logo inverse={inverse} />
      <div className="flex min-w-0 items-center gap-3 text-sm">{children}</div>
    </header>
  );
}

export function ErrorBox({ message, details }: { message: string; details?: string[] }) {
  return (
    <div role="alert" className="relative border border-mark/50 bg-mark-wash p-4 text-sm">
      <Crosshairs tone="mark" />
      <p className="font-medium text-mark-deep">{message}</p>
      {details && details.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-5 font-mono text-xs text-mark-deep/80">
          {details.map((d) => (
            <li key={d}>{d}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
