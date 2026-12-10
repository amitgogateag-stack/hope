const assert=require('node:assert/strict');
const crypto=require('node:crypto');
global.crypto=crypto.webcrypto;
const api=require('../../docs/dashboard/synthetic.js');
const source='1'.repeat(40),tested='2'.repeat(40),now=Date.parse('2026-12-01T10:00:00Z');
const digest=raw=>crypto.createHash('sha256').update(raw).digest('hex');
const canonical=value=>JSON.stringify(Array.isArray(value)?value.map(item=>JSON.parse(canonical(item))):
 (value&&typeof value==='object'?Object.fromEntries(Object.keys(value).sort().map(key=>[key,JSON.parse(canonical(value[key]))])):value));
function fixture(){
 const receipts={},hashes={};
 for(const market of ['INDIA','USA'])for(const scenario of ['FILLED','NO_TRADE','RISK_BLOCKED']){
  const count=Number(scenario==='FILLED'),decision=Number(scenario!=='NO_TRADE'),noTrade=Number(scenario!=='FILLED'),currency=market==='INDIA'?'INR':'USD',db='a'.repeat(64),inputs='b'.repeat(64);
  const provenance={data_classification:'DISPOSABLE_LAB',database_identity_sha256:db,synthetic_activity:true,execution_authorized:false,live_enabled:false};
  const outcomes={FILLED:0,NO_TRADE:0,RISK_BLOCKED:0};outcomes[scenario]=1;
  const riskReasons=Object.fromEntries(['CONCENTRATION_CONTEXT_REQUIRED','INTELLIGENCE_ENTRY_REVIEW_REQUIRED','MAX_CONCENTRATION_EXPOSURE_EXCEEDED','MAX_DAILY_LOSS_REACHED','MAX_DRAWDOWN_REACHED','MAX_GROSS_EXPOSURE_EXCEEDED','MAX_OPEN_POSITIONS_EXCEEDED','MAX_POSITION_NOTIONAL_EXCEEDED','MAX_STRATEGY_EXPOSURE_EXCEEDED','OTHER'].map(reason=>[reason,0]));if(scenario==='RISK_BLOCKED')riskReasons.MAX_POSITION_NOTIONAL_EXCEEDED=1;
  const marketFills={INDIA:0,OTHER:0,USA:0};marketFills[market]=count;
  const ledger={status:'AVAILABLE',fills:count,applied_fills:count,fill_applications:count,accounting_receipts:count,fills_without_application:0,applications_without_pnl:0,fills_by_market:marketFills,unapplied_fills_by_market:{INDIA:0,OTHER:0,USA:0},reconciliation_state:count?'OBSERVED_COMPLETE':'NO_FILLS'};
  const projections={blocked_runs:{status:'AVAILABLE',total:0},certified_chain:{status:'AVAILABLE'},dataset_certification:{status:'AVAILABLE'},datasets:{status:'AVAILABLE'},decisions:{status:'AVAILABLE',total:1},experiments:{status:'AVAILABLE',total:2},portfolio:{status:'UNAVAILABLE'},strategies:{status:'AVAILABLE',versions:1},market_data:{status:'AVAILABLE',bar_count:41,latest_event_at:'2025-01-01T10:02:00Z'},execution_ledger:ledger,certified_outcomes:{status:'AVAILABLE',total:1,claimed_records:0,latest_decision_at:'2025-01-01T10:00:00Z',by_outcome:outcomes,risk_blocked_reasons:riskReasons},decision_activity:{status:'AVAILABLE',claimed_no_trade:0,no_trade_records:noTrade,latest_decision_at:noTrade?'2025-01-01T10:00:00Z':null},paper_activity:{status:'AVAILABLE',succeeded_no_trade:noTrade,last_completed_at:'2025-01-01T10:01:00Z'},strategy_catalog:{status:'AVAILABLE',total:1,truncated:false,rows:[{candidate_state:'OPERATIONAL_CANDIDATE',family_code:'TIME_SERIES_TREND',markets:[market]}]}};
  const paper={environment_state:'RUNNING',job_runs:{claimed:0,failed:0,succeeded:1,total:1},recovery:{claimed_with_effects:0,claimed_without_effects:0,claims_older_than_one_hour:0,reconciliation_receipts:1}};
  const d={scope:'SYNTHETIC_LAB',source_commit:source,release_commit:source,tested_commit:tested,operational_paper:false,live_enabled:false,independent_production_admission:false,market,scenario,currency,persisted_bars:41,pit_bars:40,max_volume_participation:'0.1',reconciliation_receipts:1,
   manifest_sha256:'e'.repeat(64),cost_assumptions:'0.1% commission and 2bps slippage; synthetic fixture',
   reviewer_authority:'EXPLICIT_TEST_MODEL',other_stage_scope:'EXPLICIT_TEST_REVIEW_MODEL_NOT_STAGE_QUALIFICATION',strategy_qualification:'NOT_QUALIFIED; synthetic smoke hypothesis only',
   inputs_sha256:inputs,
   technical_indicators:{instrument_id:'3'.repeat(8)+'-'+['4'.repeat(4),'4'.repeat(4),'8'.repeat(4),'4'.repeat(12)].join('-'),event_time:'2025-01-01T10:00:00Z',available_time:'2025-01-01T10:00:00Z',close:'100',ema:'100.000',rsi:'50',macd:'0E-31',macd_signal:'0E-37',macd_histogram:'0',atr:'2',momentum_return:'0',input_count:40,inputs_sha256:inputs},
   synthetic_provider:{display_authorized:true,qualification_receipt_sha256:'c'.repeat(64),import_binding_sha256:'d'.repeat(64)},
   research_summary:{decisions:decision,fills:count,total_return:count?'-0.00024004':'0'},
   simulated_execution:{signals:Array.from({length:count},()=>({state:'SIGNAL',decision_time:'2025-01-01T10:00:00Z'})),orders:Array.from({length:count},()=>({side:'BUY',quantity:'2',filled_quantity:'2',fill_price:'100.02',transaction_cost:'0.20004',filled_at:'2025-01-01T10:01:00Z'}))},
   portfolio:count?{status:'AVAILABLE',currency,cash:'799.75996',equity:'999.75996',commissions:'0.20004',pnl:'-0.24004',positions:{instrument:'2'}}:{status:'UNAVAILABLE'},
   walk_forward:[0,1].map(i=>({train_end:`2025-01-01T10:0${i*3}:00Z`,test_start:`2025-01-01T10:0${i*3+1}:00Z`,test_end:`2025-01-01T10:0${i*3+2}:00Z`,fill_count:count,total_return:count?'-0.00024004':'0'})),
   dashboard_refresh:{before_research:{schema_version:2,source:'hope_postgresql',deployed_commit:source,generated_at:'2026-12-01T07:00:00Z',provenance,research:{run_count:0},paper:JSON.parse(JSON.stringify(paper)),projections:Object.assign(JSON.parse(JSON.stringify(projections)),{market_data:{bar_count:0},execution_ledger:{fills:0},certified_outcomes:{total:0}})},after_research:{schema_version:2,source:'hope_postgresql',deployed_commit:source,generated_at:'2026-12-01T08:00:01Z',provenance,research:{run_count:2},paper:JSON.parse(JSON.stringify(paper)),projections:JSON.parse(JSON.stringify(projections))}},
   snapshot:{schema_version:2,source:'hope_postgresql',deployed_commit:source,generated_at:'2026-12-01T08:00:00Z',provenance,research:{run_count:2},paper,projections}};
  const name=`SYNTHETIC_LAB_${market}_${scenario}.json`;receipts[name]=JSON.stringify(d);hashes[name]=digest(receipts[name]);
 }
 return {schema:'hope.synthetic-preview.v1',manifest:JSON.stringify({schema_version:1,scope:'SYNTHETIC_LAB_RECEIPT_BUNDLE',source_commit:source,tested_commit:tested,operational_paper:false,live_enabled:false,independent_production_admission:false,receipts:hashes}),receipts};
}
const raw=x=>Buffer.from(JSON.stringify(x));
async function validate(x){const b=raw(x);return api.validate(b,digest(b),source,now);}
function mutate(change){const x=fixture(),name='SYNTHETIC_LAB_INDIA_FILLED.json',d=JSON.parse(x.receipts[name]);change(d);x.receipts[name]=JSON.stringify(d);const m=JSON.parse(x.manifest);m.receipts[name]=digest(x.receipts[name]);x.manifest=JSON.stringify(m);return x;}
(async()=>{
 const x=fixture(),model=await validate(x);assert.equal(model.cases.length,6);
 const elements=new Map(),el=id=>{if(!elements.has(id))elements.set(id,{textContent:''});return elements.get(id);};
 api.render(model,el,now);
 assert.equal(el('holdout-research').textContent,'UNAVAILABLE');
 assert.match(el('ranking-readiness').textContent,/UNAVAILABLE · HOLDOUT_EVIDENCE_ABSENT/);
 assert.match(el('ranking-readiness').textContent,/No rank, winner, score, execution authority/);
 const withHoldouts=fixture();
 const sample=market=>({schema:'hope.research.synthetic-hypothesis-evidence.v1',market,hypothesis:'BREAKOUT',
  regime:'BULL_TREND',strategy_family:'TIME_SERIES_TREND',study_sha256:'a'.repeat(64),minimum_completed_trades:2,sample_sufficient:false,
  folds:[{start:'2026-12-01T08:00:00Z',end:'2026-12-01T09:00:00Z',bars_sha256:'b'.repeat(64),fills:[{},{}],
   measurements:{completed_trades:'1',gross_pnl:'1',net_pnl:'-1',commissions:'2',drawdown:'0.01',executed_slippage:'0.1',
    gross_profit_factor:null,net_profit_factor:'0'}}]});
 const bound=study=>{const evidence=JSON.stringify(study);return {source_commit:source,tested_commit:tested,evidence,sha256:digest(evidence)};};
 const rankingMatrix=()=>{
  const regimes={BULL_TREND:['BREAKOUT','TIME_SERIES_TREND'],BEAR_TREND:['DEFENSIVE_RELATIVE_STRENGTH','LOW_VOLATILITY_DEFENSIVE'],
   SIDEWAYS:['RSI2_REVERSAL','SHORT_TERM_REVERSAL'],RECOVERY:['RELATIVE_STRENGTH_RECOVERY','CROSS_SECTIONAL_MOMENTUM']};
  return Object.fromEntries(['INDIA','USA'].map(market=>[market,Object.fromEntries(Object.entries(regimes).map(([regime,[hypothesis,strategy_family]])=>{
   const studies=['a','b'].map(marker=>{
    const returns=marker==='a'?['0.01','0.01']:['0.02','0.03'];
    const folds=['00','02'].map((hour,index)=>({start:`2026-12-01T${hour}:00:00Z`,end:`2026-12-01T0${index*2+1}:00:00Z`,
     bars_sha256:'c'.repeat(64),trace:[],fills:[],decisions:[],measurements:{commissions:'0',completed_trades:'2',decisions:'2',
      drawdown:'0.02',executed_slippage:'0',fills:'2',gross_pnl:'0',gross_profit_factor:null,matched_trade_lots:'2',
      missing_regime_decisions:'0',net_pnl:'0',net_profit_factor:null,open_quantity:'0',peak_gross_exposure:'0',
      pending_orders:'0',return_over_cash:returns[index]}}));
    return canonical({schema:'hope.research.synthetic-hypothesis-evidence.v1',market,hypothesis,regime,strategy_family,
     study_sha256:marker.repeat(64),minimum_completed_trades:1,sample_sufficient:true,folds});
   });
   const policy=canonical({schema:'hope.research.regime-ranking-policy.v1',market,regime,currency:market==='INDIA'?'INR':'USD',
    expected_study_sha256s:['a'.repeat(64),'b'.repeat(64)],minimum_folds:2,minimum_completed_trades:2});
   const candidates=['b','a'].map((marker,index)=>({rank:index+1,study_sha256:marker.repeat(64),evidence_sha256:digest(studies[marker==='a'?0:1]),
    hypothesis,strategy_family,worst_fold_return:marker==='b'?'0.02':'0.01',total_return:marker==='b'?'0.05':'0.02',maximum_drawdown:'0.02',completed_trades:4}));
   const result=canonical({schema:'hope.research.regime-ranking-result.v1',policy_sha256:digest(policy),market,regime,currency:market==='INDIA'?'INR':'USD',research_only:true,candidates});
   const receipt=canonical({schema:'hope.research.regime-ranking-receipt.v1',source_commit:source,tested_commit:tested,research_only:true,
    policy_sha256:digest(policy),policy,result_sha256:digest(result),result,studies});
   return [regime,{receipt,sha256:digest(receipt)}];
  }))]));
 };
 withHoldouts.holdout_evidence={INDIA:bound(sample('INDIA')),USA:bound(sample('USA'))};
 api.render(await validate(withHoldouts),el,now);
 assert.match(el('holdout-research').textContent,/INDIA · BREAKOUT · BULL_TREND · INSUFFICIENT SAMPLE/);
 assert.match(el('holdout-research').textContent,/net -1 INR/);
 assert.match(el('holdout-research').textContent,/net -1 USD/);
 assert.match(el('holdout-research').textContent,/gross profit factor UNAVAILABLE/);
 assert.match(el('holdout-research').textContent,/return on starting cash UNAVAILABLE · peak gross exposure UNAVAILABLE/);
 assert.match(el('holdout-research').textContent,/missing regime decisions UNAVAILABLE/);
 assert.match(el('holdout-research').textContent,/open quantity UNAVAILABLE · pending orders UNAVAILABLE/);
 withHoldouts.holdout_evidence.USA=bound({...sample('USA'),sample_sufficient:true});
 await assert.rejects(validate(withHoldouts),/HOLDOUT_SAMPLE_MISMATCH/);
 withHoldouts.holdout_evidence.USA=bound(sample('INDIA'));
 await assert.rejects(validate(withHoldouts),/HOLDOUT_STUDY_INVALID/);
 const badPnl=sample('USA');
 badPnl.folds[0].measurements.net_pnl='2';
 withHoldouts.holdout_evidence.USA=bound(badPnl);
 await assert.rejects(validate(withHoldouts),/HOLDOUT_PNL_MISMATCH/);
 const hypotheses=[
  ['BREAKOUT','BULL_TREND','TIME_SERIES_TREND'],
  ['DEFENSIVE_RELATIVE_STRENGTH','BEAR_TREND','LOW_VOLATILITY_DEFENSIVE'],
  ['RSI2_REVERSAL','SIDEWAYS','SHORT_TERM_REVERSAL'],
  ['RELATIVE_STRENGTH_RECOVERY','RECOVERY','CROSS_SECTIONAL_MOMENTUM'],
 ];
 const measured=(market,hypothesis,regime,strategy_family)=>{
  const study={...sample(market),hypothesis,regime,strategy_family};
  const fold=study.folds[0];
  Object.assign(fold.measurements,{return_over_cash:'-0.01',peak_gross_exposure:'40',missing_regime_decisions:'1',
   open_quantity:'2',pending_orders:'1',completed_trades:'0'});
  fold.trace=[{at:fold.start,reason:'REGIME_DECISION_UNAVAILABLE',input_sha256:null}];
  return study;
 };
 withHoldouts.holdout_evidence=Object.fromEntries(['INDIA','USA'].map(market=>[
  market,Object.fromEntries(hypotheses.map(([hypothesis,regime,strategy_family])=>[
   hypothesis,bound(measured(market,hypothesis,regime,strategy_family)),
  ])),
 ]));
 const matrix=await validate(withHoldouts);
 assert.equal(matrix.holdouts.length,8);
 api.render(matrix,el,now);
 assert.match(el('holdout-research').textContent,/USA · RSI2_REVERSAL · SIDEWAYS/);
 assert.match(el('holdout-research').textContent,/INDIA · RELATIVE_STRENGTH_RECOVERY · RECOVERY/);
 assert.match(el('holdout-research').textContent,/return on starting cash -0.01 · peak gross exposure 40 INR/);
 assert.match(el('holdout-research').textContent,/return on starting cash -0.01 · peak gross exposure 40 USD/);
 assert.match(el('holdout-research').textContent,/missing regime decisions 1/);
 assert.match(el('holdout-research').textContent,/open quantity 2 · pending orders 1 · net P&L includes open-position marks/);
 assert.match(el('ranking-readiness').textContent,/UNAVAILABLE · SAMPLE_INSUFFICIENT/);
 assert.match(el('ranking-readiness').textContent,/Digest-verified holdout studies 8 · sample sufficient 0/);
 for(const market of ['INDIA','USA'])for(const [hypothesis,regime,strategy_family] of hypotheses){
  const study=measured(market,hypothesis,regime,strategy_family);
  study.minimum_completed_trades=1;
  study.sample_sufficient=true;
  study.folds[0].measurements.completed_trades='1';
  withHoldouts.holdout_evidence[market][hypothesis]=bound(study);
 }
 const sufficientMatrix=await validate(withHoldouts);
 api.render(sufficientMatrix,el,now);
 assert.match(el('ranking-readiness').textContent,/UNAVAILABLE · COMPARABLE_CANDIDATE_SET_ABSENT/);
 assert.match(el('ranking-readiness').textContent,/Digest-verified holdout studies 8 · sample sufficient 8/);
 const ranked=fixture();ranked.ranking_evidence=rankingMatrix();
 const rankedModel=await validate(ranked);api.render(rankedModel,el,now);
 assert.match(el('ranking-readiness').textContent,/RESEARCH_ONLY · VERIFIED_COMPARABLE_CANDIDATES/);
 assert.match(el('ranking-readiness').textContent,/Digest-verified ranking publications 8/);
 assert.match(el('ranking-readiness').textContent,/INDIA · SIDEWAYS · INR · RESEARCH_ONLY/);
 assert.match(el('ranking-readiness').textContent,/#1 RSI2_REVERSAL \/ SHORT_TERM_REVERSAL/);
 assert.match(el('ranking-readiness').textContent,/No execution authority, PAPER authority or LIVE authority is published/);
 const crossedRanking=fixture();crossedRanking.ranking_evidence=rankingMatrix();
 crossedRanking.ranking_evidence.INDIA.BULL_TREND=crossedRanking.ranking_evidence.USA.BULL_TREND;
 await assert.rejects(validate(crossedRanking),/RANKING_SCOPE_INVALID/);
 const incompleteRanking=fixture();incompleteRanking.ranking_evidence=rankingMatrix();
 delete incompleteRanking.ranking_evidence.USA.RECOVERY;
 await assert.rejects(validate(incompleteRanking),/RANKING_REGIMES_INVALID/);
 const emptyRankingFolds=fixture();emptyRankingFolds.ranking_evidence=rankingMatrix();
 const emptyFoldBound=emptyRankingFolds.ranking_evidence.INDIA.BULL_TREND;
 const emptyFoldReceipt=JSON.parse(emptyFoldBound.receipt),emptyFoldStudy=JSON.parse(emptyFoldReceipt.studies[0]);
 emptyFoldStudy.folds=[];emptyFoldReceipt.studies[0]=canonical(emptyFoldStudy);
 emptyFoldBound.receipt=canonical(emptyFoldReceipt);emptyFoldBound.sha256=digest(emptyFoldBound.receipt);
 await assert.rejects(validate(emptyRankingFolds),/RANKING_STUDY_INVALID/);
 const detachedRankingMetrics=fixture();detachedRankingMetrics.ranking_evidence=rankingMatrix();
 const detachedMetricBound=detachedRankingMetrics.ranking_evidence.USA.RECOVERY;
 const detachedMetricReceipt=JSON.parse(detachedMetricBound.receipt),detachedMetricStudy=JSON.parse(detachedMetricReceipt.studies[0]);
 detachedMetricStudy.folds[0].measurements.return_over_cash='99';
 detachedMetricReceipt.studies[0]=canonical(detachedMetricStudy);
 const detachedMetricResult=JSON.parse(detachedMetricReceipt.result);
 detachedMetricResult.candidates.find(row=>row.study_sha256===detachedMetricStudy.study_sha256).evidence_sha256=digest(detachedMetricReceipt.studies[0]);
 detachedMetricReceipt.result=canonical(detachedMetricResult);detachedMetricReceipt.result_sha256=digest(detachedMetricReceipt.result);
 detachedMetricBound.receipt=canonical(detachedMetricReceipt);detachedMetricBound.sha256=digest(detachedMetricBound.receipt);
 await assert.rejects(validate(detachedRankingMetrics),/RANKING_STUDY_BINDING_INVALID/);
 const invalidPending=measured('INDIA',...hypotheses[0]);
 invalidPending.folds[0].measurements.pending_orders='1.5';
 withHoldouts.holdout_evidence.INDIA.BREAKOUT=bound(invalidPending);
 await assert.rejects(validate(withHoldouts),/HOLDOUT_PENDING_ORDERS_INVALID/);
 const invalidMissing=measured('INDIA',...hypotheses[0]);
 invalidMissing.folds[0].measurements.missing_regime_decisions='0';
 withHoldouts.holdout_evidence.INDIA.BREAKOUT=bound(invalidMissing);
 await assert.rejects(validate(withHoldouts),/HOLDOUT_MISSING_REGIME_INVALID/);
 const wrongWindow=measured('INDIA',...hypotheses[0]);
 const wrongFold=wrongWindow.folds[0];
 for(const at of [new Date(Date.parse(wrongFold.start)-1000).toISOString(),wrongFold.end]){
  wrongFold.trace[0].at=at;
  withHoldouts.holdout_evidence.INDIA.BREAKOUT=bound(wrongWindow);
  await assert.rejects(validate(withHoldouts),/HOLDOUT_MISSING_REGIME_INVALID/);
 }
 withHoldouts.holdout_evidence.INDIA.BREAKOUT=bound(measured('INDIA',...hypotheses[0]));
 const invalidExposure=measured('USA',...hypotheses[0]);
 invalidExposure.folds[0].measurements.peak_gross_exposure='-1';
 withHoldouts.holdout_evidence.USA.BREAKOUT=bound(invalidExposure);
 await assert.rejects(validate(withHoldouts),/HOLDOUT_METRIC_INVALID/);
 const invalidReturn=measured('INDIA',...hypotheses[0]);
 invalidReturn.folds[0].measurements.return_over_cash='NaN';
 withHoldouts.holdout_evidence.INDIA.BREAKOUT=bound(invalidReturn);
 await assert.rejects(validate(withHoldouts),/HOLDOUT_METRIC_INVALID/);
 withHoldouts.holdout_evidence.INDIA.BREAKOUT=bound(measured('INDIA',...hypotheses[0]));
 const incomplete=sample('USA');
 delete incomplete.folds[0].bars_sha256;
 withHoldouts.holdout_evidence.USA.BREAKOUT=bound(incomplete);
 await assert.rejects(validate(withHoldouts),/HOLDOUT_BAR_DIGEST_INVALID/);
 delete withHoldouts.holdout_evidence.USA.BREAKOUT;
 await assert.rejects(validate(withHoldouts),/HOLDOUT_HYPOTHESES_INVALID/);
 const regime=mutate(d=>{
  const decision={decision_at:'2026-12-01T08:00:00Z',label:'RECOVERY',reason:'PERSISTENT_CLASSIFICATION',disposition:'RESEARCH_ONLY',config_sha256:'1'.repeat(64),input_sha256:'2'.repeat(64),session_end:'2026-12-01T07:59:00Z',fresh_until:'2026-12-01T10:01:00Z'};
  d.snapshot.regime_research={schema:'hope.dashboard.synthetic-regimes.v1',markets:{INDIA:{freshness:'CURRENT',history:[decision]},USA:{freshness:'UNAVAILABLE',history:[]}}};
  d.dashboard_refresh.after_research.regime_research=d.snapshot.regime_research;
 });
 const regimeModel=await validate(regime);api.render(regimeModel,el,now);
 assert.match(el('INDIA').textContent,/INDIA · CURRENT · RECOVERY · RESEARCH_ONLY/);
 assert.match(el('INDIA').textContent,/USA · UNAVAILABLE/);
 api.render(regimeModel,el,now+60001);assert.match(el('INDIA').textContent,/INDIA · STALE · RECOVERY/);
 const ciBundle=fixture();
 ciBundle.regime_evidence=Object.fromEntries(['INDIA','USA'].map(market=>{
  const history=[{decision_at:'2026-12-01T08:00:00Z',label:market==='INDIA'?'BULL_TREND':'BEAR_TREND',reason:'PERSISTENT_CLASSIFICATION',disposition:'RESEARCH_ONLY',config_sha256:'1'.repeat(64),input_sha256:'2'.repeat(64),session_end:'2026-12-01T07:59:00Z',fresh_until:'2026-12-01T10:01:00Z'}];
  const markets={INDIA:{freshness:'UNAVAILABLE',history:[]},USA:{freshness:'UNAVAILABLE',history:[]}};
  const families=['CROSS_SECTIONAL_MOMENTUM','FIFTY_TWO_WEEK_HIGH','TIME_SERIES_TREND','LOW_VOLATILITY_DEFENSIVE','QUALITY_DEFENSIVE','MULTIFACTOR_QMV','SECTOR_INDUSTRY_MOMENTUM','SHORT_TERM_REVERSAL','EARNINGS_DRIFT','VALUE_RECOVERY'];
  const eligibility_at_decision=families.map(family=>({family,reason:family==='TIME_SERIES_TREND'?'ELIGIBLE_FOR_RESEARCH':'FAMILY_REGIME_INELIGIBLE'}));
  const portfolio_at_decision={as_of:history[0].decision_at,currency:market==='INDIA'?'INR':'USD',scope_sha256:'3'.repeat(64),regime_input_sha256:history[0].input_sha256,sectors:[{sector:'TECHNOLOGY',long_exposure:'50',short_exposure:'20'}],cash:'70',commissions:'1',drawdown:'0',equity:'100',gross_pnl:'1',long_gross_exposure:'50',net_exposure:'30',realized_pnl:'0',short_gross_exposure:'20',total_pnl:'0',unrealized_pnl:'1',cash_to_equity:'0.7',gross_to_equity:'0.7',max_exit_bars_at_observed_volume:null};
  markets[market]={freshness:'CURRENT',history,eligibility_at_decision,portfolio_at_decision};
  const receipt=JSON.stringify({schema:'hope.synthetic-regime-receipt.v1',market,source_commit:source,tested_commit:tested,postgres_major:16,generated_at:'2026-12-01T08:00:00Z',projection:{schema:'hope.dashboard.synthetic-regimes.v1',markets}});
  return [market,{receipt,sha256:digest(receipt)}];
 }));
 api.render(await validate(ciBundle),el,now);
 assert.match(el('regime-research').textContent,/INDIA · CURRENT · BULL_TREND/);
 assert.match(el('regime-research').textContent,/USA · CURRENT · BEAR_TREND/);
 assert.match(el('regime-research').textContent,/Eligible for research at decision: TIME_SERIES_TREND/);
 assert.match(el('regime-research').textContent,/Blocked at decision: CROSS_SECTIONAL_MOMENTUM \(FAMILY_REGIME_INELIGIBLE\)/);
 assert.match(el('regime-research').textContent,/Portfolio at decision \(INR\): long 50 · short 20 · net 30/);
 assert.match(el('regime-research').textContent,/Portfolio at decision \(USD\): long 50 · short 20 · net 30/);
 assert.match(el('regime-research').textContent,/estimated exit bars UNAVAILABLE/);
 ciBundle.regime_evidence.USA.receipt+=' ';
 await assert.rejects(validate(ciBundle),/REGIME_RECEIPT_HASH_MISMATCH/);
 api.render(model,el,now);assert.match(el('freshness').textContent,/HISTORICAL \/ STALE/);assert.match(el('INDIA').textContent,/799.75996/);assert.match(el('USA').textContent,/USD/);assert.match(el('INDIA').textContent,/Positions: "UNAVAILABLE/);
 const b=raw(x),control=api.controller(el,source,digest(b));await control.accept(b,now);const before=el('INDIA').textContent;control.failed(now+60000);assert.equal(el('INDIA').textContent,before);assert.match(el('transport').textContent,/retained last verified/);
 await assert.rejects(control.accept(Buffer.from('tampered'),now),/HASH_MISMATCH/);
 const unknownEnvelope=fixture();unknownEnvelope.deployment_authorized=true;await assert.rejects(validate(unknownEnvelope),/EVIDENCE_SCHEMA_INVALID/);
 const unknownManifest=fixture(),manifest=JSON.parse(unknownManifest.manifest);manifest.deployment_authorized=true;unknownManifest.manifest=JSON.stringify(manifest);await assert.rejects(validate(unknownManifest),/MANIFEST_SCHEMA_INVALID/);
 const wrongManifest=fixture(),versioned=JSON.parse(wrongManifest.manifest);versioned.schema_version=999;wrongManifest.manifest=JSON.stringify(versioned);await assert.rejects(validate(wrongManifest),/MANIFEST_VERSION_INVALID/);
 for(const [change,reason] of [
  [d=>d.deployment_authorized=true,'RECEIPT_SCHEMA_INVALID'],
  [d=>d.synthetic_provider.credentials_hint='x','PROVIDER_SCHEMA_INVALID'],
  [d=>d.snapshot.provenance.operational_paper=true,'PROVENANCE_SCHEMA_INVALID'],
  [d=>d.dashboard_refresh.authorized=true,'REFRESH_SCHEMA_INVALID'],
  [d=>d.simulated_execution.live_order_id='x','EXECUTION_SCHEMA_INVALID'],
  [d=>d.snapshot.operational_paper=true,'ROOT_SNAPSHOT_SCHEMA_INVALID'],
  [d=>d.snapshot.paper.activation=true,'ROOT_PAPER_SCHEMA_INVALID'],
  [d=>d.snapshot.projections.release_authorized=true,'ROOT_PROJECTION_SCHEMA_INVALID'],
  [d=>d.dashboard_refresh.before_research.deployment_authorized=true,'REFRESH_SNAPSHOT_SCHEMA_INVALID'],
  [d=>d.snapshot.provenance.execution_authorized=true,'UNSAFE_PROVENANCE'],
  [d=>d.source_commit='3'.repeat(40),'SOURCE_MISMATCH'],
  [d=>d.snapshot.projections.execution_ledger.fills=2,'LEDGER_CONTRADICTION'],
  [d=>delete d.snapshot.projections,'ROOT_SNAPSHOT_SCHEMA_INVALID'],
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
  [d=>d.snapshot.projections.certified_outcomes.by_outcome={FILLED:0,NO_TRADE:1,RISK_BLOCKED:0},'SCENARIO_OUTCOME_CONTRADICTION'],
  [d=>d.snapshot.projections.certified_outcomes.risk_blocked_reasons.MAX_POSITION_NOTIONAL_EXCEEDED=1,'RISK_REASON_CONTRADICTION'],
  [d=>d.snapshot.projections.strategy_catalog.rows[0].markets=['USA'],'STRATEGY_MARKET_CONTRADICTION'],
  [d=>d.snapshot.projections.execution_ledger.fills_by_market={INDIA:0,OTHER:1,USA:0},'LEDGER_MARKET_CONTRADICTION'],
  [d=>d.simulated_execution.orders[0].quantity='3','EXECUTION_SCENARIO_CONTRADICTION'],
  [d=>d.dashboard_refresh.after_research.projections.market_data.bar_count=40,'REFRESH_GENERATION_CONTRADICTION'],
  [d=>d.dashboard_refresh.before_research.projections.certified_outcomes.total=1,'REFRESH_BASELINE_CONTRADICTION'],
  [d=>d.dashboard_refresh.after_research.schema_version=1,'REFRESH_SCHEMA_MISMATCH'],
  [d=>d.walk_forward[0].fill_count=2,'FOLD_RESULT_INVALID'],
 ])await assert.rejects(validate(mutate(change)),new RegExp(reason));
 const missing=fixture();delete missing.receipts['SYNTHETIC_LAB_USA_NO_TRADE.json'];await assert.rejects(validate(missing),/SET_MISMATCH/);
 const bad=fixture();bad.receipts['SYNTHETIC_LAB_INDIA_FILLED.json']+=' ';await assert.rejects(validate(bad),/RECEIPT_HASH_MISMATCH/);
 console.log('Synthetic preview: integrity, provenance, stale labels, missing evidence, contradictions and last-good behavior PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
