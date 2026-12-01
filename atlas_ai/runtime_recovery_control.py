"""Explicit launch/shutdown routing for the registered recovery monitor."""
from datetime import datetime,timezone
from pathlib import Path
from atlas_ai.atomic_files import atomic_json
from atlas_ai.config.settings import load_settings


def set_paused(config,paused,reason):
    storage=Path(load_settings().storage_dir)
    if not storage.is_absolute():storage=Path(config.project_root)/storage
    if not (storage/'runtime_recovery_registration.json').exists():return
    atomic_json(storage/'runtime_recovery_control.json',{'schema':'atlas_recovery_control_v1',
        'paused':bool(paused),'reason':reason,'updated_at':datetime.now(timezone.utc).isoformat()})
