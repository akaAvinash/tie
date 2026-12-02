import assert from 'node:assert/strict';
import test from 'node:test';
import { feedbackAttempt, MarketApiError, readHistory, readSnapshot, saveApiFeedback } from '../src/market-api.js';

test('uses an abortable same-origin request with caching disabled for snapshot and history', async (context) => {
  const mock = context.mock.method(globalThis, 'fetch', async () => Response.json([]));
  const source = new AbortController();
  await readSnapshot(source.signal);
  await readHistory();
  assert.deepEqual(mock.mock.calls.map(({ arguments: [path] }) => path), ['/api/v1/snapshot', '/api/v1/signals']);
  for (const { arguments: [, options] } of mock.mock.calls) {
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.cache, 'no-store');
    assert.ok(options.signal instanceof AbortSignal);
    assert.equal(options.headers, undefined);
  }
  const [, options] = mock.mock.calls[0].arguments;
  source.abort();
  assert.equal(options.signal.aborted, true);
});

test('reuses the key for an equivalent retry and creates new keys for new decisions', () => {
  const initial = feedbackAttempt(undefined, { verdict: 'correct' }, () => 'first');
  const retry = feedbackAttempt(initial, { verdict: 'correct', note: '' }, () => 'unused');
  assert.equal(retry, initial);
  const changedNote = feedbackAttempt(initial, { verdict: 'correct', note: 'updated' }, () => 'second');
  assert.deepEqual(changedNote, { key: 'second', payload: { verdict: 'correct', note: 'updated' } });
  const changedVerdict = feedbackAttempt(initial, { verdict: 'incorrect', note: '' }, () => 'third');
  assert.equal(changedVerdict.key, 'third');
  const fresh = feedbackAttempt(undefined, { verdict: 'correct', note: '' });
  assert.match(fresh.key, /^[0-9a-f-]{36}$/);
  assert.notEqual(fresh.key, initial.key);
});

test('sends one encoded signal path, a key header, and the normalized body, returning the receipt', async (context) => {
  const receipt = { verdict: 'correct', note: '', revision: 1, saved_at: '2026-12-02T10:00:00Z' };
  const mock = context.mock.method(globalThis, 'fetch', async () => Response.json(receipt));
  const attempt = feedbackAttempt(undefined, { verdict: 'correct' }, () => 'opaque-key');
  assert.deepEqual(await saveApiFeedback('stored/01', attempt), receipt);
  const [path, options] = mock.mock.calls[0].arguments;
  assert.equal(path, '/api/v1/signals/stored%2F01/feedback');
  assert.equal(options.method, 'POST');
  assert.deepEqual(options.headers, { 'Content-Type': 'application/json', 'Idempotency-Key': 'opaque-key' });
  assert.deepEqual(JSON.parse(options.body), { verdict: 'correct', note: '' });
});

test('rejects a successful HTTP response without a valid matching receipt', async (context) => {
  const receipt = { verdict: 'correct', note: '', revision: 1, saved_at: '2026-12-02T10:00:00Z' };
  const attempt = feedbackAttempt(undefined, { verdict: 'correct' });
  const mock = context.mock.method(globalThis, 'fetch', async () => Response.json(null));
  for (const sample of [
    null, { ...receipt, verdict: 'incorrect' }, { ...receipt, note: 'Different note' }, { ...receipt, revision: '1' },
    { ...receipt, revision: 0 }, { ...receipt, saved_at: 'invalid' },
  ]) {
    mock.mock.mockImplementationOnce(async () => Response.json(sample));
    await assert.rejects(saveApiFeedback('signal', attempt), /Invalid feedback receipt/);
  }
});

test('preserves HTTP status codes and rejects network or invalid JSON responses', async (context) => {
  const mock = context.mock.method(globalThis, 'fetch', async () => { throw new TypeError('offline'); });
  await assert.rejects(readSnapshot(), /offline/);
  for (const status of [401, 404, 409, 422, 503]) {
    mock.mock.mockImplementationOnce(async () => new Response(null, { status }));
    await assert.rejects(readSnapshot(), (error) => error instanceof MarketApiError && error.status === status);
  }
  mock.mock.mockImplementationOnce(async () => new Response('invalid JSON'));
  await assert.rejects(readHistory(), SyntaxError);
});
