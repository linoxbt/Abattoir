# Audit status

Findings from the staff-level audit of 12 Dec 2026, and what was done about each. Severity is the
audit's. "Fixed" means the change is in and a test or reproduction shows the issue is gone.

## Critical

| ID | Issue | Status | Evidence |
|----|-------|--------|----------|
| S-1 | A 5 KB workbook could exhaust server memory (sparse cells, whole-sheet validations, zip bombs, DTDs) | Fixed | `ingest._check_zip` caps declared sizes, parts, cell entries and refuses DTDs before parsing; only stored cells are read; used range bounded (`MAX_USED_AREA`); validations clipped; `formulas` loads a clean copy. `tests/test_limits.py` |
| M-1 | Monthly models with date headers silently audited nothing ("No rule failed") | Open | |
| B-1 | FY total columns between quarters gave false High findings and destructive fixes | Open | |

## High

| ID | Issue | Status | Evidence |
|----|-------|--------|----------|
| M-2 | No Actual/Forecast row: I7 and I6 never ran | Open | |
| M-3 | 120-rule cap silently dropped whole rule types | Open | |
| M-4 | Unsupported functions became `#NAME?` and the audit carried on | Open | |
| B-2 | Narration number check gaps; other Gemini text unchecked | Open | |
| B-3 | Reloaded audits showed zeros | Open | |
| S-2 | No rate limit, capacity race, unbounded Gemini spend | Open | |
| S-3 | Slow `file_url` server could hold threads indefinitely | Open | |

## Medium and Low

Tracked in the same way below as they are fixed.
