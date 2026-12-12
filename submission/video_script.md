# Demo video script (target 4:00, hard cap 4:45)

A captioned recording of this flow, made in one take against the live URL, is already in
[`abattoir_demo.mp4`](abattoir_demo.mp4) (3:24). Use this script to record a narrated take by hand.

Record against the **live URL**, not localhost: https://abattoir-production-131e8ff6.up.railway.app

Voice: plain, first person. Every number spoken must be on screen in the run being recorded (Appendix C).
The dollar figures below are deterministic for the demo model (seed 4242). Read the rule and recalculation
counts off your own run, because they can differ by a few when Gemini proposes a different rule set.

## Before recording (10 minutes)

1. **Warm the deployment.** Open the live URL and run "Audit the demo model" once. The first run after a
   deploy calls Gemini (about 15–45 s); later runs use the cached answers and finish in a few seconds.
   Abattoir still recalculates every experiment; only the language-model answers are cached.
2. Run the audit again for the take, so the live view is a real run on camera.
3. Have the slides PDF open at slide 2 in a second window.
4. For the MCP segment, have one of these ready:
   - MCP Inspector: `npx @modelcontextprotocol/inspector`, transport "Streamable HTTP", URL
     `https://abattoir-production-131e8ff6.up.railway.app/mcp`.
   - Or Claude (desktop or claude.ai) with a custom connector pointing at the same URL.
5. Have Excel or LibreOffice ready to open the downloaded corrected workbook.

## Script

| Time | Screen | Voice-over |
|------|--------|-----------|
| 0:00–0:15 | S3 findings screen, the F-1 card in view | "This model looks clean. Abattoir found one cell that understates FY2026 revenue by **$479,813**, and it can show you exactly which cell and why." |
| 0:15–0:45 | Slide 2: the problem | "Spreadsheets carry valuations, budgets and board decisions. The worst errors look correct when you open the file: a total that stops two rows short, a typed number in a formula row, a scenario switch that rewrites last year. Reading formulas cell by cell doesn't catch errors that only show up when an input moves." |
| 0:45–1:45 | S1 → click **Audit the demo model** → S2 live | "So Abattoir doesn't read the model. It experiments on it. Gemini reads the row labels and writes rules the model has to obey. *(point at the rules list)* Total revenue equals the sum of its lines. Raise a price and revenue can't fall. Switching scenarios never changes an actual. Then a formula engine tests every rule against the real workbook. This counter is real recalculations. *(read the number on screen)* And here rules start failing. *(click "failed only")*" |
| 1:45–2:15 | S3 → **Show trace** on F-3 (`P&L!H6`) | "Here's an error no reviewer would catch. Hosting cost for Q3 2026 is a typed number. Today it equals what the formula would give, so it looks right. Abattoir moved the Growth price and watched the change flow through. *(follow the red trace)* Every cell responds until H6, which doesn't. That's the culprit. Under the Upside scenario it overstates FY2026 gross profit by **$1,909**. Here's the formula diff: put the formula back." |
| 2:15–2:45 | **F-2** trace (`P&L!B11`) | "This one is worse. The 2025 actuals for sales and marketing are calculated from the scenario multiplier, so switching to Downside rewrites history. In Base you'd never see it. Under Downside, FY2025 EBITDA is overstated by **$108,000**. And it left the $250,000 office move alone: that's a declared one-time cost, not an error." |
| 2:45–3:05 | **Download corrected workbook** → open it | "Every fix goes into a new file. *(open it)* The formulas are corrected, and the Abattoir Audit sheet lists every finding with its cell and its dollar impact. My original file is never touched." |
| 3:05–3:25 | MCP Inspector (or Claude) calling `audit_workbook` with `{"demo": true}` | "It's also an MCP server on the same URL. Any agent can do this with one tool call. *(run it)* Same three culprits, same dollar figures, and a link back to the trace." |
| 3:25–3:50 | Slides 8 and 9: buyers, market, positioning | "This is for people who lose money when a model is wrong: PE and M&A diligence, FP&A teams, auditors, founders before a raise. It's priced per model audited, with team seats for continuous audit. Cloud FP&A software alone was put at 2.6 billion dollars for 2025, and diligence and audit spend sit on top of that. Metamorphic testing of spreadsheets is established research. We automated it and made it usable." |
| 3:50–4:00 | Slide 10: roadmap and close | "Next: re-test on every save, a Google Sheets add-on, and review between model versions. We don't read your spreadsheet. We interrogate it." |

## Facts behind each spoken claim

| Claim | Where it comes from |
|-------|---------------------|
| $479,813 (24.3%) FY2026 Revenue, Base | F-1 headline, audit `13cc50dfd7a0` and MCP audit `adcb8d02923b` |
| $108,000 (13.4%) FY2025 EBITDA, Downside | F-2 headline, same audits |
| $1,909 (0.2%) FY2026 Gross Profit, Upside | F-3 headline, same audits |
| $250,000 office move left alone | F-4 (Info, declared one-off); the value is in `P&L!G14` |
| Clean model: zero High or Medium findings | audit `e1ca411f9c44` (76 rules, 1,517 recalculations, 0 failed) |
| USD 2.6 billion, cloud FP&A, 2025 | Custom Market Insights, "Global Cloud Financial Planning and Analysis Solution Market", press release, 1 Jul 2026 (shown on slide 8) |
| Prior research | Poon, Kuo, Liu & Chen, *Information Technology & People* 27(4), 2014, doi:10.1108/ITP-01-2013-0004 (shown on slide 9) |

## Do not say

- "Nobody has done this before." (Appendix C.)
- "This model passed three reviews." It is a generated demo model, so that is not true.
- Any accuracy percentage or benchmark: none was measured.
- A rule or recalculation count that is not on screen in the take.
