import assert from 'node:assert/strict';
import test from 'node:test';
import {
  acknowledgeFeedbackAttempt, feedbackAttempt, hasPendingFeedback, MarketApiError, readHistory,
  readSnapshot, sameFeedback, saveApiFeedback,
} from '../src/market-api.js';

test.beforeEach((context) => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const items = new Map();
  const storage = {
    getItem(key) { return items.get(key) ?? null; },
    setItem(key, value) { items.set(key, value); },
    removeItem(key) { items.delete(key); },
  };
  Object.defineProperty(globalThis, 'sessionStorage', { value: storage, configurable: true });
  context.after(() => {
    if (previous) Object.defineProperty(globalThis, 'sessionStorage', previous);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });
});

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

test('reuses the key for an equivalent retry and creates new keys for new decisions', async () => {
  const id = 'key-rules';
  assert.equal(hasPendingFeedback(id), false);
  const initial = await feedbackAttempt(id, { verdict: 'correct' });
  assert.match(initial.key, /^[0-9a-f-]{36}$/);
  assert.equal(hasPendingFeedback(id), true);
  const retry = await feedbackAttempt(id, { verdict: 'correct', note: '' });
  assert.deepEqual(retry, initial);
  assert.equal(sameFeedback(initial.payload, { verdict: 'correct' }), true);
  assert.equal(sameFeedback(initial.payload, { verdict: 'incorrect' }), false);
  assert.equal(sameFeedback(initial.payload, { verdict: 'correct', note: 'updated' }), false);
  assert.equal(sameFeedback(initial.payload, { verdict: 'correct', note: '' }), true);
  const changedNote = await feedbackAttempt(id, { verdict: 'correct', note: 'updated' });
  assert.deepEqual(changedNote.payload, { verdict: 'correct', note: 'updated' });
  assert.notEqual(changedNote.key, initial.key);
  const entry = JSON.parse(globalThis.sessionStorage.getItem(`tie-api-attempt:${id}`));
  assert.deepEqual(Object.keys(entry).sort(), ['fingerprint', 'key']);
  assert.match(entry.fingerprint, /^[0-9a-f]{64}$/);
  const deniedRecovery = await feedbackAttempt(id, initial.payload, { recoverOnly: true });
  assert.equal(deniedRecovery, null);
  assert.deepEqual(await feedbackAttempt(id, changedNote.payload, { recoverOnly: true }), changedNote);
  const newDecision = await feedbackAttempt(id, changedNote.payload, { newDecision: true });
  assert.notEqual(newDecision.key, changedNote.key);
  const otherSignal = await feedbackAttempt('another-signal', changedNote.payload);
  assert.notEqual(otherSignal.key, newDecision.key);
  globalThis.sessionStorage.setItem(`tie-api-attempt:${id}`, JSON.stringify({ ...entry, key: false }));
  assert.match((await feedbackAttempt(id, changedNote.payload)).key, /^[0-9a-f-]{36}$/);
});

test('retains an unacknowledged write until the receipt is shown or the key conflicts', async (context) => {
  const id = 'write-retry';
  const payload = { verdict: 'correct', note: '' };
  const first = await feedbackAttempt(id, payload);
  const mock = context.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 503 }));
  await assert.rejects(saveApiFeedback(id, first), { status: 503 });
  assert.deepEqual(await feedbackAttempt(id, payload), first);
  const receipt = { ...payload, revision: 1, saved_at: '2026-12-02T10:00:00Z' };
  mock.mock.mockImplementationOnce(async () => Response.json(receipt));
  await saveApiFeedback(id, first);
  assert.equal(hasPendingFeedback(id), true);
  acknowledgeFeedbackAttempt(id, 'other-key');
  assert.equal(hasPendingFeedback(id), true);
  acknowledgeFeedbackAttempt(id, first.key);
  assert.equal(globalThis.sessionStorage.getItem(`tie-api-attempt:${id}`), null);
  const next = await feedbackAttempt(id, payload);
  assert.notEqual(next.key, first.key);
  mock.mock.mockImplementationOnce(async () => new Response(null, { status: 409 }));
  await assert.rejects(saveApiFeedback(id, next), { status: 409 });
  assert.equal(globalThis.sessionStorage.getItem(`tie-api-attempt:${id}`), null);
});

test('keeps the retry key in memory when tab storage is unavailable', async (context) => {
  const unavailable = () => { throw new Error('storage unavailable'); };
  context.mock.method(globalThis.sessionStorage, 'getItem', unavailable);
  context.mock.method(globalThis.sessionStorage, 'setItem', unavailable);
  context.mock.method(globalThis.sessionStorage, 'removeItem', unavailable);
  const id = 'storage-fallback';
  const payload = { verdict: 'inconclusive', note: '' };
  const first = await feedbackAttempt(id, payload);
  assert.deepEqual(await feedbackAttempt(id, payload), first);
  context.mock.method(globalThis, 'fetch', async () =>
    Response.json({ ...payload, revision: 1, saved_at: '2026-12-02T10:00:00Z' }));
  await saveApiFeedback(id, first);
  assert.deepEqual(await feedbackAttempt(id, payload), first);
  acknowledgeFeedbackAttempt(id, first.key);
  assert.notEqual((await feedbackAttempt(id, payload)).key, first.key);
});

test('sends one encoded signal path, a key header, and the normalized body, returning the receipt', async (context) => {
  const receipt = { verdict: 'correct', note: '', revision: 1, saved_at: '2026-12-02T10:00:00Z' };
  const mock = context.mock.method(globalThis, 'fetch', async () => Response.json(receipt));
  const attempt = { key: 'opaque-key', payload: { verdict: 'correct', note: '' } };
  assert.deepEqual(await saveApiFeedback('stored/01', attempt), receipt);
  const [path, options] = mock.mock.calls[0].arguments;
  assert.equal(path, '/api/v1/signals/stored%2F01/feedback');
  assert.equal(options.method, 'POST');
  assert.deepEqual(options.headers, { 'Content-Type': 'application/json', 'Idempotency-Key': 'opaque-key' });
  assert.deepEqual(JSON.parse(options.body), { verdict: 'correct', note: '' });
});

test('rejects a successful HTTP response without a valid matching receipt', async (context) => {
  const receipt = { verdict: 'correct', note: '', revision: 1, saved_at: '2026-12-02T10:00:00Z' };
  const attempt = await feedbackAttempt('invalid-receipt', { verdict: 'correct' });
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
