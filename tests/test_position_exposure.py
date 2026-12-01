from types import SimpleNamespace as NS
import pytest
from atlas_ai.config.settings import Settings
from atlas_ai.risk.position_exposure import describe
from atlas_ai.risk.risk_manager import RiskManager
from atlas_ai.trader import AtlasTrader


@pytest.mark.parametrize('positions,managed,other',[
    ([NS(magic=0,comment=''),NS(magic=0,comment='manual')],0,2),
    ([NS(magic=20260330,comment='AtlasAI'),NS(magic=0,comment='')],1,1),
    ([NS(magic=20260330,comment='other'),NS(magic=9,comment='AtlasAI')],0,2),
    ([],0,0)])
def test_manual_and_other_counts_are_distinct_but_share_original_cap(positions,managed,other):
    cfg=Settings(1,'test','Demo',max_open_trades=2)
    result=describe(positions,cfg)
    assert result['atlas_managed_positions']==managed
    assert result['manual_or_other_positions']==other
    assert result['total_positions']==len(positions)
    assert result['scope']=='all_positions_on_configured_symbol'


@pytest.mark.parametrize('positions',[None,[],[NS(magic=0,comment=''),NS(magic=0,comment='')]])
def test_broker_inventory_failure_is_not_a_flat_account(monkeypatch,positions):
    from atlas_ai import trader as module
    trader=AtlasTrader.__new__(AtlasTrader);trader.settings=Settings(1,'test','Demo',max_open_trades=2)
    trader._decision_cycle={'decision_id':'current'};trader._load_guard_state=lambda flags:{}
    def accounting(account):
        trader._account_pnl={'verified':True}
        return {'verified':True,'day':{'loss_fraction':0.},'week':{'loss_fraction':0.}}
    trader._account_performance=accounting
    monkeypatch.setattr(module.mt5,'account_info',lambda:NS(equity=1000.,balance=1000.))
    monkeypatch.setattr(module.mt5,'positions_get',lambda **kw:positions)
    monkeypatch.setattr(module.mt5,'symbol_info_tick',lambda symbol:NS(ask=100.1,bid=100.))
    monkeypatch.setattr(module.mt5,'symbol_info',lambda symbol:NS(point=.01))
    snapshot=trader._risk_snapshot({});allowed,reason=RiskManager(trader.settings).evaluate(snapshot)
    assert trader._position_exposure['decision_id']=='current'
    if positions is None:
        assert not allowed and reason=='Open-position inventory unavailable'
        assert trader._position_exposure['total_positions'] is None
    elif positions:
        assert not allowed and reason=='Max open trades reached'
        assert trader._position_exposure['atlas_managed_positions']==0
    else:assert allowed
