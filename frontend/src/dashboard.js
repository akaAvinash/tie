import demoUrl from './demo-snapshot.json?url&no-inline';
import { serviceStatus } from './health.js';
import { mountPriceChart } from './price-chart.js';
import {
  candlesForInterval, dateIST, demoScenario, displayDirection, displayJudge, displayOutcome, formatPremium,
  formatPrice, loadDemo, quoteAge, sessionOutcomes, timeIST,
} from './research.js';

const byId = (id) => document.getElementById(id);
const write = (id, text) => { byId(id).textContent = text; };
const scenario = byId('scenario');
const retry = byId('retry');
const intervalButtons = [...document.querySelectorAll('[data-interval]')];
const draw = mountPriceChart(byId('price-chart'));
const feedbackForm = byId('feedback');
const feedbackChoices = [...feedbackForm.querySelectorAll('[name="verdict"]')];
const soundButton = byId('sound');
const verdictLabels = { correct: 'Correct', incorrect: 'Incorrect', inconclusive: 'Inconclusive' };
const tones = { BUY_CE: 'positive', BUY_PE: 'negative', WAIT: '' };
const soundedSignals = new Set();
let audio;
let fixture;
let current;
let interval = 15;
let editing;

function renderChart(snapshot, overlays) {
  const bars = candlesForInterval(snapshot.candles, interval);
  draw(bars, overlays);
  const recent = bars.at(-1);
  byId('chart-empty').hidden = Boolean(recent);
  write('chart-empty', 'No candles available.');
  byId('chart-key').hidden = !overlays;
  if (overlays) {
    write('support', formatPrice(overlays.support));
    write('resistance', formatPrice(overlays.resistance));
  }
  write('chart-summary', recent
    ? `${interval}m · ${bars.length} candles · ${recent.closed ? 'Closed' : 'Forming'} ${timeIST(recent.time)} IST · ${formatPrice(recent.close)}`
    : '');
}

function signalLabel(signal, direction = signal.direction) {
  return [displayDirection[direction], signal?.contract?.symbol].filter(Boolean).join(' · ');
}

function renderSignal({ as_of: asOf, direction, evidence_score: score, signal, stale }) {
  byId('direction').className = `signal-direction ${tones[direction]}`;
  write('direction', signalLabel(signal, direction));
  write('evidence', `Evidence score ${score ?? '—'}${score == null ? '' : '/100'}`);
  write('judge', displayJudge[signal?.judge_status] ?? '—');

  const { contract, entry, target, stop, spot_entry: spot, spot_target: spotTarget,
    spot_invalidation: invalidation, reasons = [] } = signal ?? {};
  byId('signal-meta').hidden = !contract;
  if (contract) {
    const captured = timeIST(signal.created_at);
    write('signal-meta', `Expiry ${dateIST(contract.expiry)} · Captured ${captured} IST · Quote age ${quoteAge(contract.quote_time, signal.created_at)}`);
  }
  byId('premium').hidden = [entry, target, stop].every((value) => value == null);
  write('entry', formatPremium(entry));
  write('target', formatPremium(target));
  write('stop', formatPremium(stop));
  byId('spot-levels').hidden = [spot, spotTarget, invalidation].every((value) => value == null);
  write('spot-entry', formatPrice(spot));
  write('spot-target', formatPrice(spotTarget));
  write('spot-invalidation', formatPrice(invalidation));

  const items = reasons.map((reason) => {
    const li = document.createElement('li');
    li.textContent = reason;
    return li;
  });
  byId('reasons').replaceChildren(...items);
  byId('reasons-empty').hidden = items.length > 0;
  write('reasons-empty', stale ? `Market data is stale as of ${timeIST(asOf)} IST. The signal is on hold.` : 'No rationale available.');
}

function tableRow(values) {
  const row = document.createElement('tr');
  for (const value of values) row.insertCell().textContent = value;
  return row;
}

