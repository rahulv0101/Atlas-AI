from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from atlas_ai.atomic_files import atomic_json
from atlas_ai.brain.answer_engine import AnswerEngine
from atlas_ai.memory.knowledge_store import KnowledgeStore
from atlas_ai.research_status import load_research_progress
from atlas_ai.ui.ask_atlas import AskAtlasService
from tools.learn_candidate_ranker import save_signed


@pytest.fixture
def reports(tmp_path):
    now = datetime.now(timezone.utc)
    atomic_json(tmp_path / "acceptance_plan.status.json", {
        "checked_at": now.isoformat(), "state": "collecting", "first_stage_cases": 2,
        "validation_stage_cases": 0, "required_per_stage": 30, "natural_cycle_verified": False,
        "execution_costs": {"state": "diagnostic_only", "measured_fill_observations": 0, "cost_calibration_ready": False}})
    atomic_json(tmp_path / "activity_review/status.json", {"checked_at": now.isoformat(), "state": "observing",
        "deadline": (now+timedelta(days=7)).isoformat(), "directional_publications": 6,
        "analysis_eligible_publications": 0, "verified_natural_cycles_in_window": 0})
    directory = tmp_path / "learning/test"; directory.mkdir(parents=True)
    atomic_json(tmp_path / "learned_ranker_active.json", {"run_dir": str(directory)})
    save_signed(directory, "manifest", {"broker_eligible": False, "auto_promotion": False, "frozen_at": now.isoformat()})
    save_signed(directory, "model", {"broker_eligible": False, "state": "fitted_research_only", "rows": 1978, "dates": 17})
    save_signed(directory, "historical_report", {"historical_review_passed": False,
        "validation_previously_inspected": {"learner": {"trades": 0}, "baseline": {"trades": 42, "net_r": -14.58}}})
    atomic_json(directory / "forward_status.json", {"state": "collecting_frozen_model_paper", "checked_at": now.isoformat(),
        "learner_paper_trades": 0, "baseline_paper_trades": 3, "first_stage": {"learner": {"trades": 0}},
        "validation_stage": {"learner": {"trades": 0}}})
    return tmp_path, directory, now


