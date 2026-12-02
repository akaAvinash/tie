import demoUrl from './demo-snapshot.json?url&no-inline';
import {
  acknowledgeFeedbackAttempt, feedbackAttempt, hasPendingFeedback, readHistory, readSnapshot, sameFeedback, saveApiFeedback,
} from './market-api.js';
import { mountPriceChart } from './price-chart.js';
import {
  candlesForInterval, dateIST, demoScenario, displayDirection, displayJudge, displayOutcome, formatPremium,
  formatPrice, loadDemo, quoteAge, sessionOutcomes, timeIST,
} from './research.js';

const byId = (id) => document.getElementById(id);
const write = (id, text) => {
  const element = byId(id);
  const content = String(text ?? '');
  if (element.textContent !== content) element.textContent = content;
};
const source = byId('source');
const scenario = byId('scenario');
const retry = byId('retry');
const retryHistory = byId('retry-history');
const intervalButtons = [...document.querySelectorAll('[data-interval]')];
const draw = mountPriceChart(byId('price-chart'));
const feedbackForm = byId('feedback');
const feedbackChoices = [...feedbackForm.querySelectorAll('[name="verdict"]')];
const saveButton = byId('save-feedback');
const newFeedback = byId('new-feedback');
const noteField = byId('feedback-note');
const soundButton = byId('sound');
const verdictLabels = { correct: 'Correct', incorrect: 'Incorrect', inconclusive: 'Inconclusive' };
const tones = { BUY_CE: 'positive', BUY_PE: 'negative', WAIT: '' };
const soundedSignals = new Set();
let audio;
let fixture;
let current;
let demoInterval = 15;
let editing;
let feedbackSaving = false;
let sourceRequest;
let pollTimer;
let historyPending = false;
let historyRequest;

function apiFailure(error, subject) {
  if (error.status === 401) return `Sign in to TIE to access ${subject}.`;
  if (error.status === 503) return `The local service could not provide ${subject}. Retry when local access or storage is available.`;
  return `Could not load ${subject}. Try again.`;
}

