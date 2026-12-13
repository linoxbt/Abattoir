# Submission package (Phases 7 and 8)

Everything the Agent Stack 48 submission form asks for.

| Item | File | Notes |
|------|------|-------|
| Slide deck (PDF) | [`abattoir_deck.pdf`](abattoir_deck.pdf) | 10 slides, 16:9, per spec §17.3. Source: [`src/deck.html`](src/deck.html) |
| Cover image (16:9) | [`abattoir_cover.png`](abattoir_cover.png) | 1920×1080, per spec §17.4. Source: [`src/cover.html`](src/cover.html) |
| Narrated motion video (recommended) | [`abattoir_motion.mp4`](abattoir_motion.mp4) | 3:33, 1920×1080 at 60 fps, H.264 + AAC. Animated explainer plus the real app screens, Kokoro `af_heart` voiceover, original music and sound effects, mastered to −14 LUFS |
| Motion video captions | [`abattoir_motion.srt`](abattoir_motion.srt) | Captions for the motion video, for YouTube |
| Screen-recording video | [`abattoir_demo.mp4`](abattoir_demo.mp4) | 3:24, 1920×1080, H.264, burned-in captions, silent audio track. One real-time take against the live URL |
| Video captions | [`abattoir_demo.srt`](abattoir_demo.srt) | Same captions as a subtitle file, for YouTube |
| Video script | [`video_script.md`](video_script.md) | For recording a narrated take by hand |
| Form text | [`descriptions.md`](descriptions.md) | Title, short descriptions (117/197/246 chars), long description (1,938 chars), tags, architecture |
| App screenshots | [`img/`](img/) | Captured from the live deployment, audit `13cc50dfd7a0` |

Rebuild: `node scripts/capture_screens.js <url> <audit-id>` refreshes the screenshots, and
`node scripts/render_submission.js` re-renders the cover and the PDF. The render script exits non-zero if
any slide content overflows. `scripts/record_demo.sh <url> <out-dir>` re-records the video (needs Xvfb,
ffmpeg, xdotool and LibreOffice); see DECISIONS D-047.

## How the video was made

It is one continuous screen recording of a headed browser and LibreOffice Calc on a virtual display, with
captions timed against the same clock. Nothing in it is staged or edited:

- The audit in the live view is started on camera by clicking "Audit the demo model".
- The workbook shown in LibreOffice is the file downloaded on camera, opened as downloaded.
- The MCP segment runs `scripts/mcp_demo_call.py` against the live `/mcp` endpoint, and each line appears
  as the server returns it.
- Slides 2, 8, 9 and 10 are the deck itself, shown in the same browser.

## Recorded runs these materials quote

All runs are on https://abattoir-production-131e8ff6.up.railway.app, 12 Dec 2026, seed 4242 (the app has since moved to https://abattoir-two.vercel.app, D-059).

| Audit | What | Result |
|-------|------|--------|
| `13cc50dfd7a0` | Demo model, REST | 79 rules, 1,577 recalculations, 89 failed; F-1 $479,813 (24.3%) FY2026 Revenue, Base; F-2 $108,000 (13.4%) FY2025 EBITDA, Downside; F-3 $1,909 (0.2%) FY2026 Gross Profit, Upside; F-4 Info (office move) |
| `adcb8d02923b` | Demo model over MCP (`audit_workbook`, separate client) | Same four findings and figures; 0.9 s round trip with the Gemini answers cached |
| `e1ca411f9c44` | Clean model (negative control) | 76 rules, 1,517 recalculations, 0 failed; one Info finding, zero High or Medium |
| `c4a8f990c451` | Demo model, used for the video's findings, traces and download | 79 rules, 1,577 recalculations, 89 failed; same four findings and figures |
| `caf1f11fa3a0` | Demo model over MCP, live in the video | Same four findings and figures; 1.2 s |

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

1. Watch `abattoir_motion.mp4` (or the silent screen recording `abattoir_demo.mp4`) once. Upload it to YouTube (unlisted) with its `.srt` file as the
   caption track if the form wants a link, and keep the MP4 for a direct upload. If you prefer a narrated
   video, record over it or record a new take with `video_script.md`.
2. Done: the full code is on `main`, the repository's default branch, and the live URL deploys from `main`
   (D-048).
3. Fill in the form with `descriptions.md`, then upload `abattoir_deck.pdf`, `abattoir_cover.png` and the
   video, before Sun 13 Dec, 15:30 Lagos.
4. After judging, delete or rotate the Gemini API key. It is stored as a Railway service variable and in the
   local `.env`, which is not committed.
