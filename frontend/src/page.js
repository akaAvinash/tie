import { serviceStatus } from './health.js';

async function showHealth() {
  document.getElementById('health-result').textContent = await serviceStatus();
  const checkedAt = new Date();
  const localTime = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit',
  });
  const time = document.getElementById('health-time');
  time.dateTime = checkedAt.toISOString();
  time.textContent = `${localTime.format(checkedAt)} IST`;
  time.hidden = false;
}

void showHealth();
void import('./dashboard.js').catch(() => {
  document.getElementById('feed-status').textContent = 'Dashboard could not start.';
  document.getElementById('market-layout').setAttribute('aria-busy', 'false');
  document.getElementById('chart-empty').textContent = 'Chart unavailable.';
  document.getElementById('direction').textContent = 'WAIT';
  document.getElementById('source').disabled = true;
  document.getElementById('scenario').disabled = true;
  document.getElementById('sound').disabled = true;
  const retry = document.getElementById('retry');
  retry.textContent = 'Reload dashboard';
  retry.addEventListener('click', () => location.reload());
  document.getElementById('load-error-message').textContent = 'Dashboard components are unavailable.';
  document.getElementById('load-error').hidden = false;
});
