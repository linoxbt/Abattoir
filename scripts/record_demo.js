// Record the demo video against a live deployment as one real-time take (run by record_demo.sh).
//
// Usage: DISPLAY=:97 node scripts/record_demo.js <base-url> <out-dir>
//
// Chromium runs headed on an Xvfb display and ffmpeg films the whole screen (x11grab), so every caption is
// timed against the same wall clock as the footage. The corrected workbook downloaded on camera is then
// opened in LibreOffice Calc on the same display, driven with xdotool. Writes <out-dir>/take.mp4 and
// <out-dir>/captions.json.
//
// Nothing is staged. The audit in the live view is started on camera, the workbook shown in LibreOffice
// is the file downloaded on camera, and the MCP call runs live from scripts/mcp_demo_call.py, each line
// shown as it arrives.
const fs = require('fs');
const path = require('path');
const { spawn, execFileSync } = require('child_process');
const { chromium } = require('playwright');

const [base, outDir] = process.argv.slice(2);
if (!base || !outDir || !process.env.DISPLAY) {
  console.error('usage: DISPLAY=:97 node scripts/record_demo.js <base-url> <out-dir>');
  process.exit(2);
}
const ROOT = path.resolve(__dirname, '..');
const DECK = `file://${ROOT}/submission/src/deck.html`;
const PY = fs.existsSync(`${ROOT}/.venv/bin/python`) ? `${ROOT}/.venv/bin/python` : 'python3';
fs.mkdirSync(outDir, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const xdo = (...args) => execFileSync('xdotool', args);

// ------------------------------------------------------------------------------------------- captions
const caps = [];
let T0 = 0;
let openCap = null;
const now = () => (Date.now() - T0) / 1000;
function caption(text) {
  const t = now();
  if (openCap) openCap.end = t;
  openCap = text ? { start: t, end: null, text } : null;
  if (openCap) caps.push(openCap);
}

// A visible cursor for the browser parts (Playwright's mouse does not move the X pointer).
const CURSOR = () => {
  const add = () => {
    if (document.getElementById('__demo_cursor')) return;
    const c = document.createElement('div');
    c.id = '__demo_cursor';
    Object.assign(c.style, {
      position: 'fixed', left: '-40px', top: '-40px', width: '26px', height: '26px', borderRadius: '50%',
      background: 'rgba(255,255,255,.18)', border: '3px solid #fff', boxShadow: '0 0 0 2px rgba(0,0,0,.5)',
      zIndex: 2147483647, pointerEvents: 'none', transform: 'translate(-50%,-50%)', transition: 'width .12s, height .12s',
    });
    document.documentElement.appendChild(c);
    addEventListener('mousemove', (e) => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
    addEventListener('mousedown', () => { c.style.width = c.style.height = '18px'; }, true);
    addEventListener('mouseup', () => { c.style.width = c.style.height = '26px'; }, true);
  };
  if (document.readyState === 'loading') addEventListener('DOMContentLoaded', add); else add();
};

async function glide(page, locator, { click = true } = {}) {
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  if (!box) throw new Error('element not visible');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 30 });
  await sleep(350);
  if (click) await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
}

async function showSlide(page, n) {
  await page.goto(DECK, { waitUntil: 'load' });
  await page.evaluate(() => document.fonts.ready);
  await page.evaluate((y) => window.scrollTo(0, y), (n - 1) * 1080);
}

