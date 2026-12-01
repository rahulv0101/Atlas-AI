"""Freeze and compare one M5 timing hypothesis; no broker calls or activation."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
import shutil,sys,tempfile
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
import MetaTrader5 as mt5
import pandas as pd
from atlas_ai.analysis.timing_setup import RULES,track
from atlas_ai.analysis.entry_confirmation import resolve_retest_timing_context
from atlas_ai.config.settings import load_settings
from atlas_ai.learning.observation_checkpoint import account_scope
from atlas_ai.atomic_files import atomic_json
from atlas_ai.decision_record import digest as value_digest
from atlas_ai.memory.knowledge_store import KnowledgeStore
from atlas_ai.strategies.inventory import base_inventory
from atlas_ai.testing.historical_broker import BrokerSpec,ExitVariant
from atlas_ai.testing import policy_replay
from tools.learn_candidate_ranker import signed,save_signed,digest,settings_for,deny
from tools.cost_aware_strategy_audit import prepare_frame
from tools.m5_stop_research import review as qualification


@contextmanager
def hypothesis(enabled,audit):
    original=policy_replay.historical_decision
    def evaluate(trader,chosen,signals,window,regime,bias,snapshot,now,**kwargs):
        gate=trader._timing_discipline_snapshot
        strategies=base_inventory('M5',top_down=True)
        def translated(signal,context,status=None):
            resolved,_=resolve_retest_timing_context(signal,window,context,strategies)
            if enabled and signal.strategy=='momentum_continuation':
                evidence=track(window,signal.side,now)
                current=next(s for s in strategies if s.name==signal.strategy).generate_signal(window)
                if evidence['confirmed'] and current.side==signal.side and current.confidence>0:
                    resolved={**resolved,'entry_location_state':'fresh_retest','entry_momentum_state':'turning'}
                audit[evidence['state']]=audit.get(evidence['state'],0)+1
            return gate(signal,resolved,status)
        trader._timing_discipline_snapshot=translated
        try:return original(trader,chosen,signals,window,regime,bias,snapshot,now,**kwargs)
        finally:del trader._timing_discipline_snapshot
    with patch.object(policy_replay,'historical_decision',evaluate):yield


def register_forward(settings):
    folder=Path(settings.storage_dir)/'timing_confirmation';path=folder/'plan.json'
    if path.exists():raise FileExistsError('existing_timing_plan_no_reset')
    acceptance=Path(settings.storage_dir)/'acceptance_plan.json'
    if digest(acceptance)!=acceptance.with_suffix('.sha256').read_text().strip():raise ValueError('acceptance_plan_changed')
    deadline=json.loads(acceptance.read_text())['deadline']
    now=datetime.now(timezone.utc)
    if not 0<(datetime.fromisoformat(deadline)-now).total_seconds()<=14*86400:raise ValueError('bounded_forward_window_required')
    sources=[ROOT/'atlas_ai/analysis/timing_setup.py',ROOT/'atlas_ai/analysis/timing_candidate_review.py',
             ROOT/'atlas_ai/analysis/entry_confirmation.py',ROOT/'atlas_ai/strategies/minute_pack.py']
    plan={'schema':'atlas_timing_forward_plan_v1','started_at':now.isoformat(),'deadline':deadline,
        'account_scope':account_scope(settings),'rules_sha256':value_digest(RULES),
        'source_hashes':{str(p):digest(p) for p in sources},'rules':RULES,'broker_eligible':False,'orders_sent':0,
        'purpose':'Candidate-bearing closed M5 candles only; first observation per candle and backend instance. Not total opportunity frequency. Alternatives are timing/H1 observations, not trades. No auto activation.'}
    plan['content_sha256']=value_digest(plan);folder.mkdir(exist_ok=True);atomic_json(path,plan)
    return plan


def run():
    source=ROOT/'storage/h1_m5_retest_20261124T142609Z'
    receipt=signed(source,'prediction_receipt');old=signed(source,'protocol')
    settings=load_settings();public=asdict(settings)
    for key in ('hfm_login','hfm_password','hfm_server','gemini_api_key','openai_api_key','storage_dir','hfm_terminal_path'):public.pop(key,None)
    output=ROOT/'storage'/('timing_confirmation_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'));output.mkdir()
    directories={'discovery':ROOT/'storage/smc_entry_rerun_20261116/smc_event_retest_v5',
                 'separate_validation':ROOT/'storage/m5_stop_research_20261114'}
    inputs={};frames={};caches={}
    for name,directory in directories.items():
        candidate=source/(name+'_candidates.json');frame=directory/'M5.csv'
        if digest(candidate)!=receipt['candidates'][name] or digest(frame)!=receipt['native_inputs'][name]['M5']:
            raise ValueError('frozen_input_changed')
        inputs[name]={'candles_sha256':digest(frame),'candidates_sha256':digest(candidate)}
        frames[name]=prepare_frame(pd.read_csv(frame));caches[name]=signed(source,name+'_candidates')['rows']
    hashes={}
    for folder in ('atlas_ai','tools'):
        for path in (ROOT/folder).rglob('*.py'):
            rel=path.relative_to(ROOT);target=output/'frozen_source'/rel;target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(path,target);hashes[rel.as_posix()]=digest(target)
    protocol={'schema':'atlas_strategy_timing_research_v1','rules':RULES,'settings':public,'spec':old['spec'],
        'limits':old['limits'],'periods':old['periods'],'input_hashes':inputs,'source_hashes':hashes,
        'frozen_at':datetime.now(timezone.utc).isoformat(),'broker_eligible':False,'orders_sent':0,
        'criteria':'30 trades and two dates per period; PF >= 1.1; positive mean net R; drawdown <= 6R; improve mean net R in both periods. Fresh forward evidence also required.',
        'costs':'Lagged recorded spread; three points slippage each side; prior frozen broker units and fees. These are assumptions, not a representative account cost calibration.',
        'limitations':['Disjoint historical periods have been inspected before; they are not blind holdout data.',
            'Partial shared policy replay: external macro/news, live learned state, operator approvals and real broker execution are not reconstructed.',
            'Existing signal streams are held fixed. Gold retest evidence translation is applied identically in both lanes.',
            'Only momentum_continuation gains the proposed first-retest rule; ranking and all remaining replay gates are unchanged.',
            'No automatic promotion. Fresh demo observation and full gate review are required even if historical criteria pass.']}
    save_signed(output,'protocol',protocol)
    results={};audits={}
    with patch.object(mt5,'initialize',deny),patch.object(mt5,'login',deny),patch.object(mt5,'order_send',deny):
        for name,frame in frames.items():
            results[name]={};audits[name]={};start,end=protocol['periods'][name]
            execution=frame.copy();execution['spread']=frame.spread.shift(1)
            for lane in ('baseline','momentum_retest_candidate'):
                atomic_json(output/'progress.json',{'state':'running','period':name,'lane':lane})
                audit={}
                with tempfile.TemporaryDirectory() as temp,hypothesis(lane!='baseline',audit):
                    cfg=settings_for(protocol,temp)
                    result=policy_replay.replay(execution,deepcopy(caches[name]),cfg,BrokerSpec(**protocol['spec']),
                        ExitVariant('configured',cfg.backtest_break_even_lock_r,3.),KnowledgeStore(temp),protocol['limits'],
                        start=pd.Timestamp(start).to_pydatetime(),end=pd.Timestamp(end).to_pydatetime())
                result['review']=qualification(result);results[name][lane]=result;audits[name][lane]=audit
                save_signed(output,'checkpoint',{'results':results,'audits':audits})
    passed=all(v['momentum_retest_candidate']['review']['passed'] and v['baseline']['mean_net_r'] is not None
               and v['momentum_retest_candidate']['mean_net_r']>v['baseline']['mean_net_r'] for v in results.values())
    report={'state':'completed_research_only','results':results,'audits':audits,'historical_review_passed':passed,
        'live_activated':False,'broker_eligible':False,'orders_sent':0,'protocol_sha256':digest(output/'protocol.json'),
        'limitations':protocol['limitations']}
    save_signed(output,'report',report)
    portable={**report,'results':{period:{lane:{k:v for k,v in stats.items() if k!='trade_list'} for lane,stats in lanes.items()} for period,lanes in results.items()}}
    (ROOT/'docs/TIMING_CONFIRMATION_REVIEW_20261201.json').write_text(json.dumps(portable,indent=2))
    atomic_json(output/'progress.json',{'state':'completed_research_only','historical_review_passed':passed,'live_activated':False})
    print(json.dumps({'output':str(output),'passed':passed,'results':portable['results']}),flush=True)


if __name__=='__main__':run()
