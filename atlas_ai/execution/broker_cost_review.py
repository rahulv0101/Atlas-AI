"""Read-only reconciliation of attributed broker fills and historical quotes.

Historical quote-to-fill differences are explicitly NOT dispatch slippage.
No observations automatically calibrate a strategy or alter execution policy.
"""
from datetime import datetime,timedelta,timezone
import json
import math
from pathlib import Path

import MetaTrader5 as mt5
from atlas_ai.atomic_files import atomic_json
from atlas_ai.data.broker_clock import broker_time_to_utc,utc_query_time,server_timezone
from atlas_ai.decision_record import digest
from atlas_ai.learning.closed_position_ledger import ClosedPositionLedger
from atlas_ai.learning.observation_checkpoint import account_scope


def field(row,key,default=None):
    try:return row[key]
    except (KeyError,ValueError,IndexError,TypeError):return default


def valid_quote(tick):
    try:
        bid,ask=float(tick['bid']),float(tick['ask'])
        return math.isfinite(bid) and math.isfinite(ask) and 0<bid<=ask
    except (KeyError,ValueError,TypeError):return False


def quote_match(fill,ticks,settings,point):
    if not math.isfinite(point) or point<=0:raise ValueError('invalid_broker_point')
    at=datetime.fromisoformat(fill['time_utc'])
    if at.tzinfo is None:raise ValueError('aware_fill_time_required')
    target=int(round(utc_query_time(at,settings).timestamp()*1000))
    candidates=[t for t in ticks if valid_quote(t) and 0<=target-int(t['time_msc'])<=1000]
    if not candidates:return {'state':'no_valid_pre_fill_quote','quote_to_fill_difference_points':None}
    tick=max(candidates,key=lambda t:t['time_msc']);bid,ask=float(tick['bid']),float(tick['ask'])
    side=fill['deal_type'];price=float(fill['price'])
    if side not in {mt5.DEAL_TYPE_BUY,mt5.DEAL_TYPE_SELL} or not math.isfinite(price) or price<=0:
        raise ValueError('invalid_fill_side_or_price')
    difference=price-ask if side==mt5.DEAL_TYPE_BUY else bid-price
    return {'state':'historical_quote_matched','quote_bid':bid,'quote_ask':ask,
        'quote_raw_broker_time_msc':int(tick['time_msc']),
        'quote_at_utc':(broker_time_to_utc(int(tick['time_msc'])//1000,settings)+timedelta(milliseconds=int(tick['time_msc'])%1000)).isoformat(),
        'quote_age_ms':target-int(tick['time_msc']),'quote_spread_points':(ask-bid)/point,
        'quote_to_fill_difference_points':difference/point,
        'measurement':'Nearest valid quote at/before the fill, within 1000 ms. Not request-to-fill or venue-only slippage.'}


def attributed_fills(document):
    selected={}
    for pos in document.get('positions',{}).values():
        if (pos.get('state') not in {'closed','broker_reports_open'} or pos.get('manual_test')
                or pos.get('decision_linked') is not True or pos.get('strategy') in {None,'unknown'}):continue
        for ticket in pos['fill_tickets']:
            row=dict(document['fills'][str(ticket)])
            if row.get('manual_test'):continue
            selected[str(ticket)]={**row,'strategy':pos['strategy']}
    return selected


def collect(settings,api=mt5):
    folder=Path(settings.storage_dir)/'execution_quality';folder.mkdir(parents=True,exist_ok=True)
    path=folder/'broker_cost_review.json';scope=account_scope(settings)
    saved=json.loads(path.read_text()) if path.exists() else {}
    if saved and digest({k:v for k,v in saved.items() if k!='content_sha256'})!=saved.get('content_sha256'):
        raise ValueError('saved_cost_evidence_changed')
    if saved and saved.get('account_scope')!=scope:raise ValueError('cost_review_account_changed')
    if saved and saved.get('broker_clock_timezone')!=server_timezone(settings):raise ValueError('cost_review_clock_changed')
    ledger=ClosedPositionLedger(settings)
    with ledger._storage._locked():document=ledger._load()
    rows=attributed_fills(document)
    account=api.account_info()
    if not account or account.login!=settings.hfm_login or account.server!=settings.hfm_server or account.trade_mode!=mt5.ACCOUNT_TRADE_MODE_DEMO:
        raise ValueError('matching_demo_account_required')
    info=api.symbol_info(settings.symbol)
    if info is None:raise ValueError('symbol_metadata_unavailable')
    quotes=dict(saved.get('quote_evidence') or {});queries=0
    for ticket,fill in sorted(rows.items()):
        identity={k:fill[k] for k in ('ticket','order_id','position_id','time_utc','deal_type','volume','price')}
        fingerprint=digest(identity);prior=quotes.get(ticket) or {}
        if prior and prior.get('fill_sha256')!=fingerprint:raise ValueError('broker_fill_identity_changed')
        if prior and digest({'fill':fingerprint,'ticks':prior['query_ticks'],'point':prior['point_at_collection']})!=prior.get('evidence_sha256'):
            raise ValueError('recorded_quote_evidence_changed')
        if prior.get('state')=='historical_quote_matched' or prior.get('attempts',0)>=3:continue
        if queries>=10:break
        at=datetime.fromisoformat(fill['time_utc']);raw=api.copy_ticks_range(settings.symbol,
            utc_query_time(at-timedelta(seconds=2),settings),utc_query_time(at+timedelta(seconds=1),settings),mt5.COPY_TICKS_ALL)
        queries+=1
        oversized=raw is not None and len(raw)>20000
        ticks=[] if raw is None or oversized else [{'time_msc':int(field(t,'time_msc',0) or float(field(t,'time',0))*1000),
            'bid':float(field(t,'bid',0)),'ask':float(field(t,'ask',0))} for t in raw]
        # Retain the bounded source slice, including future/invalid quotes that
        # must not be selected as a benchmark. Nonfinite fields are discarded.
        ticks=[t for t in ticks if all(math.isfinite(v) for v in t.values())]
        match=quote_match(fill,ticks,settings,float(info.point)) if raw is not None and not oversized else {'state':'history_slice_oversized' if oversized else 'tick_history_unavailable','quote_to_fill_difference_points':None}
        quotes[ticket]={**match,'fill_sha256':fingerprint,'attempts':prior.get('attempts',0)+1,
                        'query_ticks':ticks,'point_at_collection':float(info.point),
                        'evidence_sha256':digest({'fill':fingerprint,'ticks':ticks,'point':float(info.point)}),
                        'queried_at':datetime.now(timezone.utc).isoformat()}
    current=api.account_info()
    if not current or (current.login,current.server,current.trade_mode)!=(account.login,account.server,account.trade_mode):
        raise ValueError('account_changed_during_cost_review')
    matched=[(ticket,row) for ticket,row in rows.items() if (quotes.get(ticket) or {}).get('state')=='historical_quote_matched']
    closed=[p for p in document.get('positions',{}).values() if p.get('strict_strategy_evidence') is True]
    report={'schema':'atlas_broker_cost_review_v1','checked_at':datetime.now(timezone.utc).isoformat(),
        'state':'collecting_account_scoped_costs' if rows else 'awaiting_attributed_fills','account_scope':scope,'currency':document.get('currency'),
        'broker_clock_timezone':server_timezone(settings),
        'broker_recorded_fills':len(rows),'broker_recorded_roundtrips':len(closed),
        'broker_recorded_charges_on_attributed_fills':sum(float(row[k]) for row in rows.values() for k in ('commission','swap','fee')),
        'historical_quote_observations':len(matched),
        'historical_quote_entry_observations':sum(row['entry_type']==mt5.DEAL_ENTRY_IN for _,row in matched),
        'historical_quote_exit_observations':sum(row['entry_type'] in {mt5.DEAL_ENTRY_OUT,mt5.DEAL_ENTRY_OUT_BY} for _,row in matched),
        'fills':rows,'quote_evidence':quotes,'cost_calibration_ready':False,'broker_eligible':False,'orders_sent':0,
        'limitations':['Historical quote matching does not recover a missing dispatch request or measure broker latency.',
          'Quotes after the fill or more than 1000 ms before it are never used; unavailable quotes remain unknown.',
          'Sample size and market-condition coverage still require review. Fees outside attributed broker fills may be absent.',
          'No automatic substitution into frozen tests, risk limits or live execution costs.']}
    report['content_sha256']=digest(report)
    atomic_json(path,report)
    return report
