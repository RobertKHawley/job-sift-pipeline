#!/usr/bin/env python3
"""Report whether this repository is configured and ready per stage.

    python3 scripts/readiness.py                     # full JSON, exit 0 only when configured
    python3 scripts/readiness.py --stage screen      # exit 0 only when screening is ready
    python3 scripts/readiness.py --ack jev-key       # record a human-completed step
    python3 scripts/readiness.py --ack sifter-configured
    python3 scripts/readiness.py --init-config       # copy config/config.example.yml
    python3 scripts/readiness.py --install-extension # download/verify latest release into .sift/
    python3 scripts/readiness.py --set-extension-dir /path/to/extension
    python3 scripts/readiness.py --use-detected-extension-id

Stages: scrape (job-scraper), screen (job-sifter), apply (job-administrator).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import browser  # noqa: E402
import paths  # noqa: E402

BROWSER_USE_PIN = "1.0.12"
CONFIG_TEMPLATE = paths.ROOT / "config" / "config.example.yml"


def check(capability: str, status: str, detail: str, fix: str = "", stage: str = "") -> dict:
    return {"capability": capability, "status": status, "detail": detail,
            "fix": fix, "stage": stage}


def check_python() -> dict:
    v = "%d.%d.%d" % sys.version_info[:3]
    return check("python", "ok" if sys.version_info >= (3, 10) else "missing", v,
                 "install Python 3.10+")


def check_pyyaml() -> dict:
    try:
        import yaml  # type: ignore
    except ImportError:
        return check("python yaml", "missing", "PyYAML is not importable by python3",
                     "install PyYAML: sudo apt-get update && sudo apt-get install -y python3-yaml "
                     "(or pip install pyyaml)")
    return check("python yaml", "ok", "PyYAML %s" % getattr(yaml, "__version__", "installed"))


def check_uv() -> dict:
    found = shutil.which("uv")
    if not found:
        return check("uv", "missing", "not on PATH",
                     "install uv yourself or with the setup agent: "
                     "curl -LsSf https://astral.sh/uv/install.sh | sh "
                     "(then ensure ~/.local/bin is on PATH)")
    version = None
    try:
        out = subprocess.run([found, "--version"], capture_output=True, text=True,
                             timeout=10).stdout.strip()
        version = out or None
    except (OSError, subprocess.SubprocessError):
        pass
    return check("uv", "ok", "%s · %s" % (version or "version unknown", found))


def check_config(parser_name: str) -> dict:
    if parser_name == "defaults":
        return check("config", "missing", "%s absent" % paths.CONFIG_PATH,
                     "python3 scripts/readiness.py --init-config")
    if parser_name == "unreadable":
        return check("config", "missing", "%s is YAML and PyYAML is not installed"
                     % paths.CONFIG_PATH, "install PyYAML (for example: sudo apt-get update && "
                     "sudo apt-get install -y python3-yaml), or rewrite it as JSON")
    return check("config", "ok", "%s (%s)" % (paths.CONFIG_PATH, parser_name))


def _browser_use_version_output(found: str) -> tuple[bool, str]:
    try:
        proc = subprocess.run([found, "--version"], capture_output=True, text=True,
                              timeout=15)
        return proc.returncode == 0, (proc.stdout or proc.stderr or "").strip()
    except (OSError, subprocess.SubprocessError):
        return False, ""


def check_browser_use() -> dict:
    found = shutil.which("browser-use")
    if not found:
        return check("browser-use", "missing", "not on PATH",
                     "uv tool install browser-use==%s" % BROWSER_USE_PIN)
    _ok, out = _browser_use_version_output(found)
    version = None
    match = re.search(r"browser-use\s+(\d+)\.(\d+)\.(\d+)", out)
    if match:
        version = ".".join(match.groups())
    elif out:
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
        if match:
            version = ".".join(match.groups())
    detail = "%s · %s" % (version or "version unknown", found)
    return check("browser-use", "ok", detail)


def check_browser_harness() -> dict:
    found = shutil.which("browser-use")
    if not found:
        return check("browser-harness", "missing", "browser-use CLI is not installed yet",
                     "install browser-use==%s with uv (it installs browser-harness)"
                     % BROWSER_USE_PIN)
    ok, out = _browser_use_version_output(found)
    match = re.search(r"browser-harness\s+([0-9][^\s)]*)", out, re.I)
    if ok and match:
        return check("browser-harness", "ok", "%s · bundled with browser-use" % match.group(1))
    return check("browser-harness", "missing",
                 "browser-use does not report a working browser-harness",
                 "reinstall pinned browser-use: uv tool install --force browser-use==%s"
                 % BROWSER_USE_PIN)


def check_browser_executable(config: dict) -> dict:
    found = browser.find_executable(config)
    if not found:
        return check("browser executable", "missing", "no Chrome/Chromium on PATH",
                     "install Google Chrome, Chromium, Edge or Brave "
                     "(or set browser.executable in .sift/config.yml)")
    try:
        proc = subprocess.run([found, "--version"], capture_output=True, text=True,
                              timeout=15)
        out = (proc.stdout or proc.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        proc, out = None, str(exc)
    if proc is None or proc.returncode != 0 or not out:
        return check("browser executable", "missing",
                     "%s is present but not runnable (%s)" % (found, (out or "no output")[:120]),
                     "install a working Google Chrome/Chromium browser, then re-check")
    return check("browser executable", "ok", "%s · %s" % (out.splitlines()[0][:100], found))


def check_browser_use_skill() -> dict:
    homes = [
        paths.ROOT / ".agents" / "skills",
        paths.ROOT / ".opencode" / "skills",
        Path.home() / ".agents" / "skills",
        Path.home() / ".config" / "opencode" / "skills",
        Path.home() / ".claude" / "skills",
        Path.home() / ".codex" / "skills",
    ]
    for directory in homes:
        if (directory / "browser-use" / "SKILL.md").is_file():
            return check("browser-use skill", "ok", str(directory / "browser-use"))
    return check("browser-use skill", "missing", "browser-use SKILL.md not found",
                 "browser-use skill install --target opencode   "
                 "(or --path .agents/skills)")


def check_display() -> dict:
    status = browser.display_status()
    if status["status"] == "ok":
        return check("display", "ok", status["detail"])
    return check("display", "missing", "%s — %s" % (status["detail"], status["fix"]),
                 status["fix"])


def check_browser(config: dict) -> tuple[dict, str | None]:
    cdp = paths.selected_cdp(config)
    state = paths.load_browser_state() or {}
    if not cdp or not state.get("confirmed_at"):
        return check(
            "browser", "missing", "no confirmed browser selection",
            "python3 scripts/browser.py start && python3 scripts/browser.py open; "
            "ask the human if they see the check tab, then "
            "python3 scripts/browser.py confirm",
        ), None
    if browser.probe_url(cdp) is None:
        return check("browser", "missing", "confirmed endpoint %s is not answering" % cdp,
                     "python3 scripts/browser.py start (reuses the persistent profile) "
                     "then browser.py open and confirm"), None
    return check("browser", "ok", "%s (confirmed, persistent profile)" % cdp), cdp


def find_extension(config: dict) -> Path | None:
    raw = str(os.environ.get("URL_SIFTER_DIR") or "").strip() or \
        str(config["screen"].get("extension_dir") or "").strip()
    if raw:
        base = Path(raw).expanduser()
        if not base.is_absolute():
            base = paths.resolve_home(raw)
        built = base / "dist" / "chrome"
        if built.is_dir():
            return built
        if base.is_dir():
            return base
    for base in (paths.HOME / "URL-sifter", paths.ROOT / "URL-sifter",
                 paths.ROOT.parent / "URL-sifter"):
        built = base / "dist" / "chrome"
        if built.is_dir():
            return built
        if (base / "manifest.json").is_file():
            return base
    return None


def _manifest_info(path: Path | None) -> tuple[str | None, str | None]:
    if path is None:
        return None, None
    manifest = path / "manifest.json"
    if not manifest.is_file():
        return None, None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    name = str(data.get("name") or "").strip() or None
    version = str(data.get("version") or "").strip() or None
    return name, version


def loaded_extensions(config: dict) -> list[dict]:
    """URL Sifter entries loaded in the persistent profile (unpacked or store)."""
    prefs = browser.profile_dir(config) / "Default" / "Preferences"
    if not prefs.is_file():
        return []
    try:
        data = json.loads(prefs.read_text(encoding="utf-8"))
        settings = data.get("extensions", {}).get("settings", {})
    except (ValueError, OSError):
        return []
    found = []
    for ext_id, entry in settings.items():
        if not isinstance(entry, dict):
            continue
        manifest = entry.get("manifest") or {}
        name = str(manifest.get("name") or "").strip()
        version = str(manifest.get("version") or "").strip()
        raw_path = str(entry.get("path") or "").strip()
        entry_path = Path(raw_path) if raw_path else None
        disk_name, disk_version = _manifest_info(entry_path)
        if disk_name == "URL Sifter":
            name = disk_name
            version = disk_version or version
        if name != "URL Sifter":
            continue
        found.append({
            "id": ext_id,
            "name": name,
            "version": version or "?",
            "path": raw_path or None,
        })
    return found


def detect_extension_id(config: dict, extension_dir: Path | None) -> str | None:
    loaded = loaded_extensions(config)
    if extension_dir is not None:
        wanted = set()
        for candidate in (extension_dir, extension_dir.parent):
            try:
                wanted.add(str(candidate.resolve()))
            except OSError:
                wanted.add(str(candidate))
        for record in loaded:
            if not record.get("path"):
                continue
            try:
                entry = str(Path(record["path"]).resolve())
            except OSError:
                entry = str(record["path"])
            if entry in wanted:
                return record["id"]
    for record in loaded:
        if record.get("name") == "URL Sifter":
            return record["id"]
    return None


def _extension_release_metadata() -> dict | None:
    try:
        data = json.loads((paths.HOME / "extension-release.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _source_for(path: Path | None, loaded_path: Path | None, version: str) -> str:
    if path is None and loaded_path is None:
        return "browser profile install"
    candidate = path or loaded_path
    assert candidate is not None
    if loaded_path is not None and loaded_path.exists() and (
            path is None or str(loaded_path.resolve()) != str(path.resolve())):
        return "browser profile install"
    metadata = _extension_release_metadata()
    if metadata:
        try:
            same = str(Path(str(metadata.get("path") or "")).resolve()) == str(candidate.resolve())
        except OSError:
            same = False
        if same and str(metadata.get("version") or "") == version:
            tag = str(metadata.get("tag") or metadata.get("version") or version)
            return "release %s (unpacked)" % tag
    try:
        if (paths.HOME / "URL-sifter").resolve() == candidate.resolve():
            return "unpacked release"
    except OSError:
        pass
    if "dist" in candidate.parts:
        return "local build"
    return "unpacked extension"


def extension_details(path: Path | None, loaded: list[dict] | None = None) -> dict:
    loaded = loaded or []
    manifest_name, manifest_version = _manifest_info(path)
    record = None
    if loaded:
        if path is not None:
            try:
                wanted = str(path.resolve())
                record = next((row for row in loaded
                               if row.get("path") and str(Path(row["path"]).resolve()) == wanted),
                              None)
            except OSError:
                record = None
        record = record or loaded[0]
    name = (record or {}).get("name") or manifest_name or "URL Sifter"
    version = (record or {}).get("version") or manifest_version or "?"
    if version == "?" and manifest_version:
        version = manifest_version
    loaded_path = None
    if record and record.get("path"):
        loaded_path = Path(record["path"])
    source = "browser profile install" if record and loaded_path is None else \
        _source_for(path, loaded_path, version)
    detail_path = loaded_path if loaded_path and loaded_path.exists() else path
    return {
        "name": name,
        "version": version,
        "source": source,
        "loaded": bool(record),
        "path_used": str(detail_path) if detail_path else None,
    }


def check_extension(config: dict) -> tuple[dict, Path | None, str | None]:
    path = find_extension(config)
    loaded = loaded_extensions(config)
    details = extension_details(path, loaded)
    if path is not None and path.is_dir():
        detected = detect_extension_id(config, path)
        if detected is None:
            return check(
                "extension", "missing",
                "%s %s available at %s but not loaded in the persistent profile"
                % (details["name"], details["version"], path),
                "in the persistent browser open chrome://extensions, enable Developer mode, "
                "Load unpacked -> %s (or run python3 scripts/readiness.py "
                "--install-extension for the latest release)" % path,
            ), path, None
        detail = "%s %s · %s · %s" % (details["name"], details["version"],
                                      details["path_used"] or path, details["source"])
        return check("extension", "ok", detail), path, detected
    if loaded:
        detail = "%s %s · %s · %s" % (details["name"], details["version"],
                                      details["path_used"] or "loaded in persistent profile",
                                      details["source"])
        return check("extension", "ok", detail), path, loaded[0]["id"]
    return check(
        "extension", "missing", "URL Sifter extension is not installed or loaded",
        "run python3 scripts/readiness.py --install-extension to download and verify the "
        "latest public release into .sift/URL-sifter, then in the persistent browser open "
        "chrome://extensions, enable Developer mode, Load unpacked -> that directory",
    ), None, None


def check_extension_id(config: dict, detected: str | None, path: Path | None) -> dict:
    configured = str(config["screen"].get("extension_id") or "").strip()
    if configured:
        if detected and detected != configured:
            return check("extension id", "missing",
                         "%s in config, profile has %s" % (configured, detected),
                         "python3 scripts/readiness.py --use-detected-extension-id")
        return check("extension id", "ok", configured)
    if detected:
        return check("extension id", "missing",
                     "%s (detected in profile, not recorded in config)" % detected,
                     "python3 scripts/readiness.py --use-detected-extension-id")
    return check("extension id", "missing", "not set / not detected",
                 "load the extension unpacked, then run "
                 "python3 scripts/readiness.py --use-detected-extension-id")


def check_career_ops() -> dict:
    """Optional backup capability: cover letters, CV tailoring, hard ATS flows."""
    root = paths.CAREER_OPS_DIR
    needed = [root / "AGENTS.md", root / "modes", root / ".agents" / "skills" / "career-ops" / "SKILL.md"]
    if not all(path.exists() for path in needed):
        return check(
            "career-ops", "info", "%s not initialised (optional fallback)" % root,
            "",
        )
    doctor = root / "doctor.mjs"
    if not doctor.is_file():
        return check("career-ops", "info", "doctor.mjs absent in %s (optional fallback)" % root, "")
    try:
        proc = subprocess.run(
            ["node", "doctor.mjs", "--json", "--cli", "opencode"],
            cwd=str(root), capture_output=True, text=True, timeout=45,
        )
        data = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return check("career-ops", "info", "career-ops doctor failed: %s" % str(exc)[:160], "")
    if data.get("dataRootError"):
        return check("career-ops", "info", "career-ops refused its data root: %s"
                     % str(data["dataRootError"])[:200], "")
    if data.get("onboardingNeeded"):
        missing = ", ".join(data.get("missing") or ["onboarding"])
        return check("career-ops", "info", "career-ops onboarding needed: %s (optional fallback)"
                     % missing, "")
    skill_ok = (root / ".agents" / "skills" / "career-ops" / "SKILL.md").is_file()
    return check("career-ops", "ok",
                 "backup ready at %s · onboarding complete · skill %s"
                 % (root, "present" if skill_ok else "missing"))


def check_career_ops_skill() -> dict:
    skill = paths.CAREER_OPS_DIR / ".agents" / "skills" / "career-ops" / "SKILL.md"
    if skill.is_file():
        return check("career-ops skill", "ok", str(skill))
    return check("career-ops skill", "info", "optional fallback skill not installed", "")


def check_cv_tracks() -> dict:
    path = paths.CV_TRACKS_PATH
    if not path.is_file():
        return check(
            "cv tracks", "missing", "%s absent" % path,
            "run `python3 scripts/readiness.py --init-apply` or copy "
            "config/cv-tracks.example.yml to .apply/cv-tracks.yml, add each CV track "
            "with markdown + PDF files under .apply/cv/",
        )
    try:
        text = path.read_text(encoding="utf-8")
        try:
            import yaml  # type: ignore
            data = yaml.safe_load(text)
        except ImportError:
            data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        return check("cv tracks", "missing", "%s is unreadable: %s" % (path, str(exc)[:120]),
                     "rewrite .apply/cv-tracks.yml as valid YAML/JSON")
    tracks = data.get("tracks") if isinstance(data, dict) else None
    if not isinstance(tracks, dict) or not tracks:
        return check("cv tracks", "missing", "%s has no `tracks:` mapping" % path,
                     "add at least one track with `cv:`, `pdf:` and `when:`")
    problems = []
    names = []
    for name, spec in tracks.items():
        if isinstance(spec, str):
            spec = {"cv": spec}
        if not isinstance(spec, dict):
            problems.append("%s: invalid track entry" % name)
            continue
        cv_ref = spec.get("cv") or spec.get("path")
        pdf_ref = spec.get("pdf")
        when = spec.get("when") or spec.get("roles") or ""
        if not cv_ref:
            problems.append("%s: missing `cv` path" % name)
            continue
        cv_path = Path(str(cv_ref)).expanduser()
        if not cv_path.is_absolute():
            cv_path = (paths.ROOT / cv_path).resolve()
        if not cv_path.is_file() or cv_path.stat().st_size == 0:
            problems.append("%s: no CV markdown at %s" % (name, cv_path))
            continue
        if not pdf_ref:
            problems.append("%s: missing `pdf` path (fast apply uploads the PDF)" % name)
            continue
        pdf_path = Path(str(pdf_ref)).expanduser()
        if not pdf_path.is_absolute():
            pdf_path = (paths.ROOT / pdf_path).resolve()
        if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
            problems.append("%s: no CV PDF at %s" % (name, pdf_path))
            continue
        names.append("%s -> %s + %s%s" % (name, cv_path, pdf_path,
                                          (" (%s)" % when) if when else ""))
    if problems:
        return check("cv tracks", "missing", "; ".join(problems),
                     "fix .apply/cv-tracks.yml and put the CV markdown/PDF files under .apply/cv/")
    return check("cv tracks", "ok", "; ".join(names))


def check_applicant_profile() -> dict:
    path = paths.APPLICANT_PATH
    if not path.is_file():
        return check("applicant profile", "missing", "%s absent" % path,
                     "run `python3 scripts/readiness.py --init-apply`, then fill "
                     ".apply/applicant.yml (job-setup helps)")
    try:
        text = path.read_text(encoding="utf-8")
        try:
            import yaml  # type: ignore
            data = yaml.safe_load(text)
        except ImportError:
            data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        return check("applicant profile", "missing", "%s is unreadable: %s"
                     % (path, str(exc)[:120]), "rewrite .apply/applicant.yml as valid YAML/JSON")
    personal = data.get("personal") if isinstance(data, dict) else None
    if not isinstance(personal, dict):
        return check("applicant profile", "missing", "missing `personal:` section",
                     "fill .apply/applicant.yml from config/applicant.example.yml")
    missing = [field for field in ("first_name", "last_name", "email")
               if not str(personal.get(field) or "").strip()]
    work = data.get("work") if isinstance(data, dict) else None
    if isinstance(work, dict) and work.get("currently_employed") is None:
        missing.append("work.currently_employed")
    if missing:
        return check("applicant profile", "missing",
                     "missing required fields: %s" % ", ".join(missing),
                     "fill .apply/applicant.yml including employment facts (job-setup helps)")
    return check("applicant profile", "ok",
                 "%s %s <%s>" % (personal.get("first_name"), personal.get("last_name"),
                                 personal.get("email")))


def check_answers_bank() -> dict:
    path = paths.ANSWERS_PATH
    if not path.is_file():
        return check("answers bank", "missing", "%s absent" % path,
                     "run `python3 scripts/readiness.py --init-apply` (job-setup)")
    try:
        text = path.read_text(encoding="utf-8")
        try:
            import yaml  # type: ignore
            data = yaml.safe_load(text)
        except ImportError:
            data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        return check("answers bank", "missing", "%s is unreadable: %s"
                     % (path, str(exc)[:120]), "rewrite .apply/answers.yml as valid YAML/JSON")
    if isinstance(data, dict):
        entries = data.get("answers")
    elif isinstance(data, list):
        entries = data
    else:
        entries = None
    if not isinstance(entries, list):
        return check("answers bank", "missing", "expected an `answers:` list",
                     "copy config/answers.example.yml to .apply/answers.yml")
    return check("answers bank", "ok", "%d stored answer(s)" % len(entries))


def check_apply_tracker() -> dict:
    path = paths.APPLY_TRACKER_PATH
    if not path.is_file():
        return check("apply tracker", "missing", "%s absent" % path,
                     "run `python3 scripts/apply_tracker.py init`")
    try:
        with path.open("r", encoding="utf-8") as handle:
            header = handle.readline().strip().split("\t")
    except OSError as exc:
        return check("apply tracker", "missing", "unreadable: %s" % exc,
                     "python3 scripts/apply_tracker.py init")
    if "status" not in header or "url" not in header:
        return check("apply tracker", "missing", "tracker header is not valid",
                     "re-init .apply/tracker.tsv with scripts/apply_tracker.py init")
    return check("apply tracker", "ok", str(path))


def check_application_mailbox() -> dict:
    """Optional on-demand status-sync mailbox configured in .apply/email.yml."""
    import status_sync
    status = status_sync.mailbox_status()
    fixes = {
        "no_email": "fill personal.email in .apply/applicant.yml (job-setup helps)",
        "needs_setup": "python3 scripts/status_sync.py configure, then log in via setup",
        "needs_login": "log in to the application mailbox in the persistent browser, then "
                       "python3 scripts/status_sync.py ack-login",
        "needs_url": "python3 scripts/status_sync.py configure --webmail-url URL",
        "email_mismatch": "python3 scripts/status_sync.py configure (applicant email changed)",
    }
    fix = fixes.get(status.get("status"), "python3 scripts/status_sync.py configure")
    if status.get("ready"):
        return check("application mailbox", "ok",
                     "%s · %s (shared browser login acknowledged)"
                     % (status.get("provider") or "webmail", status.get("webmail_url")),
                     stage="status")
    return check("application mailbox", "missing", str(status.get("detail") or "not configured"),
                 fix, stage="status")


def check_acks() -> dict:
    data = paths.load_setup()
    acked = set(data.get("acked") or [])
    missing = [key for key in ("jev-key", "sifter-configured") if key not in acked]
    if missing:
        return check("human setup acks", "missing", "not acknowledged: %s" % ", ".join(missing),
                     "complete the human step, then: python3 scripts/readiness.py --ack <key>")
    return check("human setup acks", "ok", "jev-key + sifter-configured acknowledged")


def workflow_preferences() -> dict:
    """Non-secret workflow switches the orchestrator needs (from .apply/preferences.yml)."""
    try:
        import apply_store
        prefs = apply_store.load_preferences()
    except Exception:
        prefs = {}
    apps = prefs.get("applications") or {}
    status = prefs.get("status") or {}
    try:
        max_concurrent = max(1, int(apps.get("max_concurrent", 5)))
    except (TypeError, ValueError):
        max_concurrent = 5
    return {
        "max_concurrent": max_concurrent,
        "submission_mode": str(apps.get("submission_mode") or "human_only"),
        "effort_checkin": bool(apps.get("effort_checkin", True)),
        "leave_opened_read": bool(status.get("leave_opened_read", False)),
    }


def gather() -> dict:
    config, parser_name = paths.load_config(strict=False)
    checks = {}
    checks["python"] = check_python()
    checks["python yaml"] = check_pyyaml()
    checks["config"] = check_config(parser_name)
    checks["uv"] = check_uv()
    checks["browser-use"] = check_browser_use()
    checks["browser-harness"] = check_browser_harness()
    checks["browser-use skill"] = check_browser_use_skill()
    checks["browser executable"] = check_browser_executable(config)
    checks["display"] = check_display()
    browser_row, cdp = check_browser(config)
    checks["browser"] = browser_row
    extension_row, extension_path, detected = check_extension(config)
    extension_info = extension_details(extension_path, loaded_extensions(config))
    checks["extension"] = extension_row
    checks["extension id"] = check_extension_id(config, detected, extension_path)
    checks["human setup acks"] = check_acks()
    checks["career-ops"] = check_career_ops()
    checks["career-ops skill"] = check_career_ops_skill()
    checks["cv tracks"] = check_cv_tracks()
    checks["applicant profile"] = check_applicant_profile()
    checks["answers bank"] = check_answers_bank()
    checks["apply tracker"] = check_apply_tracker()
    checks["application mailbox"] = check_application_mailbox()

    core = ["config", "python", "python yaml", "uv", "browser-use",
            "browser-harness", "browser-use skill", "browser executable", "display"]
    stage_members = {
        "scrape": [*core, "browser"],
        "screen": [*core, "browser", "extension", "extension id",
                   "human setup acks"],
        "apply": [*core, "browser", "cv tracks", "applicant profile",
                  "answers bank", "apply tracker"],
        "status": [*core, "browser", "application mailbox"],
    }
    stages = {}
    for stage, members in stage_members.items():
        problems = []
        for member in members:
            row = checks[member]
            if member == "human setup acks":
                acked = set((paths.load_setup().get("acked") or []))
                missing = [k for k in ("jev-key", "sifter-configured") if k not in acked]
                if missing:
                    problems.append({"capability": member, "detail": "not acknowledged: "
                                     + ", ".join(missing),
                                     "fix": "complete the human step, then ack it"})
                continue
            if row["status"] != "ok":
                problems.append({"capability": member, "detail": row["detail"],
                                 "fix": row["fix"]})
        stages[stage] = {"ready": not problems, "problems": problems}

    required_stages = ("scrape", "screen", "apply")
    configured = all(stages[stage]["ready"] for stage in required_stages)
    missing_caps = [name for name, row in checks.items()
                    if row["status"] == "missing" and name != "human setup acks"]
    return {
        "configured": configured,
        "required_stages": list(required_stages),
        "optional_stages": ["status"],
        "stages": stages,
        "checks": checks,
        "extension": {
            "path": str(extension_path) if extension_path else None,
            "detected_id": detected,
            "configured_id": str(config["screen"].get("extension_id") or "").strip() or None,
            "version": extension_info.get("version"),
            "source": extension_info.get("source"),
        },
        "missing": missing_caps,
        "cdp_url": cdp,
        "workflow_preferences": workflow_preferences(),
        "next": [row["fix"] for row in checks.values()
                 if row["status"] == "missing" and row.get("fix")],
    }


# --- config mutators --------------------------------------------------------

def init_config() -> dict:
    paths.ensure_home()
    if paths.CONFIG_PATH.exists():
        return {"status": "exists", "config": str(paths.CONFIG_PATH)}
    template = CONFIG_TEMPLATE.read_text(encoding="utf-8")
    paths.CONFIG_PATH.write_text(template, encoding="utf-8")
    return {"status": "created", "config": str(paths.CONFIG_PATH)}


def _patch_config(key: str, value: str) -> None:
    if not paths.CONFIG_PATH.exists():
        init_config()
    text = paths.CONFIG_PATH.read_text(encoding="utf-8")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    pattern = re.compile(r"^(\s*%s:\s*).*$" % re.escape(key), re.M)
    if pattern.search(text):
        updated = pattern.sub(lambda m: '%s"%s"' % (m.group(1), escaped), text, count=1)
    else:
        updated = text.rstrip() + '\n%s: "%s"\n' % (key, escaped)
    paths.CONFIG_PATH.write_text(updated, encoding="utf-8")


def set_extension_dir(path_value: str) -> dict:
    paths.ensure_home()
    resolved = str(Path(path_value).expanduser().resolve())
    _patch_config("extension_dir", resolved)
    return {"status": "updated", "extension_dir": resolved}


def install_extension(archive: str | None = None, checksum: str | None = None) -> dict:
    """Download/verify the latest release and record screen.extension_dir."""
    import sifter_release

    paths.ensure_home()
    try:
        result = sifter_release.install_latest(
            paths.HOME,
            archive=archive,
            checksum=checksum,
            token=os.environ.get("GITHUB_TOKEN") or None,
        )
    except sifter_release.ReleaseError as exc:
        return {
            "status": "blocked",
            "reason": str(exc),
            "fix": "check network access to GitHub releases, set GITHUB_TOKEN if rate-limited, "
                   "or pass --extension-archive <zip> with a SHA256SUMS file beside it",
        }
    if result.get("status") in ("installed", "up_to_date"):
        _patch_config("extension_dir", result["path"])
        result["extension_dir"] = result["path"]
        if result["status"] == "installed":
            result["next"] = (
                "In the persistent browser open chrome://extensions, enable Developer mode, "
                "and Load unpacked -> %s (if updating in place, click Reload instead)"
                % result["path"]
            )
        else:
            result["next"] = (
                "Latest version is already installed at %s; load it unpacked once or click "
                "Reload if you just updated it" % result["path"]
            )
    return result


def init_apply_layout(migrate_sift: bool = False) -> dict:
    import apply_store
    return apply_store.init_apply(migrate_sift=migrate_sift)


def use_detected_extension_id() -> dict:
    config, _ = paths.load_config(strict=False)
    path = find_extension(config)
    detected = detect_extension_id(config, path)
    if not detected:
        return {"status": "blocked", "reason": "no loaded URL Sifter extension detected in "
                                               "the persistent profile"}
    _patch_config("extension_id", detected)
    return {"status": "updated", "extension_id": detected}


def main() -> int:
    parser = argparse.ArgumentParser(description="Readiness and setup helper.")
    parser.add_argument("--stage", choices=["all", "scrape", "screen", "apply", "status"],
                        default="all")
    parser.add_argument("--ack", help="record a completed human step (jev-key, sifter-configured)")
    parser.add_argument("--init-config", action="store_true", help="copy config template to .sift/config.yml")
    parser.add_argument("--init-apply", action="store_true",
                        help="create .apply layout/config files (copies CV tracks from .sift if present)")
    parser.add_argument("--migrate-sift-cv", action="store_true",
                        help="with --init-apply: copy CV files/tracks from .sift/ into .apply/")
    parser.add_argument("--set-extension-dir", help="record the URL Sifter extension directory")
    parser.add_argument("--install-extension", action="store_true",
                        help="download/verify the latest public URL Sifter release into .sift/")
    parser.add_argument("--extension-archive",
                        help="with --install-extension: install this local zip instead of downloading")
    parser.add_argument("--extension-checksum",
                        help="with --install-extension --extension-archive: expected SHA-256")
    parser.add_argument("--use-detected-extension-id", action="store_true",
                        help="record the extension id found in the persistent profile")
    args = parser.parse_args()

    if args.init_config:
        print(json.dumps(init_config(), indent=2))
        return 0
    if args.init_apply:
        print(json.dumps(init_apply_layout(migrate_sift=args.migrate_sift_cv), indent=2))
        return 0
    if args.set_extension_dir:
        print(json.dumps(set_extension_dir(args.set_extension_dir), indent=2))
        return 0
    if args.install_extension:
        result = install_extension(args.extension_archive, args.extension_checksum)
        print(json.dumps(result, indent=2))
        return 0 if result.get("status") in ("installed", "up_to_date") else 1
    if args.use_detected_extension_id:
        result = use_detected_extension_id()
        print(json.dumps(result, indent=2))
        return 0 if result.get("status") == "updated" else 1
    if args.ack:
        acked = paths.ack(args.ack)
        print(json.dumps({"status": "acknowledged", "key": args.ack, "acked": acked}, indent=2))
        return 0

    report = gather()
    if args.stage != "all":
        report["requested_stage"] = args.stage
        report["ready"] = report["stages"][args.stage]["ready"]
        report["requested_problems"] = report["stages"][args.stage]["problems"]
    else:
        report["ready"] = report["configured"]
    print(json.dumps(report, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
