from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


# Purpose: start the Atlas full stack without creating a visible cmd window.
ROOT = Path(__file__).resolve().parent
VENV_ROOT = ROOT / ".venv"
LOG_PATH = ROOT / "storage" / "atlas_fullstack_startup.log"


def _hidden_creationflags() -> int:
    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _bootstrap_venv_imports() -> None:
    # Purpose: allow this launcher to run under base pythonw.exe while preserving venv packages.
    if str(getattr(sys, "prefix", "")) != str(VENV_ROOT):
        site_packages = VENV_ROOT / "Lib" / "site-packages"
        if site_packages.exists():
            sys.path.insert(0, str(site_packages))
    scripts_dir = VENV_ROOT / "Scripts"
    os.environ.setdefault("VIRTUAL_ENV", str(VENV_ROOT))
    os.environ["PATH"] = str(scripts_dir) + os.pathsep + os.environ.get("PATH", "")


def _setup_logging() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8")],
    )


def _preferred_pythonw() -> str:
    # Purpose: resolve a stable pythonw.exe path for Atlas background children.
    current = Path(sys.executable)
    if current.name.lower() == "pythonw.exe" and current.exists():
        return str(current)
    candidate = VENV_ROOT / "Scripts" / "pythonw.exe"
    if candidate.exists():
        return str(candidate)
    base = str(getattr(sys, "_base_executable", "") or "").strip()
    if base:
        pyw = Path(base.replace("python.exe", "pythonw.exe"))
        if pyw.exists():
            return str(pyw)
    return str(candidate)


def _is_core_stack_running() -> bool:
    # Other checkouts must not suppress this installation's startup.
    from atlas_ai.runtime_processes import atlas_mode_processes
    live = atlas_mode_processes("live", project_root=ROOT)
    ui = atlas_mode_processes("ui", project_root=ROOT)
    if live is None or ui is None:
        raise RuntimeError("Atlas process inspection unavailable; refusing an unverified duplicate launch")
    return bool(live and ui)


def _ensure_acceptance_observation() -> None:
    try:
        from tools.resume_settled_forecasts import resume as resume_settled
        result = resume_settled(ROOT / "storage")
        logging.info("Settled M5 observation: %s", result.get("state", "unknown"))
    except Exception:
        logging.exception("Settled M5 observation could not resume; core startup remains independent.")
    try:
        from tools.evaluate_settled_forecasts import resume as resume_outcomes
        result = resume_outcomes(ROOT / "storage")
        logging.info("Settled M5 outcomes: %s", result.get("state", "unknown"))
    except Exception:
        logging.exception("Paper outcome evaluator could not resume; core startup remains independent.")
    plan = ROOT / "storage/acceptance_plan.json"
    if not plan.exists():
        return
    try:
        from tools.acceptance_startup import resume
        result = resume(plan)
        logging.info("Acceptance observation: %s", result.get("state", "unknown"))
    except Exception:
        logging.exception("Acceptance observation could not resume; core startup remains independent.")


def _is_audio_path_running() -> bool:
    # Purpose: detect an existing Atlas listener/watchdog before spawning another one.
    ps_cmd = (
        "$p = Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python|pythonw' -and "
        "(($_.CommandLine -match '-m\\s+atlas_ai\\.atlas_audio_listener(\\s|$)') -or "
        "($_.CommandLine -match 'atlas_audio_watchdog\\.py')) }; "
        "if ($p) { exit 0 } else { exit 1 }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=_hidden_creationflags(),
        )
        return int(result.returncode) == 0
    except Exception:
        return False


def _ensure_audio_path() -> None:
    # Purpose: keep the listener watchdog running without using a cmd wrapper.
    if _is_audio_path_running():
        logging.info("Atlas audio path already running.")
        return
    cmd = [_preferred_pythonw(), str(ROOT / "atlas_audio_watchdog.py")]
    kwargs: dict[str, object] = {
        "cwd": str(ROOT),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": dict(os.environ),
    }
    if os.name == "nt":
        creationflags = 0
        with contextlib.suppress(Exception):
            creationflags |= int(getattr(subprocess, "DETACHED_PROCESS", 0))
        with contextlib.suppress(Exception):
            creationflags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        if creationflags:
            kwargs["creationflags"] = creationflags
    subprocess.Popen(cmd, **kwargs)
    logging.info("Started Atlas audio watchdog without cmd wrapper.")


