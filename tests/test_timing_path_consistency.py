from datetime import datetime,timezone
from copy import deepcopy
from zoneinfo import ZoneInfo
import pytest
from atlas_ai.data.top_down import POLICY,entry_gate,entry_gate_message
from atlas_ai.analysis.timing_readiness import from_gate
from atlas_ai.execution.session_control import DayTradingSessionControl,SessionWindow


@pytest.mark.parametrize('bias,status,state',[
    ('sell','available','opposed'),('flat','available','neutral'),('unknown','unavailable','unavailable'),
    ('unknown','available','unknown_direction'),('buy','available','confirmed')])
def test_h1_opposition_neutral_and_missing_data_are_explained_separately(bias,status,state):
    ctx={'policy':POLICY,'entry_timeframe':'M5','closed_candles_only':True,
         'details':{'H1':bias},'evidence':{'H1':{'status':status}}}
    result=entry_gate(ctx,'buy');message=entry_gate_message(result)
    assert result['confirmation_state']==state
    assert result['passed']==(bias=='buy' and status=='available')
    if state=='opposed':assert 'opposing' in message and 'unavailable' not in message
    if state=='neutral':assert 'neutral' in message and 'unavailable' not in message
    if state=='unavailable':assert 'unavailable' in message


def test_readiness_uses_the_resolved_gate_and_keeps_lesson_context():
    previous={'status':'timing_not_ready','failure_axis':'timing','missing':['fresh_entry_or_retest']}
    original=deepcopy(previous)
    passed={'passed':True,'side':'buy','observed':{'entry_timeframe':'M5','location':'retest','momentum':'strong'},'missing':[]}
    view=from_gate(previous,passed)
    assert previous==original and view['gate_passed'] and view['missing']==[]
    assert view['observed']['location']=='retest' and view['learning_lesson_status']=='timing_not_ready'
    blocked=from_gate({},dict(passed,passed=False,missing=['strong_or_turning_m1_momentum']))
    assert not blocked['momentum_turning_or_strong'] and blocked['status']=='timing_not_ready'
    flat=from_gate({},dict(passed,side='flat',passed=False))
    assert flat['status']=='not_applicable' and flat['fresh_location_or_retest'] is None


def test_overnight_session_uses_its_start_day_and_early_close():
    session=SessionWindow('overnight','22:00','02:00',weekdays=(4,),no_trade_buffer_minutes=10,
        early_close_overrides={'2026-12-04':'01:30'})
    control=DayTradingSessionControl(sessions=[session])
    inside=control.check(runtime_flags={},now=datetime(2026,12,5,1,0,tzinfo=timezone.utc))
    assert inside.allowed and inside.minutes_to_close==30 and inside.calendar_status=='early_close'
    closing=control.check(runtime_flags={},now=datetime(2026,12,5,1,25,tzinfo=timezone.utc))
    assert not closing.allowed and closing.reason=='early_close_no_new_trades'
    control=DayTradingSessionControl(sessions=[SessionWindow('overnight','22:00','02:00',weekdays=(4,),holidays=('2026-12-04',))])
    assert not control.check(runtime_flags={},now=datetime(2026,12,5,1,0,tzinfo=timezone.utc)).allowed


def test_session_elapsed_minutes_use_real_UTC_time_across_DST():
    zone=ZoneInfo('America/New_York')
    start=datetime(2026,11,1,0,30,tzinfo=zone);end=datetime(2026,11,1,3,30,tzinfo=zone)
    assert DayTradingSessionControl._minutes_between(start,end)==240
    session=SessionWindow('sunday','00:30','03:30',timezone_name='America/New_York',weekdays=(6,))
    result=DayTradingSessionControl(sessions=[session]).check(runtime_flags={},now=datetime(2026,11,1,5,0,tzinfo=timezone.utc))
    assert result.allowed and result.minutes_to_close==210


def test_naive_legacy_session_inputs_are_UTC_not_host_local_time():
    session=SessionWindow('day','08:00','16:00',timezone_name='UTC')
    control=DayTradingSessionControl(sessions=[session])
    naive=datetime(2026,12,1,10,0)
    assert control.check(runtime_flags={},now=naive).local_time_iso=='2026-12-01T10:00:00+00:00'


