"""Local receipts for a real post-reboot Windows Startup-folder invocation."""
from datetime import datetime, timezone
import json
import hashlib
import math
import os
from pathlib import Path
import subprocess
from functools import lru_cache

import psutil

from atlas_ai.atomic_files import atomic_json


@lru_cache(maxsize=1)
def boot_clock():
    """Prefer Windows' recorded boot time over wall-clock minus uptime estimates."""
    if os.name == "nt":
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')"],
                capture_output=True, text=True, timeout=10, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            value = datetime.fromisoformat(result.stdout.strip().replace("Z", "+00:00"))
            if value.tzinfo is not None and math.isfinite(value.timestamp()) and value.timestamp() > 0:
                return value.timestamp(), "windows_last_boot_up_time"
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return psutil.boot_time(), "psutil_fallback"


def baseline(storage):
    path = Path(storage) / "startup_verification/baseline.json"
    if not path.exists():
        value, source = boot_clock()
        atomic_json(path, {"schema": "atlas_startup_baseline_v1", "boot_time": value, "boot_clock_source": source,
                           "installed_at": datetime.now(timezone.utc).isoformat()})


def source_reference():
    root=Path(__file__).resolve().parents[1]
    files=[root/'atlas_fullstack_startup.pyw']
    for folder in ('atlas_ai','tools'):files.extend((root/folder).rglob('*.py'))
    hashes={path.relative_to(root).as_posix():hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(files)}
    return hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()


def prepare_reboot_test(storage, *, boot_time=None):
    """Record the release awaiting a new boot. Never restart the computer."""
    current,source=boot_clock() if boot_time is None else (boot_time,'explicit_test_clock')
    value={'schema':'atlas_prepared_reboot_v1','prepared_at':datetime.now(timezone.utc).isoformat(),
           'boot_time':current,'boot_clock_source':source,'source_sha256':source_reference(),
           'scope':'Require a later boot and a successful sign-in command with this saved source reference.'}
    atomic_json(Path(storage)/'startup_verification/prepared_reboot.json',value)
    return value


def record(storage, started_at, exit_code, *, at_logon=False, boot_time=None):
    storage = Path(storage)
    health = {}; path = storage / "atlas_fullstack_startup_result.json"
    # Reusing an old successful run must never establish a new boot's health.
    try:
        if path.stat().st_mtime >= started_at.timestamp() and path.stat().st_size <= 16*1024*1024:
            value = json.loads(path.read_text(encoding="utf-8"))
            candidate = value.get("health") or {}
            checked = datetime.fromisoformat(candidate.get("checked_at", "").replace("Z", "+00:00"))
            if checked.tzinfo is not None and checked >= started_at:
                health = {key: candidate.get(key) for key in ("checked_at", "overall_result", "overall_reason")}
    except (OSError, ValueError, TypeError, AttributeError): pass
    current, source = boot_clock() if boot_time is None else (boot_time, "explicit_test_clock")
    receipt = {"schema": "atlas_startup_receipt_v1", "started_at": started_at.isoformat(),
               "finished_at": datetime.now(timezone.utc).isoformat(), "exit_code": exit_code,
               "boot_time": current, "boot_clock_source": source,
               "startup_folder_invocation": bool(at_logon), "health": health,
               "source_sha256":source_reference()}
    atomic_json(storage / "startup_verification" / ("last_logon.json" if at_logon else "last_manual.json"), receipt)
    return receipt


def verify(storage, *, boot_time=None):
    folder = Path(storage) / "startup_verification"
    current, source = boot_clock() if boot_time is None else (boot_time, "explicit_test_clock")
    try:
        prepared_path=folder/'prepared_reboot.json'
        prepared=json.loads(prepared_path.read_text()) if prepared_path.exists() else None
        if prepared is not None:
            if prepared.get('schema')!='atlas_prepared_reboot_v1':raise ValueError('invalid_prepared_test')
            initial=prepared
        else:
            initial=json.loads((folder/'baseline.json').read_text())
        initial_boot = float(initial["boot_time"])
        if not math.isfinite(initial_boot) or not math.isfinite(current) or initial_boot <= 0 or current <= 0:
            raise ValueError("invalid_boot_identity")
        if current <= initial_boot + 1:
            return {"state": "pending_reboot", "verified": False}
        receipt = json.loads((folder / "last_logon.json").read_text())
        release_matches=True
        if prepared is not None:
            prepared_at=datetime.fromisoformat(prepared['prepared_at'])
            started_at=datetime.fromisoformat(receipt['started_at'])
            release_matches=bool(prepared_at.tzinfo and started_at.tzinfo and started_at>=prepared_at
                                 and prepared.get('source_sha256') and receipt.get('source_sha256')==prepared['source_sha256'])
        verified = (receipt.get("schema") == "atlas_startup_receipt_v1"
                    and abs(float(receipt["boot_time"]) - current) < 2
                    and receipt.get("startup_folder_invocation") is True and receipt.get("exit_code") == 0
                    and (receipt.get("health") or {}).get("overall_result") == "SUCCESS" and release_matches)
        return {"state": "post_reboot_startup_verified" if verified else "startup_health_review_required",
                "verified": verified, "receipt": receipt, "boot_clock_source": source,
                "scope": ("New-boot sign-in command matched the prepared source reference; not binary attestation or proof of profitability."
                          if prepared is not None else "Saved sign-in run on this boot; not a reboot test of subsequent code changes.")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"state": "startup_receipt_unavailable", "verified": False}
