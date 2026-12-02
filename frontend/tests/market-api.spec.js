import { expect, test } from '@playwright/test';
import demo from '../src/demo-snapshot.json' with { type: 'json' };
import { candlesForInterval } from '../src/research.js';

const snapshotUrl = '**/api/v1/snapshot';
const historyUrl = '**/api/v1/signals';
const feedbackUrl = '**/api/v1/signals/*/feedback';
const record = {
  ...demo.history.find(({ direction }) => direction === 'BUY_PE'),
  id: 'stored-signal-1',
};
const replay = {
  ...demo.snapshot,
  mode: 'replay',
  candles: candlesForInterval(demo.snapshot.candles, 15),
  direction: 'WAIT',
  signal: null,
  candidates: [],
  evidence_score: null,
};
const fiveMinute = [
  { time: '2026-12-02T09:10:00Z', open: 25460, high: 25485, low: 25458, close: 25482, closed: true },
  { time: '2026-12-02T09:15:00Z', open: 25482, high: 25491, low: 25480, close: 25490, closed: true },
];

class MarketDashboard {
  constructor(page) {
    this.page = page;
    this.source = page.getByLabel('Data source');
    this.history = page.getByRole('region', { name: 'Signal history', exact: true });
    this.form = page.locator('#feedback');
  }

  async openApi() {
    await this.page.goto('/');
    await expect(this.page.getByText('BUY CE · NIFTY26D0825500CE', { exact: true })).toBeVisible();
    await this.source.selectOption('api');
  }

  async feedback(button = 'Add feedback') {
    await this.history.getByRole('button', { name: button }).click();
    await expect(this.form.getByRole('heading', { name: /Signal feedback/ })).toBeFocused();
  }
}

async function serveReplay(page) {
  await page.route(snapshotUrl, (route) => route.fulfill({ json: replay }));
  await page.route(historyUrl, (route) => route.fulfill({ json: [record] }));
}

test('reports page-load health when the dashboard bundle fails to load', async ({ page }) => {
  await page.route('**/assets/dashboard-*.js', (route) => route.abort());
  await page.goto('/');
  await expect(page.getByRole('alert')).toHaveText('Dashboard components are unavailable.');
  const health = page.getByText('Local service at page load');
  await expect(health.getByRole('status')).toHaveText('Operational');
  await expect(health.locator('time')).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T/);
});

test('reports page-load health when market formatting fails during startup', async ({ page }) => {
  await page.addInitScript(() => {
    globalThis.Intl.NumberFormat = class {
      constructor() { throw new Error('Market price formatter unavailable'); }
    };
  });
  await page.goto('/');
  await expect(page.getByRole('alert')).toHaveText('Dashboard components are unavailable.');
  const health = page.getByText('Local service at page load');
  await expect(health.getByRole('status')).toHaveText('Operational');
  await expect(health.locator('time')).toHaveText(/^\d{2}:\d{2} IST$/);
  await expect(health.locator('time')).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T/);
});

test('handles market and history access errors and recovers through their retry controls', async ({ page }) => {
  let calls = 0;
  await page.route(snapshotUrl, (route) => {
    calls += 1;
    if (calls === 1) return route.fulfill({ status: 401 });
    if (calls === 2) return route.fulfill({ status: 503 });
    return route.fulfill({ json: replay });
  });
  const future = { ...record, id: 'future', created_at: '2026-12-02T09:30:00Z' };
  await page.route(historyUrl, (route) => route.fulfill({ json: [record, future] }));
  await page.route(historyUrl, (route) => route.fulfill({ status: 503 }), { times: 1 });
  const view = new MarketDashboard(page);
  await view.openApi();
  await expect(page.getByRole('alert')).toHaveText('Sign in to TIE to access the market snapshot.');
  await expect(page.getByRole('link', { name: 'Sign in to TIE' })).toHaveAttribute('href', '/');
  const retry = page.getByRole('button', { name: 'Retry market snapshot' });
  await retry.click();
  await expect(page.getByRole('alert')).toContainText('Retry when local access or storage is available.');
  await retry.click();
  await expect(page.getByText('REPLAY', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: '5m', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: '15m' })).toHaveAttribute('aria-pressed', 'true');
  await expect(view.history.getByRole('status')).toContainText('could not provide signal history');
  await view.history.getByRole('button', { name: 'Retry signal history' }).click();
  await expect(view.history.getByRole('row')).toHaveCount(2);
  await expect(view.history.getByText('Unavailable in replay')).toBeVisible();
  await expect(view.history.getByText(record.contract.symbol)).toHaveCount(0);
  await expect(page.getByText('Historical option quotes are unavailable in this replay.')).toBeVisible();
});

