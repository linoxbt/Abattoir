"""Command-line audit:  python -m abattoir demo/helio_model.xlsx [--no-llm] [--seed N] [--json] [--rules]"""

from __future__ import annotations

import argparse
import sys
import textwrap
from pathlib import Path

from abattoir.audit import run_audit
from abattoir.config import get_settings
from abattoir.ingest import TooLarge, UnsupportedWorkbook


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m abattoir", description="Audit a financial-model .xlsx")
    parser.add_argument("file")
    parser.add_argument("--seed", type=int, help="override ABATTOIR_SEED")
    parser.add_argument("--max-experiments", type=int, help="override ABATTOIR_MAX_EXPERIMENTS")
    parser.add_argument("--no-llm", action="store_true", help="heuristic map, template rules and sentences only")
    parser.add_argument("--out", type=Path, help="directory for the corrected workbook and report.json")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    parser.add_argument("--rules", action="store_true", help="also list the failing rules")
    args = parser.parse_args(argv)

    try:
        out = run_audit(args.file, settings=get_settings(), use_llm=not args.no_llm, out_dir=args.out,
                        seed=args.seed, max_experiments=args.max_experiments)
    except (UnsupportedWorkbook, TooLarge) as e:
        print("Unsupported workbook:", file=sys.stderr)
        for r in getattr(e, "reasons", [str(e)]):
            print(f"  - {r}", file=sys.stderr)
        return 2
    r, state = out.report, out.state
    if args.json:
        print(r.model_dump_json(indent=1))
        return 0

    mm = r.model_map
    print(f"{r.file_name}  sha256 {r.file_sha256[:12]}  engine {r.engine.get('recalc')}  llm {r.engine.get('llm')}")
    print(f"map ({mm.source}): {len(mm.line_items)} line items, {len(mm.periods)} periods, "
          f"scenario {mm.scenario_selector} {mm.scenario_values}")
    by_type: dict[str, int] = {}
    for inv in r.invariants:
        by_type[inv.code] = by_type.get(inv.code, 0) + 1
    llm_rules = sum(1 for i in r.invariants if i.source == "llm")
    print(f"rules: {len(r.invariants)} ({llm_rules} from Gemini)  "
          f"({', '.join(f'{k}x{v}' for k, v in sorted(by_type.items(), key=lambda kv: int(kv[0][1:])))})")
    print(f"experiments: {r.experiments_run} real recalculations, {r.experiments_failed} failed; "
          f"total {r.duration_s:.1f}s")
    for w in r.warnings:
        print(f"note: {w}")

    print(f"\nfindings: {len(r.findings)}")
    for f in r.findings:
        print(f"\n  {f.id}  {f.severity.upper():6}  {f.title}")
        print(f"      culprit {f.culprit}" + (f" (+{len(f.cells) - 1} cells)" if len(f.cells) > 1 else "")
              + (f"; worst case {f.worst_scenario}" if f.worst_scenario else "") + ("; latent" if f.latent else ""))
        if f.fix:
            print(f"      fix: {f.fix.before} -> {f.fix.after}" + (f" (+{len(f.fix.edits) - 1} more)" if len(f.fix.edits) > 1 else ""))
        print(textwrap.indent(textwrap.fill(f.explanation, 96), "      "))
    print(f"\ncorrected workbook: {out.corrected_path}")

    if args.rules:
        print("\nfailing rules:")
        for inv, res in state.failed_rules():
            print(f"  {inv.id} [{inv.code} {inv.source}] {inv.statement} "
                  f"(static {len(res.static_violations)}, experiments failed {res.experiments_failed}/{res.experiments_run})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
