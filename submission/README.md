# Submission package (Phase 7)

Everything the Agent Stack 48 submission form asks for, besides the video itself.

| Item | File | Notes |
|------|------|-------|
| Slide deck (PDF) | [`abattoir_deck.pdf`](abattoir_deck.pdf) | 10 slides, 16:9, per spec §17.3. Source: [`src/deck.html`](src/deck.html) |
| Cover image (16:9) | [`abattoir_cover.png`](abattoir_cover.png) | 1920×1080, per spec §17.4. Source: [`src/cover.html`](src/cover.html) |
| Video script | [`video_script.md`](video_script.md) | 4:00 target; record against the live URL |
| Form text | [`descriptions.md`](descriptions.md) | Title, short descriptions (117/197/246 chars), long description (1,938 chars), tags, architecture |
| App screenshots | [`img/`](img/) | Captured from the live deployment, audit `13cc50dfd7a0` |

Rebuild: `node scripts/capture_screens.js <url> <audit-id>` refreshes the screenshots, and
`node scripts/render_submission.js` re-renders the cover and the PDF. The render script exits non-zero if
any slide content overflows.

## Recorded runs these materials quote

All runs are on https://abattoir-production-131e8ff6.up.railway.app, 12 Dec 2026, seed 4242.

| Audit | What | Result |
|-------|------|--------|
| `13cc50dfd7a0` | Demo model, REST | 79 rules, 1,577 recalculations, 89 failed; F-1 $479,813 (24.3%) FY2026 Revenue, Base; F-2 $108,000 (13.4%) FY2025 EBITDA, Downside; F-3 $1,909 (0.2%) FY2026 Gross Profit, Upside; F-4 Info (office move) |
| `adcb8d02923b` | Demo model over MCP (`audit_workbook`, separate client) | Same four findings and figures; 0.9 s round trip with the Gemini answers cached |
| `e1ca411f9c44` | Clean model (negative control) | 76 rules, 1,517 recalculations, 0 failed; one Info finding, zero High or Medium |

## Appendix C check

| Claim in the deck, script or descriptions | Status |
|-------------------------------------------|--------|
| Dollar figures for F-1, F-2, F-3 | From the engine in the recorded runs above |
| "Found three planted errors and stayed quiet on a legitimate one-time cost" | Allowed wording; F-4 is Info, not an error |
| "Every number on screen comes from recalculating your workbook" | Allowed wording; `narrate.py` rejects LLM prose with any number not in the evidence |
| Clean model: zero High or Medium findings | Audit `e1ca411f9c44` |
| Herndon, Ash & Pollin: a spreadsheet error excluded five countries | Checked against the primary source: the PERI working paper page (April 2013) names Australia, Austria, Belgium, Canada and Denmark |
| Market size: USD 2.6B, cloud FP&A, 2025 | Checked on the publisher's page (Custom Market Insights, press release 1 Jul 2026); the source is printed on slide 8. Other published estimates for broader FP&A definitions could not be checked at source and are not used |
| Prior research credited | Poon, Kuo, Liu & Chen, *Information Technology & People* 27(4), 440–462, 2014, doi:10.1108/ITP-01-2013-0004, checked on the publisher's page. Spec Appendix D dates it 2013; that is the DOI's submission year, and the paper was published in 2014 |
| Pricing | Model only (per model, team seats, enterprise); no price points are claimed |
| "Nobody has done this", accuracy or benchmark percentages | Not used anywhere |
| Competition table | Describes how each approach checks a model; names no product and makes no measured comparison |

## Still to do by hand (Phase 8)

1. Record the video against the live URL using `video_script.md`, upload it to YouTube as unlisted, and keep the MP4 for upload.
2. Make the GitHub repository public. The form requires it, and the deck links to it.
3. Fill in the form with `descriptions.md`, then upload `abattoir_deck.pdf`, `abattoir_cover.png` and the video.
4. After judging, delete or rotate the Gemini API key. It is stored as a Railway service variable and in the local `.env`, which is not committed.
