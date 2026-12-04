'use strict';

const assert = require('node:assert/strict');
const {createHash, webcrypto} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtime = fs.readFileSync(path.join(__dirname, '../../deploy/synthetic_research/runtime.js'), 'utf8');
const source = 'a'.repeat(40);
const tested = 'b'.repeat(40);
const initial = Date.parse('2026-12-03T17:00:01Z');
const slotBase = Math.floor(initial / 300000) - 100;
const iso = value => {
  const stamp = new Date(value).toISOString();
  return stamp.endsWith('.000Z') ? stamp.slice(0, -5) + '+00:00' : stamp.slice(0, -1) + '000+00:00';
};
const sha = value => createHash('sha256').update(value).digest('hex');

function publication(slot, finish, evidence, state = 'CURRENT') {
  const sha256 = sha(evidence);
  const metrics = JSON.stringify({evidence_sha256: sha256, cases: {}});
  return {
    source, tested, slot: slotBase + slot, state, evidence, sha256, metrics, metrics_sha256: sha(metrics),
    research_started_at: iso(finish - 1000), research_finished_at: iso(finish),
  };
}

async function main() {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {textContent: ''});
    return elements.get(id);
  };
  let now = initial + 390000;
  let documentValue = publication(100, initial, 'slot 100');
  let scheduled;
  let rendered;
  vm.runInNewContext(runtime, {
    AbortSignal, TextEncoder, TextDecoder, Uint8Array, crypto: webcrypto,
    Date: class extends Date { static now() { return now; } },
    document: {
      getElementById: element,
      querySelector: query => ({content: query.includes('source') ? source : tested}),
    },
    fetch: async () => {
      if (!documentValue) throw Error('transport');
      return {ok: true, arrayBuffer: async () => new TextEncoder().encode(JSON.stringify(documentValue))};
    },
    SyntheticPreview: {
      validate: async bytes => ({tested, cases: [], latest: Date.parse(documentValue.research_finished_at),
                                 evidence: new TextDecoder().decode(bytes)}),
      render: model => { rendered = model.evidence; },
    },
    setInterval: callback => { scheduled = callback; },
  });
  const status = () => element('transport').textContent;
  const history = () => element('research-history').textContent.split('\n');
  while (!status()) await new Promise(resolve => setImmediate(resolve));
  assert.match(status(), /^CURRENT/);
  now++;
  await scheduled();
  assert.match(status(), /^STALE/);
  assert.equal(history().length, 1);
  const failed = {...publication(100, initial, 'slot 100', 'FAILED'),
    error: 'RESEARCH_TIMEOUT', attempt_started_at: iso(initial + 300000),
    attempt_finished_at: iso(initial + 310000)};
  documentValue = failed;
  await scheduled();
  assert.match(status(), /^REFRESH FAILED · STALE/);
  assert.match(element('freshness').textContent, /Research timed out/);
  assert.equal(history().length, 2);
  assert.match(history()[0], /Research timed out · kept slot/);
  await scheduled();
  assert.equal(history().length, 2);
  for (const invalid of [
    {...failed, error: 'UNRECOGNIZED'},
    {...failed, error: 'RESEARCH_REFRESH_FAILED'},
    {...failed, attempt_started_at: iso(initial)},
    {...failed, attempt_finished_at: iso(initial + 309999)},
    {...failed, attempt_finished_at: iso(now + 1)},
  ]) {
    documentValue = invalid;
    await scheduled();
    assert.match(status(), /^VERIFICATION FAILED · STALE/);
    assert.match(element('freshness').textContent, /Research timed out/);
    assert.equal(rendered, 'slot 100');
    assert.equal(history().length, 2);
  }
  documentValue = publication(100, initial, 'slot 100');
  await scheduled();
  assert.match(status(), /^VERIFICATION FAILED · STALE/);
  assert.equal(rendered, 'slot 100');
  documentValue = publication(100, initial, 'rewritten evidence');
  await scheduled();
  assert.match(status(), /^VERIFICATION FAILED · STALE/);
  assert.equal(rendered, 'slot 100');
  documentValue = null;
  await scheduled();
  assert.match(status(), /^VERIFICATION FAILED · STALE/);
  assert.equal(rendered, 'slot 100');
  documentValue = publication(101, now, 'slot 101');
  await scheduled();
  assert.match(status(), /^CURRENT/);
  assert.doesNotMatch(element('freshness').textContent, /Research timed out/);
  assert.equal(rendered, 'slot 101');
  assert.equal(history().length, 3);
  assert.match(history()[0], /Verified synthetic publication/);
  const accepted = documentValue;
  const changedMetrics = JSON.stringify({...JSON.parse(accepted.metrics), added: true});
  for (const invalid of [
    {...accepted, metrics: changedMetrics, metrics_sha256: sha(changedMetrics)},
    {...accepted, research_started_at: iso(now - 2000)},
    {...accepted, research_finished_at: iso(now - 1)},
    publication(102, now - 1, 'completion regressed'),
    publication(100, now + 1, 'older slot'),
  ]) {
    documentValue = invalid;
    await scheduled();
    assert.match(status(), /^VERIFICATION FAILED/);
    assert.equal(rendered, 'slot 101');
  }
  for (let offset = 1; offset <= 12; offset++) {
    now += 300000;
    documentValue = publication(101 + offset, now, `slot ${101 + offset}`);
    await scheduled();
    assert.match(status(), /^CURRENT/);
  }
  assert.equal(history().length, 12);
  assert.doesNotMatch(history().join('\n'), /Research timed out/);
  console.log('Passed freshness, failure distinction, immutable publication slots, and chronological recovery');
}

main().catch(error => { console.error(error); process.exitCode = 1; });
