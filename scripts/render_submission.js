// Render the submission media: cover PNG (1920x1080) and the slide deck PDF (10 pages, 16:9).
// Usage: node scripts/render_submission.js            (needs the `playwright` package and Chromium)
// Refresh the screenshots first with scripts/capture_screens.js if the UI or the demo results change.
const path = require('path');
const { chromium } = require('playwright');

(async () => {
  const dir = path.resolve(__dirname, '..', 'submission');
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  const errors = [];
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()));
  page.on('requestfailed', (r) => errors.push(`failed ${r.url()}`));

  await page.goto(`file://${dir}/src/cover.html`);
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: `${dir}/abattoir_cover.png` });

  await page.goto(`file://${dir}/src/deck.html`, { waitUntil: 'load' });
  await page.evaluate(() => document.fonts.ready);
  const overflow = await page.evaluate(() =>
    [...document.querySelectorAll('.slide')].flatMap((s, i) => {
      const box = s.getBoundingClientRect();
      return [...s.querySelectorAll('*')]
        .filter((e) => { const r = e.getBoundingClientRect(); return r.width && (r.bottom > box.bottom - 60 || r.right > box.right + 1); })
        .slice(0, 1).map((e) => `slide ${i + 1}: ${e.tagName.toLowerCase()}.${e.className}`);
    }));
  await page.pdf({ path: `${dir}/abattoir_deck.pdf`, width: '1920px', height: '1080px', printBackground: true, preferCSSPageSize: true });
  await browser.close();

  if (overflow.length) console.error('content overflows the slide:', overflow);
  if (errors.length) console.error('page errors:', errors);
  console.log(`wrote ${dir}/abattoir_cover.png and ${dir}/abattoir_deck.pdf`);
  process.exit(overflow.length || errors.length ? 1 : 0);
})();
