/* Static CI evidence only. No trading, provider, database or admission endpoint. */
'use strict';
const SyntheticPreview = (() => {
  const hash = async raw => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', raw)), b => b.toString(16).padStart(2,'0')).join('');
  const bytes = s => new TextEncoder().encode(s);
  const require = (condition, reason) => {if (!condition) throw Error(reason);};
  const stamp = s => {require(typeof s==='string' && /(?:Z|[+-]\d\d:\d\d)$/.test(s) && Number.isFinite(Date.parse(s)), 'INVALID_TIMESTAMP');return Date.parse(s);};
  const digest = (s,reason) => {require(typeof s==='string' && /^[0-9a-f]{64}$/.test(s),reason);return s;};
  const number = (s,reason) => {require(typeof s==='string' && /^-?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$/.test(s) && Number.isFinite(Number(s)),reason);return Number(s);};
  const decimal = (s,reason) => {
    const match=typeof s==='string'&&/^(-?)(\d+)(?:\.(\d*))?(?:[Ee]([+-]?\d+))?$/.exec(s);
    require(match!==null,reason);
    const exponent=Number(match[4]||0),fraction=match[3]||'',digits=match[2]+fraction;
    require(Number.isSafeInteger(exponent)&&Math.abs(exponent)<=128&&digits.length<=256,reason);
    let coefficient=BigInt((match[1]||'')+digits),scale=fraction.length-exponent;
    if(scale<0){coefficient*=10n**BigInt(-scale);scale=0;}
    while(scale>0&&coefficient%10n===0n){coefficient/=10n;scale--;}
    return {coefficient,scale};
  };
  const decimalCompare = (left,right) => {
    const scale=Math.max(left.scale,right.scale);
    const l=left.coefficient*10n**BigInt(scale-left.scale),r=right.coefficient*10n**BigInt(scale-right.scale);
    return l<r?-1:(l>r?1:0);
  };
  const decimalAdd = (left,right) => {
    const scale=Math.max(left.scale,right.scale);
    return decimalNormal({coefficient:left.coefficient*10n**BigInt(scale-left.scale)+right.coefficient*10n**BigInt(scale-right.scale),scale});
  };
  const decimalNormal = value => {while(value.scale>0&&value.coefficient%10n===0n){value.coefficient/=10n;value.scale--;}return value;};
  const stable = value => Array.isArray(value)?value.map(stable):(value && typeof value==='object'?Object.fromEntries(Object.keys(value).sort().map(key=>[key,stable(value[key])])):value);
  const equal = (left,right) => JSON.stringify(stable(left))===JSON.stringify(stable(right));
  const keys = (value,expected,reason) => require(value && typeof value==='object' && !Array.isArray(value) && equal(Object.keys(value).sort(),expected),reason);
  const receiptFields=['cost_assumptions','currency','dashboard_refresh','independent_production_admission','inputs_sha256','live_enabled','manifest_sha256','market','max_volume_participation','operational_paper','other_stage_scope','persisted_bars','pit_bars','portfolio','reconciliation_receipts','release_commit','research_summary','reviewer_authority','scenario','scope','simulated_execution','snapshot','source_commit','strategy_qualification','synthetic_provider','technical_indicators','tested_commit','walk_forward'].sort();
  const snapshotFields=['deployed_commit','generated_at','paper','projections','provenance','research','schema_version','source'];
  const projectionFields=['blocked_runs','certified_chain','certified_outcomes','dataset_certification','datasets','decision_activity','decisions','execution_ledger','experiments','market_data','paper_activity','portfolio','strategies','strategy_catalog'];
  const snapshotKeys = (value,reason) => {keys(value,value.regime_research===undefined?snapshotFields:[...snapshotFields,'regime_research'].sort(),`${reason}_SNAPSHOT_SCHEMA_INVALID`);if(value.regime_research!==undefined){require(value.provenance?.data_classification==='DISPOSABLE_LAB','REGIME_PROVENANCE_INVALID');regimeMarkets(value.regime_research,stamp(value.generated_at));}keys(value.research,['run_count'],`${reason}_RESEARCH_SCHEMA_INVALID`);keys(value.paper,['environment_state','job_runs','recovery'],`${reason}_PAPER_SCHEMA_INVALID`);keys(value.paper.job_runs,['claimed','failed','succeeded','total'],`${reason}_JOB_RUN_SCHEMA_INVALID`);keys(value.paper.recovery,['claimed_with_effects','claimed_without_effects','claims_older_than_one_hour','reconciliation_receipts'],`${reason}_RECOVERY_SCHEMA_INVALID`);keys(value.projections,projectionFields,`${reason}_PROJECTION_SCHEMA_INVALID`);};
  async function validate(raw, expectedHash, source, now=Date.now()) {
    require(await hash(raw)===expectedHash, 'EVIDENCE_HASH_MISMATCH');
    const data=JSON.parse(new TextDecoder().decode(raw));
    const fields=['manifest','receipts','schema'];
    for(const field of ['regime_evidence','holdout_evidence','ranking_evidence']) if(data[field]!==undefined)fields.push(field);
    keys(data,fields.sort(),'EVIDENCE_SCHEMA_INVALID');
    require(data.schema==='hope.synthetic-preview.v1', 'SCHEMA_MISMATCH');
    const m=JSON.parse(data.manifest), cases=[];
    keys(m,['independent_production_admission','live_enabled','operational_paper','receipts','schema_version','scope','source_commit','tested_commit'],'MANIFEST_SCHEMA_INVALID');
    require(m.schema_version===1, 'MANIFEST_VERSION_INVALID');
    require(m.source_commit===source && /^[0-9a-f]{40}$/.test(m.tested_commit), 'SOURCE_MISMATCH');
    require(m.scope==='SYNTHETIC_LAB_RECEIPT_BUNDLE' && m.operational_paper===false && m.live_enabled===false && m.independent_production_admission===false, 'UNSAFE_MANIFEST');
    const names=['INDIA','USA'].flatMap(m=>['FILLED','NO_TRADE','RISK_BLOCKED'].map(s=>`SYNTHETIC_LAB_${m}_${s}.json`)).sort();
    require(JSON.stringify(Object.keys(m.receipts).sort())===JSON.stringify(names) && JSON.stringify(Object.keys(data.receipts).sort())===JSON.stringify(names), 'RECEIPT_SET_MISMATCH');
    for (const name of names) {
      const text=data.receipts[name];
      require(typeof text==='string' && await hash(bytes(text))===m.receipts[name], 'RECEIPT_HASH_MISMATCH');
      const d=JSON.parse(text), p=d.snapshot?.provenance, l=d.snapshot?.projections?.execution_ledger;
      keys(d,receiptFields,'RECEIPT_SCHEMA_INVALID');
      snapshotKeys(d.snapshot,'ROOT');
      keys(p,['data_classification','database_identity_sha256','execution_authorized','live_enabled','synthetic_activity'],'PROVENANCE_SCHEMA_INVALID');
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
      keys(provider,['display_authorized','import_binding_sha256','qualification_receipt_sha256'],'PROVIDER_SCHEMA_INVALID');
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
      keys(execution,['orders','signals'],'EXECUTION_SCHEMA_INVALID');
      require(Array.isArray(execution?.signals) && Array.isArray(execution?.orders) && execution.signals.length===count && execution.orders.length===count, 'EXECUTION_EVIDENCE_INVALID');
      if(count) {
        const signal=execution.signals[0],order=execution.orders[0];
        require(signal?.state==='SIGNAL' && order?.side==='BUY' && order.quantity==='2' && order.filled_quantity==='2' && number(order.fill_price,'FILL_PRICE_INVALID')===100.02 && number(order.transaction_cost,'TRANSACTION_COST_INVALID')===0.20004 && stamp(signal.decision_time)<=stamp(order.filled_at), 'EXECUTION_SCENARIO_CONTRADICTION');
      }
      const projections=d.snapshot.projections,outcomes=projections.certified_outcomes;
      const expectedOutcomes={FILLED:0,NO_TRADE:0,RISK_BLOCKED:0};expectedOutcomes[d.scenario]=1;
      require(outcomes?.status==='AVAILABLE' && outcomes.total===1 && outcomes.claimed_records===0 && equal(outcomes.by_outcome,expectedOutcomes), 'SCENARIO_OUTCOME_CONTRADICTION');
      stamp(outcomes.latest_decision_at);
      const reasonNames=['CONCENTRATION_CONTEXT_REQUIRED','INTELLIGENCE_ENTRY_REVIEW_REQUIRED','MAX_CONCENTRATION_EXPOSURE_EXCEEDED','MAX_DAILY_LOSS_REACHED','MAX_DRAWDOWN_REACHED','MAX_GROSS_EXPOSURE_EXCEEDED','MAX_OPEN_POSITIONS_EXCEEDED','MAX_POSITION_NOTIONAL_EXCEEDED','MAX_STRATEGY_EXPOSURE_EXCEEDED','OTHER'];
      const expectedReasons=Object.fromEntries(reasonNames.map(reason=>[reason,0]));if(d.scenario==='RISK_BLOCKED')expectedReasons.MAX_POSITION_NOTIONAL_EXCEEDED=1;
      require(equal(outcomes.risk_blocked_reasons,expectedReasons), 'RISK_REASON_CONTRADICTION');
      const noTrade=Number(d.scenario!=='FILLED'),activity=projections.decision_activity,paperActivity=projections.paper_activity;
      require(activity?.status==='AVAILABLE' && activity.claimed_no_trade===0 && activity.no_trade_records===noTrade && (noTrade?Number.isFinite(stamp(activity.latest_decision_at)):activity.latest_decision_at===null), 'DECISION_ACTIVITY_CONTRADICTION');
      require(paperActivity?.status==='AVAILABLE' && paperActivity.succeeded_no_trade===noTrade && Number.isFinite(stamp(paperActivity.last_completed_at)), 'PAPER_ACTIVITY_CONTRADICTION');
      require(d.snapshot.paper?.environment_state==='RUNNING' && equal(d.snapshot.paper.job_runs,{claimed:0,failed:0,succeeded:1,total:1}) && equal(d.snapshot.paper.recovery,{claimed_with_effects:0,claimed_without_effects:0,claims_older_than_one_hour:0,reconciliation_receipts:1}), 'ISOLATED_PAPER_OBSERVATION_CONTRADICTION');
      const catalog=projections.strategy_catalog,row=catalog?.rows?.[0];
      require(catalog?.status==='AVAILABLE' && catalog.total===1 && catalog.truncated===false && catalog.rows.length===1 && row.candidate_state==='OPERATIONAL_CANDIDATE' && row.family_code==='TIME_SERIES_TREND' && equal(row.markets,[d.market]), 'STRATEGY_MARKET_CONTRADICTION');
      const expectedMarketFills={INDIA:0,OTHER:0,USA:0};expectedMarketFills[d.market]=count;
      require(equal(l.fills_by_market,expectedMarketFills) && equal(l.unapplied_fills_by_market,{INDIA:0,OTHER:0,USA:0}) && l.reconciliation_state===(count?'OBSERVED_COMPLETE':'NO_FILLS'), 'LEDGER_MARKET_CONTRADICTION');
      const {before_research:before, after_research:after}=d.dashboard_refresh??{};
      keys(d.dashboard_refresh,['after_research','before_research'],'REFRESH_SCHEMA_INVALID');
      snapshotKeys(before,'REFRESH');snapshotKeys(after,'REFRESH');
      keys(before?.provenance,['data_classification','database_identity_sha256','execution_authorized','live_enabled','synthetic_activity'],'PROVENANCE_SCHEMA_INVALID');
      keys(after?.provenance,['data_classification','database_identity_sha256','execution_authorized','live_enabled','synthetic_activity'],'PROVENANCE_SCHEMA_INVALID');
      require(before?.research?.run_count===0 && after?.research?.run_count===d.snapshot.research?.run_count && after.research.run_count===2, 'REFRESH_COUNT_MISMATCH');
      require([before,after].every(s=>s.deployed_commit===source && s.provenance?.database_identity_sha256===p.database_identity_sha256 && s.provenance?.data_classification==='DISPOSABLE_LAB' && s.provenance?.synthetic_activity===true && s.provenance?.execution_authorized===false && s.provenance?.live_enabled===false), 'REFRESH_IDENTITY_MISMATCH');
      require([before,after].every(s=>s.schema_version===d.snapshot.schema_version && s.source===d.snapshot.source), 'REFRESH_SCHEMA_MISMATCH');
      require(equal(after.paper,d.snapshot.paper) && equal(after.projections,d.snapshot.projections) && equal(after.regime_research,d.snapshot.regime_research), 'REFRESH_GENERATION_CONTRADICTION');
      require(before.projections?.market_data?.bar_count===0 && before.projections?.execution_ledger?.fills===0 && before.projections?.certified_outcomes?.total===0, 'REFRESH_BASELINE_CONTRADICTION');
      require(stamp(before.generated_at)<generation && generation<=stamp(after.generated_at) && stamp(after.generated_at)<=now, 'REFRESH_TIME_INVALID');
      cases.push(d);
    }
    const regimes=[];
    if(data.regime_evidence!==undefined){
      keys(data.regime_evidence,['INDIA','USA'],'REGIME_RECEIPTS_INVALID');
      let major;
      for(const market of ['INDIA','USA']){
        const bound=data.regime_evidence[market];
        keys(bound,['receipt','sha256'],'REGIME_RECEIPT_INVALID');
        require(typeof bound.receipt==='string'&&bytes(bound.receipt).byteLength<=16384&&await hash(bytes(bound.receipt))===bound.sha256,'REGIME_RECEIPT_HASH_MISMATCH');
        const receipt=JSON.parse(bound.receipt);
        keys(receipt,['generated_at','market','postgres_major','projection','schema','source_commit','tested_commit'],'REGIME_RECEIPT_FIELDS_INVALID');
        require(receipt.market===market&&receipt.schema==='hope.synthetic-regime-receipt.v1'&&receipt.source_commit===source&&receipt.tested_commit===m.tested_commit&&[16,17].includes(receipt.postgres_major)&&(major===undefined||major===receipt.postgres_major),'REGIME_RECEIPT_IDENTITY_MISMATCH');
        major=receipt.postgres_major;
        const generated=stamp(receipt.generated_at);
        require(generated<=now,'REGIME_RECEIPT_FROM_FUTURE');
        for(const [name,result] of regimeMarkets(receipt.projection,generated)){
          require((name===market)===(result.history.length>0),'REGIME_RECEIPT_MARKET_MISMATCH');
          if(name===market)regimes.push([name,result]);
        }
      }
    }
    const holdouts=data.holdout_evidence===undefined?[]:await validateHoldouts(data.holdout_evidence,source,m.tested_commit,now);
    const rankings=data.ranking_evidence===undefined?[]:await validateRankings(data.ranking_evidence,source,m.tested_commit);
    const ranking=rankingReadiness(holdouts,rankings);
    return {source, tested:m.tested_commit, cases, regimes, holdouts, ranking, latest:Math.max(...cases.map(d=>stamp(d.snapshot.generated_at))), now};
  }
  function rankingReadiness(holdouts,rankings){
    const sufficient=holdouts.filter(study=>study.sample_sufficient).length;
    if(rankings.length)return {status:'RESEARCH_ONLY',reason:'VERIFIED_COMPARABLE_CANDIDATES',authenticated:holdouts.length,sufficient,published:rankings.length,results:rankings};
    if(!holdouts.length)return {status:'UNAVAILABLE',reason:'HOLDOUT_EVIDENCE_ABSENT',authenticated:0,sufficient:0};
    if(sufficient<holdouts.length)return {status:'UNAVAILABLE',reason:'SAMPLE_INSUFFICIENT',authenticated:holdouts.length,sufficient};
    return {status:'UNAVAILABLE',reason:'COMPARABLE_CANDIDATE_SET_ABSENT',authenticated:holdouts.length,sufficient};
  }
  async function validateRankings(evidence,source,tested){
    const markets=['INDIA','USA'],regimes=['BULL_TREND','BEAR_TREND','SIDEWAYS','RECOVERY'];
    const hypotheses={BULL_TREND:['BREAKOUT','TIME_SERIES_TREND'],BEAR_TREND:['DEFENSIVE_RELATIVE_STRENGTH','LOW_VOLATILITY_DEFENSIVE'],
      SIDEWAYS:['RSI2_REVERSAL','SHORT_TERM_REVERSAL'],RECOVERY:['RELATIVE_STRENGTH_RECOVERY','CROSS_SECTIONAL_MOMENTUM']};
    const measurementFields=['commissions','completed_trades','decisions','drawdown','executed_slippage','fills','gross_pnl','gross_profit_factor','matched_trade_lots','missing_regime_decisions','net_pnl','net_profit_factor','open_quantity','peak_gross_exposure','pending_orders','return_over_cash'];
    keys(evidence,markets,'RANKING_MARKETS_INVALID');
    const results=[];
    for(const market of markets){
      keys(evidence[market],[...regimes].sort(),'RANKING_REGIMES_INVALID');
      for(const regime of regimes){
        const bound=evidence[market][regime];
        keys(bound,['receipt','sha256'],'RANKING_RECEIPT_INVALID');
        require(typeof bound.receipt==='string'&&bytes(bound.receipt).length<=32768&&
          await hash(bytes(bound.receipt))===bound.sha256,'RANKING_RECEIPT_HASH_MISMATCH');
        const receipt=JSON.parse(bound.receipt);
        keys(receipt,['policy','policy_sha256','research_only','result','result_sha256','schema','source_commit','studies','tested_commit'],'RANKING_RECEIPT_FIELDS_INVALID');
        require(receipt.schema==='hope.research.regime-ranking-receipt.v1'&&receipt.source_commit===source&&
          receipt.tested_commit===tested&&receipt.research_only===true&&typeof receipt.policy==='string'&&
          typeof receipt.result==='string'&&Array.isArray(receipt.studies),'RANKING_RECEIPT_IDENTITY_INVALID');
        require(JSON.stringify(stable(receipt))===bound.receipt&&await hash(bytes(receipt.policy))===receipt.policy_sha256&&
          await hash(bytes(receipt.result))===receipt.result_sha256,'RANKING_RECEIPT_BINDING_INVALID');
        const policy=JSON.parse(receipt.policy),result=JSON.parse(receipt.result);
        keys(policy,['currency','expected_study_sha256s','market','minimum_completed_trades','minimum_folds','regime','schema'],'RANKING_POLICY_INVALID');
        keys(result,['candidates','currency','market','policy_sha256','regime','research_only','schema'],'RANKING_RESULT_INVALID');
        const currency=market==='INDIA'?'INR':'USD';
        require(JSON.stringify(stable(policy))===receipt.policy&&JSON.stringify(stable(result))===receipt.result&&
          policy.schema==='hope.research.regime-ranking-policy.v1'&&result.schema==='hope.research.regime-ranking-result.v1'&&
          policy.market===market&&result.market===market&&policy.regime===regime&&result.regime===regime&&
          policy.currency===currency&&result.currency===currency&&result.research_only===true&&
          result.policy_sha256===receipt.policy_sha256&&Number.isSafeInteger(policy.minimum_folds)&&policy.minimum_folds>0&&
          Number.isSafeInteger(policy.minimum_completed_trades)&&policy.minimum_completed_trades>0,'RANKING_SCOPE_INVALID');
        require(Array.isArray(policy.expected_study_sha256s)&&policy.expected_study_sha256s.length>=2&&
          equal(policy.expected_study_sha256s,[...policy.expected_study_sha256s].sort())&&
          new Set(policy.expected_study_sha256s).size===policy.expected_study_sha256s.length&&
          policy.expected_study_sha256s.every(value=>digest(value,'RANKING_POLICY_INVALID'))&&Array.isArray(result.candidates)&&
          receipt.studies.length===result.candidates.length&&result.candidates.length===policy.expected_study_sha256s.length&&
          result.candidates.length>0,'RANKING_INVENTORY_INVALID');
        const publishedStudies=new Map();
        let commonWindows;
        for(const text of receipt.studies){
          require(typeof text==='string'&&JSON.stringify(stable(JSON.parse(text)))===text,'RANKING_STUDY_INVALID');
          const study=JSON.parse(text);
          keys(study,['folds','hypothesis','market','minimum_completed_trades','regime','sample_sufficient','schema','strategy_family','study_sha256'],'RANKING_STUDY_INVALID');
          const expected=hypotheses[regime];
          require(study.schema==='hope.research.synthetic-hypothesis-evidence.v1'&&study.market===market&&study.regime===regime&&
            study.hypothesis===expected[0]&&study.strategy_family===expected[1]&&study.sample_sufficient===true&&
            Number.isSafeInteger(study.minimum_completed_trades)&&study.minimum_completed_trades>0&&Array.isArray(study.folds)&&
            study.folds.length>=policy.minimum_folds&&digest(study.study_sha256,'RANKING_STUDY_DIGEST_INVALID')&&
            !publishedStudies.has(study.study_sha256),'RANKING_STUDY_INVALID');
          let priorEnd=-Infinity,completed=0n,total={coefficient:0n,scale:0},worst,maximumDrawdown;
          const windows=[];
          for(const fold of study.folds){
            keys(fold,['bars_sha256','decisions','end','fills','measurements','start','trace'],'RANKING_FOLD_INVALID');
            const start=stamp(fold.start),end=stamp(fold.end);
            require(start>=priorEnd&&end>start&&digest(fold.bars_sha256,'RANKING_FOLD_DIGEST_INVALID')&&
              Array.isArray(fold.trace)&&Array.isArray(fold.fills)&&Array.isArray(fold.decisions)&&
              fold.measurements&&typeof fold.measurements==='object'&&!Array.isArray(fold.measurements),'RANKING_FOLD_INVALID');
            priorEnd=end;
            windows.push([start,end]);
            keys(fold.measurements,measurementFields,'RANKING_FOLD_INVALID');
            const trades=decimal(fold.measurements.completed_trades,'RANKING_METRIC_INVALID'),pending=decimal(fold.measurements.pending_orders,'RANKING_METRIC_INVALID'),
              open=decimal(fold.measurements.open_quantity,'RANKING_METRIC_INVALID'),missing=decimal(fold.measurements.missing_regime_decisions,'RANKING_METRIC_INVALID'),
              matched=decimal(fold.measurements.matched_trade_lots,'RANKING_METRIC_INVALID'),returns=decimal(fold.measurements.return_over_cash,'RANKING_METRIC_INVALID'),
              drawdown=decimal(fold.measurements.drawdown,'RANKING_METRIC_INVALID');
            require(trades.scale===0&&trades.coefficient>=0n&&decimalCompare(pending,{coefficient:0n,scale:0})===0&&
              decimalCompare(open,{coefficient:0n,scale:0})===0&&decimalCompare(missing,{coefficient:0n,scale:0})===0&&
              decimalCompare(matched,trades)===0&&decimalCompare(drawdown,{coefficient:0n,scale:0})>=0&&
              decimalCompare(drawdown,{coefficient:1n,scale:0})<=0,'RANKING_STUDY_UNSETTLED');
            completed+=trades.coefficient;total=decimalAdd(total,returns);
            if(worst===undefined||decimalCompare(returns,worst)<0)worst=returns;
            if(maximumDrawdown===undefined||decimalCompare(drawdown,maximumDrawdown)>0)maximumDrawdown=drawdown;
          }
          require(commonWindows===undefined||equal(commonWindows,windows),'RANKING_WINDOW_INVALID');
          commonWindows??=windows;
          require(completed<=BigInt(Number.MAX_SAFE_INTEGER)&&completed>=BigInt(study.minimum_completed_trades)&&
            completed>=BigInt(policy.minimum_completed_trades),'RANKING_SAMPLE_INVALID');
          publishedStudies.set(study.study_sha256,{evidence:await hash(bytes(text)),completed:Number(completed),worst,total,maximumDrawdown});
        }
        const order=[];
        const evidenceDigests=new Set();
        result.candidates.forEach((row,index)=>{
          keys(row,['completed_trades','evidence_sha256','hypothesis','maximum_drawdown','rank','strategy_family','study_sha256','total_return','worst_fold_return'],'RANKING_CANDIDATE_INVALID');
          const expected=hypotheses[regime],worst=decimal(row.worst_fold_return,'RANKING_METRIC_INVALID'),total=decimal(row.total_return,'RANKING_METRIC_INVALID'),drawdown=decimal(row.maximum_drawdown,'RANKING_METRIC_INVALID'),study=publishedStudies.get(row.study_sha256);
          require(row.rank===index+1&&row.hypothesis===expected[0]&&row.strategy_family===expected[1]&&
            digest(row.study_sha256,'RANKING_CANDIDATE_DIGEST_INVALID')&&digest(row.evidence_sha256,'RANKING_CANDIDATE_DIGEST_INVALID')&&
            study?.evidence===row.evidence_sha256&&!evidenceDigests.has(row.evidence_sha256)&&Number.isSafeInteger(row.completed_trades)&&
            row.completed_trades>=policy.minimum_completed_trades&&study.completed===row.completed_trades&&decimalCompare(study.worst,worst)===0&&
            decimalCompare(study.total,total)===0&&decimalCompare(study.maximumDrawdown,drawdown)===0,'RANKING_STUDY_BINDING_INVALID');
          evidenceDigests.add(row.evidence_sha256);order.push({worst,total,drawdown,completed:row.completed_trades,identity:row.study_sha256});
        });
        const compare=(a,b)=>-decimalCompare(a.worst,b.worst)||-decimalCompare(a.total,b.total)||decimalCompare(a.drawdown,b.drawdown)||
          (b.completed-a.completed)||a.identity.localeCompare(b.identity);
        require(equal([...publishedStudies.keys()],policy.expected_study_sha256s)&&order.every((row,index)=>compare(row,[...order].sort(compare)[index])===0),'RANKING_ORDER_INVALID');
        results.push(result);
      }
    }
    return results;
  }
  async function validateHoldouts(evidence,source,tested,now){
    keys(evidence,['INDIA','USA'],'HOLDOUT_MARKETS_INVALID');
    const hypotheses={BREAKOUT:['BULL_TREND','TIME_SERIES_TREND'],DEFENSIVE_RELATIVE_STRENGTH:['BEAR_TREND','LOW_VOLATILITY_DEFENSIVE'],
      RSI2_REVERSAL:['SIDEWAYS','SHORT_TERM_REVERSAL'],RELATIVE_STRENGTH_RECOVERY:['RECOVERY','CROSS_SECTIONAL_MOMENTUM']};
    const inventory=Object.keys(hypotheses);
    const legacy=evidence.INDIA?.evidence!==undefined;
    const pairs=['INDIA','USA'].flatMap(market=>{
      if(legacy)return [[market,'BREAKOUT',evidence[market]]];
      keys(evidence[market],[...inventory].sort(),'HOLDOUT_HYPOTHESES_INVALID');
      return inventory.map(hypothesis=>[market,hypothesis,evidence[market][hypothesis]]);
    });
    return Promise.all(pairs.map(async ([market,hypothesis,record])=>{
      keys(record,['evidence','sha256','source_commit','tested_commit'],'HOLDOUT_RECEIPT_INVALID');
      require(record.source_commit===source&&record.tested_commit===tested&&typeof record.evidence==='string'&&
        bytes(record.evidence).length<=65536&&await hash(bytes(record.evidence))===record.sha256,'HOLDOUT_RECEIPT_IDENTITY_MISMATCH');
      const study=JSON.parse(record.evidence);
      keys(study,['folds','hypothesis','market','minimum_completed_trades','regime','sample_sufficient','schema','strategy_family','study_sha256'],'HOLDOUT_STUDY_INVALID');
      require(study.schema==='hope.research.synthetic-hypothesis-evidence.v1'&&study.market===market&&study.hypothesis===hypothesis&&
        equal(hypotheses[study.hypothesis],[study.regime,study.strategy_family])&&Array.isArray(study.folds)&&
        study.folds.length>0&&study.folds.length<=24&&Number.isSafeInteger(study.minimum_completed_trades)&&
        study.minimum_completed_trades>0&&typeof study.sample_sufficient==='boolean','HOLDOUT_STUDY_INVALID');
      digest(study.study_sha256,'HOLDOUT_DIGEST_INVALID');
      let end=-Infinity,completed=0;
      for(const row of study.folds){
        const start=stamp(row.start), finish=stamp(row.end), metrics=row.measurements;
        require(start>=end&&finish>start&&finish<=now&&metrics&&Array.isArray(row.fills),'HOLDOUT_WINDOW_INVALID');
        if(!legacy)digest(row.bars_sha256,'HOLDOUT_BAR_DIGEST_INVALID');
        end=finish;
        const trades=number(metrics.completed_trades,'HOLDOUT_TRADE_COUNT_INVALID');
        require(Number.isSafeInteger(trades)&&trades>=0&&trades<=row.fills.length,'HOLDOUT_TRADE_COUNT_INVALID');
        completed+=trades;
        for(const key of ['gross_pnl','net_pnl','commissions','drawdown','executed_slippage','gross_profit_factor','net_profit_factor']){
          if(key.endsWith('_profit_factor')&&metrics[key]===null)continue;
          const value=number(metrics[key],'HOLDOUT_METRIC_INVALID');
          require(key.endsWith('_pnl')||value>=0,'HOLDOUT_METRIC_INVALID');
        }
        if(metrics.return_over_cash!==undefined)number(metrics.return_over_cash,'HOLDOUT_METRIC_INVALID');
        if(metrics.peak_gross_exposure!==undefined)
          require(number(metrics.peak_gross_exposure,'HOLDOUT_METRIC_INVALID')>=0,'HOLDOUT_METRIC_INVALID');
        if(metrics.open_quantity!==undefined)number(metrics.open_quantity,'HOLDOUT_OPEN_QUANTITY_INVALID');
        if(metrics.pending_orders!==undefined){
          const pending=number(metrics.pending_orders,'HOLDOUT_PENDING_ORDERS_INVALID');
          require(Number.isSafeInteger(pending)&&pending>=0,'HOLDOUT_PENDING_ORDERS_INVALID');
        }
        if(metrics.missing_regime_decisions!==undefined){
          const count=number(metrics.missing_regime_decisions,'HOLDOUT_MISSING_REGIME_INVALID');
          require(Number.isSafeInteger(count)&&count>=0&&Array.isArray(row.trace),'HOLDOUT_MISSING_REGIME_INVALID');
          const observations=row.trace.filter(entry=>entry?.reason==='REGIME_DECISION_UNAVAILABLE');
          const times=observations.map(entry=>entry.at);
          require(count===times.length&&new Set(times).size===count&&
            observations.every(entry=>{
              const decisionAt=stamp(entry.at);
              return entry.input_sha256===null&&decisionAt>=start&&decisionAt<finish;
            }),
            'HOLDOUT_MISSING_REGIME_INVALID');
        }
        const [gross,net,commission]=[metrics.gross_pnl,metrics.net_pnl,metrics.commissions].map(Number);
        const tolerance=8*Number.EPSILON*Math.max(1,Math.abs(gross),Math.abs(net),commission);
        require(Math.abs(gross-commission-net)<=tolerance,'HOLDOUT_PNL_MISMATCH');
      }
      require(study.sample_sufficient===(completed>=study.minimum_completed_trades),'HOLDOUT_SAMPLE_MISMATCH');
      return study;
    }));
  }
  function regimeMarkets(evidence,generated) {
    keys(evidence,['markets','schema'],'REGIME_PROJECTION_INVALID');
    require(evidence.schema==='hope.dashboard.synthetic-regimes.v1','REGIME_PROVENANCE_INVALID');
    keys(evidence.markets,['INDIA','USA'],'REGIME_MARKETS_INVALID');
    const markets=['INDIA','USA'].map(market=>{
      const result=evidence.markets[market];
      const fields=['freshness','history'];
      for(const field of ['eligibility_at_decision','portfolio_at_decision']) if(result[field]!==undefined)fields.push(field);
      keys(result,fields.sort(),'REGIME_MARKET_INVALID');
      require(['CURRENT','STALE','UNAVAILABLE'].includes(result.freshness)&&Array.isArray(result.history)&&result.history.length<=12,'REGIME_HISTORY_INVALID');
      let previous=-Infinity;
      for(const row of result.history){
        keys(row,['config_sha256','decision_at','disposition','fresh_until','input_sha256','label','reason','session_end'],'REGIME_FIELDS_INVALID');
        const decision=stamp(row.decision_at), classified=row.label!=='UNKNOWN';
        require(decision>previous&&decision<=generated&&['BULL_TREND','BEAR_TREND','SIDEWAYS','RECOVERY','UNKNOWN'].includes(row.label)&&row.disposition===(classified?'RESEARCH_ONLY':'NO_TRADE')&&/^[A-Z_]{1,48}$/.test(row.reason)&&/^[a-f0-9]{64}$/.test(row.config_sha256),'REGIME_DECISION_INVALID');
        if(row.input_sha256!==null) require(/^[a-f0-9]{64}$/.test(row.input_sha256)&&stamp(row.session_end)<=decision&&stamp(row.fresh_until)>=decision&&stamp(row.fresh_until)>stamp(row.session_end),'REGIME_EVIDENCE_INVALID');
        else require(!classified&&row.session_end===null&&row.fresh_until===null,'REGIME_EVIDENCE_REQUIRED');
        previous=decision;
      }
      if(result.eligibility_at_decision!==undefined){
        const families=result.eligibility_at_decision;
        require(result.history.length>0&&Array.isArray(families)&&families.length===10,'REGIME_ELIGIBILITY_INVALID');
        for(const row of families){
          keys(row,['family','reason'],'REGIME_ELIGIBILITY_ROW_INVALID');
          require(/^[A-Z_]{1,48}$/.test(row.family)&&['ELIGIBLE_FOR_RESEARCH','FAMILY_MARKET_INELIGIBLE','FAMILY_REGIME_INELIGIBLE','REGIME_UNKNOWN'].includes(row.reason),'REGIME_ELIGIBILITY_ROW_INVALID');
        }
        require(new Set(families.map(row=>row.family)).size===families.length,'REGIME_ELIGIBILITY_DUPLICATE');
        if(result.history.at(-1).label==='UNKNOWN')require(families.every(row=>row.reason==='REGIME_UNKNOWN'),'REGIME_ELIGIBILITY_CONTRADICTION');
      }
      if(result.portfolio_at_decision!==undefined)verifyRegimePortfolio(result.portfolio_at_decision,market,result.history.at(-1));
      return [market,result];
    });
    return markets;
  }
  function regimeText(snapshot,now){
    if(snapshot.regime_research===undefined)return 'Regime evidence unavailable';
    return renderRegimes(regimeMarkets(snapshot.regime_research,stamp(snapshot.generated_at)),now);
  }
  function verifyRegimePortfolio(portfolio,market,decision){
    const mandatory=['cash','commissions','drawdown','equity','gross_pnl','long_gross_exposure','net_exposure','realized_pnl','short_gross_exposure','total_pnl','unrealized_pnl'];
    const optional=['cash_to_equity','gross_to_equity','max_exit_bars_at_observed_volume'];
    keys(portfolio,[...mandatory,...optional,'as_of','currency','regime_input_sha256','scope_sha256','sectors'].sort(),'REGIME_PORTFOLIO_FIELDS_INVALID');
    require(decision&&portfolio.currency===({INDIA:'INR',USA:'USD'})[market]&&stamp(portfolio.as_of)===stamp(decision.decision_at)&&portfolio.regime_input_sha256===decision.input_sha256,'REGIME_PORTFOLIO_IDENTITY_INVALID');
    digest(portfolio.scope_sha256,'REGIME_PORTFOLIO_SCOPE_INVALID');
    for(const field of mandatory)number(portfolio[field],'REGIME_PORTFOLIO_NUMBER_INVALID');
    for(const field of optional)if(portfolio[field]!==null)number(portfolio[field],'REGIME_PORTFOLIO_NUMBER_INVALID');
    require(Array.isArray(portfolio.sectors)&&portfolio.sectors.length<=24,'REGIME_PORTFOLIO_SECTORS_INVALID');
    let previous='';
    for(const row of portfolio.sectors){
      keys(row,['long_exposure','sector','short_exposure'],'REGIME_PORTFOLIO_SECTOR_INVALID');
      require(/^[A-Z][A-Z_]{0,31}$/.test(row.sector)&&row.sector>previous&&number(row.long_exposure,'REGIME_PORTFOLIO_NUMBER_INVALID')>=0&&number(row.short_exposure,'REGIME_PORTFOLIO_NUMBER_INVALID')>=0,'REGIME_PORTFOLIO_SECTOR_INVALID');
      previous=row.sector;
    }
  }
  function regimePortfolioText(p){
    if(!p)return '';
    return '\nPortfolio at decision ('+p.currency+'): long '+p.long_gross_exposure+' · short '+p.short_gross_exposure+' · net '+p.net_exposure+' · equity '+p.equity+' · ledger cash '+p.cash+'\nGross P&L '+p.gross_pnl+' · net P&L '+p.total_pnl+' · commissions '+p.commissions+' · drawdown '+p.drawdown+' · gross/equity '+(p.gross_to_equity??'UNAVAILABLE')+' · estimated exit bars '+(p.max_exit_bars_at_observed_volume??'UNAVAILABLE')+'\nSector exposure (long/short): '+(p.sectors.map(row=>row.sector+' '+row.long_exposure+'/'+row.short_exposure).join(', ')||'none');
  }
  function renderRegimes(markets,now){
    return markets.map(([market,result])=>{
      const history=result.history.filter(row=>stamp(row.decision_at)<=now), latest=history.at(-1);
      if(!latest)return market+' · UNAVAILABLE';
      const freshness=latest.fresh_until!==null?(now>stamp(latest.fresh_until)?'STALE':'CURRENT'):(latest.reason==='STALE_SESSION'?'STALE':'UNAVAILABLE');
      const transitions=history.filter((entry,index)=>index===0||entry.label!==history[index-1].label);
      const families=latest===result.history.at(-1)?result.eligibility_at_decision:undefined;
      const eligibility=families?'\nEligible for research at decision: '+(families.filter(row=>row.reason==='ELIGIBLE_FOR_RESEARCH').map(row=>row.family).join(', ')||'none')+'\nBlocked at decision: '+(families.filter(row=>row.reason!=='ELIGIBLE_FOR_RESEARCH').map(row=>row.family+' ('+row.reason+')').join(', ')||'none'):'';
      const session=latest.session_end?' · completed session '+latest.session_end:'';
      const portfolio=latest===result.history.at(-1)?regimePortfolioText(result.portfolio_at_decision):'';
      return market+' · '+freshness+' · '+latest.label+' · '+latest.disposition+' · '+latest.reason+session+'\n'+transitions.map(entry=>entry.decision_at+' '+entry.label).join(' → ')+eligibility+portfolio;
    }).join('\n');
  }
  function render(model, element, now=Date.now()) {
    element('identity').textContent=`Source ${model.source}\nTested ${model.tested}\nUnsigned CI audit receipts · not independent admission`;
    element('freshness').textContent=`STATIC TEST EVIDENCE · ${now-model.latest>300000?'HISTORICAL / STALE':'RECENT TEST RUN'}\nLatest snapshot generation ${new Date(model.latest).toISOString()}\nPage checked ${new Date(now).toISOString()} · page refresh does not refresh database evidence`;
    element('regime-research').textContent=model.regimes.length?renderRegimes(model.regimes,now):'UNAVAILABLE';
    const holdouts=element('holdout-research');
    if(holdouts) holdouts.textContent=(model.holdouts||[]).map(study=>{
      const currency=study.market==='INDIA'?'INR':'USD';
      return study.market+' · '+study.hypothesis+' · '+study.regime+' · '+(study.sample_sufficient?'MINIMUM SAMPLE MET':'INSUFFICIENT SAMPLE')+
        '\n'+study.folds.map(({start,end,measurements:m})=>start+' → '+end+' · '+m.completed_trades+' completed trades · gross '+m.gross_pnl+
          ' '+currency+' · net '+m.net_pnl+' '+currency+' · commissions '+m.commissions+' · slippage '+m.executed_slippage+
          ' · drawdown '+m.drawdown+' · gross profit factor '+(m.gross_profit_factor??'UNAVAILABLE')+
          ' · net profit factor '+(m.net_profit_factor??'UNAVAILABLE')+
          ' · return on starting cash '+(m.return_over_cash??'UNAVAILABLE')+
          ' · peak gross exposure '+(m.peak_gross_exposure===undefined?'UNAVAILABLE':m.peak_gross_exposure+' '+currency)+
          ' · missing regime decisions '+(m.missing_regime_decisions??'UNAVAILABLE')+
          ' · open quantity '+(m.open_quantity??'UNAVAILABLE')+' · pending orders '+(m.pending_orders??'UNAVAILABLE')+
          (m.open_quantity!==undefined&&Number(m.open_quantity)!==0?' · net P&L includes open-position marks':'')).join('\n');
    }).join('\n\n')||'UNAVAILABLE';
    const ranking=element('ranking-readiness');
    if(ranking) {
      const published=(model.ranking.results||[]).map(result=>result.market+' · '+result.regime+' · '+result.currency+' · RESEARCH_ONLY\n'+
        result.candidates.map(row=>'#'+row.rank+' '+row.hypothesis+' / '+row.strategy_family+' · worst fold '+row.worst_fold_return+
          ' · total '+row.total_return+' · max drawdown '+row.maximum_drawdown+' · completed trades '+row.completed_trades).join('\n')).join('\n\n');
      ranking.textContent=model.ranking.status+' · '+model.ranking.reason+
        '\nDigest-verified holdout studies '+model.ranking.authenticated+' · sample sufficient '+model.ranking.sufficient+
        '\nDigest-verified ranking publications '+(model.ranking.published||0)+
        (published?'\n\n'+published+'\n\nNo execution authority, PAPER authority or LIVE authority is published.':
          '\nNo rank, winner, score, execution authority, PAPER authority or LIVE authority is published.');
    }
    for(const market of ['INDIA','USA']) {
      const rows=model.cases.filter(d=>d.market===market);
      element(market).textContent=rows.map(d=>{
        const l=d.snapshot.projections.execution_ledger;
        const indicators=d.technical_indicators ? JSON.stringify(d.technical_indicators,null,2) : 'UNAVAILABLE in this historical receipt; all five indicator assertions passed in the referenced CI';
        const marketData=d.snapshot.projections.market_data;
        const refresh=d.dashboard_refresh;
        const grant=d.synthetic_provider?.display_authorized===true && marketData?.status==='AVAILABLE' ? 'GRANTED FOR SYNTHETIC FIXTURE' : 'UNAVAILABLE';
        const execution=d.simulated_execution;
        return `${d.scenario} · ${d.currency}\nSnapshot generated ${d.snapshot.generated_at}\nLatest fixture market observation ${marketData?.latest_event_at??'UNAVAILABLE'}\nFixture freshness policy ${marketData?.freshness_policy??'UNAVAILABLE'}\nProvider display authorization ${grant}\n${d.persisted_bars} persisted bars → ${d.pit_bars} PIT bars → sealed manifest ${d.manifest_sha256}\nINDICATORS\n${indicators}\nSYNTHETIC REGIMES\n${regimeText(d.snapshot,now)}\nRESEARCH / WALK-FORWARD\nCommitted research runs ${d.snapshot.research?.run_count??'UNAVAILABLE'}\n${refresh?`Isolated refresh observed ${refresh.before_research.research.run_count} → ${refresh.after_research.research.run_count} committed runs\n`:''}${JSON.stringify(d.research_summary??{status:'UNAVAILABLE'},null,2)}\n${JSON.stringify(d.walk_forward,null,2)}\nSIMULATED EXECUTION / LEDGER\nFills ${l.fills}; applications ${l.fill_applications}; accounting ${l.accounting_receipts}; reconciliation ${d.reconciliation_receipts}\nSignals ${execution?JSON.stringify(execution.signals,null,2):'UNAVAILABLE'}\nOrders ${execution?JSON.stringify(execution.orders,null,2):'UNAVAILABLE'}\nPORTFOLIO\n${JSON.stringify(d.portfolio,null,2)}\nPositions: ${JSON.stringify(d.portfolio.positions??'UNAVAILABLE in this receipt')}\nCOSTS\n${d.cost_assumptions}\nVolume participation cap ${d.max_volume_participation}\nQualification: ${d.strategy_qualification}\n`;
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
