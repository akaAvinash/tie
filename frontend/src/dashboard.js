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
let marketInterval = 15;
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
  const hasFiveMinute = isDemo || Array.isArray(snapshot.candles_5m);
  const interval = hasFiveMinute ? (isDemo ? demoInterval : marketInterval) : 15;
  for (const button of intervalButtons) {
    const choice = Number(button.dataset.interval);
    button.setAttribute('aria-pressed', choice === interval);
    button.disabled = !hasFiveMinute && choice === 5;
    button.title = button.disabled ? 'The market API did not provide a 5m series' : '';
  }
  const bars = isDemo ? candlesForInterval(snapshot.candles, interval)
    : interval === 5 ? snapshot.candles_5m : snapshot.candles;
  draw(bars, overlays);
  const recent = bars.at(-1);
  byId('chart-empty').hidden = Boolean(recent);
  write('chart-empty', isDemo ? 'No candles available.' : `No ${interval}m candles available.`);
  byId('chart-key').hidden = !overlays;
  if (overlays) {
    write('support', formatPrice(overlays.support));
    write('resistance', formatPrice(overlays.resistance));
  }
  write('chart-summary', recent
    ? `${interval}m · ${bars.length} candles · ${recent.closed ? 'Closed' : 'Forming'} ${timeIST(recent.time)} IST · ${formatPrice(recent.close)}`
    : '');
}

function renderSignal({ as_of: asOf, direction, evidence_score: score, signal, stale }) {
  const evidence = score ?? signal?.evidence_score;
  const { contract, entry, target, stop } = direction === 'WAIT' ? {} : signal ?? {};
  byId('direction').className = `signal-direction ${tones[direction]}`;
  write('direction', [displayDirection[direction], contract?.symbol].filter(Boolean).join(' · '));
  write('evidence', `Evidence score ${evidence ?? '—'}${evidence == null ? '' : '/100'}`);
  write('judge', displayJudge[signal?.judge_status] ?? '—');

  const { spot_entry: spot, spot_target: spotTarget, spot_invalidation: invalidation, reasons = [] } = signal ?? {};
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

function renderCandidates({ candidates, as_of: asOf, signal, stale, mode, option_quote_status: quoteStatus }) {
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
  let message = 'No eligible contracts in this snapshot.';
  if (mode === 'replay' && quoteStatus === 'unavailable') message = 'Historical option quotes are unavailable in this replay.';
  else if (stale) message = 'Rankings are paused while the feed is stale.';
  else if (quoteStatus === 'stale') message = 'Rankings are paused while option quotes are stale.';
  else if (quoteStatus === 'unavailable') message = 'Option quotes are unavailable in this snapshot.';
  write('ranking-empty', message);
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

function renderHistory(history, asOf, { isDemo = false, mode, message } = {}) {
  closeFeedback();
  const table = byId('history-rows');
  const focusedSignal = table.querySelector('button:focus')?.dataset.signalId;
  const replay = mode === 'replay';
  const outcomes = [];
  const cutoff = Date.parse(asOf);
  let focusTarget;
  const rows = history.map((signal) => {
    const scoped = !replay || signal.mode === 'replay';
    const option = scoped ? signal : {};
    const outcomeAt = Date.parse(signal.outcome_at);
    const visible = scoped && (!replay || signal.outcome === 'pending'
      || (outcomeAt >= Date.parse(signal.created_at) && outcomeAt <= cutoff));
    const outcome = visible ? signal.outcome : 'unavailable';
    if (scoped) outcomes.push({ direction: signal.direction, outcome });
    const row = tableRow([
      timeIST(signal.created_at), displayDirection[signal.direction], option.contract?.symbol ?? '—',
      formatPremium(option.entry), formatPremium(option.target), formatPremium(option.stop),
      replay && outcome === 'unavailable' ? 'Unavailable in replay' : displayOutcome[outcome],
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
  const showCounts = asOf && (!replay || outcomes.length > 0);
  for (const [id, value] of Object.entries(sessionOutcomes(outcomes))) write(id, showCounts ? value : '—');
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
  const { as_of: asOf, candles, candles_5m: fiveMinute, regime, stale } = snapshot;
  const previous = current?.snapshot;
  const hasFiveMinute = Array.isArray(fiveMinute);
  const chartChanged = !previous || hasFiveMinute !== Array.isArray(previous.candles_5m)
    || (marketInterval === 5 && hasFiveMinute
      ? JSON.stringify(fiveMinute) !== JSON.stringify(previous.candles_5m)
      : JSON.stringify(candles) !== JSON.stringify(previous.candles));
  if (isDemo || chartChanged) {
    renderChart(snapshot, overlays, isDemo);
  }
  renderSignal(snapshot);
  renderCandidates(snapshot);
  current = { snapshot, overlays, isDemo };
  write('feed-mode', !isDemo && snapshot.mode === 'demo' ? 'API DEMO' : snapshot.mode.toUpperCase());
  const primary = candles.at(-1);
  const confirmation = fiveMinute?.at(-1);
  const recent = confirmation && (!primary || Date.parse(confirmation.time) >= Date.parse(primary.time))
    ? confirmation : primary;
  write('spot-price', formatPrice(recent?.close));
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
    const history = records.filter(({ created_at: createdAt, mode: signalMode }) =>
      (signalMode == null || signalMode === mode)
      && Date.parse(createdAt) <= Date.parse(asOf) && dateIST(createdAt) === dateIST(asOf));
    renderHistory(history, asOf, { mode });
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
  const quoteStatus = raw.option_quote_status ?? (raw.mode === 'replay' ? 'unavailable' : undefined);
  const snapshot = { ...raw, option_quote_status: quoteStatus };
  if (raw.stale || quoteStatus === 'unavailable' || quoteStatus === 'stale') {
    snapshot.direction = 'WAIT';
    snapshot.candidates = [];
    if (raw.stale || raw.signal?.direction !== 'WAIT') {
      snapshot.signal = null;
      snapshot.evidence_score = null;
    }
  }
  const sessionChanged = previous && dateIST(previous.as_of) !== dateIST(snapshot.as_of);
  showSnapshot(snapshot, null, false);
  if (snapshot.mode === 'demo') {
    renderHistory([], null, { message: 'The empty API demo has no signal history.' });
    byId('history-actions').hidden = true;
  } else if (sessionChanged || previous?.mode !== snapshot.mode || previous?.signal?.id !== snapshot.signal?.id
    || previous?.signal?.outcome !== snapshot.signal?.outcome
    || (snapshot.mode === 'live' && previous?.as_of !== snapshot.as_of && historyRequest !== request)) {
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
    if (!current) return;
    const interval = Number(button.dataset.interval);
    if (current.isDemo) demoInterval = interval;
    else marketInterval = interval;
    renderChart(current.snapshot, current.overlays, current.isDemo);
  });
}
void refreshSource();
