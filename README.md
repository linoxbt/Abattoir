# Abattoir

An AI agent that audits financial spreadsheets by experimenting on them, traces every broken rule to one cell, and prices the error in dollars.

Built for **AGENT STACK 48 — AI Agents & Tools Hackathon** (lablab.build), track: Specialized AI Agents.

> Work in progress. See `PHASES.md` for the build plan and `DECISIONS.md` for every deviation from the spec.

## Development

```bash
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -r requirements.txt
python scripts/smoke_test.py          # Phase 0 checks
uvicorn abattoir.main:app --reload    # http://localhost:8000  (/api/health, /mcp)
```

Environment variables: `GEMINI_API_KEY`, `GEMINI_MODEL`, `ABATTOIR_SEED`, `ABATTOIR_MAX_EXPERIMENTS`, `ABATTOIR_TIME_BUDGET_S`, `ABATTOIR_DATA_DIR`, `PUBLIC_BASE_URL`, `PORT`.

## Licence

MIT