def test_legacy_timing_buckets_differ_from_calendar_and_are_not_silently_rewritten():
    from atlas_ai.trader import AtlasTrader
    trader=AtlasTrader.__new__(AtlasTrader)
    winter=datetime(2026,12,1,20,30,tzinfo=timezone.utc)
    assert trader._session_label(winter)=='late_us'
    assert DayTradingSessionControl().check(runtime_flags={},now=winter).current_session=='new_york'


def test_current_inclusive_open_buffer_is_preserved():
    control=DayTradingSessionControl(sessions=[SessionWindow('day','08:00','16:00',no_trade_open_buffer_minutes=0)])
    assert control.check(runtime_flags={},now=datetime(2026,12,1,8,0,30,tzinfo=timezone.utc)).reason=='near_session_open_no_new_trades'
    assert control.check(runtime_flags={},now=datetime(2026,12,1,8,1,tzinfo=timezone.utc)).allowed


def test_shared_replay_applies_the_same_verified_gold_retest_as_live(tmp_path,monkeypatch):
    from test_confirmed_retest_entry_adapter import frame
    from atlas_ai.testing.historical_decision import historical_decision
    from atlas_ai.testing.policy_replay import policy_trader
    from atlas_ai.strategies.minute_pack import GoldBreakoutRetestStrategy
    from atlas_ai.config.settings import Settings
    from atlas_ai.memory.knowledge_store import KnowledgeStore
    from atlas_ai.risk.risk_manager import RiskSnapshot
    data=frame();strategy=GoldBreakoutRetestStrategy();signal=strategy.generate_signal(data)
    trader=policy_trader(Settings(0,'','',timeframe='M5'),KnowledgeStore(str(tmp_path)))
    trader.strategies=[strategy];observed=[]
    monkeypatch.setattr(trader,'_derive_runtime_chart_features',lambda **kwargs:{'timeframe':'M5',
        'location_state':'breakout','momentum_state':'strong','trend_state':'uptrend','setup_type_hint':'breakout'})
    original=trader._timing_discipline_snapshot
    def inspect(signal,context,status):
        observed.append(context.get('entry_location_state'))
        return original(signal,context,status)
    monkeypatch.setattr(trader,'_timing_discipline_snapshot',inspect)
    historical_decision(trader,signal,[signal],data,{'name':'trend','trend_strength':.3,'volatility_pct':.01},
        'buy',RiskSnapshot(10000,10000,0,0,20),datetime(2026,1,5,10,tzinfo=timezone.utc))
    assert observed==['retest']


def test_unscoped_replay_cache_cannot_reuse_an_older_candle_window(tmp_path,monkeypatch):
    from test_confirmed_retest_entry_adapter import frame
    from atlas_ai.testing.historical_decision import historical_decision
    from atlas_ai.testing.policy_replay import policy_trader
    from atlas_ai.config.settings import Settings
    from atlas_ai.memory.knowledge_store import KnowledgeStore
    from atlas_ai.models import TradeSignal
    from atlas_ai.risk.risk_manager import RiskSnapshot
    trader=policy_trader(Settings(0,'','',timeframe='M5'),KnowledgeStore(str(tmp_path)));seen=[]
    original=trader._derive_runtime_chart_features
    def derive(**kwargs):
        seen.append(float(kwargs['df'].close.iloc[-1]));return original(**kwargs)
    monkeypatch.setattr(trader,'_derive_runtime_chart_features',derive)
    data=frame();cache={};signal=TradeSignal('ema_crossover','buy',.8,100.,150.)
    for delta in (0.,.3):
        sample=data.copy();sample.loc[sample.index[-1],'close']+=delta
        historical_decision(trader,signal,[signal],sample,{'name':'trend','trend_strength':.3,'volatility_pct':.01},
            'buy',RiskSnapshot(10000,10000,0,0,20),datetime(2026,1,5,10,tzinfo=timezone.utc),cache=cache)
    assert seen==pytest.approx([102.1,102.4])
