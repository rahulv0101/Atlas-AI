from types import SimpleNamespace as NS
from unittest.mock import Mock
from pathlib import Path
import json
import pytest
from atlas_ai.config.settings import Settings
from atlas_ai.memory.knowledge_store import KnowledgeStore
from tools import runtime_recovery as recovery


@pytest.mark.parametrize('values,expected',[
    ({'enabled':False},'not_registered'),({'sleep':True},'operator_sleep'),
    ({'service':'ui_server','ui_enabled':False},'operator_backend_only'),
    ({'running':True,'healthy':False},'running_stale_alert_only'),
    ({'running':True,'healthy':True},'healthy'),({'attempts':3},'restart_budget_exhausted'),
    ({},'start_missing_service')])
def test_missing_service_recovery_never_overrides_operator_or_kills_a_live_process(values,expected):
    defaults=dict(enabled=True,sleep=False,ui_enabled=True,service='backend',running=False,healthy=False,attempts=0)
    assert recovery.action(**{**defaults,**values})==expected


def test_registration_budget_and_sleep_are_enforced_without_real_processes(tmp_path,monkeypatch):
    cfg=Settings(1,'private','Demo',storage_dir=str(tmp_path));recovery.register(cfg)
    (tmp_path/'automation_state.json').write_text(json.dumps({'schema_version':1,'payload':{'sleep_mode_active':False}}))
    monkeypatch.setattr(recovery,'KnowledgeStore',lambda path:NS(load_runtime_flags=lambda:{}))
    monkeypatch.setattr(recovery,'get_backend_health',lambda store:{'is_fresh':False})
    monkeypatch.setattr(recovery.services,'_live_backend_process_state',lambda:NS(running=False,pid=None))
    monkeypatch.setattr(recovery.services,'_ui_server_process_state',lambda:NS(running=True,pid=3))
    monkeypatch.setattr(recovery.services,'probe_ui_http',lambda:{'ok':True})
    start=Mock(return_value={'started':True,'pid':10});monkeypatch.setattr(recovery.services,'_start_backend',start)
    stop=Mock(side_effect=AssertionError('Never stop a process'));monkeypatch.setattr(recovery.services,'stop_process',stop)
    for i in range(4):result=recovery.tick(cfg)
    assert start.call_count==3 and result['services']['backend']['action']=='restart_budget_exhausted'
    monkeypatch.setattr(recovery,'KnowledgeStore',lambda path:NS(load_runtime_flags=lambda:{'sleep_mode_active':True}))
    assert recovery.tick(cfg)['services']['backend']['action']=='operator_sleep'
    assert start.call_count==3;stop.assert_not_called()
    assert 'private' not in (tmp_path/'runtime_recovery_registration.json').read_text()


def test_canonical_sleep_shutdown_and_missing_state_cannot_restart_services(tmp_path,monkeypatch):
    cfg=Settings(1,'private','Demo',storage_dir=str(tmp_path));recovery.register(cfg)
    monkeypatch.setattr(recovery,'KnowledgeStore',lambda path:NS(load_runtime_flags=lambda:{}))
    process=Mock(side_effect=AssertionError('No process launch or inventory during explicit sleep'))
    monkeypatch.setattr(recovery.services,'_live_backend_process_state',process)
    assert recovery.tick(cfg)['services']['backend']['action']=='operator_sleep'
    state=tmp_path/'automation_state.json';state.write_text(json.dumps({'schema_version':1,'payload':{'sleep_mode_active':True}}))
    assert recovery.tick(cfg)['services']['backend']['action']=='operator_sleep'
    state.write_text(json.dumps({'schema_version':1,'payload':{'sleep_mode_active':False}}))
    from atlas_ai import runtime_recovery_control as control
    monkeypatch.setattr(control,'load_settings',lambda:cfg)
    control.set_paused(NS(project_root=tmp_path),True,'explicit_full_shutdown')
    assert recovery.tick(cfg)['services']['backend']['action']=='operator_sleep'
    control.set_paused(NS(project_root=tmp_path),False,'validated_full_launch')
    assert json.loads((tmp_path/'runtime_recovery_control.json').read_text())['paused'] is False
    process.assert_not_called()


def test_startup_reuses_the_monitor_lock_and_requires_explicit_registration(tmp_path):
    from atlas_ai.learning.observation_checkpoint import observation_lock
    cfg=Settings(1,'private','Demo',storage_dir=str(tmp_path));start=Mock(return_value=NS(pid=9))
    assert recovery.ensure_started(cfg,start)['state']=='not_registered';start.assert_not_called()
    recovery.register(cfg)
    with observation_lock(tmp_path/'runtime_recovery.lock'):
        assert recovery.ensure_started(cfg,start)['state']=='already_running'
    start.assert_not_called()
    assert recovery.ensure_started(cfg,start)['state']=='started'
    assert start.call_args.args[0][0].endswith('pythonw.exe')
