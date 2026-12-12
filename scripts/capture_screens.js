// Capture the app screens used in the slide deck from a live deployment.
// Usage: node scripts/capture_screens.js <base-url> <audit-id>
const path = require('path');
const { chromium } = require('playwright');

const [base, id] = process.argv.slice(2);
if (!base || !id) { console.error('usage: node scripts/capture_screens.js <base-url> <audit-id>'); process.exit(2); }

(async () => {
  const out = path.resolve(__dirname, '..', 'submission', 'img');
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const shot = async (hash, name, waitFor) => {
    await page.goto(`${base}/#${hash}`, { waitUntil: 'networkidle' });
    await page.getByText(waitFor).first().waitFor({ timeout: 30000 });
    await page.waitForTimeout(1000);
    await page.screenshot({ path: path.join(out, name) });
  };
  await shot('/', 'start.png', 'Audit the demo model');
  await shot(`/audit/${id}`, 'live.png', '479,813');
  await shot(`/audit/${id}/findings`, 'findings.png', '1,909');
  await shot(`/audit/${id}/finding/F-1`, 'trace_f1.png', 'F11:F15');
  await shot(`/audit/${id}/finding/F-2`, 'trace_f2.png', '108,000');
  await shot(`/audit/${id}/finding/F-3`, 'trace_f3.png', '1,909');
  await browser.close();
  console.log(`screens written to ${out}`);
})();
