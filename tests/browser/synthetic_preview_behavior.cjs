const assert=require('node:assert/strict');
const crypto=require('node:crypto');
global.crypto=crypto.webcrypto;
const api=require('../../docs/dashboard/synthetic.js');
const source='1'.repeat(40),tested='2'.repeat(40),now=Date.parse('2026-12-01T10:00:00Z');
const digest=raw=>crypto.createHash('sha256').update(raw).digest('hex');
function fixture(){
 const receipts={},hashes={};
 for(const market of ['INDIA','USA'])for(const scenario of ['FILLED','NO_TRADE','RISK_BLOCKED']){
  const count=Number(scenario==='FILLED'),decision=Number(scenario!=='NO_TRADE'),currency=market==='INDIA'?'INR':'USD',db='a'.repeat(64),inputs='b'.repeat(64);
  const provenance={data_classification:'DISPOSABLE_LAB',database_identity_sha256:db,synthetic_activity:true,execution_authorized:false,live_enabled:false};
  const d={scope:'SYNTHETIC_LAB',source_commit:source,release_commit:source,tested_commit:tested,operational_paper:false,live_enabled:false,independent_production_admission:false,market,scenario,currency,persisted_bars:41,pit_bars:40,max_volume_participation:'0.1',reconciliation_receipts:1,
   inputs_sha256:inputs,
   technical_indicators:{instrument_id:'3'.repeat(8)+'-'+['4'.repeat(4),'4'.repeat(4),'8'.repeat(4),'4'.repeat(12)].join('-'),event_time:'2025-01-01T10:00:00Z',available_time:'2025-01-01T10:00:00Z',close:'100',ema:'100.000',rsi:'50',macd:'0E-31',macd_signal:'0E-37',macd_histogram:'0',atr:'2',momentum_return:'0',input_count:40,inputs_sha256:inputs},
   synthetic_provider:{display_authorized:true,qualification_receipt_sha256:'c'.repeat(64),import_binding_sha256:'d'.repeat(64)},
   research_summary:{decisions:decision,fills:count,total_return:count?'-0.00024004':'0'},
   simulated_execution:{signals:Array.from({length:count},()=>({state:'SIGNAL'})),orders:Array.from({length:count},()=>({side:'BUY'}))},
   portfolio:count?{status:'AVAILABLE',currency,cash:'799.75996',equity:'999.75996',commissions:'0.20004',pnl:'-0.24004',positions:{instrument:'2'}}:{status:'UNAVAILABLE'},
   walk_forward:[0,1].map(i=>({train_end:`2025-01-01T10:0${i*3}:00Z`,test_start:`2025-01-01T10:0${i*3+1}:00Z`,test_end:`2025-01-01T10:0${i*3+2}:00Z`,fill_count:count,total_return:count?'-0.00024004':'0'})),
   dashboard_refresh:{before_research:{deployed_commit:source,generated_at:'2026-12-01T07:00:00Z',provenance,research:{run_count:0}},after_research:{deployed_commit:source,generated_at:'2026-12-01T08:00:00Z',provenance,research:{run_count:2}}},
   snapshot:{schema_version:2,source:'hope_postgresql',deployed_commit:source,generated_at:'2026-12-01T08:00:00Z',provenance,research:{run_count:2},projections:{market_data:{status:'AVAILABLE',bar_count:41,latest_event_at:'2025-01-01T10:02:00Z'},execution_ledger:{status:'AVAILABLE',fills:count,applied_fills:count,fill_applications:count,accounting_receipts:count,fills_without_application:0,applications_without_pnl:0}}}};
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
  [d=>d.technical_indicators.rsi='51','INDICATOR_RSI_CONTRADICTION'],
  [d=>d.inputs_sha256='e'.repeat(64),'INDICATOR_BINDING_INVALID'],
  [d=>d.synthetic_provider.display_authorized=false,'DISPLAY_AUTHORIZATION_MISSING'],
  [d=>d.synthetic_provider.import_binding_sha256='invalid','IMPORT_DIGEST_INVALID'],
  [d=>d.research_summary.fills=2,'RESEARCH_SUMMARY_INVALID'],
  [d=>d.portfolio.positions.instrument='3','PORTFOLIO_POSITION_INVALID'],
  [d=>d.snapshot.projections.market_data.bar_count=40,'MARKET_DATA_CONTRADICTION'],
  [d=>d.dashboard_refresh.after_research.research.run_count=1,'REFRESH_COUNT_MISMATCH'],
  [d=>d.simulated_execution.orders=[],'EXECUTION_EVIDENCE_INVALID'],
  [d=>d.walk_forward[0].fill_count=2,'FOLD_RESULT_INVALID'],
 ])await assert.rejects(validate(mutate(change)),new RegExp(reason));
 const missing=fixture();delete missing.receipts['SYNTHETIC_LAB_USA_NO_TRADE.json'];await assert.rejects(validate(missing),/SET_MISMATCH/);
 const bad=fixture();bad.receipts['SYNTHETIC_LAB_INDIA_FILLED.json']+=' ';await assert.rejects(validate(bad),/RECEIPT_HASH_MISMATCH/);
 console.log('Synthetic preview: integrity, provenance, stale labels, missing evidence, contradictions and last-good behavior PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
