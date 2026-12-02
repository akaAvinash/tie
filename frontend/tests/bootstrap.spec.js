import { expect, test } from '@playwright/test';

const fixtureUrl = '**/assets/demo-snapshot-*.json';

class Dashboard {
  constructor(page) {
    this.page = page;
    this.chart = page.getByRole('region', { name: 'NIFTY 50 chart' });
    this.signal = page.getByRole('region', { name: 'Research signal' });
    this.rankings = page.getByRole('region', { name: 'Option rankings', exact: true });
    this.history = page.getByRole('region', { name: 'Signal history', exact: true });
    this.health = page.getByText('Local service at page load');
  }

  go() {
    return this.page.goto('/');
  }

  chooseScenario(scenario) {
    return this.page.getByLabel('Demo scenario').selectOption(scenario);
  }

  chooseInterval(minutes) {
    return this.chart.getByRole('button', { name: `${minutes}m`, exact: true }).click();
  }
}

test('serves the compiled page, styles and timestamped health result', async ({ page }) => {
  const dashboard = new Dashboard(page);
  const response = await dashboard.go();

  expect(response.status()).toBe(200);
  await expect(page.getByRole('heading', { name: 'Technical Intelligence Engine' })).toBeVisible();
  await expect(dashboard.chart).toHaveCSS('background-color', 'rgb(23, 28, 35)');
  await expect(dashboard.health.getByRole('status')).toHaveText('Operational');
  await expect(dashboard.health.locator('time')).toBeVisible();
  await expect(dashboard.health.locator('time')).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T/);
  expect(await page.locator('body').evaluate((body) => body.scrollWidth)).toBeLessThanOrEqual(
    (await page.viewportSize()).width,
  );

  const health = await page.request.get('/health');
  await expect(health).toBeOK();
  expect(await health.json()).toEqual({ status: 'ok' });
});

test('shows an unavailable service when the health request fails', async ({ page }) => {
  const dashboard = new Dashboard(page);
  await page.route('**/health', (route) => route.fulfill({ status: 503 }));
  await dashboard.go();

  await expect(dashboard.health.getByRole('status')).toHaveText('Unavailable');
  await expect(dashboard.signal.getByText('BUY CE · NIFTY26D0825500CE')).toBeVisible();
});