function renderCandidates({ candidates, as_of: asOf, signal, stale }) {
  const rows = candidates.toSorted((a, b) => b.score - a.score).map((candidate) => {
    const selected = candidate.symbol === signal?.contract?.symbol;
    const row = tableRow([
      candidate.symbol, dateIST(candidate.expiry), `${formatPremium(candidate.bid)} / ${formatPremium(candidate.ask)}`,
      formatPrice(candidate.delta), quoteAge(candidate.quote_time, asOf), candidate.score,
    ]);
    if (selected) {
      row.className = 'selected';
      row.cells[0].append(' (signal)');
    }
    return row;
  });
  byId('candidate-rows').replaceChildren(...rows);
  byId('ranking-empty').hidden = rows.length > 0;
  write('ranking-empty', stale ? 'Rankings are paused while the feed is stale.' : 'No eligible contracts in this snapshot.');
}

const feedbackKey = (id) => `tie-demo-feedback:${id}`;

function savedFeedback(signal) {
  try {
    return JSON.parse(localStorage.getItem(feedbackKey(signal.id))) ?? signal.feedback;
  } catch {
    return signal.feedback;
  }
}

function feedbackLabel(signal) {
  const saved = savedFeedback(signal);
  return verdictLabels[saved?.verdict] ?? 'Add feedback';
}

function openFeedback(signal, button) {
  const saved = savedFeedback(signal);
  editing = { signal, button };
  feedbackForm.reset();
  for (const input of feedbackChoices) input.checked = input.value === saved?.verdict;
  byId('feedback-note').value = saved?.note ?? '';
  write('feedback-status', '');
  write('feedback-title', `Demo feedback · ${displayDirection[signal.direction]} · ${timeIST(signal.created_at)} IST`);
  feedbackForm.hidden = false;
  byId('feedback-title').focus();
}

function closeFeedback(restoreFocus = false) {
  feedbackForm.hidden = true;
  if (restoreFocus) editing?.button.focus();
  editing = undefined;
}

function renderHistory(history, asOf) {
  closeFeedback();
  const rows = history.map((signal) => {
    const row = tableRow([
      timeIST(signal.created_at), displayDirection[signal.direction], signal.contract?.symbol ?? '—',
      formatPremium(signal.entry), formatPremium(signal.target), formatPremium(signal.stop), displayOutcome[signal.outcome],
    ]);
    row.cells[1].className = tones[signal.direction];
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = feedbackLabel(signal);
    button.setAttribute('aria-description', `${displayDirection[signal.direction]} at ${timeIST(signal.created_at)} IST`);
    button.addEventListener('click', () => openFeedback(signal, button));
    row.insertCell().append(button);
    return row;
  });
  byId('history-rows').replaceChildren(...rows);
  byId('history-empty').hidden = rows.length > 0;
  write('history-empty', 'No recorded signals in this snapshot.');
  write('history-date', asOf ? dateIST(asOf) : 'Demo session');
  for (const [id, value] of Object.entries(sessionOutcomes(history))) write(id, asOf ? value : '—');
}

feedbackForm.addEventListener('submit', (event) => {
  event.preventDefault();
  if (!editing) return;
  const fields = new FormData(feedbackForm);
  const { signal, button } = editing;
  try {
    localStorage.setItem(feedbackKey(signal.id), JSON.stringify({
      verdict: fields.get('verdict'), note: fields.get('note'),
    }));
    button.textContent = feedbackLabel(signal);
    write('feedback-status', 'Saved in this browser.');
  } catch {
    write('feedback-status', 'Could not save feedback. Browser storage is unavailable.');
  }
});
byId('feedback-close').addEventListener('click', () => closeFeedback(true));

