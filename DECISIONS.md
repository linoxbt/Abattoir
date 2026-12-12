# Decisions

Every deviation from the build spec (v1.0), and every "[verify]" item settled at
build time, one line of decision plus the evidence. Lino reviews this before
submission.

## Phase 0 — setup and smoke (Sat 12 Dec)

**D-001 · Phase plan file.** Added `PHASES.md` at the repo root (not in the §13 layout) to split §16 into eight build phases (0–7); §16's Phase 8 (submit) is manual.

**D-002 · Pinned versions.** Python 3.12.3. `formulas[excel]` 1.3.4, `openpyxl` 3.1.5, `networkx` 3.7, `numpy` 2.5.5, `pydantic` 2.14.4, `fastapi` 0.168.0, `uvicorn` 0.56.0, `google-genai` 3.9.0, `mcp` 2.3.0. All pinned in `requirements.txt` after `scripts/smoke_test.py` passed.

**D-003 · Gemini config shape and model id: settled (Sat 12 Dec, after the key arrived).** The installed `google-genai` 3.9.0 `GenerateContentConfig` has no `response_format` field (the §8.10 snippet). Structured output uses `response_mime_type="application/json"` + `response_json_schema=<pydantic JSON schema>`. Both `gemini-3.8-flash` and the fallback `gemini-3.5-flash-lite` are listed for the key and return valid JSON for the schema; the smoke test's Gemini check passes. Measured latency for one small structured call:

| Model | Latency (6 calls) | Notes |
|---|---|---|
| `gemini-3.8-flash`, default / `high` thinking | 9–47 s | ~300 thought tokens; intermittent **503 "high demand"** |
| `gemini-3.8-flash`, `low` thinking | 21–50 s | ~70 thought tokens: the wait is queueing, not thinking |
| `gemini-3.8-flash`, `minimal` thinking | — | 400: not supported for this model |
| `gemini-3.5-flash-lite` | 0.5 s | |

So in Phase 3 every Gemini call has a hard timeout and one retry on 503/429, then falls to `gemini-3.5-flash-lite`, then to the heuristic map / template rules / template sentences (§8.10). Responses are cached on disk keyed by (model, prompt, schema, file SHA-256), so a repeat audit of the same file is instant and identical; the report says when a cached answer was used. The key lives only in the environment (`GEMINI_API_KEY`; a gitignored `.env` locally, a Railway variable in production).

**D-004 · Recalculation engine: compiled evaluator, formulas as the reference oracle.** Measured on a 1,292-cell, demo-sized workbook:

| Engine | Recalcs/s (20 restricted outputs) | Experiments in 60 s |
|---|---|---|
| `formulas` `calculate(outputs=...)` | 3.7 | ~224 |
| `formulas` `compile(inputs, outputs)` | 5.4 | ~324 |
| Compiled-Python prototype, incremental | ~41,800 (1.3 ms for a full recalc) | far above the 1,000 target |

`formulas` evaluates about 0.3 ms per cell, so it cannot meet §8.5's ≥ 1,000 experiments in 60 s. Phase 2 therefore builds `abattoir/engine.py`. It parses each formula in the supported subset (§7.3: arithmetic, comparison, `&`, SUM, IF and a short list of common functions, cross-sheet refs, ranges, defined names) into a Python closure. It evaluates in topological order and recomputes only the descendants of the perturbed inputs. `formulas` stays in the product as the independent oracle:
- at audit start, the compiled engine's baseline must equal the `formulas` baseline on every formula cell (relative 1e-9);
- on any mismatch, or any function outside the compiled subset, the audit runs on `formulas` itself, with a warning and the true, smaller count;
- the golden test's independent recomputation (§9.4) uses `formulas`.

The prototype matched `formulas` on all 1,171 formula cells. Every experiment counted is a real recalculation by whichever engine ran (§0.1 rule 2). §5.2's process pool is no longer needed; audits run single-process.