test('shows the ranked demo signal and renders both chart intervals in IST', async ({ page }, info) => {
  const dashboard = new Dashboard(page);
  const pageProblems = [];
  page.on('pageerror', (error) => pageProblems.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') pageProblems.push(message.text());
  });
  await dashboard.go();

  await expect(page.getByText('DEMO', { exact: true })).toBeVisible();
  await expect(dashboard.signal.getByText('BUY CE · NIFTY26D0825500CE')).toBeVisible();
  await expect(dashboard.signal.getByText('Evidence score 86/100')).toBeVisible();
  await expect(dashboard.signal.getByText('Expiry 8 Dec 2026 · Captured 14:45 IST · Quote age 1s')).toBeVisible();
  await expect(dashboard.signal.getByText('₹85.00')).toBeVisible();
  await expect(dashboard.signal.getByText('₹115.00')).toBeVisible();
  await expect(dashboard.signal.getByText('₹70.00')).toBeVisible();
  await expect(dashboard.signal.getByText('Off', { exact: true })).toBeVisible();
  await expect(dashboard.rankings.getByRole('row').nth(1)).toContainText('NIFTY26D0825500CE');
  await expect(dashboard.rankings.getByRole('row').nth(1).getByRole('cell', { name: '2s' })).toBeVisible();
  await expect(dashboard.chart.locator('canvas').first()).toBeVisible();
  await expect(dashboard.chart.getByText('Demo trendline')).toBeVisible();
  await expect(dashboard.chart.getByText('Support 25,340.00')).toBeVisible();
  await expect(dashboard.chart.getByText('Resistance 25,535.00')).toBeVisible();
  await expect(dashboard.chart.getByRole('status')).toHaveText('15m · 23 candles · Forming 14:45 IST · 25,450.00');
  await dashboard.chooseInterval(5);
  await expect(dashboard.chart.getByRole('button', { name: '5m', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(dashboard.chart.getByRole('status')).toHaveText('5m · 68 candles · Forming 14:50 IST · 25,450.00');
  await dashboard.chooseInterval(15);
  await expect(dashboard.chart.getByRole('status')).toContainText('Forming 14:45 IST');

  const chart = await dashboard.chart.boundingBox();
  const signal = await dashboard.signal.boundingBox();
  if (info.project.name === 'mobile') expect(signal.y + signal.height).toBeLessThan(chart.y);
  else expect(chart.x + chart.width).toBeLessThan(signal.x);
  expect(pageProblems).toEqual([]);
});

test('shows a neutral WAIT and suppresses current quotes and levels when the demo feed is stale', async ({ page }) => {
  const dashboard = new Dashboard(page);
  await dashboard.go();
  await dashboard.chooseScenario('wait');
  await expect(dashboard.signal.getByText('WAIT', { exact: true }).first()).toBeVisible();
  await expect(dashboard.signal.getByText('Entry estimate')).toBeHidden();
  await expect(dashboard.rankings.getByText('No eligible contracts in this snapshot.')).toBeVisible();
  await expect(dashboard.chart.getByRole('status')).toHaveText('15m · 17 candles · Closed 13:15 IST · 25,362.00');
  await expect(dashboard.chart.getByText('Demo trendline')).toBeHidden();
  await expect(dashboard.history.getByRole('cell', { name: 'BUY CE' })).toHaveCount(0);

  await dashboard.chooseScenario('stale');
  await expect(page.getByText(/Stale data · Last snapshot/)).toBeVisible();
  await expect(dashboard.signal.getByText('WAIT', { exact: true })).toBeVisible();
  await expect(page.getByText(/The signal is on hold/)).toBeVisible();
  await expect(dashboard.rankings.getByText('Rankings are paused while the feed is stale.')).toBeVisible();
  await expect(dashboard.signal.getByText('Spot target')).toBeHidden();
  await expect(dashboard.chart.getByRole('status')).toContainText('Forming 14:45 IST');
  await expect(dashboard.history.getByRole('cell', { name: 'BUY CE' })).toHaveCount(1);
});

test('shows loading, handles an unavailable snapshot, and retries without a page reload', async ({ page }) => {
  const dashboard = new Dashboard(page);
  const blocked = Promise.withResolvers();
  const firstRequest = Promise.withResolvers();
  await page.route(fixtureUrl, async (route) => {
    firstRequest.resolve();
    await blocked.promise;
    await route.fulfill({ status: 503 });
  }, { times: 1 });
  await dashboard.go();
  await firstRequest.promise;
  await expect(page.getByText('Loading demo snapshot…')).toBeVisible();
  await expect(dashboard.chart.getByText('Loading candles…')).toBeVisible();
  await expect(dashboard.signal.getByText('Loading…', { exact: true })).toBeVisible();
  blocked.resolve();
  await expect(page.getByRole('alert')).toHaveText('Demo data is unavailable.');
  await expect(dashboard.chart.getByText('Candles unavailable.')).toBeVisible();
  await expect(dashboard.signal.getByText('WAIT', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Retry demo snapshot' }).press('Enter');
  await expect(dashboard.signal.getByText('BUY CE · NIFTY26D0825500CE')).toBeVisible();
  await expect(page.getByRole('alert')).toBeHidden();
  await expect(page.getByText('Snapshot 2 Dec 2026, 14:50 IST')).toBeFocused();
});

test('saves manual feedback and reloads the note without changing the objective outcome', async ({ page }) => {
  const dashboard = new Dashboard(page);
  await dashboard.go();
  const row = dashboard.history.getByRole('row').filter({ hasText: 'BUY PE' });
  const add = row.getByRole('button', { name: 'Add feedback' });
  await add.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: /Demo feedback · BUY PE/ })).toBeFocused();
  await page.getByRole('radio', { name: 'Incorrect' }).check();
  await page.getByLabel('Note (optional)').fill('Review the demo entry candle.');
  await page.getByRole('button', { name: 'Save feedback' }).click();
  await expect(page.getByText('Saved in this browser.')).toBeVisible();
  await expect(row.getByRole('cell', { name: 'Target first' })).toBeVisible();
  await page.getByRole('button', { name: 'Close', exact: true }).click();
  await expect(row.getByRole('button', { name: 'Incorrect' })).toBeFocused();
  await page.reload();
  await row.getByRole('button', { name: 'Incorrect' }).click();
  await expect(page.getByRole('radio', { name: 'Incorrect' })).toBeChecked();
  await expect(page.getByLabel('Note (optional)')).toHaveValue('Review the demo entry candle.');
  await expect(row.getByRole('cell', { name: 'Target first' })).toBeVisible();
});

test('opts in to sound and plays each eligible demo signal at most once', async ({ page }) => {
  await page.addInitScript(() => {
    globalThis.demoSounds = 0;
    globalThis.AudioContext = class {
      currentTime = 0;
      destination = {};
      resume() { return Promise.resolve(); }
      createGain() {
        return { gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect() {} };
      }
      createOscillator() {
        return {
          frequency: {}, connect(node) { return node; }, stop() {},
          start() { globalThis.demoSounds += 1; },
        };
      }
    };
  });
  const dashboard = new Dashboard(page);
  await dashboard.go();
  const toggle = page.getByRole('button', { name: 'Alert sound' });
  await expect(toggle).toHaveAttribute('aria-pressed', 'false');
  await dashboard.chooseScenario('wait');
  expect(await page.evaluate(() => globalThis.demoSounds)).toBe(0);
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-pressed', 'true');
  await dashboard.chooseScenario('stale');
  expect(await page.evaluate(() => globalThis.demoSounds)).toBe(0);
  await dashboard.chooseScenario('breakout');
  expect(await page.evaluate(() => globalThis.demoSounds)).toBe(1);
  await dashboard.chooseScenario('wait');
  await dashboard.chooseScenario('breakout');
  expect(await page.evaluate(() => globalThis.demoSounds)).toBe(1);
});
