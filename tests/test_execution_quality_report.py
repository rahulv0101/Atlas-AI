from tools.execution_quality_report import summarize,build_report


def test_unscoped_and_other_account_fills_are_not_current_account_cost_evidence():
    row={'schema':'atlas_execution_cost_v1','source':'entry','started_at':'now',
         'order_id':'1','deal_id':'1','filled':True,'diagnostic':False,'adverse_fill_difference_bps':.2}
    report=summarize([row,{**row,'order_id':'2','account_scope':'current'},
                     {**row,'order_id':'3','account_scope':'other'}],account_scope='current')
    assert report['measured_fill_observations']==3
    assert report['scoped_measured_fill_observations']==1
    assert report['unscoped_measured_fill_observations']==1
    assert report['other_account_fill_observations']==1
    assert not report['cost_calibration_ready']
import json
from tools.candidate_score_audit import filtered_cache


def test_quality_report_does_not_count_diagnostics_unknown_fills_or_duplicates():
    row={"schema":"atlas_execution_cost_v1","source":"entry","started_at":"2026-11-10T10:00Z",
        "order_id":"1","deal_id":"2","filled":True,"diagnostic":False,
        "adverse_fill_difference_bps":.5,"dispatch_ms":20}
    result=summarize([row,row,{**row,"order_id":"3","diagnostic":True},
        {**row,"order_id":"4","filled":False},{**row,"order_id":"5","adverse_fill_difference_bps":float("nan")}])
    assert result["measured_fill_observations"]==1 and result["diagnostic_dispatches_excluded"]==1
    assert result["unmeasured_or_unfilled_dispatches"]==2
    assert result["adverse_request_to_fill_bps"]["mean"]==.5
    assert not result["strategy_performance_proven"] and not result["broker_eligible"]


def test_empty_evidence_is_not_a_zero_slippage_estimate():
    result=summarize([])
    assert result["state"]=="awaiting_measured_fills"
    assert result["adverse_request_to_fill_bps"]["mean"] is None


def test_historical_quote_matches_cannot_become_dispatch_measurements(tmp_path):
    from atlas_ai.config.settings import Settings
    from atlas_ai.decision_record import digest
    from atlas_ai.learning.observation_checkpoint import account_scope
    cfg=Settings(1,'not-published','Demo',storage_dir=str(tmp_path))
    report={'schema':'atlas_broker_cost_review_v1','account_scope':account_scope(cfg),
        'historical_quote_observations':4,'historical_quote_exit_observations':2,
        'broker_recorded_roundtrips':2,'broker_eligible':False,'orders_sent':0}
    report['content_sha256']=digest(report)
    folder=tmp_path/'execution_quality';folder.mkdir();path=folder/'broker_cost_review.json'
    path.write_text(json.dumps(report))
    result=build_report(tmp_path,settings=cfg)
    assert result['broker_history_costs']['historical_quote_observations']==4
    assert result['scoped_measured_fill_observations']==0 and not result['cost_calibration_ready']
    report['historical_quote_observations']=999;path.write_text(json.dumps(report))
    assert build_report(tmp_path,settings=cfg)['broker_history_costs']['state']=='unavailable_or_review_required'


def test_report_refresh_reads_new_fills_and_exposes_bad_rows(tmp_path):
    folder=tmp_path/"execution_quality";folder.mkdir()
    journal=folder/"dispatches_2026-11-11.jsonl"
    journal.write_text("bad row\n")
    first=build_report(tmp_path)
    assert first["invalid_journal_rows"]==1 and first["measured_fill_observations"]==0
    with journal.open("a") as stream:
        stream.write(json.dumps({"schema":"atlas_execution_cost_v1","source":"entry","started_at":"now",
            "order_id":"1","deal_id":"1","filled":True,"diagnostic":False,"adverse_fill_difference_bps":.2})+"\n")
    second=build_report(tmp_path)
    assert second["measured_fill_observations"]==1 and not second["cost_calibration_ready"]


def test_measured_diagnostic_fills_never_become_natural_strategy_cost_evidence():
    rows=[{"schema":"atlas_execution_cost_v1","source":source,"started_at":str(i),"order_id":str(i),"deal_id":str(i),
        "filled":True,"diagnostic":True,"adverse_fill_difference_bps":value,"dispatch_ms":20}
        for i,(source,value) in enumerate((("entry",.2),("intraday_close",-.1)))]
    report=summarize(rows)
    assert report["state"]=="diagnostic_only" and report["diagnostic_measured_fill_observations"]==2
    assert report["diagnostic_adverse_request_to_fill_bps"]["mean"]==.05
    assert report["measured_fill_observations"]==0 and report["adverse_request_to_fill_bps"]["mean"] is None
    assert not report["cost_calibration_ready"] and not report["strategy_performance_proven"]


def test_research_score_filter_is_fixed_and_does_not_rewrite_its_source_cache():
    cache={"bar":[{"side":"buy","confidence":.54},{"side":"sell","confidence":.55}]}
    filtered=filtered_cache(cache)
    assert filtered["bar"][0]["side"]=="flat" and cache["bar"][0]["side"]=="buy"
    assert filtered["bar"][1]==cache["bar"][1]
