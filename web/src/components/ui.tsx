import type { ReactNode } from "react";
import type { Severity } from "../api";

export function SeverityPill({ severity }: { severity: Severity }) {
  const styles: Record<Severity, string> = {
    high: "bg-blood text-white border-blood",
    medium: "bg-blood-deep/40 text-red-200 border-blood/70",
    low: "bg-panel-2 text-muted border-line",
    info: "bg-transparent text-muted border-line",
  };
  return (
    <span
      className={`inline-flex items-center rounded border px-1.5 py-px font-mono text-[10px] font-semibold uppercase tracking-wider ${styles[severity]}`}
    >
      {severity}
    </span>
  );
}

export function Tag({ children, tone = "plain" }: { children: ReactNode; tone?: "plain" | "accent" | "llm" }) {
  const tones = {
    plain: "border-line text-muted",
    accent: "border-blood/60 text-red-300",
    llm: "border-sky-900 text-sky-300/80",
  };
  return (
    <span className={`inline-flex shrink-0 items-center rounded border px-1.5 font-mono text-[10px] leading-4 ${tones[tone]}`}>
      {children}
    </span>
  );
}

export function Panel({ title, right, children, className = "" }: { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`flex min-h-0 flex-col rounded-md border border-line bg-panel ${className}`}>
      {title !== undefined && (
        <header className="flex h-9 shrink-0 items-center justify-between border-b border-line px-3">
          <h2 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted">{title}</h2>
          {right}
        </header>
      )}
      {children}
    </section>
  );
}

export function Mono({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <span className={`font-mono ${className}`}>{children}</span>;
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
  kind?: "primary" | "secondary" | "ghost";
  disabled?: boolean;
  download?: boolean;
}) {
  const kinds = {
    primary: "bg-blood text-white hover:bg-red-500 border-blood",
    secondary: "bg-panel-2 text-text hover:border-muted border-line",
    ghost: "bg-transparent text-muted hover:text-text border-transparent",
  };
  const cls = `inline-flex h-9 shrink-0 items-center whitespace-nowrap justify-center gap-2 rounded-md border px-4 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${kinds[kind]}`;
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

export function Logo() {
  return (
    <a href="#/" className="flex items-center gap-2.5" aria-label="Abattoir home">
      <span className="grid h-6 w-6 place-items-center rounded-[5px] border-2 border-blood">
        <span className="h-2 w-2 bg-blood" />
      </span>
      <span className="font-mono text-sm font-semibold tracking-[0.25em] text-text">ABATTOIR</span>
    </a>
  );
}

export function TopBar({ children }: { children?: ReactNode }) {
  return (
    <header className="flex h-12 shrink-0 items-center justify-between gap-4 border-b border-line px-5">
      <Logo />
      <div className="flex min-w-0 items-center gap-3 text-sm text-muted">{children}</div>
    </header>
  );
}

export function ErrorBox({ message, details }: { message: string; details?: string[] }) {
  return (
    <div className="rounded-md border border-blood/60 bg-blood-deep/20 p-4 text-sm">
      <p className="font-medium text-red-200">{message}</p>
      {details && details.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-5 font-mono text-xs text-red-200/80">
          {details.map((d) => (
            <li key={d}>{d}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
