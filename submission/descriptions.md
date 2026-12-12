# Submission form text

Every figure below comes from the recorded run on the live deployment (audit `13cc50dfd7a0`, seed 4242).
The figures are deterministic for the demo model. Rule and recalculation counts can shift slightly if
Gemini proposes a different rule set, so re-check them against the run you record (see the note at the end).

## Project title

Abattoir: the spreadsheet auditor that experiments

## Short description

Three versions, for whatever limit the form sets.

**≤ 120 characters** (117)

> An AI agent that audits financial spreadsheets by experimenting on them, tracing each error to one cell and its cost.

**≤ 200 characters** (197)

> Abattoir audits financial models by experimenting on them: Gemini turns row labels into rules, a formula engine tests them with real recalculations, and each error is traced to one cell and priced.

**≤ 300 characters** (spec §17.1 draft, 246)

> Abattoir audits financial spreadsheets by experimenting on them. An AI agent turns row labels into rules the model must obey, a formula engine tests them with real recalculations, and every broken rule is traced to one cell and priced in dollars.

## Long description (1,938 characters)

> Financial models fail silently: SUM ranges that stop two rows short, typed numbers hiding in formula rows, scenario switches that rewrite last year's actuals. Reviewers read formulas cell by cell and still miss errors that only appear when an input moves.
>
> Abattoir takes a different approach: it applies metamorphic testing to the model. A Gemini-powered agent reads the model's labels and structure and writes the rules it must obey: totals equal their parts, a higher price never lowers revenue, doubling volume doubles revenue, and scenarios never touch history. A deterministic formula engine then tests those rules against the real workbook with seeded perturbations. A graph search finds the first cell where behaviour departs from the rule. Abattoir then prices the error on revenue, gross profit and EBITDA under every scenario and writes a corrected workbook with an audit sheet.
>
> On the demo model, the live deployment inferred 79 rules and ran 1,577 recalculations. It found three planted errors: FY2026 revenue understated by $479,813 (24.3%), FY2025 EBITDA overstated by $108,000 under Downside, and a hard-coded cost that is correct today but overstates Upside gross profit by $1,909. It left a legitimate one-time office move alone. The same model without the planted errors produces zero High or Medium findings.
>
> The LLM never produces a number. Every figure on screen is the difference between two recalculations, and Gemini's explanations are rejected if they contain a number the engine did not compute. Abattoir runs as a web app and as an MCP server on the same URL, so any agent can audit a model with one tool call (audit_workbook, explain_cell, apply_fix, list_rules).
>
> It is built for PE and M&A diligence, FP&A teams, audit and advisory firms, and founders checking a fundraising model. Metamorphic testing of spreadsheets is established research (Poon et al., 2014). Abattoir automates it and makes it usable.

## Track and tags

- Track: **Specialized AI Agents**
- Tags: Gemini, MCP, Python, FastAPI, React, Agents, Finance, Spreadsheets, Developer tools

## Technical architecture (for the form)

> One Docker container on Railway serves the React UI, a FastAPI REST and SSE API, and an MCP server (Streamable HTTP at /mcp) from a single URL. An audit runs nine stages: parse (openpyxl, with unsupported features refused loudly), dependency graph and compiled evaluator, map (Gemini, structured JSON), rules (template plus Gemini proposals, each validated against the workbook), experiment (seeded perturbations, real recalculations), localize (first divergence along the trace), price (key metrics × every scenario), explain (Gemini prose, number-checked against the engine), and fix (corrected .xlsx with an "Abattoir Audit" sheet). The compiled evaluator is checked against the `formulas` library on every formula cell before each audit and falls back to it on any disagreement. Gemini calls fall back to a second model and then to a heuristic path, so an audit never depends on the LLM to produce a number.

## Links

- Live app: https://abattoir-production-131e8ff6.up.railway.app
- MCP endpoint: https://abattoir-production-131e8ff6.up.railway.app/mcp
- Repository: https://github.com/linoxbt/Abattoir (MIT)

## Note on counts

The dollar figures (seed 4242, demo model) are the same every run. The rule count depends on which Gemini
rules pass validation: 79 rules and 1,577 recalculations in this run, 83 and 1,664 in an earlier cold run.
If the recorded video shows different counts, use those in the long description.
