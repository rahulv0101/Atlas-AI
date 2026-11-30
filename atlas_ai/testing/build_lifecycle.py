"""Check new, version-linked natural lifecycles from raw observer rows only."""
from datetime import datetime
import hashlib
import json
from pathlib import Path

from atlas_ai.runtime_build import current_build
from atlas_ai.learning.decision_index import GuardedDecisionIndex
from tools.observe_day_trading import lifecycle_summary, protected_positions


def audit_window(manifest, status, decisions):
    ref=manifest['reference'];window=manifest.get('journal_window')
    result={'verified':False,'state':'awaiting_natural_cycle','build_id':ref['build_id'],
            'instance_id':ref['instance_id'],'verified_cycles':[], 'broker_eligible':False,'orders_sent':0,
            'scope':'Current backend incarnation: linked natural entry, observed SL/TP, balanced exit and broker-flat position. Not profitability or new-model qualification.'}
    if (status.get('decision_snapshot') or {}).get('runtime_build')!=ref:
        return {**result,'state':'awaiting_matching_build_decision'}
    if not window:return {**result,'state':'observer_journal_unavailable'}
    selected=[row for row in decisions if (row.get('meta') or {}).get('runtime_build')==ref]
    start=datetime.fromisoformat(ref['started_at_utc'])
    if start.tzinfo is None:raise ValueError('aware_build_start_required')
    if any(datetime.fromisoformat(row['time'])<start for row in selected):raise ValueError('decision_predates_build')
    path=Path(window['path']);before=path.stat();offset=int(window['offset'])
    if (before.st_dev,before.st_ino)!=(window['device'],window['inode']) or before.st_size<offset:
        raise ValueError('observer_journal_replaced_or_truncated')
    seen={};timelines={};last_open=None;sha=hashlib.sha256();samples=0
    with path.open('rb') as stream:
        stream.seek(max(0,offset-64))
        if hashlib.sha256(stream.read(min(offset,64))).hexdigest()!=window['boundary_sha256']:
            raise ValueError('observer_window_boundary_changed')
        stream.seek(offset)
        while stream.tell()<before.st_size:
            raw=stream.readline(before.st_size-stream.tell())
            if not raw.endswith(b'\n'):return {**result,'state':'waiting_for_complete_observer_row'}
            sha.update(raw);row=json.loads(raw)
            at=datetime.fromisoformat(row['observed_at'])
            if at.tzinfo is None:raise ValueError('aware_observation_time_required')
            if at<start or row.get('broker_ok') is not True:continue
            samples+=1;stamp=at.isoformat();last_open={str(p['position_id']) for p in row.get('positions',[])}
            for pos in protected_positions(row.get('positions',[])):
                timelines.setdefault(pos,{}).setdefault('protected_at',stamp)
            for fill in row.get('new_deals',[]):
                ticket=str(fill['ticket']);pos=str(fill['position_id'])
                if ticket in seen and seen[ticket]!=fill:raise ValueError('conflicting_observer_fill')
                seen[ticket]=fill
                key='entry_at' if fill['entry']==0 else 'exit_at'
                timelines.setdefault(pos,{}).setdefault(key,stamp)
    after=path.stat()
    if (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):
        return {**result,'state':'observer_advanced_retry'}
    cycles=lifecycle_summary(seen,selected,last_open or set()) if last_open is not None else []
    for cycle in cycles:
        timeline=timelines[cycle['position_id']]
        times=[timeline.get(k) for k in ('entry_at','protected_at','exit_at')]
        parsed=[datetime.fromisoformat(at) for at in times] if all(times) else []
        if parsed and parsed==sorted(parsed):result['verified_cycles'].append({**cycle,**timeline})
    result.update(samples=samples,matched_build_decisions=len(selected),window_sha256=sha.hexdigest(),
                  verified=bool(result['verified_cycles']),state='verified' if result['verified_cycles'] else
                  'protection_or_ordered_lifecycle_evidence_missing' if cycles else 'awaiting_natural_cycle')
    return result


def review(settings):
    try:
        manifest=current_build(settings)
        status=json.loads((Path(settings.storage_dir)/'status.json').read_text())
        return audit_window(manifest,status,GuardedDecisionIndex(settings).events())
    except FileNotFoundError:
        return {'state':'awaiting_versioned_build_evidence','verified':False,'orders_sent':0,'broker_eligible':False}
    except (OSError,ValueError,KeyError,TypeError) as exc:
        return {'state':'evidence_review_required','error':type(exc).__name__,'reason':str(exc),
                'verified':False,'orders_sent':0,'broker_eligible':False}
