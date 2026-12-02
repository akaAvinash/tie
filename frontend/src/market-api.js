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
  const receipt = await request(`signals/${encodeURIComponent(signalId)}/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
    body: JSON.stringify(payload),
  });
  if (!receipt || receipt.verdict !== payload.verdict || receipt.note !== payload.note
    || !Number.isInteger(receipt.revision) || receipt.revision < 1 || !Number.isFinite(Date.parse(receipt.saved_at))) {
    throw new Error('Invalid feedback receipt');
  }
  return receipt;
}

export function sameFeedback(payload, { verdict, note }) {
  return payload.verdict === verdict && payload.note === (note ?? '');
}

export function feedbackAttempt(previous, { verdict, note }, createKey = () => crypto.randomUUID()) {
  if (previous && sameFeedback(previous.payload, { verdict, note })) return previous;
  return { key: createKey(), payload: { verdict, note: note ?? '' } };
}
