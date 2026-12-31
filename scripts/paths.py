#!/usr/bin/env python3
"""Project paths, configuration and shared helpers for the job pipeline.

Layout (all relative to the repository root):

    scripts/    deterministic code, shipped site configs and apply helpers
    .sift/      scrape/sift runtime state: config.yml, browser profile, site configs
    .apply/     application runtime state: applicant facts, CV tracks, answers,
                tracker, mailbox config/status history
    runs/       per-run pipeline artifacts
    career-ops/ optional backup checkout for cover letters/CV tailoring/hard apps

Nothing outside `.sift/`, `.apply/` and `runs/` is written by the pipeline scripts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
SKILL_ROOT = SCRIPTS  # compatibility alias used by the adapted browser helper

HOME_DIR_NAME = ".sift"
HOME = Path(os.environ.get("SIFT_HOME") or os.environ.get("CAREER_OPS_INC_HOME")
            or (ROOT / HOME_DIR_NAME)).expanduser().resolve()
CONFIG_PATH = HOME / "config.yml"
BROWSER_STATE_PATH = HOME / "browser.json"
BROWSER_PENDING_PATH = HOME / "browser-pending.json"
SETUP_PATH = HOME / "setup.json"
RUNS = Path(os.environ.get("CAREER_OPS_INC_RUNS") or (ROOT / "runs")).expanduser().resolve()
SITES_USER_DIR = HOME / "sites"
SITES_SHIPPED_DIR = SCRIPTS / "sites"
CAREER_OPS_DIR = Path(os.environ.get("CAREER_OPS_DIR") or (ROOT / "career-ops")).expanduser().resolve()

APPLY_HOME = Path(os.environ.get("APPLY_HOME") or os.environ.get("CAREER_OPS_INC_APPLY_HOME")
                  or (ROOT / ".apply")).expanduser().resolve()
APPLICANT_PATH = APPLY_HOME / "applicant.yml"
ANSWERS_PATH = APPLY_HOME / "answers.yml"
CV_TRACKS_PATH = APPLY_HOME / "cv-tracks.yml"
APPLY_CV_DIR = APPLY_HOME / "cv"
APPLY_TRACKER_PATH = APPLY_HOME / "tracker.tsv"
APPLY_RULES_PATH = APPLY_HOME / "rules.yml"
APPLY_ARCHIVE_DIR = APPLY_HOME / "archive"
APPLY_CONTEXT_PATH = APPLY_HOME / "context.json"
APPLY_EMAIL_PATH = APPLY_HOME / "email.yml"
APPLY_EMAIL_STATE_PATH = APPLY_HOME / "email-state.json"
APPLY_STATUS_HISTORY_PATH = APPLY_HOME / "status-history.tsv"
APPLY_PREFERENCES_PATH = APPLY_HOME / "preferences.yml"
APPLY_ACCOUNTS_PATH = APPLY_HOME / "accounts.json"
APPLY_QUEUE_PATH = APPLY_HOME / "apply-queue.json"
APPLY_STATE_LOCK_PATH = APPLY_HOME / ".state.lock"

DEFAULTS: dict = {
    "browser": {
        "cdp_url": "",
        "scan_ports": "9222-9232,9333",
        "user_data_dir": "browser-profile",
        "executable": "",
    },
    "scrape": {
        "sites_dir": "",
    },
    "screen": {
        "extension_dir": "",
        "extension_id": "",
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


class ConfigError(RuntimeError):
    """The config exists but cannot be parsed on this machine."""


def load_config(strict: bool = True) -> tuple[dict, str]:
    """Return (config, parser). YAML when PyYAML is available, else JSON."""
    if not CONFIG_PATH.exists():
        return _merge(DEFAULTS, {}), "defaults"
    text = CONFIG_PATH.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
    except ImportError:
        try:
            return _merge(DEFAULTS, json.loads(text)), "json"
        except json.JSONDecodeError as exc:
            problem = (
                "%s is YAML but PyYAML is not installed.\n"
                "  fix: pip install pyyaml\n"
                "  or:  rewrite the file as JSON (it is valid in either format)" % CONFIG_PATH
            )
            if strict:
                raise ConfigError(problem) from exc
            return _merge(DEFAULTS, {}), "unreadable"
    return _merge(DEFAULTS, yaml.safe_load(text) or {}), "yaml"


def resolve(value: str, base: Path) -> Path:
    path = Path(str(value or "")).expanduser()
    return path if path.is_absolute() else base / path


def resolve_home(value: str) -> Path:
    return resolve(value, HOME)


def resolve_root(value: str) -> Path:
    return resolve(value, ROOT)


def ensure_home() -> Path:
    HOME.mkdir(parents=True, exist_ok=True)
    SITES_USER_DIR.mkdir(parents=True, exist_ok=True)
    marker = HOME / ".gitignore"
    if not marker.exists():
        marker.write_text("*\n", encoding="utf-8")
    return HOME


def ensure_apply() -> Path:
    APPLY_HOME.mkdir(parents=True, exist_ok=True)
    APPLY_CV_DIR.mkdir(parents=True, exist_ok=True)
    APPLY_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    marker = APPLY_HOME / ".gitignore"
    if not marker.exists():
        marker.write_text("*\n", encoding="utf-8")
    return APPLY_HOME


def ensure_run(run_id: str) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or run_id in (".", ".."):
        raise ValueError("invalid run id: %r" % (run_id,))
    run_dir = RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = run_dir / "run.json"
    if not manifest.exists():
        manifest.write_text(json.dumps({
            "run_id": run_id,
            "created_at": now(),
        }, indent=2) + "\n", encoding="utf-8")
    return run_dir


def load_browser_state() -> dict | None:
    try:
        data = json.loads(BROWSER_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def selected_cdp(config: dict) -> str | None:
    """The endpoint a task may drive: a configured pin, else the confirmed selection."""
    pinned = str(config["browser"].get("cdp_url") or "").strip()
    if pinned:
        return pinned
    state = load_browser_state() or {}
    if state.get("mode") == "cdp" and state.get("confirmed_at"):
        return str(state.get("cdp_url") or "").strip() or None
    return None


def browser_confirmed() -> bool:
    """True only when browser.py confirm recorded a selection and it is still live."""
    state = load_browser_state() or {}
    return bool(state.get("confirmed_at") and state.get("mode") == "cdp")


def load_setup() -> dict:
    try:
        data = json.loads(SETUP_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"acked": []}
    if not isinstance(data, dict):
        return {"acked": []}
    acked = data.get("acked")
    if not isinstance(acked, list):
        acked = []
    data["acked"] = acked
    return data


def save_setup(data: dict) -> None:
    ensure_home()
    SETUP_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def ack(key: str) -> list[str]:
    data = load_setup()
    if key not in data["acked"]:
        data["acked"].append(key)
    data.setdefault("acked_at", {})[key] = now()
    save_setup(data)
    return data["acked"]


def resolve_apply(value: str) -> Path:
    """Resolve a path from .apply configs: relative to ROOT, else absolute."""
    return resolve_root(value)


def sites_dirs(config: dict) -> list[Path]:
    """Directories searched for site configs, most specific first."""
    dirs = [SITES_USER_DIR]
    configured = str((config.get("scrape") or {}).get("sites_dir") or "").strip()
    if configured:
        candidate = resolve_home(configured)
        if candidate not in dirs:
            dirs.append(candidate)
    if SITES_SHIPPED_DIR not in dirs:
        dirs.append(SITES_SHIPPED_DIR)
    return dirs


def now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Print project roots and the selected browser endpoint.")
    parser.add_argument("--json", action="store_true", help="JSON output (always JSON today)")
    args = parser.parse_args()
    config, parser_name = load_config(strict=False)
    print(json.dumps({
        "root": str(ROOT),
        "scripts": str(SCRIPTS),
        "home": str(HOME),
        "config": str(CONFIG_PATH),
        "config_parser": parser_name,
        "apply_home": str(APPLY_HOME),
        "applicant": str(APPLICANT_PATH),
        "answers": str(ANSWERS_PATH),
        "cv_tracks": str(CV_TRACKS_PATH),
        "apply_tracker": str(APPLY_TRACKER_PATH),
        "apply_email": str(APPLY_EMAIL_PATH),
        "apply_email_state": str(APPLY_EMAIL_STATE_PATH),
        "apply_status_history": str(APPLY_STATUS_HISTORY_PATH),
        "apply_preferences": str(APPLY_PREFERENCES_PATH),
        "apply_accounts": str(APPLY_ACCOUNTS_PATH),
        "apply_queue": str(APPLY_QUEUE_PATH),
        "runs": str(RUNS),
        "career_ops": str(CAREER_OPS_DIR),
        "selected_cdp": selected_cdp(config),
        "browser_confirmed": browser_confirmed(),
        "site_dirs": [str(path) for path in sites_dirs(config)],
    }, indent=2))
