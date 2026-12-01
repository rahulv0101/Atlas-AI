"""Display the authoritative timing result while retaining prior lesson context."""
from copy import deepcopy


def from_gate(previous, timing):
    view=deepcopy(previous or {})
    if timing.get('side') not in {'buy','sell'}:
        view.update(source='authoritative_timing_discipline_result',status='not_applicable',gate_passed=False,
            fresh_location_or_retest=None,momentum_turning_or_strong=None,missing=[],
            next_condition='No directional candidate; entry timing is not applicable.')
        return view
    passed=timing.get('passed') is True
    observed=dict(timing.get('observed') or {})
    missing=list(timing.get('missing') or [])
    view['learning_lesson_status']=view.get('status','unknown')
    view.update(source='authoritative_timing_discipline_result',gate_passed=passed,
        status='timing_ready_for_normal_gates' if passed else 'timing_not_ready',
        missing=missing,fresh_location_or_retest=not bool(set(missing)&{'tradable_location','fresh_entry_or_retest'}),
        momentum_turning_or_strong='strong_or_turning_m1_momentum' not in missing,
        observed={**dict(view.get('observed') or {}),'location':observed.get('location','unknown'),
                  'momentum':observed.get('momentum','unknown'),'entry_timeframe':observed.get('entry_timeframe')},
        recommendation='timing_clear_for_existing_gates' if passed else 'wait_for_recorded_timing_conditions',
        next_condition=timing.get('next_condition',timing.get('detail','')))
    return view
