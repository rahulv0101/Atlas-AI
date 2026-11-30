from datetime import datetime,timedelta,timezone
import hashlib
import json
from unittest.mock import Mock

import pytest

from atlas_ai.config.settings import Settings
from atlas_ai.learning.observation_checkpoint import account_scope,save_checkpoint
from tools import supervise_acceptance as module


@pytest.fixture
def fixture(tmp_path,monkeypatch):
    settings=Settings(1,"test","Demo",storage_dir=str(tmp_path))
    monkeypatch.setattr(module,"load_settings",lambda:settings)
    paper=tmp_path/"paper";snapshot=paper/"frozen_source";snapshot.mkdir(parents=True)
    hashes={}
    for name in ("tools/prospective_pullback.py","tools/observe_day_trading.py"):
        path=snapshot/name;path.parent.mkdir(exist_ok=True);path.write_text("# fixed test source\n")
        hashes[name]=module.digest(path)
    manifest={"schema":"atlas_prospective_pullback_v1","broker_eligible":False,"auto_promotion":False,"orders_sent":0,
        "broker_clock_timezone":settings.mt5_server_timezone,
        "symbol":"XAUUSD","account_scope":account_scope(settings),"frozen_at":"2026-11-10T19:51:19+00:00",
        "minimum_cases_per_stage":30,"rules":{"max_trades_day":6},"source_hashes":hashes,
        "environment":module.environment_versions()}
    (paper/"manifest.json").write_text(json.dumps(manifest))
    (paper/"manifest.sha256").write_text(module.digest(paper/"manifest.json"))
    (paper/"observed_candles.csv").write_text("fixed observed evidence\n")
    (paper/"signals.json").write_text("{}")
    (paper/"artifacts.json").write_text(json.dumps({name:module.digest(paper/name) for name in ("observed_candles.csv","signals.json")}))
    (paper/"status.json").write_text(json.dumps({"research_review_ready":False}))
    (paper/"outcomes.json").write_text("[]")
    journal=tmp_path/"journal.jsonl";journal.write_text("{}\n")
    save_checkpoint(journal.with_suffix(".checkpoint.json"),settings,set(),{},set(),
        {"orders_sent":0,"lifecycle_acceptance":{"state":"awaiting_autonomous_broker_cycle","verified_end_to_end_cycles":[]}},journal=journal)
    plan=module.create_plan(tmp_path/"plan.json",paper,journal)
    return plan,settings,paper,journal


def now():return datetime(2026,11,11,10,tzinfo=timezone.utc)


def test_publication_lock_retries_same_tick_without_losing_restart_state(tmp_path, monkeypatch):
    state_path=tmp_path/'state.json'; report=tmp_path/'report.json'
    state={'starts':{'paper':[123]}}; result={'state':'collecting','orders_sent':0}
    real=module.atomic_json; attempts=[]; sleeps=[]
    def locked_once(path, data):
        attempts.append((path, data))
        if path==report and sum(p==report for p,_ in attempts)==1:
            raise PermissionError('temporary reader lock')
        real(path,data)
    monkeypatch.setattr(module,'atomic_json',locked_once)
    monkeypatch.setattr(module.time,'sleep',lambda seconds:sleeps.append(seconds))
    module.publish_tick(state_path,report,state,result,watch=True,
                        deadline=datetime.now(timezone.utc)+timedelta(minutes=1))
    assert json.loads(state_path.read_text())==state
    assert json.loads(report.read_text())==result
    assert [p for p,_ in attempts]==[state_path,report,state_path,report]
    assert all(data is state if path==state_path else data is result for path,data in attempts)
    assert sleeps==[5]


@pytest.mark.parametrize('watch,expired',[(False,False),(True,True)])
def test_publication_lock_does_not_extend_deadline_or_hide_once_failure(tmp_path,monkeypatch,watch,expired):
    monkeypatch.setattr(module,'atomic_json',Mock(side_effect=PermissionError('locked')))
    monkeypatch.setattr(module.time,'sleep',Mock(side_effect=AssertionError('no retry allowed')))
    deadline=datetime.now(timezone.utc)+timedelta(minutes=-1 if expired else 1)
    with pytest.raises(PermissionError):
        module.publish_tick(tmp_path/'state.json',tmp_path/'report.json',{}, {},watch=watch,deadline=deadline)


