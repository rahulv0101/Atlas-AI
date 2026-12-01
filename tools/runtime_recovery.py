"""Bounded missing-service recovery. No orders, login or forced process stops."""
import argparse,json,os,subprocess
from datetime import datetime,timezone
from pathlib import Path
import sys,time
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from atlas_ai.atomic_files import atomic_json
from atlas_ai.config.settings import load_settings
from atlas_ai.decision_record import digest
from atlas_ai.learning.observation_checkpoint import account_scope,observation_lock
from atlas_ai.memory.knowledge_store import KnowledgeStore
from atlas_ai.runtime_heartbeat import get_backend_health
from atlas_ai.execution.automation_state_store import AutomationStateStore
from tools import backend_heartbeat_watchdog as services


def register(settings):
    path=Path(settings.storage_dir)/'runtime_recovery_registration.json'
    if path.exists():raise FileExistsError('existing_recovery_registration_no_reset')
    value={'schema':'atlas_runtime_recovery_v1','account_scope':account_scope(settings),
        'enabled':True,'registered_at':datetime.now(timezone.utc).isoformat(),'orders_sent':0,
        'policy':'Restart missing services only; never stop running processes; respect operator sleep and backend-only preference; three starts per service per hour.'}
    value['content_sha256']=digest(value);atomic_json(path,value)


def action(*,enabled,sleep,ui_enabled,service,running,healthy,attempts):
    if not enabled:return 'not_registered'
    if sleep:return 'operator_sleep'
    if service=='ui_server' and not ui_enabled:return 'operator_backend_only'
    if running:return 'healthy' if healthy else 'running_stale_alert_only'
    if attempts>=3:return 'restart_budget_exhausted'
    return 'start_missing_service'


def ensure_started(settings,start=subprocess.Popen):
    storage=Path(settings.storage_dir)
    if not (storage/'runtime_recovery_registration.json').exists():return {'state':'not_registered'}
    try:
        with observation_lock(storage/'runtime_recovery.lock'):pass
    except RuntimeError:return {'state':'already_running'}
    python=ROOT/'.venv/Scripts/pythonw.exe'
    if not python.is_file():raise FileNotFoundError('pinned_pythonw_required')
    with (storage/'runtime_recovery.stderr.log').open('a') as error:
        child=start([str(python),str(Path(__file__).resolve())],cwd=ROOT,
            env={**os.environ,'STORAGE_DIR':str(storage.resolve())},stdout=subprocess.DEVNULL,stderr=error,
            creationflags=services._creationflags())
    return {'state':'started','pid':child.pid}


def tick(settings):
    storage=Path(settings.storage_dir);now=datetime.now(timezone.utc);path=storage/'runtime_recovery_registration.json'
    if not path.exists():return {'state':'not_registered','orders_sent':0}
    registration=json.loads(path.read_text())
    if (registration.get('schema')!='atlas_runtime_recovery_v1' or registration.get('account_scope')!=account_scope(settings)
        or registration.get('orders_sent')!=0 or digest({k:v for k,v in registration.items() if k!='content_sha256'})!=registration.get('content_sha256')):
        raise ValueError('recovery_registration_changed')
    flags=KnowledgeStore(str(storage)).load_runtime_flags()
    execution_state,state_meta=AutomationStateStore(storage/'automation_state.json').load()
    # Missing/corrupt execution state cannot prove that the operator is awake.
    sleeping=not state_meta.get('ok') or execution_state.get('sleep_mode_active') is True
    control_path=storage/'runtime_recovery_control.json'
    if control_path.exists():
        control=json.loads(control_path.read_text())
        if control.get('schema')!='atlas_recovery_control_v1' or type(control.get('paused')) is not bool:
            raise ValueError('recovery_control_unavailable')
        sleeping=sleeping or control['paused']
    preference=storage/'operator_interface.json'
    ui_enabled=json.loads(preference.read_text())['desktop_ui_enabled'] if preference.exists() else True
    if type(ui_enabled) is not bool:raise ValueError('explicit_interface_preference_required')
    state_path=storage/'runtime_recovery_state.json'
    state=json.loads(state_path.read_text()) if state_path.exists() else {}
    result={'checked_at':now.isoformat(),'pid':os.getpid(),'services':{},'orders_sent':0,'broker_eligible':False}
    for name in ('backend','ui_server'):
        starts=[at for at in state.get(name,[]) if at>=now.timestamp()-3600]
        enabled=registration.get('enabled') is True
        sleep=sleeping or flags.get('sleep_mode_active') is True or dict(flags.get('execution') or {}).get('sleep_mode_active') is True
        early=action(enabled=enabled,sleep=sleep,ui_enabled=ui_enabled,service=name,running=False,healthy=False,attempts=len(starts))
        if early in {'not_registered','operator_sleep','operator_backend_only'}:
            result['services'][name]={'action':early};continue
        proc=(services._live_backend_process_state if name=='backend' else services._ui_server_process_state)()
        healthy=bool(get_backend_health(KnowledgeStore(str(storage))).get('is_fresh')) if name=='backend' else (services.probe_ui_http()['ok'] if proc.running else False)
        decision=action(enabled=enabled,sleep=sleep,ui_enabled=ui_enabled,service=name,running=proc.running,healthy=healthy,attempts=len(starts))
        row={'action':decision,'process_running':proc.running,'pid':proc.pid,'starts_last_hour':len(starts)}
        if decision=='start_missing_service':
            if name=='ui_server' and services._ui_port_listening():row['action']='unidentified_HTTP_owner_alert_only'
            else:
                # Save the attempt before spawning; a failed launch or restart
                # of this monitor cannot reset the per-hour recovery budget.
                starts.append(now.timestamp());state[name]=starts;atomic_json(state_path,state)
                row['launch']=(services._start_backend if name=='backend' else services._start_ui_server)()
        result['services'][name]=row
    atomic_json(storage/'runtime_recovery_status.json',result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--register',action='store_true');parser.add_argument('--once',action='store_true')
    args=parser.parse_args();settings=load_settings();storage=Path(settings.storage_dir)
    if args.register:register(settings);return
    try:
        with observation_lock(storage/'runtime_recovery.lock'):
            while True:
                try:result=tick(load_settings())
                except Exception as exc:
                    result={'state':'recovery_review_required','reason':str(exc),'error':type(exc).__name__,'orders_sent':0,'checked_at':datetime.now(timezone.utc).isoformat()}
                    atomic_json(storage/'runtime_recovery_status.json',result)
                if args.once:print(json.dumps(result));return
                time.sleep(60)
    except RuntimeError as exc:
        if 'already_running' not in str(exc):raise


if __name__=='__main__':main()
