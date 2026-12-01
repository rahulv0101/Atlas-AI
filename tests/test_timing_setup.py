from copy import deepcopy
from types import SimpleNamespace as NS
import pandas as pd
import pytest
from atlas_ai.analysis.timing_setup import track,next_live_condition
from atlas_ai.analysis.timing_candidate_review import review
from atlas_ai.config.settings import Settings
from atlas_ai.models import TradeSignal
from atlas_ai.strategies.minute_pack import MomentumContinuationStrategy,GoldBreakoutRetestStrategy
from atlas_ai.testing.policy_replay import policy_trader
from atlas_ai.memory.knowledge_store import KnowledgeStore
from test_h1_m5_retest_timing import sample as original_sample


def sample(side='buy'):
    frame,context,now=original_sample(side)
    # This proposal also rejects overextension: keep the confirmation inside
    # one pre-break ATR, unlike the older research fixture.
    frame.loc[:57,'high']=100.4
    frame.loc[:57,'low']=99.6
    return frame,context,now


@pytest.mark.parametrize('side',['buy','sell'])
def test_setup_progress_is_prefix_only_and_does_not_reuse_confirmation(side):
    f,context,now=sample(side)
    first=track(f.iloc[:-1],side,now-pd.Timedelta(minutes=5))
    ready=track(f,side,now)
    assert first['state']=='waiting_retest' and ready['confirmed']
    assert first['setup_id']==ready['setup_id']
    future=f.iloc[-1].copy();future['time']=now;future['high']=900.;future['low']=1.
    extended=pd.concat([f,pd.DataFrame([future])],ignore_index=True)
    assert track(extended,side,now)==ready
    later=track(extended,side,now+pd.Timedelta(minutes=5))
    assert not later['confirmed']


def test_breach_expiry_missing_or_malformed_data_fail_closed():
    f,_,now=sample();f.loc[59,'low']=90.
    assert track(f,'buy',now)['state']=='invalidated'
    f,_,now=sample();extra=[]
    for i in range(4):
        extra.append({'time':now+pd.Timedelta(minutes=5*i),'open':100.8,'high':101.,'low':100.7,'close':100.9})
    assert not track(pd.concat([f,pd.DataFrame(extra)],ignore_index=True),'buy',now+pd.Timedelta(minutes=20))['confirmed']
    assert track(f,'buy',now+pd.Timedelta(minutes=6))['state']=='unavailable'
    assert track(f.drop(columns='high'),'buy',now)['state']=='unavailable'
    bad=f.copy();bad.loc[59,'time']=bad.time.iloc[58]
    assert track(bad,'buy',now)['state']=='unavailable'


def test_weak_retest_can_only_wait_one_extra_candle_and_must_still_hold():
    f,_,now=sample();f.loc[59,['open','high','low','close']]=[100.6,101.,100.25,100.61]
    assert track(f,'buy',now)['state']=='waiting_momentum'
    nextbar={'time':now,'open':100.61,'high':101.05,'low':100.5,'close':101.}
    f=pd.concat([f,pd.DataFrame([nextbar])],ignore_index=True)
    assert track(f,'buy',now+pd.Timedelta(minutes=5))['confirmed']
    f.loc[60,'low']=99.
    assert track(f,'buy',now+pd.Timedelta(minutes=5))['state']=='invalidated'


def test_candidate_audit_preserves_signals_selected_and_live_gate(tmp_path,monkeypatch):
    f,ctx,now=sample();f['tick_volume']=100;f['real_volume']=100;f['spread']=20
    trader=policy_trader(Settings(0,'','',timeframe='M5',top_down_confluence_enabled=True),KnowledgeStore(str(tmp_path)))
    trader.strategies=[MomentumContinuationStrategy(),GoldBreakoutRetestStrategy()]
    monkeypatch.setattr(trader.strategies[0],'generate_signal',lambda frame:TradeSignal('momentum_continuation','buy',.9,100,150))
    signals=[TradeSignal('momentum_continuation','buy',.9,100,150),TradeSignal('ema_crossover','sell',.8,100,150)]
    status={'chosen':{'strategy':'momentum_continuation','side':'buy'},'regime':{'name':'trend','trend_strength':.3},'higher_timeframe':ctx,'timeframe':'M5'}
    originals=deepcopy((signals,status))
    result=review(trader,signals,f,status,now.isoformat())
    assert (signals,status)==originals
    row=result['candidates'][0]
    assert row['proposal_changed_timing'] and row['proposal_timing_passed'] and not row['live_timing_passed']
    assert not result['selection_changed'] and not result['broker_eligible']
    assert result['candidates'][1]['H1_passed'] is False


def test_live_explanation_does_not_promise_entry_or_name_M1():
    text=next_live_condition({'missing':['fresh_entry_or_retest','strong_or_turning_m1_momentum'],'observed':{'entry_timeframe':'M5'}})
    assert 'M5' in text and 'M1' not in text and 'strategy-verified retest' in text


def test_forward_recording_is_explicit_account_bound_and_idempotent(tmp_path):
    import json,hashlib
    from datetime import datetime,timezone,timedelta
    from atlas_ai.runtime_build import register_build
    from atlas_ai.analysis.timing_candidate_review import record
    from tools.research_timing_confirmation import register_forward
    cfg=Settings(1,'not-recorded','Demo',storage_dir=str(tmp_path))
    assert record(cfg,{}, {})=='not_registered'
    plan=tmp_path/'acceptance_plan.json';plan.write_text(json.dumps({'deadline':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(),'journal':str(tmp_path/'observer.jsonl')}))
    plan.with_suffix('.sha256').write_text(hashlib.sha256(plan.read_bytes()).hexdigest())
    ref=register_build(cfg);register_forward(cfg)
    status={'decision_id':'one','decision_snapshot':{'runtime_build':ref}}
    from atlas_ai.analysis.timing_setup import RULES
    from atlas_ai.decision_record import digest
    row={'evaluated_at':datetime.now(timezone.utc).isoformat(),'bar_utc':'2026-12-01T04:00:00+00:00','rules_sha256':digest(RULES)}
    assert record(cfg,status,row)=='recorded'
    assert record(cfg,status,row)=='duplicate_closed_bar'
    (tmp_path/'timing_confirmation/checkpoint.json').unlink()
    assert record(cfg,status,row)=='duplicate_closed_bar'
    assert len((tmp_path/'timing_confirmation/observations.jsonl').read_text().splitlines())==1
    registered=tmp_path/'timing_confirmation/plan.json';data=json.loads(registered.read_text());data['rules_sha256']='changed';registered.write_text(json.dumps(data))
    with pytest.raises(ValueError,match='timing_plan_changed'):record(cfg,status,row)
