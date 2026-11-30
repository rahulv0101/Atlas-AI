"""Versioned observation identity. Never an execution permission or risk input."""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from atlas_ai.atomic_files import atomic_json
from atlas_ai.decision_record import digest
from atlas_ai.learning.observation_checkpoint import account_scope


def register_build(settings):
    root=Path(__file__).resolve().parents[1];storage=Path(settings.storage_dir).resolve()
    sources={p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted((root/'atlas_ai').rglob('*.py'))}
    secret={'hfm_login','hfm_server','hfm_password','gemini_api_key','openai_api_key','hfm_terminal_path','storage_dir'}
    public={k:v for k,v in asdict(settings).items() if k not in secret}
    identity={'source_sha256':digest(sources),'settings_sha256':digest(public),'account_scope':account_scope(settings)}
    ref={'build_id':digest(identity),**identity,'instance_id':uuid4().hex,'pid':os.getpid(),
         'started_at_utc':datetime.now(timezone.utc).isoformat()}
    window=None;plan=storage/'acceptance_plan.json'
    if plan.exists():
        if hashlib.sha256(plan.read_bytes()).hexdigest()!=plan.with_suffix('.sha256').read_text().strip():
            raise ValueError('acceptance_plan_changed')
        config=json.loads(plan.read_text());journal=Path(config['journal']).resolve()
        if not (journal.is_relative_to(storage) or journal.is_relative_to(root/'docs'/'diagnostics')):
            raise ValueError('observer_journal_outside_evidence_directories')
        if journal.exists():
            with journal.open('rb') as stream:
                stat=os.fstat(stream.fileno());offset=stat.st_size
                stream.seek(max(0,offset-65536));tail=stream.read()
                if tail and not tail.endswith(b'\n'):offset=offset-len(tail)+tail.rfind(b'\n')+1
                stream.seek(max(0,offset-64));boundary=stream.read(min(offset,64))
            window={'path':str(journal),'offset':offset,'device':stat.st_dev,'inode':stat.st_ino,
                    'boundary_sha256':hashlib.sha256(boundary).hexdigest()}
    manifest={'schema':'atlas_runtime_build_v1','reference':ref,'source_hashes':sources,'journal_window':window,
              'broker_eligible':False,'orders_sent':0,
              'scope':'Source files and public settings at backend startup; not binary attestation or strategy qualification.'}
    folder=storage/'runtime_builds';folder.mkdir(exist_ok=True)
    path=folder/(ref['instance_id']+'.json');atomic_json(path,manifest)
    atomic_json(storage/'runtime_build_active.json',{'reference':ref,'manifest':str(path),
                'manifest_sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    return ref


def current_build(settings):
    storage=Path(settings.storage_dir).resolve();pointer=json.loads((storage/'runtime_build_active.json').read_text())
    path=Path(pointer['manifest']).resolve();path.relative_to(storage/'runtime_builds')
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=pointer['manifest_sha256']:raise ValueError('build_manifest_changed')
    manifest=json.loads(raw);ref=manifest['reference']
    identity={k:ref[k] for k in ('source_sha256','settings_sha256','account_scope')}
    if (manifest.get('schema')!='atlas_runtime_build_v1' or ref!=pointer['reference']
            or digest(identity)!=ref['build_id'] or digest(manifest['source_hashes'])!=ref['source_sha256']
            or ref['account_scope']!=account_scope(settings) or manifest.get('broker_eligible') is not False):
        raise ValueError('invalid_or_wrong_account_build')
    return manifest
