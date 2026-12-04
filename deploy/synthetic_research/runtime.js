'use strict';
(() => {
  const element = id => document.getElementById(id);
  const source = document.querySelector('meta[name=source]').content;
  const tested = document.querySelector('meta[name=tested]').content;
  const maxAgeMs = 390000;
  const failureLabels = new Map([
    ['RESEARCH_TIMEOUT', 'Research timed out'],
    ['RESEARCH_REFRESH_FAILED', 'Research refresh failed'],
  ]);
  let busy = false;
  let accepted = null;
  let lastModel = null;
  const history = [];

  function recordHistory(status) {
    const entry = status.state === 'FAILED'
      ? `${status.attempt_finished_at} · ${failureLabels.get(status.error)} · kept slot ${status.slot}`
      : `${status.research_finished_at} · Verified synthetic publication · slot ${status.slot}`;
    if (history[0] === entry) return;
    history.unshift(entry);
    if (history.length > 12) history.pop();
    element('research-history').textContent = history.join('\n');
  }

  function publicationTime(value) {
    const match = typeof value === 'string' && value.match(
      /^([0-9]{4})-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.([0-9]{6}))?\+00:00$/);
    if (!match || Number(match[1]) === 0 || match[2] === '000000') return null;
    const parsed = Date.parse(value);
    if (!Number.isFinite(parsed) ||
        new Date(parsed).toISOString().slice(0, 19) !== value.slice(0, 19)) return null;
    return {
      milliseconds: parsed,
      microseconds: BigInt(parsed) * 1000n + BigInt(match[2]?.slice(3) || '0'),
    };
  }

  function show(model, status, now, transportFailed = false) {
    SyntheticPreview.render(model, element, now);
    for (const market of ['INDIA', 'USA']) {
      const details = model.cases.filter(row => row.market === market).map(row => {
        const observed = status.metricsCases?.[`SYNTHETIC_LAB_${row.market}_${row.scenario}.json`];
        if (!observed) return `${row.scenario} · Additional stored research metrics UNAVAILABLE`;
        return `${row.scenario} · Research evidence recorded ${observed.research_evidence_recorded_at}\nBacktest max drawdown ${observed.max_drawdown}\nBacktest realized / unrealized P&L ${observed.backtest_realized_pnl??'UNAVAILABLE'} / ${observed.backtest_unrealized_pnl??'UNAVAILABLE'}\nBacktest commissions ${observed.backtest_commissions??'UNAVAILABLE'} · unfilled orders ${observed.unfilled_orders}\nSimulated outcome reason ${observed.simulated_reason??'UNAVAILABLE'}`;
      });
      element(market).textContent += '\nSTORED RESEARCH METRICS\n' + details.join('\n\n');
    }
    const stale = now - Date.parse(status.research_finished_at) > maxAgeMs;
    element('freshness').textContent =
      `Research execution ${status.research_started_at} to ${status.research_finished_at}\nLatest snapshot generation ${new Date(model.latest).toISOString()}\nBrowser refresh ${new Date(now).toISOString()}` +
      (status.state === 'FAILED' ? `\n${failureLabels.get(status.error)} · ${status.attempt_started_at} to ${status.attempt_finished_at}` : '');
    const freshness = stale ? 'STALE' : 'FRESH';
    element('transport').textContent = transportFailed
      ? `VERIFICATION FAILED · ${freshness} retained synthetic result`
      : status.state === 'FAILED' ? `REFRESH FAILED · ${freshness} retained synthetic result`
        : stale ? 'STALE · retained last verified synthetic result'
          : 'CURRENT · verified synthetic PostgreSQL results · operational PAPER OFF · LIVE OFF';
  }

  async function refresh() {
    if (busy) return;
    busy = true;
    try {
      const response = await fetch('/current.json', {cache: 'no-store', signal: AbortSignal.timeout(6000)});
      if (!response.ok) throw Error('HTTP');
      const raw = await response.arrayBuffer();
      if (raw.byteLength > 850000) throw Error('SIZE');
      const status = JSON.parse(new TextDecoder().decode(raw));
      const now = Date.now();
      if (status.source !== source || status.tested !== tested ||
          !['CURRENT', 'FAILED'].includes(status.state) || !Number.isSafeInteger(status.slot) ||
          typeof status.evidence !== 'string' || !/^[0-9a-f]{64}$/.test(status.sha256)) throw Error('STATUS');
      const started = publicationTime(status.research_started_at);
      const finished = publicationTime(status.research_finished_at);
      if (!started || !finished || started.microseconds < 0n ||
          started.microseconds > finished.microseconds || finished.microseconds > BigInt(now) * 1000n ||
          status.slot < 1 || status.slot !== Math.floor(started.milliseconds / 300000) ||
          (accepted && (status.slot < accepted.slot ||
           finished.microseconds < publicationTime(accepted.research_finished_at).microseconds))) throw Error('TIME');
      const start = started.milliseconds;
      const finish = finished.milliseconds;
      if (accepted && status.slot === accepted.slot &&
          (status.research_started_at !== accepted.research_started_at ||
           status.research_finished_at !== accepted.research_finished_at ||
           status.sha256 !== accepted.sha256 || status.metrics_sha256 !== accepted.metrics_sha256)) {
        throw Error('SLOT_REWRITE');
      }
      // The runtime records failure against the retained publication. Only a
      // later successful slot can supersede that failure.
      if (accepted?.state === 'FAILED' && status.slot === accepted.slot && status.state === 'CURRENT') {
        throw Error('SLOT_STATE_REGRESSION');
      }
      const lastAttempt = accepted?.state === 'FAILED' ? publicationTime(accepted.attempt_finished_at) : null;
      if (status.state === 'FAILED') {
        const attemptStart = publicationTime(status.attempt_started_at);
        const attemptFinish = publicationTime(status.attempt_finished_at);
        if (!failureLabels.has(status.error) || !attemptStart || !attemptFinish ||
            Math.floor(attemptStart.milliseconds / 300000) <= status.slot ||
            attemptStart.microseconds < finished.microseconds ||
            attemptStart.microseconds > attemptFinish.microseconds ||
            attemptFinish.microseconds > BigInt(now) * 1000n ||
            (lastAttempt && attemptFinish.microseconds < lastAttempt.microseconds)) throw Error('ATTEMPT');
        if (lastAttempt && attemptFinish.microseconds === lastAttempt.microseconds &&
            (status.attempt_started_at !== accepted.attempt_started_at || status.error !== accepted.error)) {
          throw Error('ATTEMPT_REWRITE');
        }
      } else if (lastAttempt && started.microseconds < lastAttempt.microseconds) {
        throw Error('ATTEMPT_REGRESSION');
      }
      const model = await SyntheticPreview.validate(new TextEncoder().encode(status.evidence), status.sha256, source, now);
      if (model.tested !== tested || model.latest < start || model.latest > finish) throw Error('IDENTITY');
      if (typeof status.metrics !== 'string' || status.metrics.length > 50000 ||
          !/^[0-9a-f]{64}$/.test(status.metrics_sha256)) throw Error('METRICS');
      const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(status.metrics)));
      const metricsHash = Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
      const metrics = JSON.parse(status.metrics);
      if (metricsHash !== status.metrics_sha256 || metrics.evidence_sha256 !== status.sha256 ||
          Object.keys(metrics.cases).length !== model.cases.length) throw Error('METRICS_BINDING');
      for (const row of model.cases) {
        const value = metrics.cases[`SYNTHETIC_LAB_${row.market}_${row.scenario}.json`];
        const decimal = field => typeof field === 'string' && Number.isFinite(Number(field)) &&
          /^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(field);
        const recorded = Date.parse(value?.research_evidence_recorded_at);
        if (!value || value.simulated_outcome !== row.scenario ||
            !(start <= recorded && recorded <= finish) ||
            !/^[0-9a-f]{64}$/.test(value.result_fingerprint) ||
            !decimal(value.max_drawdown) || Number(value.max_drawdown) < 0 ||
            !decimal(value.total_return) || Number(value.total_return) !== Number(row.research_summary.total_return) ||
            !['backtest_realized_pnl','backtest_unrealized_pnl','backtest_commissions'].every(
                field => value[field] === null || decimal(value[field])) ||
            !Number.isSafeInteger(value.unfilled_orders) || value.unfilled_orders < 0 ||
            !(value.simulated_reason === null || /^[A-Z_]{1,60}$/.test(value.simulated_reason))) throw Error('METRICS_SCHEMA');
      }
      status.metricsCases = metrics.cases;
      show(model, status, now);
      recordHistory(status);
      accepted = status;
      lastModel = model;
    } catch {
      if (lastModel) show(lastModel, accepted, Date.now(), true);
      else element('transport').textContent = 'UNAVAILABLE · no verified synthetic result';
    } finally {
      busy = false;
    }
  }

  refresh();
  setInterval(refresh, 15000);
})();
