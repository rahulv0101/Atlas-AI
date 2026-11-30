from dataclasses import replace
from datetime import datetime,timezone
import hashlib
import json
import pytest

from atlas_ai.config.settings import Settings
from atlas_ai.runtime_build import register_build,current_build
from atlas_ai.testing.build_lifecycle import audit_window
from test_day_trading_observation import fills,evidence


def setup(tmp_path):
    cfg=Settings(1,'secret-password','Demo',storage_dir=str(tmp_path))
    path=tmp_path/'journal.jsonl';path.write_text('')
    plan=tmp_path/'acceptance_plan.json';plan.write_text(json.dumps({'journal':str(path)}))
    plan.with_suffix('.sha256').write_text(hashlib.sha256(plan.read_bytes()).hexdigest())
    ref=register_build(cfg);manifest=current_build(cfg)
    return cfg,path,ref,manifest


def test_build_is_account_and_settings_bound_without_credentials(tmp_path):
    cfg,path,ref,manifest=setup(tmp_path)
    text=json.dumps(manifest)
    assert 'secret-password' not in text and 'hfm_password' not in text
    assert register_build(replace(cfg,hfm_password='other-secret'))['build_id']==ref['build_id']
    assert register_build(replace(cfg,max_risk_per_trade=cfg.max_risk_per_trade/2))['build_id']!=ref['build_id']
    with pytest.raises(ValueError):current_build(replace(cfg,hfm_login=2))


def populate(path,ref,*,protect=True,late=False):
    rows=list(fills().values())
    rows=[{**row,'ticket':str(i+1)} for i,row in enumerate(rows)]
    pos={'position_id':'10','side':'buy','current_price':100.,'sl':99.,'tp':102.}
    start=datetime.fromisoformat(ref['started_at_utc'])
    from datetime import timedelta
    records=[{'observed_at':(start+timedelta(seconds=1)).isoformat(),'broker_ok':True,'positions':[pos] if protect and not late else [],'new_deals':[rows[0]]},
             {'observed_at':(start+timedelta(seconds=2)).isoformat(),'broker_ok':True,'positions':[],'new_deals':[rows[1]]}]
    if late:
        records.extend([{'observed_at':(start+timedelta(seconds=3)).isoformat(),'broker_ok':True,'positions':[pos],'new_deals':[]},
                        {'observed_at':(start+timedelta(seconds=4)).isoformat(),'broker_ok':True,'positions':[],'new_deals':[]}])
    path.write_text(''.join(json.dumps(r)+'\n' for r in records))
    events=evidence()
    for event in events:event['time']=ref['started_at_utc'];event['meta']['runtime_build']=ref
    return events


def test_current_natural_entry_protection_exit_can_really_become_verified(tmp_path):
    cfg,path,ref,manifest=setup(tmp_path);events=populate(path,ref)
    report=audit_window(manifest,{'decision_snapshot':{'runtime_build':ref}},events)
    assert report['verified'] and len(report['verified_cycles'])==1
    assert report['orders_sent']==0 and report['broker_eligible'] is False


@pytest.mark.parametrize('kind',['old_build','forced','missing_protection','late_protection','wrong_current_build'])
def test_old_forced_or_unprotected_cycles_never_become_current_proof(tmp_path,kind):
    cfg,path,ref,manifest=setup(tmp_path)
    events=populate(path,ref,protect=kind!='missing_protection',late=kind=='late_protection')
    status={'decision_snapshot':{'runtime_build':ref}}
    if kind=='old_build':events[0]['meta']['runtime_build']={**ref,'build_id':'old'}
    if kind=='forced':events[0]['meta']['forced_demo_entry']=True
    if kind=='wrong_current_build':status={'decision_snapshot':{'runtime_build':{**ref,'instance_id':'other'}}}
    assert not audit_window(manifest,status,events)['verified']


def test_manifest_or_journal_changes_cannot_produce_verified_proof(tmp_path):
    cfg,path,ref,manifest=setup(tmp_path);events=populate(path,ref)
    pointer=json.loads((tmp_path/'runtime_build_active.json').read_text())
    from pathlib import Path
    Path(pointer['manifest']).write_text('{}')
    with pytest.raises(ValueError,match='build_manifest_changed'):current_build(cfg)
    path.unlink();path.write_text('')
    with pytest.raises(ValueError,match='replaced_or_truncated'):
        audit_window(manifest,{'decision_snapshot':{'runtime_build':ref}},events)
