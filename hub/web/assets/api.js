/* Agent Hub v0.6 API client, SSE event stream, and adaptive short-poll compensator */
window.AgentHubAPI = (function () {
  async function request(url, opts) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      ...(opts || {})
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    return data;
  }

  function connectSSE(state, handlers) {
    if (!window.EventSource) {
      handlers.onState(false);
      return null;
    }
    if (state.sse) {
      try { state.sse.close(); } catch (_) {}
    }
    const es = new EventSource('/api/events');
    state.sse = es;

    es.addEventListener('hello', () => handlers.onState(true));
    es.onopen = () => handlers.onState(true);
    es.onerror = () => handlers.onState(false);

    es.addEventListener('budget_update', () => handlers.onBudget());
    es.addEventListener('overview_dirty', () => handlers.onBudget());
    es.addEventListener('run_update', e => {
      let payload = {};
      try { payload = JSON.parse(e.data || '{}'); } catch (_) {}
      handlers.onRunUpdate(payload);
    });
    es.addEventListener('step_progress', e => {
      let payload = {};
      try { payload = JSON.parse(e.data || '{}'); } catch (_) {}
      handlers.onStepProgress(payload);
    });
    return es;
  }

  function startAdaptivePolling(state, refreshFn) {
    let busy = false;
    async function tick() {
      if (busy) return;
      const hasActive = (state.runs || []).some(r => r.status === 'queued' || r.status === 'running')
        || (state.currentRun && (state.currentRun.status === 'queued' || state.currentRun.status === 'running'))
        || Boolean(state.optimisticRun);
      const delay = hasActive ? 2000 : 30000;
      clearTimeout(state.fallbackTimer);
      state.fallbackTimer = setTimeout(async () => {
        busy = true;
        try { await refreshFn(false); } catch (_) {}
        finally { busy = false; tick(); }
      }, delay);
    }
    tick();
    return { nudge: tick };
  }

  return { request, connectSSE, startAdaptivePolling };
})();
