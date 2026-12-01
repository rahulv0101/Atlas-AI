"""Read-only candidate comparison; never selects or submits an alternative."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
from atlas_ai.analysis.entry_confirmation import resolve_retest_timing_context
from atlas_ai.analysis.timing_setup import RULES, track, next_live_condition
from atlas_ai.data.top_down import entry_gate
from atlas_ai.decision_record import digest
from atlas_ai.learning.observation_checkpoint import account_scope, observation_lock
from atlas_ai.market_context import build_context_snapshot


def review(trader, signals, frame, status, now):
    rows=[];chosen=status.get('chosen') or {};context=status.get('higher_timeframe') or {}
    tracks={};strategies=getattr(trader,'strategies',())
    for original in signals:
        signal=deepcopy(original)
        if signal.side not in {'buy','sell'} or signal.confidence<=0:continue
        chart=trader._derive_runtime_chart_features(df=frame,chosen=signal,regime=status.get('regime') or {})
        candidate={**status,'chosen':{'strategy':signal.strategy,'side':signal.side,'confidence':signal.confidence},'chart_features':chart}
        own_context=build_context_snapshot(candidate)
        own_context,resolution=resolve_retest_timing_context(signal,frame,own_context,strategies)
        timing=trader._timing_discipline_snapshot(signal,own_context,candidate)
        if signal.side not in tracks:tracks[signal.side]=track(frame,signal.side,now)
        setup=tracks[signal.side]
        registered=next((s for s in strategies if s.name==signal.strategy),None)
        momentum_current=False
        if signal.strategy=='momentum_continuation' and registered is not None:
            regenerated=registered.generate_signal(frame)
            momentum_current=regenerated.side==signal.side and regenerated.confidence>0
        hypothesis=signal.strategy=='momentum_continuation' and momentum_current and setup['confirmed']
        if hypothesis:
            proposed_context={**own_context,'entry_location_state':'fresh_retest','entry_momentum_state':'turning'}
            proposed=trader._timing_discipline_snapshot(signal,proposed_context,candidate)
        else:proposed=timing
        h1=entry_gate(context,signal.side)
        rows.append({'strategy':signal.strategy,'side':signal.side,'signal_confidence':float(signal.confidence),
            'selected':signal.strategy==chosen.get('strategy') and signal.side==chosen.get('side'),
            'live_timing_passed':bool(timing['passed']),'live_missing':timing.get('missing',[]),
            'next_live_condition':next_live_condition(timing),'strategy_retest_resolution':resolution,
            'H1_passed':h1['passed'],'setup':setup,
            'confirmation_profile':'momentum_first_structural_retest_v1' if signal.strategy=='momentum_continuation' else
                'existing_ordered_gold_retest' if signal.strategy=='gold_breakout_retest' else 'existing_timing_rules',
            'proposal_timing_passed':bool(proposed['passed']),'proposal_changed_timing':hypothesis and not timing['passed'],
            'remaining_gates':'not evaluated by this timing-only audit','broker_eligible':False})
    selected=next((r for r in rows if r['selected']),None)
    return {'schema':'atlas_timing_candidate_review_v1','mode':'read_only_shadow','rules_sha256':digest(RULES),
        'evaluated_at':str(now),'bar_utc':next(iter(tracks.values())).get('bar_utc') if tracks else None,
        'candidates':rows,'alternative_timing_and_H1_passes':sum(not r['selected'] and r['live_timing_passed'] and r['H1_passed'] for r in rows),
        'selected_setup':selected['setup'] if selected else {},'selection_changed':False,'broker_eligible':False,'orders_sent':0,
        'scope':'Timing and H1 evidence only. Ranking, consensus, conviction, session, risk, pilot and ExecutionGate still apply. No alternative is selected.'}


def record(settings, status, result):
    """Append unique closed-bar predictions only under an explicit frozen plan."""
    folder=Path(settings.storage_dir)/'timing_confirmation';path=folder/'plan.json'
    if not path.exists():return 'not_registered'
    plan=json.loads(path.read_text())
    if (plan.get('schema')!='atlas_timing_forward_plan_v1'
            or digest({k:v for k,v in plan.items() if k!='content_sha256'})!=plan['content_sha256']
            or plan['account_scope']!=account_scope(settings) or plan['rules_sha256']!=digest(RULES)
            or result.get('rules_sha256')!=plan['rules_sha256']
            or plan['broker_eligible'] is not False or plan['orders_sent']!=0):raise ValueError('timing_plan_changed')
    for name,sha in plan['source_hashes'].items():
        if hashlib.sha256(Path(name).read_bytes()).hexdigest()!=sha:raise ValueError('timing_method_changed')
    at=datetime.fromisoformat(result['evaluated_at'])
    if not datetime.fromisoformat(plan['started_at'])<=at<datetime.fromisoformat(plan['deadline']):return 'outside_frozen_window'
    from atlas_ai.runtime_build import current_build
    if current_build(settings)['reference']!=status.get('decision_snapshot',{}).get('runtime_build'):
        return 'awaiting_matching_build_snapshot'
    key=digest({'bar':result['bar_utc'],'rules':result['rules_sha256'],'instance':status['decision_snapshot']['runtime_build']['instance_id']})
    with observation_lock(folder/'journal.lock'):
        state_path=folder/'checkpoint.json'
        state=json.loads(state_path.read_text()) if state_path.exists() else {}
        if state.get('last_key')==key:return 'duplicate_closed_bar'
        journal=folder/'observations.jsonl'
        if journal.exists() and journal.stat().st_size:
            with journal.open('rb') as stream:
                stream.seek(max(0,journal.stat().st_size-2_000_000));tail=stream.read()
            if not tail.endswith(b'\n'):raise ValueError('incomplete_timing_journal_row')
            if json.loads(tail.splitlines()[-1])['key']==key:return 'duplicate_closed_bar'
        if state.get('rows',0)>=20000:return 'bounded_row_limit_reached'
        row={'key':key,'decision_id':status.get('decision_id'),'runtime_build':status['decision_snapshot']['runtime_build'],
             'observed_at':result['evaluated_at'],'observation':result,'orders_sent':0,'broker_eligible':False}
        with journal.open('a',encoding='utf-8') as stream:stream.write(json.dumps(row,allow_nan=False)+'\n')
        from atlas_ai.atomic_files import atomic_json
        atomic_json(state_path,{'last_key':key,'rows':state.get('rows',0)+1})
    return 'recorded'