**D-005 · formulas key spelling is load-bearing.** `formulas` *silently ignores* an input whose key is not spelled exactly as in the model (e.g. `'[f.xlsx]Assumptions'!B3` instead of `'[f.xlsx]ASSUMPTIONS'!B3`): no error, baseline values returned. Keys are only ever looked up through a map built from the baseline solution (§8.5), and the smoke test asserts the hazard so a library upgrade that changes it is noticed.

**D-006 · MCP mount and Host checking.** `mcp` 2.3.0 exposes `mcp.server.MCPServer`. Mounting `mcp.streamable_http_app()` at `/` *after* the FastAPI routes works as the spec describes: a second client lists and calls tools at `/mcp`, while `/api/health` and `/` still resolve (smoke check `mcp`). The SDK's default DNS-rebinding protection only accepts localhost `Host` headers, so a request to the deployed domain would get **421**. `create_app` passes explicit `TransportSecuritySettings` that allow localhost plus the host of `PUBLIC_BASE_URL`. **`PUBLIC_BASE_URL` must be set on the deployed service** (it is already in §13). Verified: public Host → 200, foreign Host → 421.

**D-007 · Library noise.** `formulas` 1.3.4 emits `SyntaxWarning`s on Python 3.12 and a tqdm progress bar on every load. Both are silenced in one place, `abattoir/formulas_compat.py`, and every module imports `formulas` from there.

**D-008 · Index without a frontend build.** `/` serves `web/dist/index.html` when it exists, else a small placeholder page, so the API and MCP surfaces are testable before Phase 4.

## Phase 1 — demo model (Sat 12 Dec)

**D-009 · B2's typed value is computed by the reference engine.** The Hosting COGS formula in P&L!H6 reads revenue, which B1 already understates, so "the value the formula returns in Base" is taken from a probe of the *buggy* model recalculated by `formulas`, not from a hand-written Python model. The generator then asserts that the constant equals the formula in Base and differs under both other scenarios, with Upside the worse case (§9.4).

**D-010 · 2025 S&M actuals are flat at the 180,000 base.** B3 replaces those constants with `=Assumptions!$B$22*ScenarioMult`, so in Base the buggy and clean models agree exactly. B3 therefore shows up only when the scenario changes, which is the behaviour §9.2 asks for. R&D and G&A actuals are also flat at their bases.

**D-011 · Deterministic files.** `make_demo_model.py` rewrites the zip with fixed entry timestamps and pins `dcterms:modified`, which openpyxl otherwise stamps with the wall clock on every save. Same code → byte-identical `.xlsx`, so the file SHA-256 (the LLM cache key, §8.10) is stable across Docker builds. `tests/test_demo_model.py` fails if the committed `demo/` files are stale.

**D-012 · Generator self-verification and an extra test file.** The generator recalculates both files with `formulas` and refuses to finish unless B1–B3, the decoy and the clean variant's stable actuals hold. `tests/test_demo_model.py` (not in §14's list) also checks that LibreOffice recalculates all 251 / 248 formula cells to the same values as `formulas`. Base-case headline: FY2025 revenue $1.45M; B1 understates FY2026 revenue by about $480k.

## Phase 2 — engine core (Sat 12 Dec)

**D-013 · Extra modules.** Besides §13's files, the core has `refs.py` (cell-reference helpers), `formula.py` (an Excel formula parser over openpyxl's tokenizer, with Excel precedence: `-2^2` is 4), `pipeline.py` (stages 1–5 as one function, so the CLI, API and tests share one path) and `__main__.py` (`python -m abattoir FILE`). The parser is what lets the compiled engine of D-004 exist and what static rules (I7, I8) read.