test('uses each server candle series and preserves the demo interval independently', async ({ page }) => {
  const fifteenMinute = [
    { time: '2026-12-02T08:45:00Z', open: 25439, high: 25461, low: 25435, close: 25442, closed: true },
    { time: '2026-12-02T09:00:00Z', open: 25442, high: 25485, low: 25440, close: 25482, closed: true },
  ];
  await page.route(snapshotUrl, (route) => route.fulfill({
    json: { ...replay, candles: fifteenMinute, candles_5m: fiveMinute },
  }));
  await page.route(historyUrl, (route) => route.fulfill({ json: [] }));
  const view = new MarketDashboard(page);
  await view.openApi();
  const chart = page.getByRole('region', { name: 'NIFTY 50 chart' });
  const five = chart.getByRole('button', { name: '5m', exact: true });
  await expect(chart.getByRole('status')).toHaveText('15m · 2 candles · Closed 14:30 IST · 25,482.00');
  await expect(page.locator('#spot-price')).toHaveText('25,490.00');
  await five.press('Enter');
  await expect(five).toHaveAttribute('aria-pressed', 'true');
  await expect(chart.getByRole('status')).toHaveText('5m · 2 candles · Closed 14:45 IST · 25,490.00');
  await view.source.selectOption('demo');
  await expect(chart.getByRole('status')).toHaveText('15m · 23 candles · Forming 14:45 IST · 25,450.00');
  await view.source.selectOption('api');
  await expect(chart.getByRole('status')).toHaveText('5m · 2 candles · Closed 14:45 IST · 25,490.00');
});

test('shows an empty API series without substituting candles', async ({ page }) => {
  await page.route(snapshotUrl, (route) => route.fulfill({ json: { ...replay, candles_5m: [] } }));
  await page.route(historyUrl, (route) => route.fulfill({ json: [] }));
  const view = new MarketDashboard(page);
  await view.openApi();
  await page.getByRole('button', { name: '5m', exact: true }).click();
  await expect(page.getByText('No 5m candles available.')).toBeVisible();
  await expect(page.locator('#chart-summary')).toBeEmpty();
});

test('shows only timestamped replay outcomes through the cutoff and keeps feedback independent', async ({ page }) => {
  const resolved = {
    ...record, mode: 'replay', outcome_at: replay.as_of,
    feedback: { verdict: 'incorrect', note: 'A manual opinion.' },
  };
  const later = {
    ...record, id: 'later-outcome', mode: 'replay', created_at: '2026-12-02T09:18:00Z',
    outcome: 'stop_first', outcome_at: '2026-12-02T09:21:00Z',
  };
  const live = { ...record, id: 'live-signal', mode: 'live', created_at: '2026-12-02T09:12:00Z' };
  const legacy = { ...record, id: 'legacy-signal', created_at: '2026-12-02T09:11:00Z' };
  await page.route(snapshotUrl, (route) => route.fulfill({ json: { ...replay, option_quote_status: 'unavailable' } }));
  await page.route(historyUrl, (route) => route.fulfill({ json: [resolved, later, live, legacy] }));
  const view = new MarketDashboard(page);
  await view.openApi();
  await expect(view.history.getByRole('row')).toHaveCount(4);
  const targetRow = view.history.getByRole('row').filter({ hasText: 'Target first' });
  await expect(targetRow.getByRole('cell', { name: record.contract.symbol })).toBeVisible();
  await expect(targetRow.getByRole('button', { name: 'Incorrect' })).toBeVisible();
  await expect(view.history.getByRole('cell', { name: 'Unavailable in replay' })).toHaveCount(2);
  await expect(view.history.getByRole('cell', { name: 'Stop first' })).toHaveCount(0);
  await expect(page.locator('#won')).toHaveText('1');
  await expect(page.locator('#lost')).toHaveText('0');
  await expect(page.locator('#unresolved')).toHaveText('1');
  await expect(page.locator('#accuracy')).toHaveText('100.0%');
});