def test_shared_file_read_retries_without_resetting_evidence(tmp_path, monkeypatch):
    path=tmp_path/'status.json';path.write_text('{"state":"saved"}')
    original=module.Path.read_text
    attempts=[]
    def read_text(self, *args, **kwargs):
        if self==path and len(attempts)<2:
            attempts.append(1);raise PermissionError('sharing conflict')
        return original(self,*args,**kwargs)
    monkeypatch.setattr(module.Path,'read_text',read_text)
    monkeypatch.setattr(module.time,'sleep',lambda seconds:None)
    assert module.read(path)=={'state':'saved'}
    assert len(attempts)==2 and path.read_bytes()==b'{"state":"saved"}'


def test_paper_access_failure_does_not_starve_independent_natural_observer(fixture, monkeypatch):
    plan,_,paper,_=fixture
    original=module.read
    def read(path, default=None):
        if module.Path(path)==paper/'status.json':raise PermissionError('sharing conflict')
        return original(path,default)
    monkeypatch.setattr(module,'read',read)
    launch=Mock(return_value=123)
    result=module.tick(plan,{},now(),is_busy=lambda *args:False,start_worker=launch,backend_ready=True)
    assert result['collector_actions']['paper']=='waiting_for_evidence_file_access'
    assert 'resumed_saved_evidence' in result['collector_actions']['natural']
    assert [call.args[1] for call in launch.call_args_list]==['natural']


def test_permission_errors_retry_within_original_window_but_corruption_stays_blocked(fixture, monkeypatch):
    plan,_,_,_=fixture
    monkeypatch.setattr(module,'tick',Mock(side_effect=PermissionError('sharing conflict')))
    assert module.checked_tick(plan,{},now())['state']=='waiting_for_evidence_file_access'
    assert module.checked_tick(plan,{},datetime.fromisoformat(plan['deadline'])+timedelta(seconds=1))['state']=='window_completed'
    monkeypatch.setattr(module,'tick',Mock(side_effect=ValueError('source_changed')))
    assert module.checked_tick(plan,{},now())['state']=='blocked_evidence_review_required'


def test_six_trades_per_day_requires_at_least_ten_trading_days_for_both_stages(fixture):
    plan,_,paper,_=fixture
    assert plan["minimum_possible_trading_days"]==10
    assert datetime.fromisoformat(plan["deadline"])-datetime.fromisoformat(plan["frozen_at"])==timedelta(days=30)
    assert json.loads((paper/"manifest.json").read_text())["minimum_cases_per_stage"]==30


def test_healthy_collectors_are_reused_without_duplicates_or_policy_changes(fixture):
    plan,_,paper,_=fixture;before=(paper/"manifest.json").read_bytes()
    launch=Mock(side_effect=AssertionError("Healthy collector must not be replaced"))
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,start_worker=launch,backend_ready=True)
    assert set(result["collector_actions"].values())=={"existing_collector_running"}
    assert not result["broker_eligible"] and result["orders_sent"]==0 and (paper/"manifest.json").read_bytes()==before


def test_expired_worker_windows_resume_original_evidence_with_bounded_chunks(fixture):
    plan,_,_,journal=fixture;launch=Mock(return_value=123)
    result=module.tick(plan,{},now(),is_busy=lambda *args:False,start_worker=launch,backend_ready=True)
    assert launch.call_count==2 and all("resumed_saved_evidence" in action for action in result["collector_actions"].values())
    paper=module.worker_command(plan,"paper",500)
    natural=module.worker_command(plan,"natural",500)
    assert float(paper[paper.index("--hours")+1])==168
    assert float(natural[natural.index("--minutes")+1])==10080
    assert "--resume" in natural and str(journal)==natural[natural.index("--output")+1]
    assert "--execute" not in paper+natural and "atlas_ai.main" not in paper+natural


@pytest.mark.parametrize("sleep,backend",[(False,False),(True,True)])
def test_supervisor_cannot_wake_a_stopped_backend_or_override_sleep(fixture,sleep,backend):
    plan,settings,_,_=fixture
    (module.Path(settings.storage_dir)/"automation_state.json").write_text(json.dumps({"sleep_mode_active":sleep}))
    launch=Mock(side_effect=AssertionError("No observer restart authorized in standby"))
    result=module.tick(plan,{},now(),is_busy=lambda *args:False,start_worker=launch,backend_ready=backend)
    assert all("no_restart" in action or "waiting_for_explicit_backend_start"==action for action in result["collector_actions"].values())


