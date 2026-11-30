from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import MetaTrader5 as mt5
import pytest

from atlas_ai.execution import cost_evidence as evidence


def test_new_dispatch_evidence_is_bound_to_account_without_extra_broker_calls(monkeypatch):
    from atlas_ai.learning.observation_checkpoint import account_scope
    rows=[];monkeypatch.setattr(evidence,'_append_row',lambda settings,row:rows.append(row))
    cfg=NS(hfm_login=1,hfm_server='Demo',symbol='XAUUSD',magic_number=123)
    result=NS(retcode=mt5.TRADE_RETCODE_DONE,price=100.,volume=.01,deal=2)
    send=Mock(return_value=result)
    evidence.send_observed(send,{'action':mt5.TRADE_ACTION_DEAL,'price':100.,'type':mt5.ORDER_TYPE_BUY},cfg,source='entry')
    assert send.call_count==1 and rows[0]['account_scope']==account_scope(cfg)


@pytest.mark.parametrize("side,price,expected",[(mt5.ORDER_TYPE_BUY,100.1,10),
    (mt5.ORDER_TYPE_SELL,99.9,10),(mt5.ORDER_TYPE_BUY,99.9,-10)])
def test_cost_measurement_preserves_request_and_result_identity(monkeypatch,side,price,expected):
    rows=[];monkeypatch.setattr(evidence,"_append_row",lambda settings,row:rows.append(row))
    request={"action":mt5.TRADE_ACTION_DEAL,"type":side,"symbol":"XAUUSD","price":100.,"volume":.01};before=deepcopy(request)
    result=NS(retcode=mt5.TRADE_RETCODE_DONE,price=price,volume=.01,order=1,deal=2)
    send=Mock(return_value=result)
    assert evidence.send_observed(send,request,NS(),source="entry",strategy="ema_crossover",
        decision_id="decision",tick=NS(bid=99.9,ask=100,time_msc=1)) is result
    send.assert_called_once_with(request)
    assert request==before and rows[0]["adverse_fill_difference_bps"]==pytest.approx(expected)
    assert rows[0]["spread_price"]==pytest.approx(.1) and not rows[0]["diagnostic"]


def test_failed_evidence_never_repeats_or_changes_a_successful_send(monkeypatch):
    monkeypatch.setattr(evidence,"_append_row",Mock(side_effect=PermissionError))
    result=NS(retcode=mt5.TRADE_RETCODE_DONE,price=100,volume=.01)
    send=Mock(return_value=result)
    assert evidence.send_observed(send,{"price":100,"type":mt5.ORDER_TYPE_BUY},NS(),source="entry") is result
    assert send.call_count==1


def test_dispatch_exception_propagates_once_with_unknown_outcome_evidence(monkeypatch):
    rows=[];monkeypatch.setattr(evidence,"_append_row",lambda settings,row:rows.append(row))
    error=RuntimeError("unknown broker outcome");send=Mock(side_effect=error)
    with pytest.raises(RuntimeError) as caught:
        evidence.send_observed(send,{},NS(),source="entry")
    assert caught.value is error and send.call_count==1
    assert rows[0]["error"]=="RuntimeError" and not rows[0]["filled"]


@pytest.mark.parametrize("code",[mt5.TRADE_RETCODE_PLACED,mt5.TRADE_RETCODE_REJECT])
def test_submitted_or_rejected_response_does_not_become_measured_fill(monkeypatch,code):
    rows=[];monkeypatch.setattr(evidence,"_append_row",lambda settings,row:rows.append(row))
    evidence.send_observed(lambda request:NS(retcode=code,price=100),{"price":100,"type":0},NS(),
        source="entry",strategy="manual_broker_test")
    assert not rows[0]["filled"] and rows[0]["adverse_fill_difference_bps"] is None
    assert rows[0]["diagnostic"]


def test_diagnostic_exit_keeps_its_explicit_evidence_role(monkeypatch):
    rows=[];monkeypatch.setattr(evidence,"_append_row",lambda settings,row:rows.append(row))
    evidence.send_observed(lambda request:NS(retcode=mt5.TRADE_RETCODE_DONE,price=100,volume=.01,deal=2),
        {"action":mt5.TRADE_ACTION_DEAL,"price":100,"type":mt5.ORDER_TYPE_SELL,"position":1},NS(),source="intraday_close",diagnostic=True)
    assert rows[0]["diagnostic"] and rows[0]["filled"]


@pytest.mark.parametrize('action,volume,deal',[
    (mt5.TRADE_ACTION_PENDING,.01,2), (mt5.TRADE_ACTION_DEAL,0,2),
    (mt5.TRADE_ACTION_DEAL,float('nan'),2), (mt5.TRADE_ACTION_DEAL,.01,0),
])
def test_done_acknowledgement_without_market_fill_proof_cannot_calibrate_costs(monkeypatch,action,volume,deal):
    rows=[];monkeypatch.setattr(evidence,'_append_row',lambda settings,row:rows.append(row))
    result=NS(retcode=mt5.TRADE_RETCODE_DONE,price=100,volume=volume,deal=deal,order=1)
    send=Mock(return_value=result)
    request={'action':action,'price':100,'volume':.01,'type':mt5.ORDER_TYPE_BUY}
    assert evidence.send_observed(send,request,NS(),source='entry') is result
    send.assert_called_once_with(request)
    assert rows[0]['filled'] is False
    assert rows[0]['adverse_fill_difference_bps'] is None
