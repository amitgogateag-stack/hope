'use strict';

// Envelope checks only. The existing preview suite exercises payload cryptography.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const {createHash, webcrypto} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtime = fs.readFileSync(path.join(__dirname, '../../deploy/synthetic_research/runtime.js'), 'utf8');
const source = 'a'.repeat(40);
const tested = 'b'.repeat(40);
const now = Date.parse('2026-12-03T17:00:02Z');
const sha = value => createHash('sha256').update(value).digest('hex');

function publication() {
  const evidence = 'synthetic envelope fixture';
  const sha256 = sha(evidence);
  const metrics = JSON.stringify({evidence_sha256: sha256, cases: {}});
  return {
    source, tested, state: 'CURRENT', evidence, sha256,
    metrics, metrics_sha256: sha(metrics),
    slot: Math.floor(Date.parse('2026-12-03T17:00:00Z') / 300000),
    research_started_at: '2026-12-03T17:00:00+00:00',
    research_finished_at: '2026-12-03T17:00:01+00:00',
  };
}

async function observe(value, cases = []) {
  let resolve;
  const finished = new Promise(done => { resolve = done; });
  const elements = new Map();
  let rendered = false;
  const element = id => {
    if (!elements.has(id)) {
      let text = '';
      elements.set(id, {
        ...(id.endsWith('-equity') ? {width: 540, height: 176, getContext: () => ({
          clearRect() {}, setLineDash() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
        })} : {}),
        get textContent() { return text; },
        set textContent(value) {
          text = value;
          if (id === 'transport') resolve();
        },
      });
    }
    return elements.get(id);
  };
  vm.runInNewContext(runtime, {
    AbortSignal, TextEncoder, TextDecoder, Uint8Array, crypto: webcrypto,
    Date: class extends Date { static now() { return now; } },
    document: {
      getElementById: element,
      querySelector: query => ({content: query.includes('source') ? source : tested}),
    },
    fetch: async () => ({ok: true, arrayBuffer: async () => new TextEncoder().encode(JSON.stringify(value))}),
    SyntheticPreview: {
      validate: async () => ({tested, cases, latest: Date.parse(value.research_finished_at)}),
      render: () => { rendered = true; },
    },
    setInterval: () => {},
  });
  await finished;
  return {status: element('transport').textContent, rendered,
          india: element('INDIA').textContent, usa: element('USA').textContent,
          indiaEquity: element('INDIA-equity-label').textContent, usaEquity: element('USA-equity-label').textContent};
}

test('trade analytics respect currency boundaries and optional historical fields', async () => {
  const value = publication();
  const cases = ['INDIA', 'USA'].map(market => ({market, currency: market === 'INDIA' ? 'INR' : 'USD',
    scenario: 'FILLED', research_summary: {total_return: '0.01'}}));
  const observed = {research_evidence_recorded_at: value.research_finished_at, result_fingerprint: 'c'.repeat(64),
    max_drawdown: '0', total_return: '0.01', backtest_realized_pnl: null, backtest_unrealized_pnl: null,
    backtest_commissions: '2', unfilled_orders: 0, simulated_outcome: 'FILLED', simulated_reason: null};
  const trade = {completed_trades: 1, gross_profit: '13', gross_loss: '0', net_profit: '11',
    net_loss: '0', net_profit_factor: null, turnover: '205'};
  const setMetrics = (india, usa) => {
    value.metrics = JSON.stringify({evidence_sha256: value.sha256, cases: {
      'SYNTHETIC_LAB_INDIA_FILLED.json': india, 'SYNTHETIC_LAB_USA_FILLED.json': usa,
    }});
    value.metrics_sha256 = sha(value.metrics);
  };
  const curve = {valuation_count: 2, points: [[value.research_started_at, '1000'], [value.research_finished_at, '1011']]};
  setMetrics({...observed, trade_analytics: trade, equity_curve: curve}, observed);
  const compatible = await observe(value, cases);
  assert.match(compatible.status, /^CURRENT/);
  assert.match(compatible.india, /Net profit \/ loss 11 \/ 0 INR/);
  assert.match(compatible.india, /Net profit factor UNAVAILABLE/);
  assert.match(compatible.usa, /Trade analytics UNAVAILABLE/);
  assert.match(compatible.indiaEquity, /1000–1011 INR/);
  assert.equal(compatible.usaEquity, 'Equity curve unavailable.');

  setMetrics(observed, {...observed, trade_analytics: trade});
  assert.match((await observe(value, cases)).usa, /Net profit \/ loss 11 \/ 0 USD/);
  setMetrics({...observed, trade_analytics: {...trade, net_profit_factor: '0'}}, observed);
  assert.match((await observe(value, cases)).status, /^UNAVAILABLE/);
  setMetrics(observed, {...observed, equity_curve: {...curve, points: curve.points.toReversed()}});
  assert.match((await observe(value, cases)).status, /^UNAVAILABLE/);
});

for (const [name, mutate] of [
  ['start Z alias', value => { value.research_started_at = '2026-12-03T17:00:00Z'; }],
  ['finish Z alias', value => { value.research_finished_at = '2026-12-03T17:00:01Z'; }],
  ['start offset alias', value => { value.research_started_at = '2026-12-03T18:00:00+01:00'; }],
  ['finish offset alias', value => { value.research_finished_at = '2026-12-03T18:00:01+01:00'; }],
  ['short fraction', value => { value.research_started_at = '2026-12-03T17:00:00.123+00:00'; }],
  ['zero fraction', value => { value.research_started_at = '2026-12-03T17:00:00.000000+00:00'; }],
  ['invalid calendar', value => { value.research_started_at = '2026-02-31T17:00:00+00:00'; }],
  ['naive start', value => { value.research_started_at = '2026-12-03T17:00:00'; }],
  ['wrong later slot', value => { value.slot++; }],
  ['wrong earlier slot', value => { value.slot--; }],
  ['missing start', value => { delete value.research_started_at; }],
  ['missing finish', value => { delete value.research_finished_at; }],
  ['reversed execution', value => { value.research_started_at = '2026-12-03T17:00:02+00:00'; }],
  ['future finish', value => { value.research_finished_at = '2026-12-03T17:00:03+00:00'; }],
  ['reversed submillisecond execution', value => {
    value.research_started_at = '2026-12-03T17:00:00.123999+00:00';
    value.research_finished_at = '2026-12-03T17:00:00.123000+00:00';
  }],
  ['future submillisecond finish', value => { value.research_finished_at = '2026-12-03T17:00:02.000001+00:00'; }],
]) {
  test(`publication refuses ${name}`, {timeout: 3000}, async () => {
    const value = publication();
    mutate(value);
    const result = await observe(value);
    assert.match(result.status, /^UNAVAILABLE/);
    assert.equal(result.rendered, false);
  });
}

for (const microseconds of [false, true]) {
  test(`canonical slot-bound publication accepted (microseconds=${microseconds})`, {timeout: 3000}, async () => {
    const value = publication();
    if (microseconds) {
      value.research_started_at = '2026-12-03T17:00:00.123456+00:00';
      value.research_finished_at = '2026-12-03T17:00:01.123456+00:00';
    }
    const result = await observe(value);
    assert.match(result.status, /^CURRENT/);
    assert.equal(result.rendered, true);
  });
}
