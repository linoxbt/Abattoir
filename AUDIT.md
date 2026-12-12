# Audit status

Findings from the staff-level audit of 12 Dec 2026, and what was done about each. Severity is the
audit's. "Fixed" means the change is in and a test or reproduction shows the issue is gone.

## Critical

| ID | Issue | Status | Evidence |
|----|-------|--------|----------|
| S-1 | A 5 KB workbook could exhaust server memory (sparse cells, whole-sheet validations, zip bombs, DTDs) | Fixed | `ingest._check_zip` caps declared sizes, parts, cell entries and refuses DTDs before parsing; only stored cells are read; used range bounded (`MAX_USED_AREA`); validations clipped; `formulas` loads a clean copy. `tests/test_limits.py` |
| M-1 | Monthly models with date headers silently audited nothing ("No rule failed") | Fixed | Ingest records date cells; typed dates and `EDATE`/`EOMONTH`/`+n` step formulas are read as periods. An audit with no period header or no rules says so in its warnings ("nothing was tested ..."). `tests/test_layouts.py::test_date_headers_*`, `test_a_workbook_without_periods_says_nothing_was_tested` |
| B-1 | FY total columns between quarters gave false High findings and destructive fixes | Fixed | The header run is split by period size; longer periods (FY, H) become summary columns outside the series. Row patterns and fixes are computed in series coordinates, so the quarter after an FY column reads the previous quarter. `test_fy_total_columns_*`, `test_planted_hardcode_after_an_fy_column_*` |

## High

| ID | Issue | Status | Evidence |
|----|-------|--------|----------|
| M-2 | No Actual/Forecast row: I7 and I6 never ran | Fixed | Row patterns are compared across unmarked periods; a warning says actuals could not be told apart and the scenario switch was not checked against them. `test_row_patterns_are_checked_without_actual_forecast_markers` |
| M-3 | 120-rule cap silently dropped whole rule types | Fixed | Whole-model rules are always kept, row rules take turns by type, static checks have their own cap, and dropped rules are listed in a warning. `test_large_models_keep_every_rule_type_*` |
| M-4 | Unsupported functions became `#NAME?` and the audit carried on | Fixed | A `#NAME?` the file does not itself show refuses the audit, naming the function. `test_functions_no_engine_knows_are_refused` |
| B-2 | Narration number check gaps; other Gemini text unchecked | Fixed | Currency codes (`US$`, `USD`, `EUR` ...) and scale words (`million`, `bn`) are parsed, so glued numbers are checked; a written sign must match the evidence's sign; `understated`/`overstated`/`too high`/`too low` must match the measured direction. Gemini rule statements, rationales and the model title go through `safe_label` (one plain line, numbers from the workbook only, the statement names its row) with deterministic wording as the fallback. Checked live against the demo with Gemini: all three explanations still accepted. `tests/test_narration.py` |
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
| B-7 | Additivity assumed a total's lines move independently | Medium | Fixed | The total's change is compared with the change of all its lines. `test_date_headers_are_periods_*` (services = 30% of product) |
| B-8 | Growth-rate inputs treated as volumes | Medium | Fixed | A change word after the volume word ("Units growth") is a rate; "Growth customers" (a plan) is still a volume. `test_growth_rate_inputs_are_not_volumes` |
| B-9 | Rule errors counted as passes | Medium | Fixed | Errored rules carry `error` in the stream and report, show "!" (not ✓) in the UI, and are listed in a warning. `test_a_rule_that_crashes_is_reported_not_counted_as_passed` |
| B-10 | Fast engine differed from `formulas`/Excel (ROUND fudge, COUNT of numeric text); cross-check covered only the file's values | Medium | Fixed | ROUND family on 15 significant digits; strict numeric text (`1_000`, `inf` are `#VALUE!`); COUNT counts typed numeric text and logicals. The engine check also compares moved inputs and every scenario value. `EDATE`, `EOMONTH`, `DATE`, `YEAR`, `MONTH`, `DAY` added to the fast engine (cross-checked). `test_rounding_and_numeric_text_match_excel` |
| B-11 | Incomplete-total fix rewrote any total as a plain SUM | Medium | Fixed | Only a pure sum (SUM of same-column ranges or a + chain) is extended; anything else gets no automatic fix. `test_incomplete_total_fix_extends_a_pure_sum_only` |
| B-12 | Narrow key-metric and scenario-switch detection | Medium | Fixed | Labels are normalised ("Adjusted EBITDA ($000)" is EBITDA, "EBITDA margin" is not); the switch must be branched on by formulas (compared with literals, CHOOSE, SWITCH), numeric 1/2/3 switches included. `test_numeric_scenario_switches_are_found`, `test_a_drop_down_no_formula_branches_on_is_not_a_scenario`, `test_adjusted_metric_labels_are_key_metrics` |
| B-16 | Gemini call list order varied between runs | Medium | Fixed | Calls are listed by stage, narration calls by request key. |
| New | A fix priced on the `formulas` fallback engine crashed when building its trace (the patched engine had no graph) | High | Fixed | Found by the EDATE layout test. `test_date_headers_are_periods_and_the_short_sum_is_found[True]` |