def test_plan_deadline_and_restart_budget_are_enforced(fixture):
    plan,_,_,_=fixture;launch=Mock(side_effect=AssertionError("No restart permitted"))
    expired=datetime.fromisoformat(plan["deadline"])+timedelta(seconds=1)
    result=module.tick(plan,{},expired,is_busy=lambda *args:False,start_worker=launch,backend_ready=True)
    assert result["state"]=="window_completed"
    state={"starts":{role:[now().timestamp()-i for i in (10,20,30)] for role in ("paper","natural")}}
    result=module.tick(plan,state,now(),is_busy=lambda *args:False,start_worker=launch,backend_ready=True)
    assert all("budget_exhausted" in action for action in result["collector_actions"].values())


def test_source_or_data_tampering_blocks_restart_without_resetting_experiment(fixture):
    plan,_,paper,_=fixture;launch=Mock(side_effect=AssertionError("Corrupt evidence cannot be resumed"))
    (paper/"observed_candles.csv").write_text("changed")
    result=module.tick(plan,{},now(),is_busy=lambda role,*args:role=="natural",start_worker=launch,backend_ready=True)
    assert result["paper_evidence_error"]=="paper_artifact_changed"
    assert result["collector_actions"]=={"paper":"blocked_artifact_review_required","natural":"existing_collector_running"}
    (module.Path(plan["source_root"])/"tools/observe_day_trading.py").write_text("changed")
    with pytest.raises(ValueError,match="source_changed"):
        module.tick(plan,{},now(),is_busy=lambda *args:False,start_worker=launch,backend_ready=True)


def test_diagnostic_or_manual_cycles_never_satisfy_natural_proof(fixture):
    plan,settings,_,journal=fixture
    save_checkpoint(journal.with_suffix(".checkpoint.json"),settings,set(),{},set(),{"orders_sent":0,
        "lifecycle_acceptance":{"state":"verified","verified_end_to_end_cycles":[{"strategy":"manual_broker_test"}],
            "manual_and_forced_tests_count_as_acceptance":True}},journal=journal)
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert not result["natural_cycle_verified"] and not result["broker_eligible"]


def test_review_evidence_does_not_automatically_promote_or_link_different_strategies(fixture):
    plan,settings,paper,journal=fixture
    (paper/"outcomes.json").write_text(json.dumps([{}]*60))
    (paper/"status.json").write_text(json.dumps({"research_review_ready":True}))
    save_checkpoint(journal.with_suffix(".checkpoint.json"),settings,set(),{},set(),{"orders_sent":0,
        "lifecycle_acceptance":{"state":"verified","verified_end_to_end_cycles":[{"strategy":"some_other_strategy"}],
            "manual_and_forced_tests_count_as_acceptance":False}},journal=journal)
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["state"]=="evidence_available_for_operator_review" and not result["broker_eligible"]
    assert "same-version" in result["note"]


def test_historical_cycle_does_not_end_observation_for_newer_builds(fixture):
    plan,settings,_,journal=fixture
    save_checkpoint(journal.with_suffix('.checkpoint.json'),settings,set(),{},set(),{'orders_sent':0,
        'lifecycle_acceptance':{'state':'verified','verified_end_to_end_cycles':[{'strategy':'ema_crossover'}],
                               'manual_and_forced_tests_count_as_acceptance':False}},journal=journal)
    launch=Mock(return_value=123)
    result=module.tick(plan,{},now(),is_busy=lambda role,*args:role=='paper',start_worker=launch,backend_ready=True)
    assert result['natural_cycle_verified'] is True
    assert result['current_build_cycle_verified'] is False
    assert 'resumed_saved_evidence' in result['collector_actions']['natural']


def test_cost_report_updates_independently_and_failures_remain_visible(fixture,monkeypatch):
    plan,settings,_,_=fixture
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["execution_costs"]["state"]=="awaiting_measured_fills"
    assert (module.Path(settings.storage_dir)/"acceptance_execution_costs.json").exists()
    monkeypatch.setattr(module,"build_report",Mock(side_effect=OSError("unreadable cost evidence")))
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["execution_costs"]["state"]=="report_failed"
    assert result["state"]=="collecting" and not result["execution_costs"]["cost_calibration_ready"]