**D-014 · Volatile, dynamic and external functions are refused.** `RAND`, `RANDBETWEEN`, `NOW` and `TODAY` make a recalculation non-reproducible; `OFFSET`, `INDIRECT`, dynamic arrays (`FILTER`, `SORT`, `UNIQUE`, `SEQUENCE`, ...), `LET`/`LAMBDA` and `WEBSERVICE`/`RTD`/`CUBE*` make dependencies unknowable from the formula text, so the workbook is refused with every reason listed (§0.1 rule 5), rather than audited with false failures.

**D-015 · Period headers need 3 consecutive period columns, not 4.** Annual summary sheets (FY2025–FY2027) have three. I7 row consistency still needs at least 4 formulas of one period kind in a row before it judges a pattern.

**D-016 · I7 compares within a period kind against the row's majority pattern.** Actual and forecast cells legitimately differ (typed history vs. formulas), so each kind is checked on its own; B1 (`SUM(x11:x13)` in every forecast column) is therefore caught by I1 additivity and I8 range completeness, not I7, and `demo_expected.json` now says so. The pattern is the most common relative formula, not the first cell's, so a single odd cell is the one reported. The row's first period is exempt when the pattern rolls forward (reads the previous column of the same row), because an opening-balance cell has no previous period.

**D-017 · Unit-aware tolerance.** Values match within relative 1e-6 with an absolute floor of 0.005 for money and counts, and 1e-9 for percentages and ratios. A flat 0.005 floor hid nothing but produced a false I5 failure on a margin row (`P&L!J18`, Δ 0.0039).

**D-018 · I5 flags only silent cells *between* responders.** A row where Q1–Q3 respond and Q4 does not is a broken link; a row whose early periods ignore a driver that only starts later is not. Combined with three magnitudes per (rule, input) pair (`REPEATS = 3`), the demo audit runs ~1,550 real recalculations in about 1 s on the compiled engine.

**D-019 · A typed constant inside a formula row is not an assumption.** A number pasted over one cell of a row whose siblings of the same period kind are ≥ 75 % formulas (B2, `P&L!H6`) is excluded from the input lists, so experiments never perturb it as if it were a driver; I5 and I4 then catch it as a cell that does not respond.

**D-020 · Totals take their unit from what they add up.** "Total customers" counts, "Total revenue" is money, and only rows in the total's unit are its children. A "Units" row directly above the revenue lines is a driver, not part of Total Revenue; without this a correct model failed I1/I8.

**D-021 · Rule tests use a second, small fixture.** `tests/fixtures.py` builds a 4-sheet operating model with a balance sheet and an annual summary, and can plant one bug per invariant family (short SUM, pasted value, scenario leak, drifted formula, negative revenue, short roll-up, wrong sign, unbalanced balance sheet). `tests/test_rules.py` asserts the clean model fails nothing and each bug fails its invariant on the planted cell; it also asserts that on the demo every failing cell is a planted culprit or a dependency-graph descendant of one. `tests/test_engine.py` checks the compiled engine against Excel semantics and the `formulas` oracle cell by cell.


## Phase 3 — localize, price, fix, Gemini (Sat 12 Dec)