function startCapture() {
  const file = path.join(outDir, 'take.mp4');
  const ff = spawn('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-f', 'x11grab', '-draw_mouse', '0',
    '-framerate', '30', '-video_size', '1920x1080', '-i', process.env.DISPLAY,
    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-pix_fmt', 'yuv420p', file], { stdio: ['pipe', 'inherit', 'inherit'] });
  return { file, stop: () => new Promise((r) => { ff.on('close', r); ff.stdin.write('q'); }) };
}

(async () => {
  // The opener shows a finished audit of the demo model; start it before filming.
  const res = await fetch(`${base}/api/audits`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{"demo":true}' });
  const { audit_id: warm } = await res.json();
  for (let i = 0; i < 120; i++) {
    if ((await (await fetch(`${base}/api/audits/${warm}`)).json()).status !== 'running') break;
    await sleep(1000);
  }

  // LibreOffice starts first, with an empty sheet, so that opening the downloaded file later takes about a
  // second instead of a cold start on camera. Chromium's window then maps on top of it.
  const lo = spawn('soffice', ['--nologo', '--norestore', '--nofirststartwizard', '--calc'], { stdio: 'ignore' });
  xdo('search', '--sync', '--name', 'Untitled');
  await sleep(2000);

  // A throwaway profile whose preferences stop Chromium from popping its download bubble over the page.
  const profile = path.join(outDir, '.chromium');
  fs.rmSync(profile, { recursive: true, force: true });
  fs.mkdirSync(path.join(profile, 'Default'), { recursive: true });
  fs.writeFileSync(path.join(profile, 'Default', 'Preferences'),
    JSON.stringify({ download_bubble: { partial_view_enabled: false } }));
  const ctx = await chromium.launchPersistentContext(profile, {
    headless: false, viewport: null, acceptDownloads: true,
    args: ['--window-position=0,0', '--window-size=1920,1080', '--disable-infobars', '--hide-scrollbars',
      '--force-device-scale-factor=1', '--no-first-run'],
  });
  await ctx.addInitScript(CURSOR);
  const page = ctx.pages()[0] || await ctx.newPage();
  // No browser UI on camera: there is no window manager (so no --kiosk), and fullscreen mode would keep
  // Chromium above LibreOffice and show an Esc toast on download. Instead the window is moved up by the
  // height of its tab strip and address bar, so the page alone fills the 1920x1080 capture area.
  const cdp = await ctx.newCDPSession(page);
  const { windowId } = await cdp.send('Browser.getWindowForTarget');
  const ui = await page.evaluate(() => outerHeight - innerHeight);
  await cdp.send('Browser.setWindowBounds', { windowId, bounds: { left: 0, top: -ui, width: 1920, height: 1080 + ui } });
  await sleep(1000);
  const vp = await page.evaluate(() => [innerWidth, innerHeight]);
  if (vp[0] !== 1920 || vp[1] !== 1080) throw new Error(`browser viewport is ${vp}, expected 1920x1080`);
  await page.goto(`${base}/#/audit/${warm}/findings`, { waitUntil: 'networkidle' });
  await page.getByText('479,813').first().waitFor();
  await sleep(1500);

  const cap = startCapture();
  await sleep(700);  // ffmpeg start-up
  T0 = Date.now();

  // ------------------------------------------------------------------ opener and problem
  caption('This model looks clean. Abattoir found one cell that understates FY2026 revenue by $479,813, and shows exactly which cell and why.');
  await page.mouse.move(300, 330, { steps: 20 });
  await sleep(1500);
  await page.mouse.move(700, 330, { steps: 40 });
  await sleep(11000);

  await showSlide(page, 2);
  caption('The worst spreadsheet errors look correct when you open the file. Reading formulas cell by cell misses errors that only show when an input moves.');
  await sleep(13000);
  caption('A total that stops two rows short. A typed number in a formula row. A scenario switch that rewrites last year.');
  await page.mouse.move(400, 640, { steps: 25 }); await sleep(3500);
  await page.mouse.move(960, 640, { steps: 25 }); await sleep(3500);
  await page.mouse.move(1500, 640, { steps: 25 }); await sleep(4500);

  // ------------------------------------------------------------------ live audit, started on camera
  await page.goto(`${base}/#/`, { waitUntil: 'networkidle' });
  caption("So Abattoir doesn't read the model. It experiments on it. Here it audits a three-year SaaS operating model.");
  await sleep(5000);
  await glide(page, page.getByRole('button', { name: 'Audit the demo model' }));
  caption('Gemini reads the row labels and writes the rules the model must obey. A formula engine tests each one with real recalculations.');
  await page.getByText(/View \d+ findings/).waitFor({ timeout: 120000 });
  await sleep(3000);
  const rules = page.getByText('Rules inferred from the labels', { exact: false }).first();
  const rbox = await rules.boundingBox();
  if (rbox) {
    await page.mouse.move(rbox.x + 500, rbox.y + 300, { steps: 25 });
    for (let i = 0; i < 6; i++) { await page.mouse.wheel(0, 260); await sleep(700); }
  }
  caption('Every number in the counter is a real recalculation of the workbook. Some rules fail: those failures are the evidence.');
  await sleep(2500);
  await glide(page, page.getByRole('button', { name: 'failed only' }));
  await sleep(7000);
  caption('Each failure is traced to one culprit cell and priced in dollars under every scenario.');
  await page.mouse.move(1700, 900, { steps: 25 });
  await sleep(5000);
  await glide(page, page.getByText(/View \d+ findings/));
  await page.getByText('1,909').first().waitFor();
  await sleep(2500);

  // ------------------------------------------------------------------ F-3: the invisible hard-code
  caption("Here's one no reviewer would catch: Q3 2026 hosting cost is a typed number that equals its formula's result today.");
  await glide(page, page.getByRole('button', { name: /Show trace/ }).nth(2));
  await page.getByText('Formula diff', { exact: false }).first().waitFor();
  await sleep(6000);
  caption('Abattoir moved the Growth price and followed the change. Every cell responds until P&L!H6, which does not: that is the culprit.');
  const culprit = page.getByText('CULPRIT', { exact: true }).first();
  if (await culprit.count()) await glide(page, culprit, { click: false });
  await sleep(8000);
  caption('Under Upside it overstates FY2026 gross profit by $1,909. The fix puts the formula back: =H5*Assumptions!$B$18.');
  await page.mouse.move(1500, 690, { steps: 30 });
  await sleep(9000);

  // ------------------------------------------------------------------ F-2: the scenario leak
  await page.goto(`${base}/#/audit/${warm}/finding/F-2`, { waitUntil: 'networkidle' });
  await page.getByText('108,000').first().waitFor();
  caption('Worse: the 2025 sales and marketing actuals are calculated from the scenario multiplier, so switching scenarios rewrites history.');
  await sleep(9000);
  caption('Invisible in Base. Under Downside, FY2025 EBITDA is overstated by $108,000. The $250,000 office move is left alone: a declared one-off.');
  await page.mouse.move(1500, 690, { steps: 30 });
  await sleep(10000);

  // ------------------------------------------------------------------ download, then open it in Calc
  caption('Every fix goes into a new file. The uploaded workbook is never modified.');
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    glide(page, page.getByRole('link', { name: 'Download corrected workbook' }).first()),
  ]);
  const xlsx = path.join(outDir, 'helio_model_abattoir.xlsx');
  await download.saveAs(xlsx);
  await sleep(2500);

  spawn('soffice', ['--nologo', '--norestore', xlsx], { stdio: 'ignore' });  // handed to the running instance
  // Calc reuses its empty window, which sits under Chromium. With no window manager nothing raises it, so
  // it is placed over the full screen and raised here.
  const calc = String(xdo('search', '--sync', '--name', 'helio_model_abattoir')).trim().split('\n');
  for (const id of calc) {
    xdo('windowmove', id, '0', '0'); xdo('windowsize', id, '1920', '1080');
    xdo('windowraise', id); xdo('windowfocus', id);
  }
  await sleep(1500);  // Calc recalculates on open
  const goto = async (ref) => {  // select a cell through the Name Box, then move the pointer away
    xdo('mousemove', '70', '92', 'click', '1'); await sleep(400);
    xdo('type', '--delay', '140', ref); xdo('key', 'Return'); await sleep(300);
    xdo('mousemove', '1100', '700');
  };
  caption('The downloaded corrected workbook, opened in LibreOffice Calc.');
  await sleep(3000);
  xdo('key', 'ctrl+Next'); await sleep(1200);
  caption('Total Revenue now sums all five revenue lines: =SUM(F11:F15).');
  await goto('F16'); await sleep(5000);
  xdo('key', 'ctrl+Next'); await sleep(1200);
  caption('Hosting COGS is a formula again, so it follows its drivers.');
  await goto('H6'); await sleep(4500);
  caption('The 2025 S&M actuals are fixed values, so the scenario switch no longer touches history.');
  await goto('B11'); await sleep(4500);
  xdo('key', 'ctrl+Next', 'ctrl+Next'); await sleep(1200);
  caption('The Abattoir Audit sheet lists every finding: culprit cell, before and after, and the worst-case dollar impact.');
  await goto('I2'); await sleep(7000);
  lo.kill();  // closes every LibreOffice window; Chromium is underneath
  await new Promise((r) => lo.on('close', r));
  await sleep(500);

  // ------------------------------------------------------------------ MCP, live
  await page.setContent(`<!DOCTYPE html><html><body style="margin:0;background:#0a0b0d;font-family:'JetBrains Mono',monospace;color:#dfe4ea">
    <div style="margin:110px 120px 0;border:1px solid #232a33;border-radius:12px;overflow:hidden">
      <div style="background:#161b22;padding:16px 22px;color:#8b95a3;font-size:20px;border-bottom:1px solid #232a33">any MCP client · Streamable HTTP</div>
      <pre id="out" style="margin:0;padding:34px 34px 40px;font-size:27px;line-height:1.6;white-space:pre-wrap;min-height:560px"></pre>
    </div></body></html>`);
  await page.evaluate(() => document.fonts.ready);
  const add = (line) => page.evaluate((l) => {
    const div = document.createElement('div');
    div.textContent = l || ' ';
    if (/^\$|^>/.test(l)) div.style.color = '#ffffff';
    if (/ HIGH | MEDIUM /.test(l)) div.style.color = '#f87171';
    document.getElementById('out').appendChild(div);
  }, line);
  caption('Abattoir is also an MCP server on the same URL. Any agent can audit a model with one tool call.');
  await sleep(2500);
  await add('$ python scripts/mcp_demo_call.py ' + base.replace(/^https?:\/\//, ''));
  await sleep(800);
  let shown = Promise.resolve();
  await new Promise((resolve, reject) => {
    const child = spawn(PY, [path.join(ROOT, 'scripts', 'mcp_demo_call.py'), base]);
    let buf = '';
    child.stdout.on('data', (d) => {
      buf += d;
      let i;
      while ((i = buf.indexOf('\n')) >= 0) { const l = buf.slice(0, i); buf = buf.slice(i + 1); shown = shown.then(() => add(l)); }
    });
    child.stderr.on('data', (d) => process.stderr.write(d));
    child.on('close', (code) => (code === 0 ? resolve() : reject(new Error(`mcp_demo_call exited ${code}`))));
  });
  await shown;
  caption('A separate client, a live call: the same three culprits and the same dollar figures, plus a link to the corrected workbook.');
  await sleep(11000);

  // ------------------------------------------------------------------ buyers, positioning, close
  await showSlide(page, 8);
  caption('For teams who lose money when a model is wrong: PE and M&A diligence, FP&A, audit firms, founders before a raise. Priced per model audited.');
  await sleep(13000);
  await showSlide(page, 9);
  caption('Metamorphic testing of spreadsheets is established research. We automated it and made it usable.');
  await sleep(10000);
  await showSlide(page, 10);
  caption("Next: re-test on every save, Google Sheets, review between model versions. We don't read your spreadsheet. We interrogate it.");
  await sleep(9000);
  caption(null);
  const total = now();
  await cap.stop();
  await ctx.close();

  fs.writeFileSync(path.join(outDir, 'captions.json'), JSON.stringify({ audit_id: warm, duration: total, captions: caps }, null, 2));
  console.log(`take ${total.toFixed(1)} s, ${caps.length} captions, audit ${warm}`);
})().catch((e) => { console.error(e); process.exit(1); });
