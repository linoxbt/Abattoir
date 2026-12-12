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
| S-2 | No rate limit, capacity race, unbounded Gemini spend | Fixed | Queue slots are reserved under the lock (`AuditManager.slot`); per-IP (12 per 10 min) and global (240 per hour) audit limits and a per-IP request limit (300 per minute) answer 429 with `Retry-After`; Gemini network calls capped per UTC day (`ABATTOIR_LLM_DAILY_CALLS`, default 1500) and narration asks Gemini about at most 8 findings. `tests/test_guards.py` |
| S-3 | Slow `file_url` server could hold threads indefinitely | Fixed | 30 s overall download deadline on top of 10 s connect/read timeouts; the download holds a queue slot, so slow servers count against capacity. `tests/test_guards.py::test_fetch_has_an_overall_deadline` |

## Medium and Low

| ID | Issue | Severity | Status | Evidence |
|----|-------|----------|--------|----------|
| S-4 | `file_url` DNS rebinding; proxy variables applied to user URLs | Medium | Fixed | The connection goes to the checked address with the real host in `Host` and SNI (certificate still verified); `trust_env=False`. `test_fetch_connects_to_the_checked_address_and_keeps_the_host_name` |
| S-5 | Multipart uploads read fully before the size check | Medium | Fixed | 413 on a declared `Content-Length` over the limit; the middleware counts streamed bytes and cuts the body off. `test_oversized_upload_is_refused_without_reading_it`, `test_streamed_upload_without_length_is_cut_off` |
| S-6 | Error messages echoed exception and Gemini text | Medium | Partly fixed | Fetch and Gemini errors now carry only the error type or HTTP code. API handler review is with the Medium batch. |
| B-17 (part) | MCP `apply_fix([])` applied every fix; MCP default of 2000 experiments ignored the server setting; LLM cache temp file shared between writers | Low | Fixed | `test_tool_errors_are_readable`; unique temp names |
| New | Concurrent first submissions raced on the data-dir write probe and could fall back to the repo directory (found by the capacity test) | Medium | Fixed | Unique probe names; root resolved once under the lock. `test_capacity_cannot_be_overrun_by_concurrent_submissions` |
