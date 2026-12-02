import assert from 'node:assert/strict';
import test from 'node:test';
import demo from '../src/demo-snapshot.json' with { type: 'json' };
import {
  candlesForInterval, dateIST, demoScenario, formatPremium, formatPrice, loadDemo, quoteAge, sessionOutcomes,
  timeIST, toSeconds,
} from '../src/research.js';

test('displays timestamp, date, premiums and quote age independently from browser locale and wall clock', () => {
  assert.equal(dateIST('2026-12-01T19:00:00Z'), '2 Dec 2026');
  assert.equal(timeIST('2026-12-02T09:20:03Z'), '14:50');
  assert.equal(formatPrice(25450), '25,450.00');
  assert.equal(formatPrice(null), '—');
  assert.equal(formatPremium(0), '₹0.00');
  assert.equal(formatPremium(undefined), '—');
  assert.equal(quoteAge('2026-12-02T09:20:01Z', '2026-12-02T09:20:03Z'), '2s');
  assert.equal(quoteAge('2026-12-02T09:20:05Z', '2026-12-02T09:20:03Z'), '—');
});

test('groups 5m candles from the session open into 15m OHLC and flags partial or missing bars', () => {
  const candles = demo.snapshot.candles;
  assert.equal(candlesForInterval(candles, 5), candles);
  assert.deepEqual(candlesForInterval(candles, 15)[0], {
    time: '2026-12-02T03:45:00.000Z',
    open: candles[0].open,
    high: Math.max(...candles.slice(0, 3).map(({ high }) => high)),
    low: Math.min(...candles.slice(0, 3).map(({ low }) => low)),
    close: candles[2].close,
    closed: true,
  });
  assert.equal(candlesForInterval(candles, 15).at(-1).closed, false);
  const [first, second, third, fourth] = candles;
  assert.equal(candlesForInterval([first, { ...second, closed: false }, third], 15)[0].closed, false);
  assert.equal(candlesForInterval([first, third], 15)[0].closed, false);
  assert.equal(candlesForInterval([first, { ...second, time: third.time }, third, fourth], 15)[0].closed, false);
});

test('withholds current contracts on WAIT and stale data, preserving only as-of history', () => {
  const breakout = demoScenario(demo, 'breakout');
  assert.equal(breakout.snapshot.mode, 'demo');
  assert.equal(breakout.snapshot.direction, 'BUY_CE');
  assert.equal(breakout.history[0].id, breakout.snapshot.signal.id);
  assert.ok(breakout.overlays.trendline.length);

  const wait = demoScenario(demo, 'wait');
  assert.equal(wait.snapshot.direction, 'WAIT');
  assert.deepEqual(wait.snapshot.candidates, []);
  assert.equal(wait.overlays, null);
  assert.ok(wait.snapshot.candles.every(({ time }) => toSeconds(time) < toSeconds(wait.snapshot.as_of)));
  assert.ok(wait.history.every(({ created_at }) => toSeconds(created_at) <= toSeconds(wait.snapshot.as_of)));

  const stale = demoScenario(demo, 'stale');
  assert.equal(stale.snapshot.direction, 'WAIT');
  assert.equal(stale.snapshot.stale, true);
  assert.equal(stale.snapshot.signal, null);
  assert.equal(stale.snapshot.evidence_score, null);
  assert.deepEqual(stale.snapshot.candidates, []);
  assert.deepEqual(stale.history, breakout.history);
  assert.equal(demo.snapshot.direction, 'BUY_CE');
});

test('uses only objective target and stop outcomes as the accuracy denominator', () => {
  const correctFeedback = { verdict: 'correct' };
  const signals = [
    { direction: 'BUY_CE', outcome: 'stop_first', feedback: correctFeedback },
    { direction: 'BUY_PE', outcome: 'target_first' },
    { direction: 'BUY_CE', outcome: 'pending', feedback: correctFeedback },
    { direction: 'BUY_CE', outcome: 'ambiguous' },
    { direction: 'WAIT', outcome: 'unavailable' },
  ];
  assert.deepEqual(sessionOutcomes(signals), { won: 1, lost: 1, unresolved: 2, accuracy: '50.0%' });
  assert.deepEqual(sessionOutcomes([]), { won: 0, lost: 0, unresolved: 0, accuracy: '—' });
});

test('loads a demo snapshot with a timeout and surfaces HTTP, network and parse errors', async (context) => {
  const request = context.mock.method(globalThis, 'fetch', async () => Response.json(demo));
  assert.deepEqual(await loadDemo('/assets/demo-snapshot.json'), demo);
  const [url, options] = request.mock.calls[0].arguments;
  assert.equal(url, '/assets/demo-snapshot.json');
  assert.equal(options.cache, 'no-store');
  assert.ok(options.signal instanceof AbortSignal);

  await assert.rejects(loadDemo('/demo', async () => new Response(null, { status: 503 })), /request failed/);
  await assert.rejects(loadDemo('/demo', async () => { throw new TypeError('offline'); }), /offline/);
  await assert.rejects(loadDemo('/demo', async () => new Response('invalid JSON')), SyntaxError);
});
