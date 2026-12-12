"""Command-line audit:  python -m abattoir demo/helio_model.xlsx [--seed N] [--json]"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time

from abattoir.config import get_settings
from abattoir.ingest import UnsupportedWorkbook
from abattoir.pipeline import run_stages_1_to_5


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m abattoir", description="Audit a financial-model .xlsx")
    parser.add_argument("file")
    parser.add_argument("--seed", type=int, help="override ABATTOIR_SEED")
    parser.add_argument("--max-experiments", type=int, help="override ABATTOIR_MAX_EXPERIMENTS")
    parser.add_argument("--json", action="store_true", help="print failing rules as JSON")
    parser.add_argument("--quiet", action="store_true", help="only the summary")
    args = parser.parse_args(argv)

    settings = get_settings()
    overrides = {}
    if args.seed is not None:
        overrides["seed"] = args.seed
    if args.max_experiments is not None:
        overrides["max_experiments"] = args.max_experiments
    settings = dataclasses.replace(settings, **overrides)

    t0 = time.perf_counter()
    try:
        state = run_stages_1_to_5(args.file, settings=settings)
    except UnsupportedWorkbook as e:
        print("Unsupported workbook:", file=sys.stderr)
        for r in e.reasons:
            print(f"  - {r}", file=sys.stderr)
        return 2
    elapsed = time.perf_counter() - t0
    mm, stats = state.model_map, state.stats
    failed = state.failed_rules()

    if args.json:
        print(json.dumps([{"id": inv.id, "type": inv.type.value, "statement": inv.statement,
                           "static": [v.model_dump() for v in res.static_violations],
                           "experiments_failed": res.experiments_failed,
                           "violating_cells": sorted({v.ref for e in res.failed_experiments for v in e.violations}
                                                     | {v.ref for v in res.static_violations})}
                          for inv, res in failed], indent=2, default=str))
        return 0

    print(f"{state.book.file_name}  sha256 {state.book.sha256[:12]}  engine {state.engine.name}")
    print(f"map ({mm.source}): {len(mm.line_items)} line items, {len(mm.periods)} periods, "
          f"scenario {mm.scenario_selector} {mm.scenario_values}")
    by_type: dict[str, int] = {}
    for inv in state.invariants:
        by_type[inv.code] = by_type.get(inv.code, 0) + 1
    print(f"rules: {len(state.invariants)}  ({', '.join(f'{k}x{v}' for k, v in sorted(by_type.items(), key=lambda kv: int(kv[0][1:])))})")
    print(f"experiments: {stats.experiments_run} run, {stats.experiments_failed} failed, "
          f"{stats.rate_per_s:,.0f}/s; total {elapsed:.2f}s")
    for w in state.warnings:
        print(f"warning: {w}")
    print(f"\nfailing rules: {len(failed)}")
    if not args.quiet:
        for inv, res in failed:
            cells = sorted({v.ref for v in res.static_violations}
                           | {v.ref for e in res.failed_experiments for v in e.violations})
            print(f"  {inv.id} [{inv.code} {inv.type.value}] {inv.statement}")
            print(f"      static violations: {len(res.static_violations)}; "
                  f"experiments failed {res.experiments_failed}/{res.experiments_run}")
            print(f"      cells: {', '.join(cells[:10])}{' ...' if len(cells) > 10 else ''}")
            sample = (res.static_violations or [v for e in res.failed_experiments[:1] for v in e.violations])[:1]
            for v in sample:
                print(f"      e.g. {v.ref}: {v.detail} (observed {v.observed!r}, expected {v.expected!r})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
