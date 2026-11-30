from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
from unittest.mock import Mock
import json
import pytest
import MetaTrader5 as mt5

from atlas_ai.config.settings import Settings
from atlas_ai.execution.broker_cost_review import quote_match,collect
from atlas_ai.learning.closed_position_ledger import ClosedPositionLedger
from tools.observe_execution_costs import ensure


def test_historical_quote_uses_last_valid_prior_tick_and_explicit_broker_clock():
    cfg=NS(mt5_server_timezone='Etc/GMT-2')
    fill={'time_utc':'2026-11-23T08:00:00.500+00:00','deal_type':mt5.DEAL_TYPE_BUY,'price':100.2}
    raw=int(datetime(2026,11,23,10,tzinfo=timezone.utc).timestamp()*1000)
    ticks=[{'time_msc':raw-1001,'bid':1,'ask':2}, {'time_msc':raw+400,'bid':99.9,'ask':100.1},
           {'time_msc':raw+600,'bid':100.1,'ask':100.2}]
    match=quote_match(fill,ticks,cfg,.01)
    assert match['quote_age_ms']==100 and match['quote_spread_points']==pytest.approx(20)
    assert match['quote_to_fill_difference_points']==pytest.approx(10)
    assert match['quote_at_utc']=='2026-11-23T08:00:00.400000+00:00'
    assert 'Not request-to-fill' in match['measurement']
    assert quote_match(fill,[ticks[-1]],cfg,.01)['quote_to_fill_difference_points'] is None


def ledger(tmp_path):
    cfg=Settings(1,'not-recorded','Demo',storage_dir=str(tmp_path),mt5_server_timezone='UTC')
    store=ClosedPositionLedger(cfg);d=store._load();d['currency']='ZAR'
    for i,kind in [(1,mt5.DEAL_ENTRY_IN),(2,mt5.DEAL_ENTRY_OUT)]:
        d['fills'][str(i)]={'ticket':i,'order_id':str(i),'position_id':'10','symbol':'XAUUSD',
            'time_utc':'2026-11-23T08:00:00+00:00','entry_type':kind,
            'deal_type':mt5.DEAL_TYPE_BUY if i==1 else mt5.DEAL_TYPE_SELL,'volume':.01,'price':100.,
            'profit':1.,'commission':-.1,'swap':0.,'fee':0.,'manual_test':False}
    d['positions']['10']={'state':'closed','decision_linked':True,'manual_test':False,
        'strategy':'ema_crossover','fill_tickets':[1,2],'strict_strategy_evidence':True}
    store._write(d)
    at=int(datetime(2026,11,23,8,tzinfo=timezone.utc).timestamp()*1000)
    api=NS(account_info=lambda:NS(login=1,server='Demo',trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO),
        symbol_info=lambda symbol:NS(point=.01),copy_ticks_range=Mock(return_value=[{'time_msc':at,'bid':99.9,'ask':100.1}]),
        order_send=Mock(side_effect=AssertionError('No orders')),login=Mock(side_effect=AssertionError('No login')))
    return cfg,api


def test_account_scoped_native_exit_costs_are_separate_from_dispatch_slippage(tmp_path):
    cfg,api=ledger(tmp_path);r=collect(cfg,api)
    assert r['broker_recorded_roundtrips']==1 and r['historical_quote_exit_observations']==1
    assert r['historical_quote_observations']==2 and r['broker_recorded_charges_on_attributed_fills']==pytest.approx(-.2)
    assert r['cost_calibration_ready'] is False and r['orders_sent']==0
    collect(cfg,api)
    assert api.copy_ticks_range.call_count==2
    api.order_send.assert_not_called();api.login.assert_not_called()
    path=tmp_path/'execution_quality/broker_cost_review.json';d=json.loads(path.read_text());d['historical_quote_observations']=999
    path.write_text(json.dumps(d))
    with pytest.raises(ValueError,match='saved_cost_evidence_changed'):collect(cfg,api)


def test_wrong_account_never_fetches_quotes_and_manual_trades_do_not_count(tmp_path):
    cfg,api=ledger(tmp_path);api.account_info=lambda:NS(login=2,server='Demo',trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO)
    with pytest.raises(ValueError,match='matching_demo'):collect(cfg,api)
    api.copy_ticks_range.assert_not_called()
    api.account_info=lambda:NS(login=1,server='Demo',trade_mode=mt5.ACCOUNT_TRADE_MODE_DEMO)
    store=ClosedPositionLedger(cfg);d=store._load();d['positions']['10']['manual_test']=True;store._write(d)
    assert collect(cfg,api)['broker_recorded_fills']==0


def test_cost_supervision_keeps_original_deadline_and_restart_budget(tmp_path,monkeypatch):
    from tools import observe_execution_costs as tool
    now=datetime.now(timezone.utc);deadline=now+timedelta(days=1);start=Mock(return_value=NS(pid=123));state={}
    cfg=Settings(1,'test','Demo',storage_dir=str(tmp_path))
    assert ensure(tmp_path,state,can_start=True,now=now,deadline=deadline,start=start)['state']=='not_configured'
    start.assert_not_called();tool.register(cfg,deadline);monkeypatch.setattr(tool,'load_settings',lambda:cfg)
    assert ensure(tmp_path,state,can_start=False,now=now,deadline=deadline,start=start)['state']=='waiting_for_backend_and_operator'
    result=ensure(tmp_path,state,can_start=True,now=now,deadline=deadline,start=start)
    assert result['state']=='cost_observer_started' and result['orders_sent']==0
    assert start.call_args.args[0][-1]==deadline.isoformat()
    state['broker_cost_observer_starts']=[now.timestamp()]*3
    assert ensure(tmp_path,state,can_start=True,now=now,deadline=deadline,start=start)['state']=='restart_budget_exhausted_review_required'
    assert ensure(tmp_path,state,can_start=True,now=deadline,deadline=deadline,start=start)['state']=='deadline_reached'