**D-022 · Severity, exactly.** *High*: a key metric moves ≥ 0.5 % in the scenario the file was saved in, **or the fix changes any actual-period value under any scenario** (this is how B3 is High although it is invisible in Base: §8.7's "any actual-period value changes" read as "under any scenario"). *Medium*: no impact as saved but some in another scenario (latent), or the cell failed under experiments; definite errors with no automatic fix (sign/range break, a driver moving the wrong way, an unbalanced balance sheet) are also Medium. *Low*: a pattern break with no measured impact. *Info*: a declared one-time row (the decoy). Implemented in `impact.py`, asserted by `tests/test_golden.py`.

**D-023 · Worst-case scenario and headline.** The worst case is the scenario with the largest fiscal-year swing; an exact tie (B3 is ±$108,000 under Upside/Downside because the multipliers are symmetric) goes to the scenario in which the error *flatters* EBITDA — Downside for B3, matching §9.4. The headline number is in the saved scenario when the error shows there (B1: FY2026 revenue understated by $479,813 as saved), else in the worst case; on the key metric closest downstream of the culprit (revenue for B1, gross profit for B2, EBITDA for B3); for the culprit's own fiscal year when affected.

**D-024 · Localization: culprits, roots and consequences.** Static checks name their own cell, so those cells are culprits; dynamic violations are reduced to roots (no violating cell upstream). A consequence (B2's silent gross-profit and EBITDA cells) belongs to the root whose *fix changes how that cell behaves in the failing experiment* — restoring H6's formula makes H8 respond, widening B1's total does not — with graph distance only as a tie-breaker. The balance identity is a symptom, merged into a culprit in the same column. Result on the demo: B1 owns I1+I8, B2 owns five I5 rules + I4, B3 owns I6, exactly `demo_expected.json`.

**D-025 · Fix pricing on a patched copy.** `patch.py` applies a fix's cell edits to an in-memory copy of the workbook and builds a separate compiled engine over it, so pricing never disturbs the audited engine (it falls back to writing a temp file for the `formulas` engine). The same edits drive the corrected `.xlsx`. The golden test re-applies every fix with openpyxl and recalculates with `formulas` to check each priced number independently, and re-audits the corrected workbook: zero High/Medium findings.

**D-026 · Gemini call policy (measured, see D-003).** 30 s timeout per call. The primary gets one retry on a quick 429/500/502/503; a timeout or a **504 "deadline expired"** is not repeated on the same model. After the primary fails once, the rest of that audit goes straight to `gemini-3.5-flash-lite` (logged as "skipped (failed earlier in this audit)"). The cache key is (file SHA-256, stage, prompt name, prompt version, exact prompt text) — the model is recorded in the entry, not the key, so a cached fallback answer is reused rather than re-asking a slow primary (§8.10 lists the model in the key; this is the deviation). Every call, its model, cache hit and fallback reason is in `report.llm_calls`.

**D-027 · Gemini map validation beyond §8.2.** Besides existence, same-sheet-or-read-by-formula and unit checks: a proposed total must **equal the sum of its proposed children in at least one period on the baseline**. B1's Total Revenue passes (its 2025 actuals add up); "Gross Profit = Hosting COGS + Support COGS", which Gemini proposed, never does and is sent back. Children with different periods (a yearly row "summing" quarterly rows) are rejected as roll-ups, which I2 already checks. Assumption cells are summarized with their column headers (one assumptions row mixes price, growth and churn), and inputs may be cells or row ids. Deterministic normalizations: a key metric uses the same-label row with the most periods; a "total" with no children is a metric; an input class Gemini leaves empty falls back to the heuristic list. Gemini never sees computed values.

**D-028 · Gemini rules that already fail wholesale are dropped.** Gemini may propose monotonicity and sign/range rules only. Each is type-checked, de-duplicated against the templates, and dry-run on the baseline; a rule violated on more than half of its targets *as saved* is a wrong belief about the model, not evidence (Gemini proposed "EBITDA margin is never negative" for a loss-making startup) and is dropped with a note. Real errors are local. With the remaining rules the clean variant still has zero High/Medium findings.

**D-029 · Narration is anchored, not just number-checked.** The number validator (§8.9) accepts a number only if it matches an evidence number at the precision shown, or appears verbatim in an evidence string (periods, formulas); cell references are not numbers. Because a first run produced a fluent but backwards explanation of B3, the evidence now also carries the auditor's own `problem` and `fix_description` sentences, which the prompt forbids contradicting, and a `direction` word with absolute amounts (no "understated by -$479,813"). Info findings use the template without a Gemini call. Explanations from Gemini are labelled `explanation_source: llm`, templates `template`.

**D-030 · Report determinism.** `AuditReport.deterministic_dump()` excludes `audit_id`, `created_at`, `duration_s`, `timings` and per-call latency; two runs with the same seed are byte-identical (tested without Gemini; with Gemini the cache makes repeat runs identical).

**D-031 · CLI runs the whole audit.** `python -m abattoir FILE [--no-llm] [--json] [--rules] [--out DIR]` prints findings with fixes and explanations and writes `<name>_abattoir.xlsx` plus `report.json` under `ABATTOIR_DATA_DIR/audits/<id>/` (falling back to `./data/` when that is not writable).

## Phase 4: API and UI

**D-032 · One orchestrator behind REST and MCP.** `orchestrator.AuditManager` runs audits in a bounded thread pool (2 running + 4 queued; beyond that `POST /api/audits` returns 429) and owns cell explanations and fix application, so the REST routes and the MCP tools return the same objects. Uploads are validated synchronously (`load_workbook`) before queueing, so unsupported and oversized files get 400/413 with every reason at once instead of a failed job. Each audit lives in `<data_dir>/audits/<id>/` (`source.xlsx`, `meta.json`, `report.json`, corrected workbooks); a job that is no longer in memory is reloaded from `report.json`, and `explain_cell` then rebuilds the graph from the stored file. Ids are 12 hex characters and are checked before touching the disk.

**D-033 · SSE is a replayable event log.** Every pipeline event is appended to the job's log with a sequence number (the SSE `id`) and `t` (seconds since the job started). `GET /events` replays the log and then streams new events, so a late or reconnecting client (`Last-Event-ID`) sees exactly what happened; the stream ends after `done` or `error`. Implemented with a plain `StreamingResponse` (100 ms poll of the in-memory log, 15 s keep-alive comments) rather than `sse-starlette`. Beyond §10 the stream also carries `rule_result` (pass/fail per rule, which drives the red rows on S2) and `stage` extras (counts per stage).

**D-034 · Extra endpoint: `POST /api/audits/{id}/fix`.** Mirrors the MCP `apply_fix` tool: writes a corrected copy with only the selected findings' fixes (`<name>_abattoir_F-1.xlsx`) and returns the key-metric impacts of those fixes **recalculated together** on one patched copy (`impacts_basis: "combined"`), since fixes can interact. For an audit reloaded from disk the per-finding impacts are returned instead and labelled `per_finding`. `GET /download?file=` serves only files in the audit's directory, never the uploaded source.

**D-035 · Stepper order follows the pipeline.** §12.1 lists "… Price, Fix, Explain"; the pipeline narrates before it writes the corrected file (the audit sheet in the workbook contains the explanations), so S2 shows Explain before Fix. "Parse" covers the parse and graph stages.

**D-036 · Findings order.** Cards are ordered by severity, then by the size of the headline impact, then by cell (the report's order), not purely by worst-case dollars: a High that misstates the saved scenario outranks a latent Medium with a bigger swing in another scenario.

**D-037 · UI.** React 19 + Vite 8 + Tailwind 4 + TypeScript, built to `web/dist` and served by FastAPI. Hash routes (`#/audit/<id>`, `/findings`, `/finding/<F-n>`) make every screen linkable and reload-safe without server routing. The screen state is a pure reducer over SSE events, so nothing on S2 moves without an engine event (no timers, no interpolated counters). The rule list has a "failed only" filter. Checked at 1280×720: S2 and S3 fit without page scrolling (panels scroll internally when a model has many rules or more than four findings).

## Phase 5: MCP and deploy

**D-038 · MCP tools share the REST orchestrator.** `audit_workbook`, `explain_cell`, `apply_fix` and `list_rules` (plus the resource `abattoir://audits/{id}/report`) call the same `AuditManager` as the web UI, return Pydantic models (structured content with output schemas) and carry the §11 annotations (`apply_fix` is not read-only but not destructive: it writes a new copy). Anticipated failures raise the SDK's `ToolError`, so the agent reads the reason (unsupported features, size, SSRF refusal) instead of a generic crash. `audit_workbook` waits up to 90 s, reports stage progress to clients that ask for it, and if the budget runs out returns `status: "running"` with the audit id and report URI instead of failing. Download links use `PUBLIC_BASE_URL`, else the request's Host header. Every summary includes the browser link `/#/audit/<id>/findings`, so an MCP-started audit can be shown on screen.

**D-039 · file_url SSRF guard.** https only, no credentials in the URL, every resolved address must be global unicast (loopback, private, link-local incl. 169.254.169.254, reserved, multicast and IPv4-mapped forms are refused), `localhost`/`.local`/`.internal` names refused, at most 2 redirects each re-checked, size enforced from Content-Length and again while streaming. Residual risk: DNS can change between the check and the connection (no IP pinning through an HTTP proxy); acceptable for a demo service with no internal network behind it. A response body that is a zip but whose URL has no extension is treated as `.xlsx` and then validated like any upload.

**D-040 · Container.** Two-stage Dockerfile (Node 22 builds `web/dist`; Python 3.12-slim runs uvicorn as a non-root user) with one worker process, because audits, their event logs and the Gemini cache live in that process (D-032). `/data` holds audits and the LLM cache; without a volume it is ephemeral, which only costs re-running an audit. Image ≈ 690 MB, demo audit 2.0 s without Gemini inside the container.

**D-041 · Deployed on Railway.** Project `abattoir`, one service built from this repo's Dockerfile on branch `claude/bold-hawking-i0zarb` (redeploys on push), public URL https://abattoir-production-131e8ff6.up.railway.app (MCP at `/mcp`). Variables: `GEMINI_API_KEY` (secret, set in Railway only), `PUBLIC_BASE_URL`, `PORT=8000`, `ABATTOIR_SEED`, model ids. No volume yet: audits and the Gemini cache reset on redeploy. `scripts/check_live.py <url>` is the Phase 5/6 checkpoint; first run on the live URL (12 Dec, 17:40 WAT): fresh demo audit 43.3 s wall (Gemini primary timed out and fell back, see D-026), B1–B3 found, 1,664 recalculations, 83 rules; clean variant 0 High/Medium in 15.6 s; a second client over MCP got the same three culprits in 3.3 s (cached Gemini answers).

## Phase 6: Harden

**D-042 · Persistent /data on Railway.** A volume is mounted at `/data` (audits and the Gemini cache survive redeploys, so a warmed demo stays instant for judges). Railway mounts volumes root-owned, so the image now starts as root only in `deploy/entrypoint.sh`, which chowns `/data` and `exec`s the server through `setpriv` as the unprivileged `abattoir` user (checked: PID 1 runs as uid 10001). Health check `/api/health` (120 s), app sleeping off, restart on failure (5 retries).

**D-043 · Phase 6 live results (12 Dec, ~18:00 WAT).** `check_live.py` on the redeployed service: all checks pass, including an uploaded workbook (400 recalcs) and an `.xlsm` refused with its reason. A fresh-cache demo audit took 13.1 s this time (43.3 s earlier, D-041: the difference is whether Gemini's primary times out); cached runs take ~2 s, so the warmed demo replays quickly. The number of rules varies between cold runs (79 vs 83) because Gemini's rule proposals vary; the planted findings and their dollar impacts do not. With a warm cache, the same seed gives the same report (D-030). Clean-browser pass of S1→S4 on the live URL at 1280×720: no console errors, and S2 and S3 fit without page scrolling.

## Phase 7: Media and submission content

**D-044 · Submission media are built from HTML and the live run.** The deck (`submission/src/deck.html` → `abattoir_deck.pdf`, 10 slides at 1920×1080) and the cover (`src/cover.html` → `abattoir_cover.png`) are rendered with Playwright by `scripts/render_submission.js`. The script fails on any slide overflow, so a text edit cannot silently clip a slide. The app screenshots on slides 5 and 6 come from the live deployment (`scripts/capture_screens.js`, audit `13cc50dfd7a0`). The MCP output on slide 7 is a real `audit_workbook` call from a separate client (audit `adcb8d02923b`). The negative-control numbers on slide 6 come from audit `e1ca411f9c44`.

**D-045 · Pitch claims checked against Appendix C.**
- The video opener no longer says "this model passed three reviews", which is untrue of a generated model. It now names the F-1 figure on screen.
- The one famous error story used (Reinhart–Rogoff, via Herndon, Ash & Pollin) was checked on the PERI working-paper page.
- The market slide uses the only figure that could be read at its source: USD 2.6B for cloud FP&A in 2025 (Custom Market Insights, 1 Jul 2026). It is framed as one slice of the market, not as the addressable market. Broader FP&A estimates ranged from about $2.6B to $11.7B in secondary listings and could not be checked at source, so they are not used.
- Pricing is shown as a model only, with no invented price points.
- The prior-research credit is Poon et al., *Information Technology & People* 27(4), 2014. Spec Appendix D gives 2013, which is the DOI's submission year.

## Phase 8: Submission

**D-046 · Audit-sheet text is written as text.** Opening the corrected workbook in LibreOffice for the demo video showed `0` where the "Abattoir Audit" sheet should read `=SUM(F11:F13)`. openpyxl saves any string that starts with `=` as a formula, so the before/after formula text was being evaluated on the audit sheet, and Excel would do the same. `fixer._as_text` now forces every text cell on that sheet to a string and adds Excel's quote prefix to formula-like text. This also stops labels from an uploaded file that start with `=`, `+`, `-` or `@` from becoming formulas (formula injection). A regression test reloads the file and asserts there are no formula cells on the audit sheet; it fails on the previous fixer.

**D-047 · The demo video is recorded by a script, in one real-time take.** `scripts/record_demo.sh` runs a headed Chromium and LibreOffice Calc on an Xvfb display and films the whole screen with ffmpeg (x11grab); `record_demo.js` drives the scenes and logs each caption against the same wall clock, and `assemble_demo.py` burns the captions in and writes an `.srt`. An earlier version recorded each scene with Playwright's per-page video and drifted 1–3 s against the captions, so it was replaced by the single take. Details that keep the take honest and clean: the audit is started on camera; the workbook in Calc is the file downloaded on camera; the MCP lines are printed as the live server returns them. There is no window manager on the virtual display, so `--kiosk` does nothing and browser fullscreen kept Chromium above Calc and showed an Esc toast; instead the browser window is moved up by the height of its tab strip so the page alone fills 1920×1080, and the script fails if the page is not exactly that size. Calc is started before Chromium so that opening the file takes about a second, then raised with xdotool. Chromium runs from a throwaway profile whose preferences turn off the download bubble. The video has a silent audio track and no narration; `submission/video_script.md` remains for a narrated take.

**D-048 · Deployments come from `main`.** The Railway service now builds from `main` instead of the work branch `claude/bold-hawking-i0zarb`. Work is done on the work branch and reaches the live URL only when `main` is fast-forwarded to it, so the deployment judges see changes only on purpose. `main` was fast-forwarded to `5cda562` on 12 Dec; the first build from `main` was that same commit.

**D-049 · Forwarded headers are trusted from any address, and nothing that matters depends on them.** Railway's edge proxy has no fixed address, so uvicorn keeps `--forwarded-allow-ips='*'`. To make that safe, links handed to clients (API download URLs, MCP results) come from `PUBLIC_BASE_URL`, or Railway's `RAILWAY_PUBLIC_DOMAIN` when it is unset, and fall back to the request's Host only for local hosts (`config.link_base`); per-client rate limits read the right-most `X-Forwarded-For` entry, the one Railway's edge writes. A forged Host header therefore cannot point download links at another site (audit S-8).

**D-050 · The image ships the committed demo workbooks instead of regenerating them at build (spec §15).** The generator is deterministic and `tests/test_demo_model.py::test_committed_demo_files_are_current` fails if the committed files differ from a fresh run, so the files in the image are the generator's output without adding the generator's run to every build. Recorded because spec §0.1 rule 7 asks for every deviation to be logged (audit M-9).

**D-051 · Uploads expire.** Uploaded models are confidential and were kept forever. Audits (upload, report, corrected copies, event log) are now deleted 72 hours after their last change (`ABATTOIR_RETENTION_HOURS`; 0 keeps them), the Gemini cache is kept under 200 MB (`ABATTOIR_LLM_CACHE_MAX_MB`) and to the same age, and each audit keeps at most 16 partial-fix files. Sweeps run at startup in the background and at most every 10 minutes on submission; running audits are never deleted. Links to an expired audit answer "not found" (audit M-7, S-7).

**D-052 · The image installs a hashed lock file and no test tools.** `requirements.txt` lists the direct dependencies; `requirements.lock` (from `scripts/lock.sh`, `uv pip compile --generate-hashes` for Linux x86-64, Python 3.12) pins all 71 packages with hashes, and the image runs `pip install --require-hashes --no-deps`. The lock matches the versions the test suite ran against. `pytest` moved to `requirements-dev.txt`. `defusedxml` is installed so openpyxl parses workbook XML with it. Both base images are pinned by digest (`python:3.12-slim`, `node:22-slim`; the node digest was read from the gcr.io mirror of Docker Hub because Docker Hub rate-limited the lookup; the python digests on both match). Logs go to stdout through `deploy/logging.json`, including the MCP SDK's, so the platform no longer tags startup lines as errors. Built and run locally: hashed install succeeded, stderr empty, server runs as the `abattoir` user, an audit survives a container restart (audit S-10, M-7, perf items 5 and 6).


**D-053 · Ranges written past the data are trimmed to the used area at load.** `SUM(A1:XFD1048576)` and `$B$1:$B$65536` are cut back to the largest used row and column over all sheets (never below their first cell), in the formula text itself, so the fast engine, the dependency graph and the `formulas` cross-check all see the same, smaller formula; the report warns with examples. The cells beyond are empty, and none of the supported functions (no ROWS, COLUMNS, INDEX or COUNTBLANK) gives a different result over them; using one bound for every sheet keeps two same-sized ranges the same size for SUMPRODUCT. On top, the total cells read through ranges are capped at 1.5 M (final review FR-1).

**D-054 · Limits count only well-formed requests; the global budget counts only queued audits.** A wrong content type or a bad JSON body costs nothing; a well-formed upload counts against its address's limit (IPv6 by /64) even if the workbook is then refused; the hourly global budget is spent only when an audit is actually queued, so one address sending junk or broken files cannot lock everyone else out. Bodies to every API route except the upload are capped at 64 KB as they stream; the MCP body limit fits a 5 MB workbook as base64 (FR-2, FR-5, FR-12).

**D-055 · Some formula differences are design, not error.** A step at the start of every year (a price rise each Q1: the same odd formula a year apart, or a year-start cell that reads everything the pattern reads plus more), a leading run of linked history on a sheet without Actual/Forecast markers, and a first period that reads an opening value when the pattern reads an earlier period of any row are not reported as pattern breaks. A static-only pattern break on an unmarked sheet is at most Medium, no fix may read the label column through a relative reference, and a fix that would leave an error or text where a number was is withheld. The trade-off: an error that happens to recur exactly once a year, or sits inside an unmarked history block, is missed by the row-pattern rule (other rules may still catch it). Wrongly "fixing" a correct model is worse than missing that case (FR-3, FR-4).

**D-056 · Gemini calls run inside the audit deadline; only recent audits stay in memory.** Mapping and rule calls must finish 30 s before the 90 s deadline and narration 5 s before it; a call close to its stop time gets a shorter timeout and none starts within 4 s of it. Only the newest four finished audits keep their pipeline state in memory; older ones answer explain_cell and /fix from disk like a reloaded audit (FR-10, FR-11).
