# Decisions

Every deviation from the build spec (v1.0), and every "[verify]" item settled at
build time, one line of decision plus the evidence. Lino reviews this before
submission.

## Phase 0 — setup and smoke (Sat 12 Dec)

**D-001 · Phase plan file.** Added `PHASES.md` at the repo root (not in the §13 layout) to split §16 into eight build phases (0–7); §16's Phase 8 (submit) is manual.

**D-002 · Pinned versions.** Python 3.12.3. `formulas[excel]` 1.3.4, `openpyxl` 3.1.5, `networkx` 3.7, `numpy` 2.5.5, `pydantic` 2.14.4, `fastapi` 0.168.0, `uvicorn` 0.56.0, `google-genai` 3.9.0, `mcp` 2.3.0. All pinned in `requirements.txt` after `scripts/smoke_test.py` passed.

**D-003 · Gemini config shape and model id: partly open.** The installed `google-genai` 3.9.0 `GenerateContentConfig` has no `response_format` field (the §8.10 snippet). Structured output uses `response_mime_type="application/json"` + `response_json_schema=<pydantic schema>`, with `response_schema=<model class>` as the second shape the smoke test tries. The model id (`gemini-3.8-flash`, fallback `gemini-3.5-flash-lite`) is **not verified**: no `GEMINI_API_KEY` exists in the build environment yet, so the smoke test's Gemini check reports SKIP. Without a key the audit still completes: stage 3 uses the heuristic map and stage 9 uses template sentences (as §8.10 already requires on Gemini failure). Re-run `python scripts/smoke_test.py` once the key is set and record the result here.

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
