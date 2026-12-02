import assert from 'node:assert/strict';
import test from 'node:test';

import { serviceStatus } from '../src/health.js';

test('checks the same-origin health endpoint and reports a healthy response', async () => {
  const status = await serviceStatus(async (path, options) => {
    assert.equal(path, '/health');
    assert.deepEqual(options, { cache: 'no-store' });
    return Response.json({ status: 'ok' });
  });

  assert.equal(status, 'Operational');
});

test('reports failed HTTP responses and unexpected health states', async () => {
  assert.equal(await serviceStatus(async () => new Response(null, { status: 503 })), 'Unavailable');
  assert.equal(await serviceStatus(async () => Response.json({ status: 'other' })), 'Unavailable');
});

test('reports network errors and malformed JSON', async () => {
  const offline = async () => {
    throw new TypeError('Network unavailable');
  };

  assert.equal(await serviceStatus(offline), 'Unavailable');
  assert.equal(await serviceStatus(async () => new Response('not json')), 'Unavailable');
});

test('uses the browser fetch by default', async (context) => {
  const fetch = context.mock.method(globalThis, 'fetch', async () => Response.json({ status: 'ok' }));

  assert.equal(await serviceStatus(), 'Operational');
  assert.equal(fetch.mock.callCount(), 1);
});