def test_shared_summary_keeps_evidence_streams_and_authority_separate(reports):
    folder, _, now = reports
    before = {str(p): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    result = load_research_progress(folder, now=now)
    assert result["acceptance"]["first_stage_cases"] == 2
    assert result["learning"]["first_stage_cases"] == 0
    assert result["learning"]["historical_review_passed"] is False
    assert not result["learning"]["stale"] and not result["profitability_proven"] and not result["broker_eligible"]
    assert result["costs"]["measured_fill_observations"] == 0
    assert before == {str(p): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_stale_reports_and_corrupt_models_cannot_look_current(reports):
    folder, directory, now = reports
    result = load_research_progress(folder, now=now+timedelta(hours=2))
    assert result["learning"]["stale"] and result["acceptance"]["stale"] and result["activity"]["stale"]
    (directory / "model.json").write_text("{}")
    result = load_research_progress(folder, now=now)
    assert result["learning"]["state"] == "integrity_review_required"
    assert "training_rows" not in result["learning"]


def test_missing_partial_and_external_reports_fail_visibly(tmp_path):
    result = load_research_progress(tmp_path)
    assert result["learning"]["state"] == "unavailable" and result["errors"]
    atomic_json(tmp_path / "learned_ranker_active.json", {"run_dir": str(tmp_path.parent)})
    assert load_research_progress(tmp_path)["learning"]["state"] == "integrity_review_required"
    (tmp_path / "acceptance_plan.status.json").write_text("{partial")
    assert load_research_progress(tmp_path)["acceptance"]["stale"]


def test_governed_trial_is_shared_by_typed_voice_and_cannot_claim_activation(reports):
    folder, _, now = reports
    atomic_json(folder/'evolution_scheduler_state.json', {'checked_at': now.isoformat(),
        'governed_trial': {'state': 'collecting_forward', 'reason': 'Collecting frozen observations.',
                           'broker_eligible': False, 'auto_promotion': False}})
    progress = load_research_progress(folder, now=now)
    assert progress['governed_trial']['state'] == 'collecting_forward'
    engine = AnswerEngine()
    context = {'status': {}, 'runtime': {'research_progress': progress}}
    for mode in ('standard', 'voice'):
        answer = engine.answer('How is the governed research trial?', context, mode=mode)
        assert answer.selected_domain == 'research_progress'
        assert answer.relevance_passed
        assert 'No broker activation is authorized' in answer.text
    atomic_json(folder/'evolution_scheduler_state.json', {'checked_at': now.isoformat(),
        'governed_trial': {'state': 'ready', 'broker_eligible': True}})
    assert load_research_progress(folder, now=now)['governed_trial']['state'] == 'unavailable'


def test_entry_forecast_counts_remain_predictions_in_typed_and_voice_answers(reports):
    folder,_,now=reports;directory=folder/'forecasts';directory.mkdir()
    save_signed(directory,'plan',{'broker_eligible':False,'auto_promotion':False})
    atomic_json(folder/'entry_forecast_active.json',{'run_dir':str(directory)})
    atomic_json(directory/'status.json',{'state':'collecting_diagnostic_forecasts','checked_at':now.isoformat(),
        'data_fresh':True,'forecasts':{'unchanged_retest':3,'sweep_reclaim':2}})
    progress=load_research_progress(folder,now=now)
    for mode in ('standard','voice'):
        answer=AnswerEngine().answer('How is the entry comparison?',{'runtime':{'research_progress':progress},'status':{}},mode=mode)
        assert answer.selected_domain=='research_progress' and answer.relevance_passed
        assert '3 retest forecasts and 2 sweep/reclaim forecasts' in answer.text
        assert 'not executed trades' in answer.text


def test_boot_inspection_failure_does_not_break_other_research_reports(reports, monkeypatch):
    folder, _, now = reports
    monkeypatch.setattr("atlas_ai.research_status.verify_startup", Mock(side_effect=OSError("boot information unavailable")))
    result = load_research_progress(folder, now=now)
    assert result["startup"]["verified"] is False
    assert result["learning"]["training_rows"] == 1978


def test_brain_uses_research_intent_evidence_plan_and_relevance(reports):
    folder, _, now = reports
    context = {"status": {"action": "hold", "message": "UNRELATED_TRADE_BLOCKER"},
               "runtime": {"research_progress": load_research_progress(folder, now=now)}}
    engine = AnswerEngine()
    typed = engine.answer("How is the learning experiment doing?", context)
    voice = engine.answer("How is the learning experiment doing?", context, mode="voice")
    assert typed.selected_intent == voice.selected_intent == "research_progress"
    assert typed.selected_plan == "research_progress_plan" and typed.relevance_passed and voice.relevance_passed
    assert "1978" in typed.text and "did not pass historical" in typed.text
    assert "no trading authority" in voice.text and len(voice.text) < len(typed.text)
    assert "UNRELATED_TRADE_BLOCKER" not in typed.text
    startup = engine.answer("Has startup verification passed?", context)
    assert "cannot confirm" in startup.text and startup.relevance_passed
    activity = engine.answer("How is the activity review?", context)
    assert "Verified natural cycles: 0" in activity.text and activity.relevance_passed
    mechanism = engine.answer("How does the learning model work?", context)
    assert "cost-adjusted" in mechanism.text and "cannot rewrite strategies" in mechanism.text
    reason = engine.answer("Why did the learning experiment not qualify?", context)
    assert "zero trades cannot qualify" in reason.text
    capabilities = engine.answer("What can you do?", context)
    assert capabilities.selected_intent == "capabilities" and capabilities.relevance_passed


def test_typed_and_voice_service_load_the_same_shared_view(reports):
    folder, _, _ = reports
    source = SimpleNamespace(store=KnowledgeStore(str(folder)), load_status=lambda: {"action": "hold"},
        load_runtime_flags=lambda: {}, load_events=lambda **kw: [], load_learning_state=lambda: {})
    service = AskAtlasService(source)
    service.decision_journal.append = Mock(side_effect=AssertionError("Research questions are not trading decisions"))
    service.decision_reviewer.review = Mock(side_effect=AssertionError("Research questions cannot train strategy preferences"))
    typed = service.answer("How is the learning experiment doing?")
    voice = service.answer("How is the learning experiment doing?", mode="voice")
    assert "1978" in typed["result"]
    assert "no trading authority" in voice["result"]
    assert typed["handled_as"] != "command" and voice["handled_as"] != "command"


def test_dashboard_and_runtime_endpoints_expose_same_view(reports, monkeypatch):
    from atlas_ai.ui_server import create_ui_app
    folder, _, _ = reports
    monkeypatch.setattr("atlas_ai.ui_server.announce_ui_ready_once", lambda *a, **kw: True)
    client = create_ui_app(KnowledgeStore(str(folder))).test_client()
    for url in ("/api/status/compact", "/api/status", "/api/runtime"):
        response = client.get(url)
        assert response.status_code == 200
        summary = response.get_json()["research_progress"]
        assert summary["learning"]["training_rows"] == 1978
        assert not summary["broker_eligible"] and summary["acceptance"]["first_stage_cases"] == 2


def test_real_dashboard_renderer_explains_failed_and_stale_evidence(reports):
    node = shutil.which("node")
    if not node: pytest.skip("Node required for frontend execution")
    folder, _, now = reports
    path = Path(__file__).resolve().parents[1] / "atlas_ai/ui/app.js"
    source = path.read_text(encoding="utf-8")
    renderer = source[source.index("function renderResearchProgress("):source.index("function renderLearningLoop(")]
    payload = {"research_progress": load_research_progress(folder, now=now)}
    script = "const output={}; function setText(id,text){output[id]=text;}\n" + renderer
    script += "\nrenderResearchProgress(" + json.dumps(payload) + "); console.log(JSON.stringify(output));"
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    rendered = json.loads(result.stdout)
    assert "historical screening not passed" in rendered["research-learning"]
    assert "2/30 + 0/30" in rendered["research-paper"]
    assert "No qualifying cycle verified" == rendered["research-cycle"]
    script += "\nrenderResearchProgress({});console.log(JSON.stringify(output));"
    rendered = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout.splitlines()[-1])
    assert "missing or stale" in rendered["research-state"] and "unavailable" in rendered["research-cycle"]


def test_dashboard_separates_failed_stage_historical_cycle_and_unscoped_costs(reports):
    node=shutil.which('node')
    if not node:pytest.skip('Node required for frontend execution')
    folder,_,now=reports
    progress=load_research_progress(folder,now=now)
    progress['acceptance'].update(paper_qualification={'state':'completed_stage_failed'},
        natural_cycle_verified=True,current_build_cycle_verified=False)
    progress['costs'].update(measured_fill_observations=2,scoped_measured_fill_observations=0,unscoped_measured_fill_observations=2)
    source=(Path(__file__).resolve().parents[1]/'atlas_ai/ui/app.js').read_text(encoding='utf-8')
    renderer=source[source.index('function renderResearchProgress('):source.index('function renderLearningLoop(')]
    script='const output={};function setText(id,text){output[id]=text;}\n'+renderer
    script+='\nrenderResearchProgress('+json.dumps({'research_progress':progress})+');console.log(JSON.stringify(output));'
    rendered=json.loads(subprocess.run([node,'-e',script],capture_output=True,text=True,check=True).stdout)
    assert 'Frozen stage failed review' in rendered['research-paper']
    assert rendered['research-cycle']=='Historical cycle verified; current build pending'
    assert '0 current-account fill observations; 2 older unscoped' in rendered['research-costs']


def test_failed_paper_stage_answer_does_not_promise_more_samples_will_qualify():
    progress={'acceptance':{'stale':False,'paper_qualification':{'state':'completed_stage_failed'}}}
    engine=AnswerEngine()
    context={'status':{'message':'UNRELATED_TRADE_BLOCKER'},'runtime':{'research_progress':progress}}
    for mode in ['standard','voice']:
        answer=engine.answer('Why did the paper experiment fail?',context,mode=mode)
        assert answer.selected_domain=='research_progress' and answer.relevance_passed
        assert 'More samples cannot change' in answer.text and 'no trading authority' in answer.text
        assert 'UNRELATED_TRADE_BLOCKER' not in answer.text


def test_penalty_progress_uses_shared_evidence_and_never_claims_trade_approval(reports):
    folder,_,now=reports
    directory=folder/"paired";directory.mkdir()
    atomic_json(folder/"penalty_shadow_active.json",{"run_dir":str(directory)})
    save_signed(directory,"manifest",{"broker_eligible":False,"auto_promotion":False})
    atomic_json(directory/"status.json",{"state":"collecting_paired_shadow","checked_at":now.isoformat(),
        "pending_pairs":1,"resolved_pairs":3,"first_stage":{"resolved_pairs":3},"validation_stage":{"resolved_pairs":0}})
    summary=load_research_progress(folder,now=now)
    assert not summary["penalty_shadow"]["stale"]
    context={"runtime":{"research_progress":summary}}
    response=AnswerEngine().answer("How is the penalty comparison doing?",context)
    assert response.relevance_passed and response.selected_domain=="research_progress"
    assert "3/30" in response.text and "no trading authority" in response.text
def test_entry_comparison_answers_do_not_fall_back_to_current_trade_state():
    from atlas_ai.research_status import research_answer
    from atlas_ai.brain.intent import classify_intent_candidates
    assert classify_intent_candidates('How is the entry model comparison doing?')[0].name=='research_progress'
    assert classify_intent_candidates('What are your limitations for entry research?')[0].name!='research_progress'
    progress={'entry_comparison':{'stale':False,'state':'completed_research_only','selection':{'selected_for_forward_paper':None}}}
    for voice in [True,False]:
        answer=research_answer(progress,'How is the entry model comparison doing?',voice=voice)
        assert 'none' in answer and 'No broker' in answer and 'HOLD' not in answer


def test_sizing_attribution_is_bound_to_completed_report(reports):
    import hashlib
    folder,_,now=reports
    directory=folder/'entry';directory.mkdir()
    atomic_json(folder/'smc_entry_comparison_active.json',{'run_dir':str(directory)})
    save_signed(directory,'protocol',{'broker_eligible':False})
    save_signed(directory,'report',{'protocol_sha256':hashlib.sha256((directory/'protocol.json').read_bytes()).hexdigest(),
                                  'selection':{'selected_for_forward_paper':None}})
    audit={'report_sha256':hashlib.sha256((directory/'report.json').read_bytes()).hexdigest(),
           'broker_eligible':False,'models':{'event':{'complete_signals':13,'risk_budget_exceeded':12}}}
    save_signed(directory,'sizing_audit',audit)
    assert load_research_progress(folder,now=now)['entry_comparison']['sizing_audit']==audit
    audit['report_sha256']='changed'
    save_signed(directory,'sizing_audit',audit)
    value=load_research_progress(folder,now=now)['entry_comparison']
    assert value['state']=='completed_research_only' and 'sizing_audit' not in value


def test_stop_research_remains_evidence_only_in_typed_and_voice_paths(reports):
    import hashlib
    folder,_,now=reports;directory=folder/'stop';directory.mkdir()
    atomic_json(folder/'m5_stop_research_active.json',{'run_dir':str(directory)})
    save_signed(directory,'protocol',{'broker_eligible':False,'auto_promotion':False,
        'validation_start_utc':'2026-04-01T00:00:00Z','validation_end_utc':'2026-05-01T00:00:00Z'})
    stats={'trades':0,'wins':0,'net_cash':0.,'mean_net_r':None,'review':{'passed':False},'rejections':{'no_risk_bounded_volume':5}}
    report={'state':'completed_research_only','broker_eligible':False,'selected_for_live':None,
        'protocol_sha256':hashlib.sha256((directory/'protocol.json').read_bytes()).hexdigest(),
        'results':{'separate_validation':{'reviewed_ATR_point_conversion':stats,'unchanged_baseline':stats}}}
    save_signed(directory,'report',report)
    summary=load_research_progress(folder,now=now)
    assert not summary['stop_distance_research']['live_learning_changed']
    from atlas_ai.research_status import research_answer
    for voice in [False,True]:
        text=research_answer(summary,'How is the stop distance research doing?',voice=voice)
        assert '0 separate-period simulated trades' in text and 'review failed' in text
        assert 'Live learning and trading rules are unchanged' in text
    response=AnswerEngine().answer('How is the stop distance research doing?',{'runtime':{'research_progress':summary}})
    assert response.relevance_passed and response.selected_domain=='research_progress'
    from atlas_ai.brain.intent import classify_intent_candidates
    assert classify_intent_candidates('What are your limitations for stop research?')[0].name!='research_progress'
    report['protocol_sha256']='wrong';save_signed(directory,'report',report)
    assert load_research_progress(folder,now=now)['stop_distance_research']['state']=='unavailable'


def test_M5_calibration_thresholds_remain_research_only_and_bound_to_protocol(reports):
    import hashlib
    folder,_,now=reports;directory=folder/'calibration';directory.mkdir()
    atomic_json(folder/'m5_calibration_active.json',{'run_dir':str(directory)})
    save_signed(directory,'protocol',{'broker_eligible':False,'auto_promotion':False})
    protocol_hash=hashlib.sha256((directory/'protocol.json').read_bytes()).hexdigest()
    save_signed(directory,'calibration',{'protocol_sha256':protocol_hash,'scale':2.,'extreme_pct':.14})
    calibration_hash=hashlib.sha256((directory/'calibration.json').read_bytes()).hexdigest()
    report={'state':'completed_research_only','protocol_sha256':protocol_hash,'calibration_sha256':calibration_hash,
        'selected_for_live':None,'historical_review_passed':False,'results':{'validation':{
            'fixed_M5_proposal':{'trades':0,'net_cash':0,'review':{'passed':False}}}}}
    save_signed(directory,'report',report)
    summary=load_research_progress(folder,now=now)
    assert summary['m5_calibration']['research_thresholds']['extreme_pct']==.14
    assert not summary['m5_calibration']['live_policy_changed']
    response=AnswerEngine().answer('How is the M5 calibration doing?',{'runtime':{'research_progress':summary}})
    assert response.relevance_passed and response.selected_domain=='research_progress'
    assert '0 simulated trades' in response.text and 'Live policy is unchanged' in response.text
    report['calibration_sha256']='changed';save_signed(directory,'report',report)
    assert load_research_progress(folder,now=now)['m5_calibration']['state']=='unavailable'
