const assert=require('node:assert/strict');
const crypto=require('node:crypto');
global.crypto=crypto.webcrypto;
const api=require('../../docs/dashboard/synthetic.js');
const source='1'.repeat(40),tested='2'.repeat(40),now=Date.parse('2026-12-01T10:00:00Z');
const digest=raw=>crypto.createHash('sha256').update(raw).digest('hex');
function fixture(){
 const receipts={},hashes={};
 for(const market of ['INDIA','USA'])for(const scenario of ['FILLED','NO_TRADE','RISK_BLOCKED']){
  const count=Number(scenario==='FILLED'),currency=market==='INDIA'?'INR':'USD';
  const d={scope:'SYNTHETIC_LAB',source_commit:source,release_commit:source,tested_commit:tested,operational_paper:false,live_enabled:false,independent_production_admission:false,market,scenario,currency,persisted_bars:41,pit_bars:40,max_volume_participation:'0.1',reconciliation_receipts:1,
   portfolio:count?{status:'AVAILABLE',currency,cash:'799.75996',equity:'999.75996',commissions:'0.20004',pnl:'-0.24004'}:{status:'UNAVAILABLE'},
   walk_forward:[1,2].map(()=>({train_end:'2025-01-01T10:00:00Z',test_start:'2025-01-01T10:01:00Z',test_end:'2025-01-01T10:02:00Z'})),
   snapshot:{schema_version:2,source:'hope_postgresql',deployed_commit:source,generated_at:'2026-12-01T08:00:00Z',provenance:{data_classification:'DISPOSABLE_LAB',synthetic_activity:true,execution_authorized:false,live_enabled:false},projections:{execution_ledger:{status:'AVAILABLE',fills:count,applied_fills:count,fill_applications:count,accounting_receipts:count,fills_without_application:0,applications_without_pnl:0}}}};
  const name=`SYNTHETIC_LAB_${market}_${scenario}.json`;receipts[name]=JSON.stringify(d);hashes[name]=digest(receipts[name]);
 }
 return {schema:'hope.synthetic-preview.v1',manifest:JSON.stringify({scope:'SYNTHETIC_LAB_RECEIPT_BUNDLE',source_commit:source,tested_commit:tested,operational_paper:false,live_enabled:false,independent_production_admission:false,receipts:hashes}),receipts};
}
const raw=x=>Buffer.from(JSON.stringify(x));
async function validate(x){const b=raw(x);return api.validate(b,digest(b),source,now);}
function mutate(change){const x=fixture(),name='SYNTHETIC_LAB_INDIA_FILLED.json',d=JSON.parse(x.receipts[name]);change(d);x.receipts[name]=JSON.stringify(d);const m=JSON.parse(x.manifest);m.receipts[name]=digest(x.receipts[name]);x.manifest=JSON.stringify(m);return x;}
(async()=>{
 const x=fixture(),model=await validate(x);assert.equal(model.cases.length,6);
 const elements=new Map(),el=id=>{if(!elements.has(id))elements.set(id,{textContent:''});return elements.get(id);};
 api.render(model,el,now);assert.match(el('freshness').textContent,/HISTORICAL \/ STALE/);assert.match(el('INDIA').textContent,/799.75996/);assert.match(el('USA').textContent,/USD/);assert.match(el('INDIA').textContent,/Positions: "UNAVAILABLE/);
 const b=raw(x),control=api.controller(el,source,digest(b));await control.accept(b,now);const before=el('INDIA').textContent;control.failed(now+60000);assert.equal(el('INDIA').textContent,before);assert.match(el('transport').textContent,/retained last verified/);
 await assert.rejects(control.accept(Buffer.from('tampered'),now),/HASH_MISMATCH/);
 for(const [change,reason] of [
  [d=>d.snapshot.provenance.execution_authorized=true,'UNSAFE_PROVENANCE'],
  [d=>d.source_commit='3'.repeat(40),'SOURCE_MISMATCH'],
  [d=>d.snapshot.projections.execution_ledger.fills=2,'LEDGER_CONTRADICTION'],
  [d=>delete d.snapshot.projections,'LEDGER_CONTRADICTION'],
  [d=>d.snapshot.generated_at='2027-01-01T00:00:00Z','FUTURE_EVIDENCE'],
  [d=>d.walk_forward[0].train_end='2026-01-01T00:00:00Z','FOLD_LOOKAHEAD'],
  [d=>d.currency='USD','MARKET_MISMATCH'],
 ])await assert.rejects(validate(mutate(change)),new RegExp(reason));
 const missing=fixture();delete missing.receipts['SYNTHETIC_LAB_USA_NO_TRADE.json'];await assert.rejects(validate(missing),/SET_MISMATCH/);
 const bad=fixture();bad.receipts['SYNTHETIC_LAB_INDIA_FILLED.json']+=' ';await assert.rejects(validate(bad),/RECEIPT_HASH_MISMATCH/);
 console.log('Synthetic preview: integrity, provenance, stale labels, missing evidence, contradictions and last-good behavior PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
