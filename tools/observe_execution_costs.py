"""Bounded account-specific cost observation. Never sends or approves an order."""
import argparse
import hashlib
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
import MetaTrader5 as mt5
from atlas_ai.atomic_files import atomic_json
from atlas_ai.config.settings import load_settings
from atlas_ai.execution.broker_cost_review import collect
from atlas_ai.learning.observation_checkpoint import observation_lock
from atlas_ai.learning.observation_checkpoint import account_scope
from atlas_ai.decision_record import digest


def register(settings,deadline):
    if not 0<(deadline-datetime.now(timezone.utc)).total_seconds()<=45*86400:raise ValueError('bounded_deadline_required')
    path=Path(settings.storage_dir)/'execution_quality/observer_registration.json'
    if path.exists():raise FileExistsError('existing_cost_registration_no_reset')
    methods=[Path(__file__),ROOT/'atlas_ai/execution/broker_cost_review.py',ROOT/'atlas_ai/data/broker_clock.py']
    value={'schema':'atlas_broker_cost_observer_v1','account_scope':account_scope(settings),
        'deadline':deadline.isoformat(),'registered_at':datetime.now(timezone.utc).isoformat(),
        'method_sources':{str(p.resolve()):hashlib.sha256(p.read_bytes()).hexdigest() for p in methods},
        'broker_eligible':False,'orders_sent':0}
    value['content_sha256']=digest(value);atomic_json(path,value)
    return value


def validate_registration(storage,settings):
    path=Path(storage)/'execution_quality/observer_registration.json';r=json.loads(path.read_text())
    if (r.get('schema')!='atlas_broker_cost_observer_v1' or r.get('account_scope')!=account_scope(settings)
            or r.get('broker_eligible') is not False or r.get('orders_sent')!=0
            or digest({k:v for k,v in r.items() if k!='content_sha256'})!=r.get('content_sha256')):
        raise ValueError('cost_observer_registration_changed')
    for name,sha in r['method_sources'].items():
        if hashlib.sha256(Path(name).read_bytes()).hexdigest()!=sha:raise ValueError('cost_observer_method_changed')
    return r


def ensure(storage,state,*,can_start,now,deadline,start=subprocess.Popen):
    folder=Path(storage)/'execution_quality';folder.mkdir(exist_ok=True)
    if not (folder/'observer_registration.json').exists():return {'state':'not_configured','orders_sent':0}
    registration=validate_registration(storage,load_settings())
    if registration['deadline']!=deadline.isoformat():raise ValueError('cost_observer_deadline_changed')
    if now>=deadline:return {'state':'deadline_reached','orders_sent':0}
    try:
        with observation_lock(folder/'broker_quotes.lock'):pass
    except RuntimeError:return {'state':'existing_cost_observer_running','orders_sent':0}
    if not can_start:return {'state':'waiting_for_backend_and_operator','orders_sent':0}
    attempts=state.setdefault('broker_cost_observer_starts',[])
    attempts[:]=[at for at in attempts if 0<=now.timestamp()-at<3600]
    if len(attempts)>=3:return {'state':'restart_budget_exhausted_review_required','orders_sent':0}
    with (folder/'observer.stdout.log').open('a') as out,(folder/'observer.stderr.log').open('a') as err:
        child=start([sys.executable,str(Path(__file__).resolve()),'--deadline',deadline.isoformat()],
            cwd=ROOT,env={**os.environ,'STORAGE_DIR':str(Path(storage).resolve())},stdout=out,stderr=err,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    attempts.append(now.timestamp())
    return {'state':'cost_observer_started','pid':child.pid,'orders_sent':0}


def once(settings):
    if not mt5.initialize(path=settings.hfm_terminal_path):raise RuntimeError('terminal_unavailable')
    try:return collect(settings)
    finally:mt5.shutdown()


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--once',action='store_true')
    parser.add_argument('--deadline');args=parser.parse_args()
    if not args.once and not args.deadline:parser.error('--deadline required for observation')
    deadline=datetime.fromisoformat(args.deadline) if args.deadline else datetime.now(timezone.utc)
    if deadline.tzinfo is None:parser.error('aware deadline required')
    if (deadline-datetime.now(timezone.utc)).total_seconds()>45*86400:parser.error('observation deadline exceeds 45 days')
    settings=load_settings();folder=Path(settings.storage_dir)/'execution_quality';folder.mkdir(exist_ok=True)
    if not args.once:
        registration=validate_registration(settings.storage_dir,settings)
        if registration['deadline']!=deadline.isoformat():raise ValueError('cost_observer_deadline_changed')
    def deny(*a,**kw):raise AssertionError('cost_observer_broker_mutation_forbidden')
    with observation_lock(folder/'broker_quotes.lock'),patch.object(mt5,'login',deny),patch.object(mt5,'order_send',deny):
        while args.once or datetime.now(timezone.utc)<deadline:
            try:
                controls_path=Path(settings.storage_dir)/'automation_state.json'
                controls=json.loads(controls_path.read_text()) if controls_path.exists() else {}
                controls=controls.get('payload',controls)
                if not args.once and controls.get('sleep_mode_active'):
                    status={'state':'waiting_for_operator','checked_at':datetime.now(timezone.utc).isoformat()}
                else:
                    report=once(settings);status={k:report.get(k) for k in ('state','checked_at','account_scope','broker_recorded_fills','broker_recorded_roundtrips','historical_quote_observations','historical_quote_exit_observations')}
            except Exception as exc:
                status={'state':'evidence_review_required','error':type(exc).__name__,'reason':str(exc),'checked_at':datetime.now(timezone.utc).isoformat()}
            atomic_json(folder/'observer_status.json',{**status,'orders_sent':0,'broker_eligible':False})
            if args.once:return
            time.sleep(min(60,max(0,(deadline-datetime.now(timezone.utc)).total_seconds())))


if __name__=='__main__':main()
