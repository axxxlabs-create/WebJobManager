'use strict';
(() => {
  const panel = document.getElementById('resources');
  if (!panel) return;
  const status = document.getElementById('resource-status');
  const refresh = document.getElementById('resource-refresh');
  let busy = false;
  let timer;
  let stopped = false;
  async function update() {
    if (busy || stopped || document.hidden) return;
    busy = true;
    refresh.disabled = true;
    try {
      const response = await fetch('/api/resources', {cache: 'no-store', credentials: 'same-origin'});
      if (response.status === 401) {
        stopped = true;
        status.textContent = 'Session expired. Reload and sign in to resume updates.';
        clearInterval(timer);
        return;
      }
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      for (const metric of data.cards) {
        const item = document.getElementById('metric-' + metric.id);
        if (!item) continue;
        item.querySelector('.metric-value').textContent = metric.value;
        item.querySelector('.metric-detail').textContent = metric.detail;
        const bar = item.querySelector('progress');
        bar.hidden = metric.percent === null;
        if (metric.percent !== null) bar.value = metric.percent;
      }
      status.textContent = 'Updated ' + new Date(data.sampled_at * 1000).toLocaleTimeString() + ' · refreshes every 3 seconds';
    } catch (error) {
      status.textContent = 'Update failed; displayed readings may be stale. Will retry.';
    } finally {
      busy = false;
      refresh.disabled = stopped;
    }
  }
  refresh.addEventListener('click', update);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) update(); });
  timer = setInterval(update, 3000);
  update();
})();