_bootstrap_venv_imports()

from atlas_ai.atlas_full_launcher import run_full_launch, run_backend_launch
from atlas_ai.atlas_wake_config import load_atlas_wake_config


def _start() -> int:
    # Purpose: launch Atlas full stack in background mode and write status to a log file.
    if not (VENV_ROOT / "Scripts" / "python.exe").exists():
        logging.error("Atlas startup failed: .venv\\Scripts\\python.exe not found.")
        return 1

    preference = ROOT / "storage/operator_interface.json"
    if preference.exists():
        value = json.loads(preference.read_text(encoding="utf-8"))
        if type(value.get("desktop_ui_enabled")) is not bool:
            raise ValueError("desktop_ui_enabled must be an explicit boolean")
        if value["desktop_ui_enabled"] is False:
            logging.info("Starting or reusing backend only; desktop UI disabled by operator preference.")
            summary = run_backend_launch(load_atlas_wake_config())
            (ROOT / "storage/atlas_fullstack_startup_result.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
            ok = summary["health"]["overall_result"] == "SUCCESS"
            if ok:
                _ensure_acceptance_observation()
            return 0 if ok else 1

    if _is_core_stack_running():
        from atlas_ai.atlas_full_launcher import verify_health
        from atlas_ai.atomic_files import atomic_json
        logging.info("Atlas core processes exist; verifying fresh health before reusing them.")
        health = verify_health(load_atlas_wake_config())
        atomic_json(ROOT / "storage/atlas_fullstack_startup_result.json", {
            "core_reused": True, "health": health, "orders_sent": 0,
            "scope": "Fresh health check of existing services; no relaunch or broker order requested.",
        })
        if health.get("overall_result") not in {"SUCCESS", "DEGRADED"}:
            logging.error("Existing Atlas services failed readiness: %s", health.get("overall_reason", "unknown"))
            return 1
        _ensure_acceptance_observation()
        _ensure_audio_path()
        return 0

    logging.info("Starting Atlas full stack via no-console guarded launcher.")
    config = load_atlas_wake_config()
    summary = run_full_launch(config)
    overall = str(dict(summary.get("health", {}) or {}).get("overall_result", "")).strip().upper()
    logging.info("Atlas full stack launcher result=%s", overall or "UNKNOWN")
    if overall in {"SUCCESS", "DEGRADED"}:
        _ensure_acceptance_observation()
    _ensure_audio_path()
    with contextlib.suppress(Exception):
        result_path = ROOT / "storage" / "atlas_fullstack_startup_result.json"
        result_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 0 if overall in {"SUCCESS", "DEGRADED"} else 1


def main() -> int:
    from atlas_ai.learning.observation_checkpoint import observation_lock
    os.chdir(str(ROOT))
    _setup_logging()
    try:
        with observation_lock(ROOT / "storage/atlas_fullstack_startup.lock"):
            started_at = datetime.now(timezone.utc)
            result = _start()
            # Logon recovery has its own per-user Startup shortcut, outside
            # the sign-in task's ten-minute process lifetime limit.
            if result == 0 and '--at-logon' not in sys.argv:
                from atlas_ai.config.settings import load_settings
                from tools.runtime_recovery import ensure_started
                logging.info('Runtime recovery: %s', ensure_started(load_settings()))
            with contextlib.suppress(Exception):
                from atlas_ai.startup_verification import record
                record(ROOT / "storage", started_at, result, at_logon="--at-logon" in sys.argv)
            return result
    except RuntimeError as exc:
        if "already_running" in str(exc):
            logging.info("Atlas startup is already in progress; not launching another copy.")
            return 0
        logging.exception("Atlas startup failed.")
        return 1
    except Exception:
        logging.exception("Atlas startup failed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
