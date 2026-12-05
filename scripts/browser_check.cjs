// Optional browser check: npm install --no-save playwright, or set PLAYWRIGHT_PACKAGE.
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const fs = require('fs');
const path = require('path');

(async () => {
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.BIDLEVEL_BROWSER ? { executablePath: process.env.BIDLEVEL_BROWSER } : {}),
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1512, height: 1100 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('http://127.0.0.1:8501', { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.getByText('See what every bid really buys.', { exact: true }).waitFor({ timeout: 30000 });
    await page.getByText('Shaktiman Electricals · ₹92.00 L', { exact: true }).waitFor();
    await page.getByTestId('stMetricValue').first().getByText('3', { exact: true }).waitFor();
    await page.getByTestId('stDataFrame').first().waitFor();
    await page.waitForFunction(() => !document.querySelector('[data-testid="stSkeleton"]'));
    const out = path.join(process.cwd(), 'prototype-artifacts');
    fs.mkdirSync(out, { recursive: true });
    await page.screenshot({ path: path.join(out, 'dashboard.png'), fullPage: true });
    await page.getByRole('button', { name: 'Try an unpriced warranty gap', exact: true }).click();
    await page.getByText('Resolve the gaps before choosing a supplier', { exact: true }).waitFor();
    await page.screenshot({ path: path.join(out, 'unpriced-gap.png'), fullPage: true });
    await page.getByRole('tab', { name: 'Source evidence', exact: true }).click();
    await page.getByText('Open the source. Check the interpretation.', { exact: true }).waitFor();
    await page.getByText('Show original PDF page', { exact: true }).first().click();
    await page.getByText('Exact source words highlighted', { exact: true }).first().waitFor();
    await page.getByTestId('stImage').locator('img').first().waitFor();
    await page.getByTestId('stImage').locator('img').first().evaluate(img => img.complete || new Promise(resolve => img.addEventListener('load', resolve, { once: true })));
    await page.screenshot({ path: path.join(out, 'evidence.png'), fullPage: true });
    await page.getByRole('tab', { name: 'Exports & run details', exact: true }).click();
    const downloadEvent = page.waitForEvent('download');
    await page.getByRole('button', { name: '↓ Excel leveling workbook', exact: true }).click();
    const download = await downloadEvent;
    await download.saveAs(path.join(out, 'browser-download.xlsx'));
    if (errors.length) throw new Error(errors.join('\n'));
    console.log(JSON.stringify({ dashboard: 'passed', unpricedGap: 'passed', sourcePage: 'passed', excelDownload: 'passed', browserErrors: errors, artifacts: out }, null, 2));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
