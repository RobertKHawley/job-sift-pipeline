#!/usr/bin/env python3
"""Report whether this repository is configured and ready per stage.

    python3 scripts/readiness.py                     # full JSON, exit 0 only when configured
    python3 scripts/readiness.py --stage screen      # exit 0 only when screening is ready
    python3 scripts/readiness.py --ack jev-key       # record a human-completed step
    python3 scripts/readiness.py --ack sifter-configured
    python3 scripts/readiness.py --init-config       # copy config/config.example.yml
    python3 scripts/readiness.py --set-extension-dir /path/to/URL-sifter/dist/chrome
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


def check_config(parser_name: str) -> dict:
    if parser_name == "defaults":
        return check("config", "missing", "%s absent" % paths.CONFIG_PATH,
                     "python3 scripts/readiness.py --init-config")
    if parser_name == "unreadable":
        return check("config", "missing", "%s is YAML and PyYAML is not installed"
                     % paths.CONFIG_PATH, "pip install pyyaml, or rewrite it as JSON")
    return check("config", "ok", "%s (%s)" % (paths.CONFIG_PATH, parser_name))


def check_browser_use() -> dict:
    found = shutil.which("browser-use")
    if not found:
        return check("browser-use", "missing", "not on PATH",
                     "uv tool install browser-use==%s" % BROWSER_USE_PIN)
    version = None
    try:
        out = subprocess.run([found, "--version"], capture_output=True, text=True,
                             timeout=15).stdout.strip()
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
        if match:
            version = ".".join(match.groups())
    except (OSError, subprocess.SubprocessError):
        pass
    detail = "%s · %s" % (version or "version unknown", found)
    return check("browser-use", "ok", detail)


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
    for base in (paths.ROOT / "URL-sifter", paths.ROOT.parent / "URL-sifter"):
        built = base / "dist" / "chrome"
        if built.is_dir():
            return built
        if (base / "manifest.json").is_file():
            return base
    return None


def detect_extension_id(config: dict, extension_dir: Path | None) -> str | None:
    if extension_dir is None:
        return None
    prefs = browser.profile_dir(config) / "Default" / "Preferences"
    if not prefs.is_file():
        return None
    wanted = {str(extension_dir).rstrip("/"), str(extension_dir.parent).rstrip("/")}
    try:
        data = json.loads(prefs.read_text(encoding="utf-8"))
        settings = data.get("extensions", {}).get("settings", {})
    except (ValueError, OSError):
        return None
    for ext_id, entry in settings.items():
        if not isinstance(entry, dict):
            continue
        entry_path = str(entry.get("path") or "").rstrip("/")
        if entry_path in wanted:
            return ext_id
        manifest = entry.get("manifest") or {}
        if str(manifest.get("name") or "") == "URL Sifter":
            return ext_id
    return None


def check_extension(config: dict) -> tuple[dict, Path | None, str | None]:
    path = find_extension(config)
    if path is None or not path.is_dir():
        return check(
            "extension", "missing", "URL Sifter build not found",
            "build URL Sifter (npm install && npm run build), set screen.extension_dir "
            "in .sift/config.yml, load dist/chrome unpacked in the persistent browser",
        ), None, None
    manifest = path / "manifest.json"
    name, version = "URL Sifter", "?"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            name = str(data.get("name") or name)
            version = str(data.get("version") or version)
        except (ValueError, OSError):
            pass
    detected = detect_extension_id(config, path)
    if detected is None:
        return check(
            "extension", "missing",
            "%s %s built at %s but not loaded in the persistent profile" % (name, version, path),
            "in the persistent browser open chrome://extensions, enable Developer mode, "
            "Load unpacked -> %s" % path,
        ), path, None
    return check("extension", "ok", "%s %s · %s" % (name, version, path)), path, detected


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
    root = paths.CAREER_OPS_DIR
    needed = [root / "AGENTS.md", root / "modes", root / ".agents" / "skills" / "career-ops" / "SKILL.md"]
    if not all(path.exists() for path in needed):
        return check(
            "career-ops", "missing", "%s is not initialised" % root,
            "run `npx @santifer/career-ops init` from the repository root "
            "(job-setup asks before downloading), then npm install and onboarding",
        )
    doctor = root / "doctor.mjs"
    if not doctor.is_file():
        return check("career-ops", "missing", "doctor.mjs absent in %s" % root,
                     "re-init career-ops in ./career-ops")
    try:
        proc = subprocess.run(
            ["node", "doctor.mjs", "--json", "--cli", "opencode"],
            cwd=str(root), capture_output=True, text=True, timeout=45,
        )
        data = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return check("career-ops", "missing", "career-ops doctor failed: %s" % str(exc)[:160],
                     "cd career-ops && node doctor.mjs --json --cli opencode")
    if data.get("dataRootError"):
        return check("career-ops", "missing", "career-ops refused its data root: %s"
                     % str(data["dataRootError"])[:200], "fix the data root, then re-run doctor")
    if data.get("onboardingNeeded"):
        missing = ", ".join(data.get("missing") or ["onboarding"])
        return check("career-ops", "missing", "career-ops onboarding needed: %s" % missing,
                     "run the career-ops first-run onboarding via the career-ops skill "
                     "(job-setup guides the human)")
    skill_ok = (root / ".agents" / "skills" / "career-ops" / "SKILL.md").is_file()
    return check("career-ops", "ok",
                 "initialised at %s · onboarding complete · skill %s"
                 % (root, "present" if skill_ok else "missing"))


def check_career_ops_skill() -> dict:
    skill = paths.CAREER_OPS_DIR / ".agents" / "skills" / "career-ops" / "SKILL.md"
    if skill.is_file():
        return check("career-ops skill", "ok", str(skill))
    return check("career-ops skill", "missing", "career-ops skill not installed",
                 "initialise career-ops in ./career-ops")


def check_cv_tracks() -> dict:
    path = paths.HOME / "cv-tracks.yml"
    if not path.is_file():
        return check(
            "cv tracks", "missing", "%s absent" % path,
            "copy config/cv-tracks.example.yml to .sift/cv-tracks.yml, add each CV "
            "track and put the CV files under .sift/cv/ (job-setup guides the human)",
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
                     "rewrite .sift/cv-tracks.yml as valid YAML/JSON")
    tracks = data.get("tracks") if isinstance(data, dict) else None
    if not isinstance(tracks, dict) or not tracks:
        return check("cv tracks", "missing", "%s has no `tracks:` mapping" % path,
                     "add at least one track with `cv:` and `when:`")
    problems = []
    names = []
    for name, spec in tracks.items():
        if isinstance(spec, str):
            cv_ref, when = spec, ""
        elif isinstance(spec, dict):
            cv_ref = spec.get("cv") or spec.get("path")
            when = spec.get("when") or spec.get("roles") or ""
        else:
            problems.append("%s: invalid track entry" % name)
            continue
        if not cv_ref:
            problems.append("%s: missing `cv` path" % name)
            continue
        cv_path = Path(str(cv_ref)).expanduser()
        if not cv_path.is_absolute():
            cv_path = (paths.ROOT / cv_path).resolve()
        if not cv_path.is_file():
            problems.append("%s: no CV file at %s" % (name, cv_path))
            continue
        if cv_path.stat().st_size == 0:
            problems.append("%s: CV file is empty at %s" % (name, cv_path))
            continue
        names.append("%s -> %s%s" % (name, cv_path, (" (%s)" % when) if when else ""))
    if problems:
        return check("cv tracks", "missing", "; ".join(problems),
                     "fix .sift/cv-tracks.yml and put the CV files under .sift/cv/")
    return check("cv tracks", "ok", "; ".join(names))


def check_acks() -> dict:
    data = paths.load_setup()
    acked = set(data.get("acked") or [])
    missing = [key for key in ("jev-key", "sifter-configured") if key not in acked]
    if missing:
        return check("human setup acks", "missing", "not acknowledged: %s" % ", ".join(missing),
                     "complete the human step, then: python3 scripts/readiness.py --ack <key>")
    return check("human setup acks", "ok", "jev-key + sifter-configured acknowledged")


def gather() -> dict:
    config, parser_name = paths.load_config(strict=False)
    checks = {}
    checks["python"] = check_python()
    checks["config"] = check_config(parser_name)
    checks["browser-use"] = check_browser_use()
    checks["browser-use skill"] = check_browser_use_skill()
    checks["display"] = check_display()
    browser_row, cdp = check_browser(config)
    checks["browser"] = browser_row
    extension_row, extension_path, detected = check_extension(config)
    checks["extension"] = extension_row
    checks["extension id"] = check_extension_id(config, detected, extension_path)
    checks["human setup acks"] = check_acks()
    checks["career-ops"] = check_career_ops()
    checks["career-ops skill"] = check_career_ops_skill()
    checks["cv tracks"] = check_cv_tracks()

    stage_members = {
        "scrape": ["config", "python", "browser-use", "browser-use skill",
                   "display", "browser"],
        "screen": ["config", "python", "browser-use", "browser-use skill",
                   "display", "browser", "extension", "extension id",
                   "human setup acks"],
        "apply": ["config", "python", "browser-use skill", "display", "browser",
                  "career-ops", "career-ops skill", "cv tracks"],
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

    configured = all(stage["ready"] for stage in stages.values())
    missing_caps = [name for name, row in checks.items()
                    if row["status"] == "missing" and name != "human setup acks"]
    return {
        "configured": configured,
        "stages": stages,
        "checks": checks,
        "extension": {
            "path": str(extension_path) if extension_path else None,
            "detected_id": detected,
            "configured_id": str(config["screen"].get("extension_id") or "").strip() or None,
        },
        "missing": missing_caps,
        "cdp_url": cdp,
        "next": [row["fix"] for row in checks.values()
                 if row["status"] != "ok" and row.get("fix")],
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
    parser.add_argument("--stage", choices=["all", "scrape", "screen", "apply"], default="all")
    parser.add_argument("--ack", help="record a completed human step (jev-key, sifter-configured)")
    parser.add_argument("--init-config", action="store_true", help="copy config template to .sift/config.yml")
    parser.add_argument("--set-extension-dir", help="record the built URL Sifter directory")
    parser.add_argument("--use-detected-extension-id", action="store_true",
                        help="record the extension id found in the persistent profile")
    args = parser.parse_args()

    if args.init_config:
        print(json.dumps(init_config(), indent=2))
        return 0
    if args.set_extension_dir:
        print(json.dumps(set_extension_dir(args.set_extension_dir), indent=2))
        return 0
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
