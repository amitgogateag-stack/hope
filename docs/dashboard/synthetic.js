/* Static CI evidence only. No trading, provider, database or admission endpoint. */
'use strict';
const SyntheticPreview = (() => {
  const hash = async raw => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', raw)), b => b.toString(16).padStart(2,'0')).join('');
  const bytes = s => new TextEncoder().encode(s);
  const require = (condition, reason) => {if (!condition) throw Error(reason);};
  const stamp = s => {require(typeof s==='string' && /(?:Z|[+-]\d\d:\d\d)$/.test(s) && Number.isFinite(Date.parse(s)), 'INVALID_TIMESTAMP');return Date.parse(s);};
  const digest = (s,reason) => {require(typeof s==='string' && /^[0-9a-f]{64}$/.test(s),reason);return s;};
  const number = (s,reason) => {require(typeof s==='string' && /^-?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$/.test(s) && Number.isFinite(Number(s)),reason);return Number(s);};
  async function validate(raw, expectedHash, source, now=Date.now()) {
    require(await hash(raw)===expectedHash, 'EVIDENCE_HASH_MISMATCH');
    const data=JSON.parse(new TextDecoder().decode(raw));
    require(data.schema==='hope.synthetic-preview.v1', 'SCHEMA_MISMATCH');
    const m=JSON.parse(data.manifest), cases=[];
    require(m.source_commit===source && /^[0-9a-f]{40}$/.test(m.tested_commit), 'SOURCE_MISMATCH');
    require(m.scope==='SYNTHETIC_LAB_RECEIPT_BUNDLE' && m.operational_paper===false && m.live_enabled===false && m.independent_production_admission===false, 'UNSAFE_MANIFEST');
    const names=['INDIA','USA'].flatMap(m=>['FILLED','NO_TRADE','RISK_BLOCKED'].map(s=>`SYNTHETIC_LAB_${m}_${s}.json`)).sort();
    require(JSON.stringify(Object.keys(m.receipts).sort())===JSON.stringify(names) && JSON.stringify(Object.keys(data.receipts).sort())===JSON.stringify(names), 'RECEIPT_SET_MISMATCH');
    for (const name of names) {
      const text=data.receipts[name];
      require(typeof text==='string' && await hash(bytes(text))===m.receipts[name], 'RECEIPT_HASH_MISMATCH');
      const d=JSON.parse(text), p=d.snapshot?.provenance, l=d.snapshot?.projections?.execution_ledger;
      require(d.source_commit===source && d.release_commit===source && d.tested_commit===m.tested_commit && d.snapshot?.deployed_commit===source, 'RECEIPT_SOURCE_MISMATCH');
      require(d.scope==='SYNTHETIC_LAB' && d.operational_paper===false && d.live_enabled===false && d.independent_production_admission===false && p?.data_classification==='DISPOSABLE_LAB' && p.synthetic_activity===true && p.execution_authorized===false && p.live_enabled===false, 'UNSAFE_PROVENANCE');
      require(name===`SYNTHETIC_LAB_${d.market}_${d.scenario}.json` && d.currency===({INDIA:'INR',USA:'USD'})[d.market], 'MARKET_MISMATCH');
      require(d.persisted_bars===41 && d.pit_bars===40 && d.max_volume_participation==='0.1' && d.reconciliation_receipts===1, 'COUNT_MISMATCH');
      require(d.snapshot.schema_version===2 && d.snapshot.source==='hope_postgresql', 'SNAPSHOT_SCHEMA_MISMATCH');
      const generation=stamp(d.snapshot.generated_at);require(generation<=now, 'FUTURE_EVIDENCE');
      const count=d.scenario==='FILLED'?1:0;
      const indicators=d.technical_indicators;
      require(indicators && indicators.input_count===40 && digest(indicators.inputs_sha256,'INDICATOR_DIGEST_INVALID')===d.inputs_sha256, 'INDICATOR_BINDING_INVALID');
      const expectedIndicators={close:100,ema:100,rsi:50,macd:0,macd_signal:0,macd_histogram:0,atr:2,momentum_return:0};
      for(const [key,value] of Object.entries(expectedIndicators)) require(number(indicators[key],`INDICATOR_${key.toUpperCase()}_INVALID`)===value,`INDICATOR_${key.toUpperCase()}_CONTRADICTION`);
      require(stamp(indicators.event_time)<=stamp(indicators.available_time), 'INDICATOR_TIME_INVALID');
      const provider=d.synthetic_provider;
      require(provider?.display_authorized===true, 'DISPLAY_AUTHORIZATION_MISSING');
      digest(provider.qualification_receipt_sha256,'QUALIFICATION_DIGEST_INVALID');digest(provider.import_binding_sha256,'IMPORT_DIGEST_INVALID');
      const summary=d.research_summary;
      require(summary?.fills===count && summary.decisions===Number(d.scenario!=='NO_TRADE'), 'RESEARCH_SUMMARY_INVALID');
      const totalReturn=number(summary.total_return,'RESEARCH_RETURN_INVALID');
      require(l?.status==='AVAILABLE' && ['fills','applied_fills','fill_applications','accounting_receipts'].every(k=>l[k]===count) && l.fills_without_application===0 && l.applications_without_pnl===0, 'LEDGER_CONTRADICTION');
      require(d.portfolio?.status===(count?'AVAILABLE':'UNAVAILABLE'), 'PORTFOLIO_CONTRADICTION');
      if(count) {
        require(d.portfolio.currency===d.currency && ['cash','equity','commissions','pnl'].every(k=>Number.isFinite(number(d.portfolio[k],'PORTFOLIO_INVALID'))), 'PORTFOLIO_INVALID');
        require(Number(d.portfolio.cash)===799.75996 && Number(d.portfolio.equity)===999.75996 && Number(d.portfolio.commissions)===0.20004 && Number(d.portfolio.pnl)===-0.24004 && totalReturn===Number(d.portfolio.pnl)/1000, 'PORTFOLIO_CONTRADICTION');
        require(d.portfolio.positions && Object.keys(d.portfolio.positions).length===1 && Object.values(d.portfolio.positions)[0]==='2', 'PORTFOLIO_POSITION_INVALID');
      }
      else require(Object.keys(d.portfolio).length===1, 'INVENTED_PORTFOLIO');
      require(Array.isArray(d.walk_forward) && d.walk_forward.length===2, 'FOLDS_MISSING');
      let priorEnd=-Infinity;
      for(const f of d.walk_forward) {const train=stamp(f.train_end),start=stamp(f.test_start),end=stamp(f.test_end);require(train<start && start<=end && priorEnd<start, 'FOLD_LOOKAHEAD');priorEnd=end;require(f.fill_count===count && Number.isFinite(number(f.total_return,'FOLD_RETURN_INVALID')), 'FOLD_RESULT_INVALID');}
      require(d.snapshot.projections.market_data?.status==='AVAILABLE' && d.snapshot.projections.market_data.bar_count===41 && stamp(d.snapshot.projections.market_data.latest_event_at)>=stamp(indicators.event_time), 'MARKET_DATA_CONTRADICTION');
      const execution=d.simulated_execution;
      require(Array.isArray(execution?.signals) && Array.isArray(execution?.orders) && execution.signals.length===count && execution.orders.length===count, 'EXECUTION_EVIDENCE_INVALID');
      const {before_research:before, after_research:after}=d.dashboard_refresh??{};
      require(before?.research?.run_count===0 && after?.research?.run_count===d.snapshot.research?.run_count && after.research.run_count===2, 'REFRESH_COUNT_MISMATCH');
      require([before,after].every(s=>s.deployed_commit===source && s.provenance?.database_identity_sha256===p.database_identity_sha256 && s.provenance?.data_classification==='DISPOSABLE_LAB' && s.provenance?.synthetic_activity===true && s.provenance?.execution_authorized===false && s.provenance?.live_enabled===false), 'REFRESH_IDENTITY_MISMATCH');
      require(stamp(before.generated_at)<stamp(after.generated_at) && stamp(after.generated_at)<=now, 'REFRESH_TIME_INVALID');
      cases.push(d);
    }
    return {source, tested:m.tested_commit, cases, latest:Math.max(...cases.map(d=>stamp(d.snapshot.generated_at))), now};
  }
  function render(model, element, now=Date.now()) {
    element('identity').textContent=`Source ${model.source}\nTested ${model.tested}\nUnsigned CI audit receipts · not independent admission`;
    element('freshness').textContent=`STATIC TEST EVIDENCE · ${now-model.latest>300000?'HISTORICAL / STALE':'RECENT TEST RUN'}\nLatest snapshot generation ${new Date(model.latest).toISOString()}\nPage checked ${new Date(now).toISOString()} · page refresh does not refresh database evidence`;
    for(const market of ['INDIA','USA']) {
      const rows=model.cases.filter(d=>d.market===market);
      element(market).textContent=rows.map(d=>{
        const l=d.snapshot.projections.execution_ledger;
        const indicators=d.technical_indicators ? JSON.stringify(d.technical_indicators,null,2) : 'UNAVAILABLE in this historical receipt; all five indicator assertions passed in the referenced CI';
        const marketData=d.snapshot.projections.market_data;
        const refresh=d.dashboard_refresh;
        const grant=d.synthetic_provider?.display_authorized===true && marketData?.status==='AVAILABLE' ? 'GRANTED FOR SYNTHETIC FIXTURE' : 'UNAVAILABLE';
        const execution=d.simulated_execution;
        return `${d.scenario} · ${d.currency}\nSnapshot generated ${d.snapshot.generated_at}\nLatest fixture market observation ${marketData?.latest_event_at??'UNAVAILABLE'}\nFixture freshness policy ${marketData?.freshness_policy??'UNAVAILABLE'}\nProvider display authorization ${grant}\n${d.persisted_bars} persisted bars → ${d.pit_bars} PIT bars → sealed manifest ${d.manifest_sha256}\nINDICATORS\n${indicators}\nRESEARCH / WALK-FORWARD\nCommitted research runs ${d.snapshot.research?.run_count??'UNAVAILABLE'}\n${refresh?`Isolated refresh observed ${refresh.before_research.research.run_count} → ${refresh.after_research.research.run_count} committed runs\n`:''}${JSON.stringify(d.research_summary??{status:'UNAVAILABLE'},null,2)}\n${JSON.stringify(d.walk_forward,null,2)}\nSIMULATED EXECUTION / LEDGER\nFills ${l.fills}; applications ${l.fill_applications}; accounting ${l.accounting_receipts}; reconciliation ${d.reconciliation_receipts}\nSignals ${execution?JSON.stringify(execution.signals,null,2):'UNAVAILABLE'}\nOrders ${execution?JSON.stringify(execution.orders,null,2):'UNAVAILABLE'}\nPORTFOLIO\n${JSON.stringify(d.portfolio,null,2)}\nPositions: ${JSON.stringify(d.portfolio.positions??'UNAVAILABLE in this receipt')}\nCOSTS\n${d.cost_assumptions}\nVolume participation cap ${d.max_volume_participation}\nQualification: ${d.strategy_qualification}\n`;
      }).join('\n────────────────────────\n\n');
    }
  }
  function controller(element, source, expectedHash) {
    let last=null;
    return {
      async accept(raw, now=Date.now()) {const next=await validate(raw,expectedHash,source,now);render(next,element,now);last=next;element('transport').textContent='Verified static evidence loaded · operational PAPER OFF · LIVE OFF';},
      failed(now=Date.now()) {element('transport').textContent=last?'REFRESH FAILED · retained last verified static evidence · never current market data':'UNAVAILABLE · evidence verification failed';if(last) render(last,element,now);},
    };
  }
  return {validate,render,controller};
})();
if(typeof module!=='undefined') module.exports=SyntheticPreview;
if(typeof document!=='undefined') {
  const element=id=>document.getElementById(id);
  const control=SyntheticPreview.controller(element,document.querySelector('meta[name=source]').content,document.querySelector('meta[name=evidence-sha256]').content);
  let busy=false;
  async function refresh(){if(busy)return;busy=true;try{const response=await fetch('./evidence.json',{cache:'no-store',signal:AbortSignal.timeout(10000)});if(!response.ok)throw Error('HTTP');const raw=await response.arrayBuffer();if(raw.byteLength>700000)throw Error('SIZE');await control.accept(raw);}catch(_){control.failed();}finally{busy=false;}}
  refresh();setInterval(refresh,60000);
}