function renderChart(snapshot, overlays, isDemo) {
  const interval = isDemo ? demoInterval : 15;
  for (const button of intervalButtons) {
    const choice = Number(button.dataset.interval);
    button.setAttribute('aria-pressed', choice === interval);
    button.disabled = !isDemo && choice === 5;
    button.title = button.disabled ? 'The market API provides 15m candles' : '';
  }
  const bars = isDemo ? candlesForInterval(snapshot.candles, interval) : snapshot.candles;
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

function savedFeedback(signal, isDemo) {
  if (!isDemo) return signal.feedback;
  try {
    return JSON.parse(localStorage.getItem(feedbackKey(signal.id))) ?? signal.feedback;
  } catch {
    return signal.feedback;
  }
}

function feedbackLabel(signal, isDemo) {
  const saved = savedFeedback(signal, isDemo);
  return verdictLabels[saved?.verdict] ?? 'Add feedback';
}

function openFeedback(signal, button, isDemo) {
  if (feedbackSaving) return;
  const saved = savedFeedback(signal, isDemo);
  const recovering = !isDemo && hasPendingFeedback(signal.id);
  editing = { signal, button, isDemo, recovering };
  feedbackForm.reset();
  for (const input of feedbackChoices) input.checked = input.value === saved?.verdict;
  noteField.value = saved?.note ?? '';
  saveButton.disabled = false;
  saveButton.textContent = recovering ? 'Retry feedback' : 'Save feedback';
  newFeedback.hidden = !recovering;
  write('feedback-status', recovering ? 'Re-enter the verdict and note from the unconfirmed submission to retry it.' : '');
  const label = isDemo ? 'Demo feedback' : 'Signal feedback';
  write('feedback-title', `${label} · ${displayDirection[signal.direction]} · ${timeIST(signal.created_at)} IST`);
  feedbackForm.hidden = false;
  byId('feedback-title').focus();
}

function closeFeedback(restoreFocus = false) {
  feedbackForm.hidden = true;
  if (restoreFocus) editing?.button.focus();
  editing = undefined;
}

function renderHistory(history, asOf, { isDemo = false, hideOutcomes = false, message } = {}) {
  closeFeedback();
  const table = byId('history-rows');
  const focusedSignal = table.querySelector('button:focus')?.dataset.signalId;
  let focusTarget;
  const rows = history.map((signal) => {
    const row = tableRow([
      timeIST(signal.created_at), displayDirection[signal.direction], signal.contract?.symbol ?? '—',
      formatPremium(signal.entry), formatPremium(signal.target), formatPremium(signal.stop),
      hideOutcomes ? 'Unavailable in replay' : displayOutcome[signal.outcome],
    ]);
    row.cells[1].className = tones[signal.direction];
    const button = document.createElement('button');
    button.type = 'button';
    button.disabled = feedbackSaving;
    button.dataset.signalId = signal.id;
    if (signal.id === focusedSignal) focusTarget = button;
    button.textContent = feedbackLabel(signal, isDemo);
    button.setAttribute('aria-description', `${displayDirection[signal.direction]} at ${timeIST(signal.created_at)} IST`);
    button.addEventListener('click', () => openFeedback(signal, button, isDemo));
    row.insertCell().append(button);
    return row;
  });
  table.replaceChildren(...rows);
  focusTarget?.focus();
  byId('history-empty').hidden = rows.length > 0;
  write('history-empty', message ?? 'No recorded signals in this snapshot.');
  write('history-date', asOf ? dateIST(asOf) : '—');
  for (const [id, value] of Object.entries(sessionOutcomes(history))) write(id, asOf && !hideOutcomes ? value : '—');
}

function feedbackFields() {
  const fields = new FormData(feedbackForm);
  return { verdict: fields.get('verdict'), note: fields.get('note') };
}

function setSaving(saving) {
  feedbackSaving = saving;
  source.disabled = saving;
  feedbackForm.querySelector('fieldset').disabled = saving;
  noteField.disabled = saving;
  saveButton.disabled = saving;
  newFeedback.disabled = saving;
  byId('feedback-close').disabled = saving;
  for (const button of byId('history-rows').querySelectorAll('button')) button.disabled = saving;
}

function feedbackFailure(error) {
  if (error.status === 401) return 'Sign in to TIE again, then retry feedback.';
  if (error.status === 409) return 'This feedback key is already in use. Close the form and start a new decision.';
  if (error.status === 503) return 'Local feedback storage or access is unavailable. Retry this submission.';
  if (error.status === 404) return 'This signal is no longer available. Refresh signal history.';
  if (error.status === 422) return 'The service rejected this feedback. Check your verdict and note.';
  return 'The feedback response was unavailable. Retry this submission.';
}

async function saveMarketFeedback(form, payload) {
  const restoreFocus = saveButton === document.activeElement;
  setSaving(true);
  write('feedback-status', 'Saving feedback…');
  try {
    form.attempt = await feedbackAttempt(form.signal.id, payload, {
      newDecision: form.newDecision, recoverOnly: form.recovering,
    });
    if (!form.attempt) {
      if (editing === form) write('feedback-status', 'These values differ from the unconfirmed submission. Re-enter the original values or start a new decision.');
      return;
    }
    form.newDecision = false;
    const receipt = await saveApiFeedback(form.signal.id, form.attempt);
    if (editing !== form) return;
    write('feedback-status', `Receipt for revision ${receipt.revision} · ${dateIST(receipt.saved_at)}, ${timeIST(receipt.saved_at)} IST`);
    acknowledgeFeedbackAttempt(form.signal.id, form.attempt.key);
    historyPending = true;
    newFeedback.hidden = true;
    form.attempt = undefined;
    form.finished = true;
  } catch (error) {
    if (editing !== form) return;
    write('feedback-status', feedbackFailure(error));
    form.finished = error.status === 409;
    newFeedback.hidden = form.finished || !form.attempt;
    saveButton.textContent = form.finished ? 'Save feedback' : 'Retry feedback';
  } finally {
    setSaving(false);
    if (editing === form) {
      saveButton.disabled = Boolean(form.finished);
      if (restoreFocus) (form.finished ? byId('feedback-status') : saveButton).focus();
    }
  }
}

feedbackForm.addEventListener('submit', (event) => {
  event.preventDefault();
  if (!editing || feedbackSaving || editing.finished) return;
  const payload = feedbackFields();
  if (!editing.isDemo) {
    void saveMarketFeedback(editing, payload);
    return;
  }
  const { signal, button } = editing;
  try {
    localStorage.setItem(feedbackKey(signal.id), JSON.stringify(payload));
    button.textContent = feedbackLabel(signal, true);
    write('feedback-status', 'Saved in this browser.');
  } catch {
    write('feedback-status', 'Could not save feedback. Browser storage is unavailable.');
  }
});

function resetFeedbackRetry() {
  editing.attempt = undefined;
  editing.recovering = false;
  saveButton.textContent = 'Save feedback';
  write('feedback-status', '');
}

feedbackForm.addEventListener('input', () => {
  if (!editing || editing.isDemo || feedbackSaving || editing.finished) return;
  if (editing.attempt && !sameFeedback(editing.attempt.payload, feedbackFields())) {
    resetFeedbackRetry();
  }
});
newFeedback.addEventListener('click', () => {
  if (editing && !feedbackSaving && !editing.finished) {
    resetFeedbackRetry();
    editing.newDecision = true;
    newFeedback.hidden = true;
    saveButton.focus();
  }
});
byId('feedback-close').addEventListener('click', () => {
  closeFeedback(true);
  if (historyPending) void refreshApiHistory();
});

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

function showSnapshot(snapshot, overlays, isDemo) {
  const { as_of: asOf, candles, regime, stale } = snapshot;
  const previous = current;
  if (isDemo || !previous || JSON.stringify(candles) !== JSON.stringify(previous.snapshot.candles)) {
    renderChart(snapshot, overlays, isDemo);
  }
  renderSignal(snapshot);
  renderCandidates(snapshot);
  current = { snapshot, overlays, isDemo };
  write('feed-mode', !isDemo && snapshot.mode === 'demo' ? 'API DEMO' : snapshot.mode.toUpperCase());
  write('spot-price', formatPrice(candles.at(-1)?.close));
  write('regime-label', stale ? 'Last market regime' : 'Market regime');
  write('regime', regime ?? '—');
  const stamp = `${dateIST(asOf)}, ${timeIST(asOf)} IST`;
  let message = stale ? `Stale data · Last snapshot ${stamp}` : `Snapshot ${stamp}`;
  if (!isDemo && snapshot.mode === 'demo') message = 'The market API is serving its empty demo snapshot.';
  setFeed(stale ? 'stale' : 'ready', message);
  if (!isDemo && !previous && snapshot.signal) soundedSignals.add(snapshot.signal.id);
  else announceSignal(snapshot);
}

function showDemo() {
  const { snapshot, history, overlays } = demoScenario(fixture, scenario.value);
  showSnapshot(snapshot, overlays, true);
  renderHistory(history, snapshot.as_of, { isDemo: true });
}

function setFeed(state, message) {
  byId('feed-status').closest('.feed-bar').dataset.state = state;
  byId('market-layout').setAttribute('aria-busy', state === 'loading');
  write('feed-status', message);
}

function clearDashboard(state, keepHistory = false) {
  current = undefined;
  const loading = state === 'loading';
  draw([], null);
  byId('chart-key').hidden = true;
  byId('chart-empty').hidden = false;
  write('chart-empty', loading ? 'Loading candles…' : 'Candles unavailable.');
  write('chart-summary', '');
  write('spot-price', '—');
  write('regime-label', 'Market regime');
  write('regime', '—');
  renderSignal({ direction: 'WAIT' });
  renderCandidates({ candidates: [] });
  if (!keepHistory) {
    renderHistory([], null, { message: loading ? 'Waiting for signal history.' : 'Signal history is unavailable.' });
    byId('history-actions').hidden = true;
  }
  if (loading) {
    write('direction', 'Loading…');
    write('reasons-empty', 'Waiting for the snapshot.');
    write('ranking-empty', 'Waiting for option rankings.');
  }
}

function showUnavailable(error, isDemo, keepHistory = false) {
  clearDashboard('error', keepHistory && error.status !== 401);
  write('load-error-message', isDemo ? 'Demo data is unavailable.' : apiFailure(error, 'the market snapshot'));
  byId('sign-in').hidden = isDemo || error.status !== 401;
  byId('load-error').hidden = false;
  setFeed('error', 'Feed unavailable · WAIT');
}

async function refreshApiHistory() {
  const request = sourceRequest;
  if (!current || current.isDemo || current.snapshot.mode === 'demo') return;
  if (editing || historyRequest === request) {
    historyPending = true;
    return;
  }
  historyPending = false;
  historyRequest = request;
  retryHistory.disabled = true;
  try {
    const records = await readHistory(request.signal);
    if (request.signal.aborted || !current || current.snapshot.mode === 'demo') return;
    if (editing) {
      historyPending = true;
      return;
    }
    if (historyPending) return;
    const { as_of: asOf, mode } = current.snapshot;
    const history = records.filter(({ created_at: createdAt }) =>
      Date.parse(createdAt) <= Date.parse(asOf) && dateIST(createdAt) === dateIST(asOf));
    renderHistory(history, asOf, { hideOutcomes: mode === 'replay' });
    byId('history-actions').hidden = true;
  } catch (error) {
    if (request.signal.aborted || !current || current.snapshot.mode === 'demo') return;
    if (editing) {
      historyPending = true;
      return;
    }
    if (historyPending) return;
    renderHistory([], null, { message: apiFailure(error, 'signal history') });
    byId('history-actions').hidden = false;
  } finally {
    if (historyRequest === request) {
      historyRequest = undefined;
      retryHistory.disabled = false;
      if (!request.signal.aborted && !editing && historyPending) void refreshApiHistory();
    }
  }
}

async function updateMarket(request) {
  const raw = await readSnapshot(request.signal);
  if (request.signal.aborted) return;
  const previous = current?.snapshot;
  const snapshot = raw.stale
    ? { ...raw, direction: 'WAIT', signal: null, candidates: [], evidence_score: null }
    : raw;
  const sessionChanged = previous && dateIST(previous.as_of) !== dateIST(snapshot.as_of);
  showSnapshot(snapshot, null, false);
  if (snapshot.mode === 'demo') {
    renderHistory([], null, { message: 'The empty API demo has no signal history.' });
    byId('history-actions').hidden = true;
  } else if (sessionChanged || previous?.mode !== snapshot.mode || previous?.signal?.id !== snapshot.signal?.id) {
    if (sessionChanged && !editing) renderHistory([], null, { message: 'Loading signal history…' });
    void refreshApiHistory();
  }
  if (snapshot.mode === 'live') {
    pollTimer = setTimeout(() => {
      void updateMarket(request).catch((error) => {
        if (!request.signal.aborted) showUnavailable(error, false, Boolean(editing));
      });
    }, 2000);
  }
}

async function refreshSource(event) {
  const restoreFocus = retry === document.activeElement;
  const isDemo = source.value === 'demo';
  const keepHistory = !isDemo && event?.currentTarget === retry && Boolean(editing);
  clearTimeout(pollTimer);
  sourceRequest?.abort();
  const request = new AbortController();
  sourceRequest = request;
  historyPending = false;
  byId('demo-controls').hidden = !isDemo;
  write('feed-mode', isDemo ? 'DEMO' : 'API');
  retry.textContent = isDemo ? 'Retry demo snapshot' : 'Retry market snapshot';
  byId('load-error').hidden = true;
  retry.disabled = true;
  scenario.disabled = true;
  clearDashboard('loading', keepHistory);
  setFeed('loading', isDemo ? 'Loading demo snapshot…' : 'Loading market snapshot…');
  try {
    if (isDemo) {
      fixture = await loadDemo(demoUrl);
      if (request.signal.aborted) return;
      showDemo();
    } else {
      await updateMarket(request);
    }
    if (!request.signal.aborted && restoreFocus) byId('feed-status').focus();
  } catch (error) {
    if (!request.signal.aborted) showUnavailable(error, isDemo, keepHistory);
  } finally {
    if (!request.signal.aborted) {
      retry.disabled = false;
      scenario.disabled = !current || !isDemo;
      if (restoreFocus && !current) retry.focus();
    }
  }
}

retry.addEventListener('click', refreshSource);
retryHistory.addEventListener('click', refreshApiHistory);
source.addEventListener('change', refreshSource);
scenario.addEventListener('change', showDemo);
for (const button of intervalButtons) {
  button.addEventListener('click', () => {
    if (source.value !== 'demo') return;
    demoInterval = Number(button.dataset.interval);
    for (const choice of intervalButtons) choice.setAttribute('aria-pressed', choice === button);
    if (current) renderChart(current.snapshot, current.overlays, true);
  });
}
void refreshSource();