def test_wrapped_persisted_sleep_state_blocks_collector_restart(fixture):
    plan,settings,_,_=fixture
    (module.Path(settings.storage_dir)/"automation_state.json").write_text(json.dumps({
        "schema_version":1,"payload":{"sleep_mode_active":True}}))
    launch=Mock(side_effect=AssertionError("Wrapped sleep must not be bypassed"))
    result=module.tick(plan,{},now(),is_busy=lambda *args:False,start_worker=launch,backend_ready=True)
    assert set(result["collector_actions"].values())=={"operator_sleep_mode_no_restart"}
    assert result["publication_evidence"]["state"]=="paused_backend_or_operator_sleep"


def test_archive_failure_does_not_stop_original_acceptance_collectors(fixture,monkeypatch):
    plan,_,_,_=fixture
    monkeypatch.setattr(module,"capture_publication",Mock(side_effect=ValueError("changed archive")))
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["publication_evidence"]["state"]=="blocked_archive_review_required"
    assert result["state"]=="collecting"
    assert set(result["collector_actions"].values())=={"existing_collector_running"}


def test_activity_failure_is_visible_without_stopping_acceptance(fixture,monkeypatch):
    plan,_,_,_=fixture
    monkeypatch.setattr(module,"review_activity",Mock(side_effect=ValueError("changed protocol")))
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["activity_review"]["state"]=="blocked_review_required"
    assert result["state"]=="collecting" and result["orders_sent"]==0


def test_learning_failure_is_visible_without_affecting_existing_experiments(fixture,monkeypatch):
    plan,_,_,_=fixture
    monkeypatch.setattr(module,"ensure_learning",Mock(side_effect=ValueError("changed frozen model")))
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["learning_experiment"]["state"]=="blocked_evidence_review_required"
    assert result["state"]=="collecting" and result["orders_sent"]==0


def test_frozen_workers_use_authoritative_storage_not_the_snapshot(fixture,monkeypatch):
    plan,_,_,_=fixture
    launch=Mock(return_value=type("Child",(),{"pid":123})())
    monkeypatch.setattr(module.subprocess,"Popen",launch)
    assert module.spawn(plan,"natural",24)==123
    assert launch.call_args.kwargs["env"]["STORAGE_DIR"]==str(module.Path(plan["storage_dir"]).resolve())
    assert launch.call_args.kwargs["cwd"]==plan["project_root"]


def test_interrupted_paper_append_restores_only_verified_prefix_and_resumes(fixture):
    plan,_,paper,_=fixture
    original=(paper/"observed_candles.csv").read_bytes()
    outcomes=(paper/"outcomes.json").read_bytes()
    (paper/"observed_candles.csv").write_bytes(original+b"uncommitted line\n")
    launch=Mock(return_value=123)
    result=module.tick(plan,{},now(),is_busy=lambda role,*args:role=="natural",start_worker=launch,backend_ready=True)
    assert result["paper_recovery"]["state"]=="previously_verified_prefix_restored"
    assert (paper/"observed_candles.csv").read_bytes()==original
    assert (paper/"outcomes.json").read_bytes()==outcomes
    assert "resumed_saved_evidence" in result["collector_actions"]["paper"]
    assert result["collector_actions"]["natural"]=="existing_collector_running"


def test_penalty_shadow_failure_does_not_stop_existing_collectors(fixture,monkeypatch):
    plan,_,_,_=fixture
    monkeypatch.setattr(module,"ensure_penalty_shadow",Mock(side_effect=ValueError("changed experiment")))
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["penalty_shadow"]["state"]=="blocked_evidence_review_required"
    assert set(result["collector_actions"].values())=={"existing_collector_running"}


def test_smc_paper_failure_does_not_stop_original_collectors(fixture,monkeypatch):
    plan,_,_,_=fixture
    monkeypatch.setattr(module,"ensure_smc_validation",Mock(side_effect=ValueError("changed paper snapshot")))
    result=module.tick(plan,{},now(),is_busy=lambda *args:True,backend_ready=True)
    assert result["smc_validation"]["state"]=="blocked_evidence_review_required"
    assert set(result["collector_actions"].values())=={"existing_collector_running"}