test('keeps public API demo empty and preserves the independent browser-only DEMO flow', async ({ page }) => {
  let apiHistoryCalls = 0;
  let apiFeedbackCalls = 0;
  await page.route(snapshotUrl, (route) => route.fulfill({
    json: { ...replay, mode: 'demo', candles: [], stale: true },
  }));
  await page.route(historyUrl, (route) => {
    apiHistoryCalls += 1;
    return route.fulfill({ status: 503 });
  });
  await page.route(feedbackUrl, (route) => {
    apiFeedbackCalls += 1;
    return route.fulfill({ status: 503 });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await expect(page.getByText('API DEMO', { exact: true })).toBeVisible();
  await expect(view.history.getByText('The empty API demo has no signal history.')).toBeVisible();
  await view.source.selectOption('demo');
  await expect(page.getByLabel('Demo scenario')).toBeEnabled();
  await expect(page.getByRole('button', { name: '5m', exact: true })).toBeEnabled();
  await view.history.getByRole('button', { name: 'Add feedback' }).first().click();
  await view.form.getByRole('radio', { name: 'Correct', exact: true }).check();
  await view.form.getByRole('button', { name: 'Save feedback' }).click();
  await expect(view.form.getByText('Saved in this browser.')).toBeVisible();
  expect(apiHistoryCalls).toBe(0);
  expect(apiFeedbackCalls).toBe(0);
});

test('reuses a feedback key after storage and network failures and suppresses a double click', async ({ page }) => {
  await serveReplay(page);
  let savedFeedback;
  await page.route(historyUrl, (route) => route.fulfill({
    json: [savedFeedback ? { ...record, feedback: savedFeedback } : record],
  }));
  const release = Promise.withResolvers();
  const posts = [];
  await page.route(feedbackUrl, async (route) => {
    posts.push({ headers: await route.request().allHeaders(), body: route.request().postDataJSON() });
    if (posts.length === 1) {
      await release.promise;
      return route.fulfill({ status: 503 });
    }
    if (posts.length === 2) return route.abort('failed');
    savedFeedback = posts.at(-1).body;
    return route.fulfill({
      json: { ...posts.at(-1).body, revision: posts.length - 2, saved_at: '2026-12-02T09:21:00Z' },
    });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await view.feedback();
  await view.form.getByRole('radio', { name: 'Correct', exact: true }).check();
  const save = view.form.getByRole('button', { name: 'Save feedback' });
  await save.evaluate((button) => {
    button.click();
    button.click();
  });
  await expect.poll(() => posts.length).toBe(1);
  await expect(save).toBeDisabled();
  release.resolve();
  await expect(view.form.getByRole('status')).toContainText('Local feedback storage or access is unavailable');
  await view.form.getByLabel('Note (optional)').fill('Temporary edit');
  await view.form.getByLabel('Note (optional)').fill('');
  await save.click();
  const retry = view.form.getByRole('button', { name: 'Retry feedback' });
  await expect(view.form.getByRole('status')).toContainText('The feedback response was unavailable');
  await retry.click();
  await expect(view.form.getByRole('status')).toHaveText('Receipt for revision 1 · 2 Dec 2026, 14:51 IST');
  expect(posts).toHaveLength(3);
  const keys = posts.map(({ headers }) => headers['idempotency-key']);
  expect(keys[0]).toBeTruthy();
  expect(new Set(keys).size).toBe(1);
  expect(posts.every(({ body }) => body.verdict === 'correct' && body.note === '')).toBe(true);
  expect(posts[0].headers.authorization).toBeUndefined();
  await view.form.getByRole('button', { name: 'Close' }).click();
  await expect(view.history.getByRole('button', { name: 'Correct' })).toBeFocused();
  await view.feedback('Correct');
  await view.form.getByRole('button', { name: 'Save feedback' }).click();
  await expect(view.form.getByRole('status')).toContainText('Receipt for revision 2');
  expect(posts[3].headers['idempotency-key']).not.toBe(keys[0]);
  expect(await page.evaluate(() => globalThis.localStorage.length)).toBe(0);
});

test('recovers an older receipt after reload without overwriting newer history feedback', async ({ page }) => {
  await page.route(snapshotUrl, (route) => route.fulfill({ json: replay }));
  const attempts = [];
  const verdict = 'inconclusive';
  const note = 'The receipt was interrupted.';
  const newerFeedback = { verdict: 'incorrect', note: 'A different decision was recorded.' };
  await page.route(historyUrl, (route) => route.fulfill({
    json: [attempts.length ? { ...record, feedback: newerFeedback } : record],
  }));
  await page.route(feedbackUrl, async (route) => {
    attempts.push({
      key: (await route.request().allHeaders())['idempotency-key'],
      payload: route.request().postDataJSON(),
    });
    if (attempts.length === 1) return route.abort('failed');
    return route.fulfill({ json: { verdict, note, revision: 1, saved_at: '2026-12-02T09:21:00Z' } });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await view.feedback();
  await view.form.getByRole('radio', { name: 'Inconclusive' }).check();
  await view.form.getByLabel('Note (optional)').fill(note);
  await view.form.getByRole('button', { name: 'Save feedback' }).click();
  await expect(view.form.getByRole('status')).toContainText('The feedback response was unavailable');
  const pending = await page.evaluate(() => globalThis.sessionStorage.getItem('tie-api-attempt:stored-signal-1'));
  expect(JSON.parse(pending)).toEqual({ key: attempts[0].key, fingerprint: expect.stringMatching(/^[0-9a-f]{64}$/) });
  expect(pending).not.toContain(note);
  expect(pending).not.toContain(verdict);

  await view.openApi();
  await view.feedback('Incorrect');
  const retry = view.form.getByRole('button', { name: 'Retry feedback' });
  await expect(view.form.getByLabel('Note (optional)')).toHaveValue(newerFeedback.note);
  await retry.click();
  await expect(view.form.getByRole('status')).toContainText('These values differ from the unconfirmed submission.');
  expect(attempts).toHaveLength(1);
  await view.form.getByRole('radio', { name: 'Inconclusive' }).check();
  await view.form.getByLabel('Note (optional)').fill(note);
  await retry.click();
  await expect(view.form.getByRole('status')).toContainText('Receipt for revision 1');
  expect(attempts).toEqual([{ key: attempts[0].key, payload: { verdict, note } }, attempts[0]]);
  expect(await page.evaluate(() => globalThis.sessionStorage.getItem('tie-api-attempt:stored-signal-1'))).toBeNull();
  await view.form.getByRole('button', { name: 'Close' }).click();
  await view.feedback('Incorrect');
  await expect(view.form.getByLabel('Note (optional)')).toHaveValue(newerFeedback.note);
  await expect(view.form.getByRole('button', { name: 'Retry feedback' })).toBeHidden();
});

test('starts an explicitly new decision with the same values and a different key', async ({ page }) => {
  await serveReplay(page);
  const keys = [];
  await page.route(feedbackUrl, async (route) => {
    keys.push((await route.request().allHeaders())['idempotency-key']);
    if (keys.length === 1) return route.fulfill({ status: 503 });
    return route.fulfill({
      json: { ...route.request().postDataJSON(), revision: 2, saved_at: '2026-12-02T09:21:00Z' },
    });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await view.feedback();
  await view.form.getByRole('radio', { name: 'Correct', exact: true }).check();
  const save = view.form.getByRole('button', { name: 'Save feedback' });
  await save.click();
  await expect(view.form.getByRole('button', { name: 'Retry feedback' })).toBeEnabled();
  await view.form.getByRole('button', { name: 'Start new decision' }).click();
  await save.click();
  await expect(view.form.getByRole('status')).toContainText('Receipt for revision 2');
  expect(keys).toHaveLength(2);
  expect(keys[0]).not.toBe(keys[1]);
});

test('requires a new decision on conflict and replaces the retry key when the user changes the note', async ({ page }) => {
  await serveReplay(page);
  const keys = [];
  await page.route(feedbackUrl, async (route) => {
    keys.push((await route.request().allHeaders())['idempotency-key']);
    return route.fulfill({ status: keys.length === 1 ? 401 : 409 });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await view.feedback();
  await view.form.getByRole('radio', { name: 'Inconclusive' }).check();
  const save = view.form.getByRole('button', { name: 'Save feedback' });
  await save.click();
  await expect(view.form.getByRole('status')).toHaveText('Sign in to TIE again, then retry feedback.');
  await view.form.getByLabel('Note (optional)').fill('Updated review.');
  await save.click();
  await expect(view.form.getByRole('status')).toContainText('Close the form and start a new decision.');
  await expect(save).toBeDisabled();
  expect(keys).toHaveLength(2);
  expect(keys[0]).not.toBe(keys[1]);
});

test('polls a live snapshot and withholds actionable data when the API marks it stale', async ({ page }) => {
  let requested = 0;
  const live = { ...replay, mode: 'live', direction: 'BUY_CE', signal: demo.snapshot.signal, candidates: demo.snapshot.candidates };
  await page.route(historyUrl, (route) => route.fulfill({ json: [record] }));
  await page.route(snapshotUrl, (route) => {
    requested += 1;
    return route.fulfill({ json: requested === 1 ? live : { ...live, stale: true } });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await expect(page.getByText('LIVE', { exact: true })).toBeVisible();
  const signal = page.getByRole('region', { name: 'Research signal' });
  await expect(signal.getByText('BUY CE · NIFTY26D0825500CE')).toBeVisible();
  await expect(page.getByText(/Stale data · Last snapshot/)).toBeVisible();
  await expect(signal.getByText('WAIT', { exact: true })).toBeVisible();
  await expect(signal.getByText('Entry estimate')).toBeHidden();
  await expect(page.getByText('Rankings are paused while the feed is stale.')).toBeVisible();
});

test('keeps the selected interval current and refreshes objective outcomes when the signal id stays the same', async ({ page }) => {
  const advance = Promise.withResolvers();
  const forming = { time: '2026-12-02T09:20:00Z', open: 25490, high: 25495, low: 25490, close: 25495, closed: false };
  const active = {
    ...replay, mode: 'live', regime: 'Bullish', direction: 'BUY_CE', option_quote_status: 'available',
    signal: { ...demo.snapshot.signal, mode: 'live', outcome: 'pending' },
    candidates: demo.snapshot.candidates, candles_5m: fiveMinute,
  };
  let advanced = false;
  let snapshots = 0;
  await page.route(snapshotUrl, async (route) => {
    snapshots += 1;
    if (snapshots === 1) return route.fulfill({ json: active });
    await advance.promise;
    advanced = true;
    return route.fulfill({ json: { ...active, as_of: '2026-12-02T09:20:05Z', candles_5m: [...fiveMinute, forming] } });
  });
  await page.route(historyUrl, (route) => route.fulfill({
    json: [advanced ? { ...active.signal, outcome: 'target_first' } : active.signal],
  }));
  const view = new MarketDashboard(page);
  await view.openApi();
  await expect(view.history.getByRole('cell', { name: 'Pending' })).toBeVisible();
  await expect(page.locator('#regime')).toHaveText('Bullish');
  await expect(page.locator('#evidence')).toHaveText('Evidence score 86/100');
  await expect(page.locator('#reasons li').first()).toHaveText(active.signal.reasons[0]);
  await expect(page.locator('#entry')).toHaveText('₹85.00');
  await expect(page.locator('#target')).toHaveText('₹115.00');
  await expect(page.locator('#stop')).toHaveText('₹70.00');
  await expect(page.locator('#signal-meta')).toContainText('Quote age 1s');
  const ranked = page.locator('#candidate-rows tr').first();
  await expect(ranked.getByRole('cell', { name: '2s', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '5m', exact: true }).click();
  await expect(page.locator('#chart-summary')).toContainText('5m · 2 candles');
  advance.resolve();
  await expect(page.locator('#chart-summary')).toHaveText('5m · 3 candles · Forming 14:50 IST · 25,495.00');
  await expect(ranked.getByRole('cell', { name: '4s', exact: true })).toBeVisible();
  await expect(view.history.getByRole('cell', { name: 'Target first' })).toBeVisible();
  await expect(page.locator('#accuracy')).toHaveText('100.0%');
});

test('holds an actionable payload when the option quotes are stale', async ({ page }) => {
  await page.route(snapshotUrl, (route) => route.fulfill({
    json: {
      ...replay, mode: 'live', direction: 'BUY_CE', signal: demo.snapshot.signal,
      candidates: demo.snapshot.candidates, option_quote_status: 'stale',
    },
  }));
  await page.route(historyUrl, (route) => route.fulfill({ json: [] }));
  const view = new MarketDashboard(page);
  await view.openApi();
  const signal = page.getByRole('region', { name: 'Research signal' });
  await expect(signal.getByText('WAIT', { exact: true })).toBeVisible();
  await expect(signal.getByText('Entry estimate')).toBeHidden();
  await expect(page.locator('#candidate-rows tr')).toHaveCount(0);
  await expect(page.getByText('Rankings are paused while option quotes are stale.')).toBeVisible();
});

test('keeps a live feedback retry available when snapshot polling fails', async ({ page }) => {
  let snapshots = 0;
  const allowPollFailure = Promise.withResolvers();
  await page.route(snapshotUrl, async (route) => {
    snapshots += 1;
    if (snapshots === 1) return route.fulfill({ json: { ...replay, mode: 'live' } });
    await allowPollFailure.promise;
    return route.fulfill({ status: 503 });
  });
  await page.route(historyUrl, (route) => route.fulfill({ json: [record] }));
  const keys = [];
  await page.route(feedbackUrl, async (route) => {
    keys.push((await route.request().allHeaders())['idempotency-key']);
    if (keys.length === 1) return route.fulfill({ status: 503 });
    return route.fulfill({
      json: { ...route.request().postDataJSON(), revision: 1, saved_at: '2026-12-02T09:21:00Z' },
    });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await view.feedback();
  await view.form.getByRole('radio', { name: 'Correct', exact: true }).check();
  await view.form.getByRole('button', { name: 'Save feedback' }).click();
  const retry = view.form.getByRole('button', { name: 'Retry feedback' });
  await expect(retry).toBeEnabled();
  allowPollFailure.resolve();
  await expect(page.getByRole('alert')).toContainText('could not provide the market snapshot');
  await retry.click();
  await expect(view.form.getByRole('status')).toContainText('Receipt for revision 1');
  expect(keys).toEqual([keys[0], keys[0]]);
});

test('keeps an unacknowledged key when a market challenge dismisses the editor during the POST', async ({ page }) => {
  let snapshots = 0;
  const allowChallenge = Promise.withResolvers();
  const allowReceipt = Promise.withResolvers();
  const keys = [];
  let savedFeedback;
  await page.route(snapshotUrl, async (route) => {
    snapshots += 1;
    if (snapshots === 1) return route.fulfill({ json: { ...replay, mode: 'live' } });
    if (snapshots === 2) {
      await allowChallenge.promise;
      return route.fulfill({ status: 401 });
    }
    return route.fulfill({ json: replay });
  });
  await page.route(historyUrl, (route) => route.fulfill({
    json: [savedFeedback ? { ...record, feedback: savedFeedback } : record],
  }));
  await page.route(feedbackUrl, async (route) => {
    keys.push((await route.request().allHeaders())['idempotency-key']);
    savedFeedback = route.request().postDataJSON();
    if (keys.length === 1) await allowReceipt.promise;
    return route.fulfill({ json: { ...savedFeedback, revision: 1, saved_at: '2026-12-02T09:21:00Z' } });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await view.feedback();
  await view.form.getByRole('radio', { name: 'Correct', exact: true }).check();
  await view.form.getByRole('button', { name: 'Save feedback' }).click();
  await expect.poll(() => keys.length).toBe(1);
  allowChallenge.resolve();
  await expect(page.getByRole('alert')).toHaveText('Sign in to TIE to access the market snapshot.');
  await expect(view.form).toBeHidden();
  await page.getByRole('button', { name: 'Retry market snapshot' }).click();
  await expect(view.history.getByRole('button', { name: 'Correct' })).toBeDisabled();
  await expect(view.source).toBeDisabled();
  expect(keys).toHaveLength(1);
  allowReceipt.resolve();
  await expect(view.source).toBeEnabled();
  await view.feedback('Correct');
  await view.form.getByRole('button', { name: 'Retry feedback' }).click();
  await expect(view.form.getByRole('status')).toContainText('Receipt for revision 1');
  expect(keys).toEqual([keys[0], keys[0]]);
});

test('fetches signal history again when a signal changes during an active history request', async ({ page }) => {
  const firstHistory = Promise.withResolvers();
  const updated = { ...demo.snapshot.signal, id: 'new-live-signal' };
  let snapshots = 0;
  let histories = 0;
  await page.route(snapshotUrl, (route) => {
    snapshots += 1;
    return route.fulfill({
      json: { ...replay, mode: 'live', ...(snapshots === 1 ? {} : { signal: updated, direction: 'BUY_CE' }) },
    });
  });
  await page.route(historyUrl, async (route) => {
    histories += 1;
    if (histories === 1) {
      await firstHistory.promise;
      return route.fulfill({ json: [record] });
    }
    return route.fulfill({ json: [updated, record] });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await expect(page.getByText('LIVE', { exact: true })).toBeVisible();
  await expect.poll(() => histories).toBe(1);
  await expect(page.getByRole('region', { name: 'Research signal' }).getByText(/BUY CE/)).toBeVisible();
  expect(histories).toBe(1);
  firstHistory.resolve();
  await expect(view.history.getByRole('cell', { name: 'BUY CE' })).toBeVisible();
  expect(histories).toBe(2);
});

test('replaces live history when WAIT crosses an IST session date boundary', async ({ page }) => {
  const advance = Promise.withResolvers();
  const beforeMidnight = '2026-12-02T18:29:00Z';
  const afterMidnight = '2026-12-02T18:31:00Z';
  const next = { ...demo.history[0], id: 'next-session', created_at: '2026-12-02T18:30:00Z' };
  let snapshots = 0;
  let histories = 0;
  await page.route(snapshotUrl, async (route) => {
    snapshots += 1;
    if (snapshots > 1) await advance.promise;
    return route.fulfill({ json: { ...replay, mode: 'live', as_of: snapshots === 1 ? beforeMidnight : afterMidnight } });
  });
  await page.route(historyUrl, (route) => {
    histories += 1;
    return route.fulfill({ json: [record, next] });
  });
  const view = new MarketDashboard(page);
  await view.openApi();
  await expect(view.history.getByRole('cell', { name: 'BUY PE' })).toBeVisible();
  await expect(view.history.getByText('2 Dec 2026', { exact: true })).toBeVisible();
  advance.resolve();
  await expect(view.history.getByText('3 Dec 2026', { exact: true })).toBeVisible();
  await expect(view.history.getByRole('cell', { name: 'WAIT' })).toBeVisible();
  await expect(view.history.getByRole('cell', { name: 'BUY PE' })).toHaveCount(0);
  expect(histories).toBe(2);
});
