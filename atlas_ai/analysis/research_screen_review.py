"""Explain saved research screens. Never recompute approval or change a model."""
import math


def paper_qualification(paper, minimum_cases):
    stages = paper.get('stages') or {}
    completed_failed = [name for name, row in stages.items()
                        if (row.get('stats') or {}).get('trades', 0) >= minimum_cases and row.get('passed') is False]
    return {'state': 'completed_stage_failed' if completed_failed else
                    'ready_for_research_review' if paper.get('research_review_ready') is True else 'collecting_or_awaiting_metrics',
            'failed_completed_stages': completed_failed, 'stages': stages,
            'note': ('Additional cases cannot change a failed, already frozen stage. Collection continues for analysis.'
                     if completed_failed else 'Sample counts alone do not establish a passing review.'),
            'broker_eligible': False, 'orders_sent': 0}


def explain_screen(report):
    """Describe the existing 30-trade/2-day/positive-R/PF1.1/6R criteria.

    Saved review verdicts remain authoritative. This is a display adapter for
    the frozen SMC method, not another qualification or activation engine.
    """
    models = {}
    for period, results in report.get('results', {}).items():
        for name, lanes in results.items():
            view = models.setdefault(name, {'saved_historically_qualified': name in report.get('historically_qualified', []),
                                             'failed_stages': [], 'candidate_funnel': []})
            for lane, result in lanes.items():
                counts = result.get('counts', {})
                view['candidate_funnel'].append({'period': period, 'cost_lane': lane,
                    'candidate_ready': counts.get('stage:candidate_ready', 0),
                    'input_or_outcome_gap_bars': counts.get('input_or_outcome_gap', 0),
                    'stage_counts': {k: v for k, v in counts.items() if k.startswith('stage:')},
                    'scope': 'Replay bar classifications; not counts of unique live rejected orders.'})
                for split, metrics in result.get('stages', {}).items():
                    if metrics.get('review_passed') is True:
                        continue
                    reasons = []
                    n = metrics.get('trades', 0)
                    if n < 30: reasons.append('fewer_than_30_trades')
                    if metrics.get('days', 0) < 2: reasons.append('fewer_than_2_trading_days')
                    mean = metrics.get('mean_r')
                    if not isinstance(mean, (int, float)) or not math.isfinite(mean) or mean <= 0:
                        reasons.append('positive_mean_net_r_not_demonstrated')
                    pf = metrics.get('profit_factor')
                    all_wins = n > 0 and metrics.get('wins') == n
                    if not all_wins and (not isinstance(pf, (int, float)) or not math.isfinite(pf) or pf < 1.1):
                        reasons.append('profit_factor_1_1_not_demonstrated')
                    dd = metrics.get('max_drawdown_r')
                    if not isinstance(dd, (int, float)) or not math.isfinite(dd) or dd > 6:
                        reasons.append('drawdown_within_6r_not_demonstrated')
                    view['failed_stages'].append({'period': period, 'cost_lane': lane, 'split': split,
                        **{k: metrics.get(k) for k in ('trades', 'days', 'mean_r', 'profit_factor', 'max_drawdown_r')},
                        'reasons': reasons or ['saved_stage_review_failed']})
    return {'models': models, 'broker_eligible': False, 'orders_sent': 0, 'auto_promotion': False,
            'scope': 'Explanation of saved research evidence; no strategy, parameter or approval changes.'}
