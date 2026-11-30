from copy import deepcopy
from atlas_ai.analysis.research_screen_review import explain_screen, paper_qualification


def test_review_exposes_quality_failure_even_when_sample_requirement_is_met():
    metrics={'trades':40,'days':10,'wins':18,'mean_r':-.2,'profit_factor':.7,'max_drawdown_r':7,'review_passed':False}
    report={'historically_qualified':[],'results':{'development':{'smc_h1_example':{'base':{'stages':{'validation':metrics},
        'counts':{'stage:candidate_ready':42,'stage:sweep_reclaim':100,'input_or_outcome_gap':15}}}}}}
    before=deepcopy(report);out=explain_screen(report)
    stage=out['models']['smc_h1_example']['failed_stages'][0]
    assert 'fewer_than_30_trades' not in stage['reasons']
    assert 'positive_mean_net_r_not_demonstrated' in stage['reasons']
    assert 'profit_factor_1_1_not_demonstrated' in stage['reasons']
    assert 'drawdown_within_6r_not_demonstrated' in stage['reasons']
    assert report==before and out['broker_eligible'] is False and out['orders_sent']==0


def test_all_wins_without_finite_pf_still_needs_enough_trades_and_days():
    m={'trades':1,'days':1,'wins':1,'mean_r':1.2,'profit_factor':None,'max_drawdown_r':0,'review_passed':False}
    out=explain_screen({'results':{'holdout':{'model':{'base':{'stages':{'holdout':m}}}}}})
    assert out['models']['model']['failed_stages'][0]['reasons']==['fewer_than_30_trades','fewer_than_2_trading_days']


def test_more_cases_cannot_reverse_a_failed_frozen_first_stage():
    paper={'research_review_ready':False,'stages':{'first':{'passed':False,'stats':{'trades':30,'mean_r':-.05}},
                                                   'validation':{'passed':False,'stats':{'trades':17}}}}
    before=deepcopy(paper)
    result=paper_qualification(paper,30)
    assert result['state']=='completed_stage_failed' and result['failed_completed_stages']==['first']
    assert 'cannot change' in result['note'] and result['broker_eligible'] is False
    assert paper==before