soundButton.addEventListener('click', async () => {
  if (soundButton.getAttribute('aria-pressed') === 'true') {
    soundButton.setAttribute('aria-pressed', 'false');
    return;
  }
  soundButton.disabled = true;
  try {
    audio ??= new AudioContext();
    await audio.resume();
    const visibleSignal = current?.snapshot.signal;
    if (visibleSignal) soundedSignals.add(visibleSignal.id);
    soundButton.setAttribute('aria-pressed', 'true');
  } catch {
    soundButton.textContent = 'Alert sound unavailable';
  } finally {
    soundButton.disabled = false;
  }
});

function announceSignal({ signal, stale, direction }) {
  if (soundButton.getAttribute('aria-pressed') !== 'true' || direction === 'WAIT'
    || stale || !signal || soundedSignals.has(signal.id)) return;
  soundedSignals.add(signal.id);
  const tone = audio.createOscillator();
  const volume = audio.createGain();
  const start = audio.currentTime;
  tone.frequency.value = 550;
  volume.gain.setValueAtTime(0.08, start);
  volume.gain.exponentialRampToValueAtTime(0.001, start + 0.22);
  tone.connect(volume).connect(audio.destination);
  tone.start(start);
  tone.stop(start + 0.23);
}

function showSnapshot() {
  const next = demoScenario(fixture, scenario.value);
  const { snapshot, history, overlays } = next;
  const { as_of: asOf, candles, regime, stale } = snapshot;
  renderChart(snapshot, overlays);
  renderSignal(snapshot);
  renderCandidates(snapshot);
  renderHistory(history, asOf);
  current = next;
  write('spot-price', formatPrice(candles.at(-1)?.close));
  write('regime-label', stale ? 'Last market regime' : 'Market regime');
  write('regime', regime);
  const stamp = `${dateIST(asOf)}, ${timeIST(asOf)} IST`;
  setFeed(stale ? 'stale' : 'ready', stale ? `Stale data · Last snapshot ${stamp}` : `Snapshot ${stamp}`);
  announceSignal(snapshot);
}

function setFeed(state, message) {
  byId('feed-status').closest('.feed-bar').dataset.state = state;
  byId('market-layout').setAttribute('aria-busy', state === 'loading');
  write('feed-status', message);
}

function showUnavailable() {
  current = undefined;
  draw([], null);
  byId('chart-key').hidden = true;
  byId('chart-empty').hidden = false;
  write('chart-empty', 'Candles unavailable.');
  write('chart-summary', '');
  write('spot-price', '—');
  write('regime-label', 'Market regime');
  write('regime', '—');
  renderSignal({ direction: 'WAIT' });
  renderCandidates({ candidates: [] });
  renderHistory([], null);
  byId('load-error').hidden = false;
  setFeed('error', 'Feed unavailable · WAIT');
}

async function refreshDemo() {
  const restoreFocus = retry === document.activeElement;
  byId('load-error').hidden = true;
  retry.disabled = true;
  scenario.disabled = true;
  setFeed('loading', 'Loading demo snapshot…');
  write('chart-empty', 'Loading candles…');
  write('direction', 'Loading…');
  try {
    fixture = await loadDemo(demoUrl);
    showSnapshot();
    if (restoreFocus) byId('feed-status').focus();
  } catch {
    showUnavailable();
  } finally {
    retry.disabled = false;
    scenario.disabled = !current;
    if (restoreFocus && !current) retry.focus();
  }
}

retry.addEventListener('click', refreshDemo);
scenario.addEventListener('change', showSnapshot);
for (const button of intervalButtons) {
  button.addEventListener('click', () => {
    interval = Number(button.dataset.interval);
    for (const choice of intervalButtons) choice.setAttribute('aria-pressed', choice === button);
    if (current) renderChart(current.snapshot, current.overlays);
  });
}
void refreshDemo();

const healthResult = await serviceStatus();
const checkedAt = new Date();
write('health-result', healthResult);
const healthTime = byId('health-time');
healthTime.dateTime = checkedAt.toISOString();
healthTime.textContent = `${timeIST(checkedAt)} IST`;
healthTime.hidden = false;
