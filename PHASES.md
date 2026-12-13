# Abattoir — build phases

The build spec (v1.0, §16) is split into eight build phases, 0–7. The spec's
Phase 8 ("Submit": filling the lablab.build form and uploading files) is done
by Lino by hand and is not part of the code. All times are Lagos (WAT, UTC+1).
Internal submit target: **Sun 13 Dec, 15:30**.

Each phase ends with a checkpoint. A phase is done only when its tests pass. If
a checkpoint is missed, apply the listed cut before going on, and log it in
DECISIONS.md.

| # | Phase | Spec sections | Deliverables | Done when (tests) | Cut if late |
|---|-------|---------------|--------------|-------------------|-------------|
| 0 | Setup + smoke | §4, §13, App. B | Repo layout, pinned `requirements.txt`, config, FastAPI app factory with `/api/health`, static index and `/mcp` mount, `scripts/smoke_test.py` | `smoke_test.py` green: formulas recalc matches LibreOffice, string scenario input propagates through IF, recalcs/s measured, Gemini returns schema-valid JSON (or SKIP with no key), MCP hello tool listed at `/mcp` with REST and index still resolving | If formulas can't recalc string-driven IF: numeric scenario index in the demo model |
| 1 | Demo model | §9 | `scripts/make_demo_model.py` → `demo/helio_model.xlsx`, `demo/helio_model_clean.xlsx`, `demo/demo_expected.json` | Both workbooks open in LibreOffice and recalc identically in formulas; planted bugs B1–B3 and the decoy are where `demo_expected.json` says | — |
| 2 | Engine core | §6, §7, §8.3–8.5 | `models.py`, `ingest.py`, `graph.py`, `layout.py`, `engine.py`, `rules/` (library + templates), `experiments.py`; CLI `python -m abattoir <file>` | `test_graph`, `test_rules`; CLI on the demo model prints failing rules that cover B1–B3 | Drop I10 and LLM-proposed rules |
| 3 | Localize + price + fix + LLM | §8.2, §8.6–8.10 | `localize.py`, `impact.py`, `fixer.py`, `mapper.py` (Gemini + heuristic), `llm.py` (cache, retries), `narrate.py` + number validator, prompts | `test_localize`, `test_golden` (demo → exactly B1–B3; clean → zero High/Medium), `test_determinism`, `test_narration` | Heuristic mapper only; Gemini for narration only |
| 4 | API + UI | §5.1, §10, §12 | `orchestrator.py` (jobs, SSE bus), `api.py` (REST + SSE), React/Vite/TS/Tailwind screens S1–S4 | API tests (create audit → events → report → download); UI builds and runs S1→S4 locally | Merge S3 and S4 into one findings page with expandable traces |
| 5 | MCP + deploy | §11, §15 | `mcp_server.py` (4 tools + report resource), Dockerfile, Railway service, `test_perf`, `test_mcp` | Public URL runs the demo audit end to end in ≤ 90 s; a second MCP client gets the three findings | Render as the fallback host |
| 6 | Harden | §14, §0.2 | Fresh-browser pass at 1280×720, clean-variant check on the live URL, upload path within the supported subset, README with architecture, DECISIONS review | Every §14 test green on the deployed container | Freeze features at 11:00; "Could" items only if green by 08:30 |
| 7 | Media + submission content | §17, App. C | Slide deck (PDF), cover image (16:9), video script with numbers from the recorded run, final short and long descriptions | Every claim on slides and in the video passes Appendix C; video recorded against the live URL | — |

## Status (12 Dec, 17:45 WAT)

Phases 0–7 done and pushed. Live: https://abattoir-two.vercel.app (front end on Vercel, backend on Render, D-059)
(`python scripts/check_live.py <url>` passes every check). No cut was needed. Phase 7 output is in `submission/`.
Phase 8: the demo video is recorded (`submission/abattoir_demo.mp4`, D-047) and an audit-sheet bug it exposed is
fixed (D-046). The code is on `main`, which the live URL now deploys from (D-048). What is left is done by hand: upload and submit the form
(see `submission/README.md`).

## Timeline (from §16, re-based on the actual start)

| Phase | Planned window (Lagos) |
|-------|------------------------|
| 0 | Sat 10:30–11:30 |
| 1 | Sat 11:30–13:00 |
| 2 | Sat 13:00–17:00 |
| 3 | Sat 17:00–21:00 |
| 4 | Sat 21:00–Sun 01:00 |
| 5 | Sun 01:00–02:30 |
| 6 | Sun 08:00–11:00 |
| 7 | Sun 11:00–13:30 |
| (8, by hand) | Sun 13:30–15:30: submit by 15:30 |
