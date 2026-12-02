const inIndia = { timeZone: 'Asia/Kolkata' };
const clock = new Intl.DateTimeFormat('en-GB', { ...inIndia, hour: '2-digit', minute: '2-digit' });
const calendar = new Intl.DateTimeFormat('en-IN', { ...inIndia, day: 'numeric', month: 'short', year: 'numeric' });
const prices = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const premiums = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' });

export const displayDirection = { BUY_CE: 'BUY CE', BUY_PE: 'BUY PE', WAIT: 'WAIT' };
export const displayOutcome = {
  pending: 'Pending', target_first: 'Target first', stop_first: 'Stop first',
  expired: 'Expired', ambiguous: 'Ambiguous', unavailable: 'Unavailable',
};
export const displayJudge = { off: 'Off', approve: 'Approve', reject: 'Reject', wait: 'Wait', error: 'Error' };

export const toSeconds = (time) => Date.parse(time) / 1000;
export const dateIST = (time) => calendar.format(new Date(time));
export const timeIST = (time) => clock.format(new Date(time));
export const formatPrice = (value) => value == null ? '—' : prices.format(value);
export const formatPremium = (value) => value == null ? '—' : premiums.format(value);

export function quoteAge(quoteTime, referenceTime) {
  const seconds = Math.floor(toSeconds(referenceTime) - toSeconds(quoteTime));
  return seconds >= 0 ? `${seconds}s` : '—';
}

export function candlesForInterval(candles, interval) {
  if (interval === 5) return candles;

  // IST is UTC+05:30, so 09:15 IST and each subsequent 15m boundary align to UTC quarter hours.
  const groups = Map.groupBy(candles, (candle) => Math.floor(toSeconds(candle.time) / 900) * 900);
  return Array.from(groups, ([start, bars]) => ({
    time: new Date(start * 1000).toISOString(),
    open: bars[0].open,
    high: Math.max(...bars.map((bar) => bar.high)),
    low: Math.min(...bars.map((bar) => bar.low)),
    close: bars.at(-1).close,
    closed: bars.length === 3 && bars.every((bar, index) => bar.closed && toSeconds(bar.time) === start + index * 300),
  }));
}

export function sessionOutcomes(history) {
  const signals = history.filter(({ direction }) => direction !== 'WAIT');
  const won = signals.filter(({ outcome }) => outcome === 'target_first').length;
  const lost = signals.filter(({ outcome }) => outcome === 'stop_first').length;
  const resolved = won + lost;
  return {
    won, lost, unresolved: signals.length - resolved,
    accuracy: resolved === 0 ? '—' : `${((won / resolved) * 100).toFixed(1)}%`,
  };
}

export async function loadDemo(url, fetchSnapshot = fetch) {
  const response = await fetchSnapshot(url, { cache: 'no-store', signal: AbortSignal.timeout(8000) });
  if (!response.ok) throw new Error('Demo snapshot request failed');
  return response.json();
}

export function demoScenario(demo, scenario) {
  const { snapshot, history, overlays } = demo;
  if (scenario === 'stale') {
    return {
      snapshot: { ...snapshot, stale: true, direction: 'WAIT', evidence_score: null, candidates: [], signal: null },
      history: [snapshot.signal, ...history],
      overlays,
    };
  }
  if (scenario === 'wait') {
    const [wait] = history;
    const asOf = wait.created_at;
    return {
      snapshot: {
        ...snapshot,
        as_of: asOf,
        direction: 'WAIT',
        regime: 'Range-bound',
        evidence_score: null,
        candidates: [],
        signal: wait,
        candles: snapshot.candles.filter((candle) => toSeconds(candle.time) < toSeconds(asOf)),
      },
      history,
      // The demo trendline is published only with the later breakout example.
      overlays: null,
    };
  }
  return { snapshot, history: [snapshot.signal, ...history], overlays };
}
