const memoryAttempts = new Map();
const attemptSlot = (signalId) => `tie-api-attempt:${signalId}`;

export class MarketApiError extends Error {
  constructor(status) {
    super(`Market API returned HTTP ${status}`);
    this.status = status;
  }
}

async function request(path, { signal, ...options }) {
  const timeout = AbortSignal.timeout(8000);
  const response = await fetch(`/api/v1/${path}`, {
    ...options,
    credentials: 'same-origin',
    cache: 'no-store',
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
  if (!response.ok) throw new MarketApiError(response.status);
  return response.json();
}

export const readSnapshot = (signal) => request('snapshot', { signal });
export const readHistory = (signal) => request('signals', { signal });

export async function saveApiFeedback(signalId, { key, payload }) {
  let receipt;
  try {
    receipt = await request(`signals/${encodeURIComponent(signalId)}/feedback`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
      body: JSON.stringify(payload),
    });
  } catch (error) {
    if (error.status === 409) acknowledgeFeedbackAttempt(signalId, key);
    throw error;
  }
  if (!receipt || receipt.verdict !== payload.verdict || receipt.note !== payload.note
    || !Number.isInteger(receipt.revision) || receipt.revision < 1 || !Number.isFinite(Date.parse(receipt.saved_at))) {
    throw new Error('Invalid feedback receipt');
  }
  return receipt;
}

export function sameFeedback(payload, { verdict, note }) {
  return payload.verdict === verdict && payload.note === (note ?? '');
}

function storedAttempt(signalId) {
  if (memoryAttempts.has(signalId)) return memoryAttempts.get(signalId);
  try {
    return JSON.parse(sessionStorage.getItem(attemptSlot(signalId)));
  } catch {
    return null;
  }
}

function rememberAttempt(signalId, attempt) {
  try {
    if (attempt) sessionStorage.setItem(attemptSlot(signalId), JSON.stringify(attempt));
    else sessionStorage.removeItem(attemptSlot(signalId));
    memoryAttempts.delete(signalId);
  } catch {
    memoryAttempts.set(signalId, attempt);
  }
}

export function acknowledgeFeedbackAttempt(signalId, key) {
  if (storedAttempt(signalId)?.key === key) rememberAttempt(signalId, null);
}

export function hasPendingFeedback(signalId) {
  return typeof storedAttempt(signalId)?.key === 'string';
}

export async function feedbackAttempt(signalId, { verdict, note }, { newDecision = false, recoverOnly = false } = {}) {
  const payload = { verdict, note: note ?? '' };
  // Keep the retry identity in this tab without storing the submitted feedback text.
  const encoded = new TextEncoder().encode(JSON.stringify(payload));
  const digest = await crypto.subtle.digest('SHA-256', encoded);
  const fingerprint = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
  const previous = storedAttempt(signalId);
  const matching = previous?.fingerprint === fingerprint && typeof previous.key === 'string';
  if (recoverOnly && !matching) return null;
  const key = !newDecision && matching ? previous.key : crypto.randomUUID();
  rememberAttempt(signalId, { key, fingerprint });
  return { key, payload };
}
