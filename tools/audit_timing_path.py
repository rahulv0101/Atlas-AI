"""Read-only current timing audit. Never log in, submit orders or alter policy."""
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
from unittest.mock import patch
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
import MetaTrader5 as mt5
from atlas_ai.atomic_files import atomic_json
from atlas_ai.config.settings import load_settings
from atlas_ai.data.broker_clock import broker_time_to_utc
from atlas_ai.data.market_data import MarketDataFeed
from atlas_ai.data.top_down import collect,closed_bars,entry_gate
from atlas_ai.data.freshness import execution_freshness
from atlas_ai.decision_record import validate_record,candle_manifest
from atlas_ai.execution.session_control import DayTradingSessionControl
from atlas_ai.trader import AtlasTrader


def main():
    settings=load_settings();storage=Path(settings.storage_dir)
    status=json.loads((storage/'status.json').read_text())
    now=datetime.now(timezone.utc);controller=DayTradingSessionControl();trader=AtlasTrader.__new__(AtlasTrader)
    cases=[]
    for at in (datetime(2026,12,1,7,30,tzinfo=timezone.utc),datetime(2026,12,1,13,15,tzinfo=timezone.utc),
               datetime(2026,12,1,20,30,tzinfo=timezone.utc),datetime(2026,7,1,7,30,tzinfo=timezone.utc)):
        decision=controller.check(runtime_flags={},now=at)
        cases.append({'at_utc':at.isoformat(),'timing_bucket':trader._session_label(at),
            'default_execution_calendar':decision.current_session,'calendar_allows_entry':decision.allowed,
            'reason':decision.reason})
    report={'schema':'atlas_timing_system_audit_v1','checked_at':now.isoformat(),
        'checked_at_sast':now.astimezone(ZoneInfo('Africa/Johannesburg')).isoformat(),
        'stored_decision':{'updated_at':status.get('updated_at'),'validation':validate_record(status),
            'decision_id':status.get('decision_id'),'action':status.get('action'),'message':status.get('message'),
            'timeframe':status.get('timeframe'),'timing_missing':status.get('timing_discipline',{}).get('missing'),
            'H1_gate':(status.get('higher_timeframe') or {}).get('entry_gate'),
            'candle_cutoffs':(status.get('decision_snapshot') or {}).get('candles')},
        'session_definition_comparison':cases,
        'retained_policy_findings':['Legacy timing/session-scoring buckets are fixed UTC; execution sessions use timezone-aware calendars. Labels can disagree. Active buckets have not been silently changed.',
            'First matching execution session wins during overlapping sessions; a close buffer can block while another session is open.',
            'Opening buffers use inclusive whole-minute boundaries: a configured zero still blocks the first opening minute. This existing policy is retained.',
            'M5 closed-bar extraction permits up to two frame durations of elapsed age; shadow structural setup tracking requires the latest completed M5 frame. These are distinct contracts.',
            'UI freshness permits up to eight frame durations; execution submission separately checks cycle/tick ages (120 seconds by default). Fresh UI data is not execution approval.'],
        'native_probe':{},'broker_eligible':False,'orders_sent':0,
        'scope':'Stored decision and independent native probe have separate timestamps; this is not an atomic replay or proof of profitability.'}
    def deny(*a,**kw):raise AssertionError('timing_audit_broker_mutation_forbidden')
    with patch.object(mt5,'order_send',deny),patch.object(mt5,'login',deny):
        try:
            if not mt5.initialize(path=settings.hfm_terminal_path):raise RuntimeError('terminal_unavailable')
            account=mt5.account_info()
            if not account or account.login!=settings.hfm_login or account.server!=settings.hfm_server:
                raise ValueError('configured_account_mismatch')
            if account.trade_mode!=mt5.ACCOUNT_TRADE_MODE_DEMO:raise ValueError('demo_account_required_for_probe')
            tick=mt5.symbol_info_tick(settings.symbol)
            if tick is None:raise ValueError('tick_unavailable')
            checked=datetime.now(timezone.utc)
            utc=broker_time_to_utc(tick.time,settings)
            feed=MarketDataFeed(settings);cutoff=datetime.now(timezone.utc)
            htf=collect(feed,cutoff,broker_timezone=settings.mt5_server_timezone or 'UTC')
            frame=closed_bars(feed.get_rates(1200),'M5',cutoff)
            positions=mt5.positions_get();orders=mt5.orders_get()
            again=mt5.account_info()
            if again is None or (again.login,again.server)!=(account.login,account.server):raise ValueError('account_changed_during_probe')
            report['native_probe']={'state':'matching_demo_read_only_probe','checked_at':checked.isoformat(),
                'broker_timezone':settings.mt5_server_timezone or 'UTC',
                'raw_tick_wall_epoch':int(tick.time),'normalized_tick_utc':utc.isoformat(),
                'tick_age_seconds':(checked-utc).total_seconds(),
                'apparent_raw_offset_seconds':round(tick.time-checked.timestamp()),
                'cutoff_utc':cutoff.isoformat(),'M5_candles':candle_manifest(frame,'M5'),
                'H1_direction':htf['details']['H1'],'H1_buy_gate':entry_gate(htf,'buy'),'H1_sell_gate':entry_gate(htf,'sell'),
                'context_status':{tf:{'status':e['status'],'bias':e['bias'],'last_closed_bar_utc':e.get('last_closed_bar_utc'),
                    'reason':e.get('reason')} for tf,e in htf['evidence'].items()},
                'freshness':execution_freshness(status_age_ms=0,market_fetch=feed.last_fetch_meta,now=datetime.now(timezone.utc)),
                'open_positions':None if positions is None else len(positions),'pending_orders':None if orders is None else len(orders)}
        except Exception as exc:report['native_probe']={'state':'probe_unavailable','reason':str(exc),'error':type(exc).__name__}
        finally:mt5.shutdown()
    atomic_json(storage/'timing_system_audit_20261201/current_probe.json',report)
    print(json.dumps({'decision_verified':report['stored_decision']['validation']['verified'],
        'probe_state':report['native_probe']['state'],'tick_age':report['native_probe'].get('tick_age_seconds'),
        'H1_direction':report['native_probe'].get('H1_direction'),'open_positions':report['native_probe'].get('open_positions')}))


if __name__=='__main__':main()
