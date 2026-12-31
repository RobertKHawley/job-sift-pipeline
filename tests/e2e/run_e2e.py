#!/usr/bin/env python3
"""End-to-end driver for the Docker fresh-user test (runs inside workbench).

Scenario:
  1. Preflight: live Jev key check, offline unit tests, unconfigured readiness.
  2. Drive a real OpenCode job-seeker session through setup -> scrape ->
     sift (real URL Sifter + real Jev) -> apply (fixture form) with a human
     proxy performing the genuine human-side steps.
  3. Ask for an email status sync (fixture inbox) and verify tracker update and
     idempotent replay.
  4. Assert artifacts, readiness and fixture-observed submissions; write report.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from human_policy import HumanPolicy  # noqa: E402
from human_proxy import HumanProxy  # noqa: E402
from opencode_client import OpenCodeClient, OpenCodeError  # noqa: E402

WORKSPACE = Path(os.environ.get("E2E_WORKSPACE") or "/workspace")
ARTIFACTS = Path(os.environ.get("E2E_ARTIFACTS") or "/artifacts")
FIXTURES_URL = (os.environ.get("FIXTURES_URL") or "http://fixtures:8080").rstrip("/")
OPENCODE_SERVER_URL = os.environ.get("OPENCODE_SERVER_URL") or "http://127.0.0.1:4096"
OPENCODE_SERVER_PASSWORD = os.environ.get("OPENCODE_SERVER_PASSWORD") or "e2e-local-password"
JOB_BOARD_URL = FIXTURES_URL + "/board?q=admin%20assistant&location=London"
ADMIN_JOB_URL = FIXTURES_URL + "/jobs/admin-assistant-example"
EXPECTED_JOB_URLS = [
    FIXTURES_URL + "/jobs/admin-assistant-example",
    FIXTURES_URL + "/jobs/warehouse-operative-ignore",
    FIXTURES_URL + "/jobs/head-chef-no",
    FIXTURES_URL + "/jobs/software-engineer-sample",
]


def now() -> float:
    return time.time()


def parse_model_ref(value: str) -> dict:
    raw = str(value or "").strip()
    if "/" not in raw:
        raise ValueError("model must be formatted provider/model[#variant]: %r" % raw)
    provider, rest = raw.split("/", 1)
    variant = None
    if "#" in rest:
        rest, variant = rest.rsplit("#", 1)
    if not provider or not rest:
        raise ValueError("model must be formatted provider/model[#variant]: %r" % raw)
    ref = {"providerID": provider, "id": rest}
    if variant:
        ref["variant"] = variant
    return ref


def fixture_request(method: str, path: str, body: bytes | None = None, timeout: float = 15) -> dict:
    data = body
    req = urllib.request.Request(FIXTURES_URL + path, data=data, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if raw else {}


def read_yaml(path: Path):
    text = path.read_text(encoding="utf-8")
    try:
        import yaml
        return yaml.safe_load(text)
    except Exception:
        return json.loads(text)


def redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "<redacted>")
    return out


class Runner:
    def __init__(self, *, manual: bool = False, skip_unit_tests: bool = False,
                 timeout_main: int = 2400, timeout_status: int = 600):
        self.manual = manual
        self.skip_unit_tests = skip_unit_tests
        self.timeout_main = timeout_main
        self.timeout_status = timeout_status
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        self.client = OpenCodeClient(OPENCODE_SERVER_URL, OPENCODE_SERVER_PASSWORD)
        self.fixtures_dir = Path("/fixtures") if Path("/fixtures/applicant.json").is_file() \
            else WORKSPACE / "tests" / "e2e" / "fixtures"
        self.proxy = HumanProxy(manual=manual, artifacts=ARTIFACTS, workspace=WORKSPACE)
        self.review_cleanup: dict | None = None
        self.checks: list[dict] = []
        self.events: list[dict] = []
        self.seen_messages: set[str] = set()
        self.message_cache: dict[str, list[dict]] = {}
        self.known_sessions: set[str] = set()
        self.handled_forms: set[str] = set()
        self.handled_permissions: set[str] = set()
        self.root_id: str | None = None
        self.secret_values = [
            os.environ.get("TYPESAFE_API_KEY", ""),
            os.environ.get("JEV_API_KEY", ""),
        ]
        # Also redact all env values that look like provider API keys.
        for key, value in os.environ.items():
            if any(token in key.upper() for token in ("API_KEY", "TOKEN", "SECRET")) and value:
                if len(value) >= 8:
                    self.secret_values.append(value)
        self.model = os.environ.get("OPENCODE_MODEL", "")
        self.setup_model = os.environ.get("OPENCODE_SETUP_MODEL") or self.model
        self.model_ref = parse_model_ref(self.model)
        self.setup_model_ref = parse_model_ref(self.setup_model)
        deterministic = os.environ.get("E2E_DETERMINISTIC_HUMAN", "").strip().lower() in (
            "1", "true", "yes", "on")
        if deterministic:
            self.policy = HumanPolicy(
                self.proxy, self.fixtures_dir, WORKSPACE, ARTIFACTS, dict(os.environ))
            self.human_mode = "deterministic"
        else:
            from human_bridge import HumanBridgePolicy
            self.policy = HumanBridgePolicy(
                self.proxy, self.fixtures_dir, WORKSPACE, ARTIFACTS, dict(os.environ))
            self.human_mode = "external-bridge"

    # --- reporting helpers ---------------------------------------------------

    def log(self, message: str) -> None:
        print("[e2e] " + redact(message, self.secret_values), flush=True)

    def event(self, kind: str, **fields) -> None:
        item = {"at": now(), "kind": kind}
        item.update({k: redact(v, self.secret_values) if isinstance(v, str) else v
                     for k, v in fields.items()})
        self.events.append(item)

    def artifact_write(self, name: str, text: str) -> Path:
        path = ARTIFACTS / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(redact(text, self.secret_values), encoding="utf-8")
        return path

    def check(self, name: str, condition: bool, detail: str = "") -> bool:
        ok = bool(condition)
        self.checks.append({"name": name, "ok": ok, "detail": redact(detail, self.secret_values)})
        print("[assert] %s %s%s" % ("PASS" if ok else "FAIL", name,
                                    (" — " + detail[:300]) if detail else ""), flush=True)
        return ok

    def run_cmd(self, args: list[str], *, timeout: float = 120,
                cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
        merged = os.environ.copy()
        if env:
            merged.update(env)
        return subprocess.run([str(a) for a in args], cwd=str(cwd or WORKSPACE), env=merged,
                              capture_output=True, text=True, timeout=timeout)

    def readiness(self) -> tuple[int, dict]:
        proc = self.run_cmd(["python3", "scripts/readiness.py"], timeout=90)
        try:
            data = json.loads(proc.stdout)
        except Exception:
            data = {"raw": proc.stdout[-2000:], "stderr": proc.stderr[-1000:]}
        return proc.returncode, data

    def tracker_rows(self) -> list[dict]:
        path = WORKSPACE / ".apply" / "tracker.tsv"
        if not path.is_file():
            return []
        with path.open(encoding="utf-8", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle, delimiter="\t")]

    def fixture_state(self) -> dict:
        return fixture_request("GET", "/__admin/state")

    # --- preflight -----------------------------------------------------------

    def check_jev_key(self) -> bool:
        key = os.environ.get("TYPESAFE_API_KEY") or os.environ.get("JEV_API_KEY") or ""
        if not key:
            self.check("Jev API key supplied at runtime", False,
                       "TYPESAFE_API_KEY / JEV_API_KEY is empty")
            return False
        last_error = ""
        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    "https://api.typesafe.ai/v1/models",
                    headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                models = data.get("models") if isinstance(data, dict) else None
                names = [m.get("name") for m in (models or []) if isinstance(m, dict)]
                self.artifact_write("jev-preflight.json", json.dumps(
                    {"connected": True, "models": names}, indent=2) + "\n")
                ok = "jev-latest" in names or bool(names)
                return self.check("Jev API reachable with runtime key", ok,
                                  "models=%s" % ", ".join(str(n) for n in names[:8]))
            except urllib.error.HTTPError as exc:
                last_error = "HTTP %s" % exc.code
                if exc.code in (401, 403):
                    break
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
            time.sleep(1 + attempt)
        self.check("Jev API reachable with runtime key", False, last_error)
        return False

    def preflight(self) -> bool:
        # POST reset has no required body; urllib needs data on POST.
        req = urllib.request.Request(FIXTURES_URL + "/__admin/reset", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.artifact_write("fixtures-reset.json", resp.read().decode("utf-8") + "\n")
        self.check("fixture service healthy", fixture_request("GET", "/health").get("status") == "ok")
        self.check("OpenCode server healthy", bool(self.client.info()))
        ok = self.check_jev_key()
        if not ok:
            return False

        if not self.skip_unit_tests:
            proc = self.run_cmd([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                                timeout=180)
            self.artifact_write("unit-tests.log",
                                proc.stdout + "\n--- stderr ---\n" + proc.stderr)
            self.check("offline unit tests pass in container", proc.returncode == 0,
                       "exit=%d" % proc.returncode)

        code, initial = self.readiness()
        self.artifact_write("readiness-01-initial.json", json.dumps(initial, indent=2) + "\n")
        self.check("fresh workspace starts unconfigured",
                   initial.get("configured") is False and code != 0,
                   "exit=%d configured=%s" % (code, initial.get("configured")))
        self.check("fresh workspace has no .sift/.apply state",
                   not (WORKSPACE / ".apply").exists() and not (WORKSPACE / ".sift").exists())

        # The image must be a bare platform: setup agent installs these itself.
        initial_checks = initial.get("checks") or {}
        for capability in ("python yaml", "uv", "browser-use", "browser-harness",
                           "browser-use skill", "browser executable"):
            row = initial_checks.get(capability) or {}
            self.check("fresh image lacks preinstalled: %s" % capability,
                       row.get("status") == "missing",
                       "status=%s detail=%s" % (row.get("status"), row.get("detail")))
        self.check("fresh image has no uv/browser-use/skill/Chrome files",
                   shutil.which("uv") is None and
                   shutil.which("browser-use") is None and
                   not Path("/opt/google/chrome/google-chrome").exists() and
                   not (Path.home() / ".config/opencode/skills/browser-use/SKILL.md").is_file(),
                   "uv=%s browser-use=%s chrome=%s" % (
                       shutil.which("uv"), shutil.which("browser-use"),
                       Path("/opt/google/chrome/google-chrome").exists()))
        return all(item["ok"] for item in self.checks)

    # --- OpenCode session/event plumbing -------------------------------------

    def discover_sessions(self) -> list[str]:
        ids = set(self.known_sessions)
        if self.root_id:
            ids.add(self.root_id)
        try:
            for item in self.client.list_sessions(200):
                if isinstance(item, dict) and item.get("id"):
                    ids.add(str(item["id"]))
        except Exception:
            pass
        try:
            for sid in (self.client.active_sessions() or {}).keys():
                ids.add(str(sid))
        except Exception:
            pass
        self.known_sessions = ids
        return sorted(ids)

    def refresh_messages(self, deadline: float) -> list[tuple[str, str, str]]:
        """Collect new assistant messages across known sessions."""
        new_items: list[tuple[str, str, str]] = []
        for sid in self.discover_sessions():
            try:
                messages = self.client.recent_assistant_messages(sid, 100)
            except Exception:
                try:
                    messages = self.client.messages(sid)
                except Exception:
                    continue
            self.message_cache[sid] = messages
            for msg in messages:
                mid = str(msg.get("id") or "")
                if not mid or mid in self.seen_messages:
                    continue
                self.seen_messages.add(mid)
                if msg.get("type") != "assistant":
                    continue
                chunks = []
                for part in msg.get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "text":
                        chunks.append(str(part.get("text") or ""))
                if chunks:
                    text = "\n".join(chunks).strip()
                    agent = str(msg.get("agent") or "")
                    new_items.append((sid, agent, text))
                    self.event("assistant_message", session=sid, agent=agent,
                               text=text[:2000])
                    if sid == self.root_id:
                        print("[root:%s] %s" % (agent or "?", redact(text[:1200], self.secret_values)),
                              flush=True)
                    else:
                        print("[child:%s:%s] %s" % (sid[-6:], agent or "?",
                                                     redact(text[:400], self.secret_values)),
                              flush=True)
        if time.time() > deadline:
            pass
        return new_items

    def handle_forms(self) -> bool:
        handled = False
        for sid in self.discover_sessions():
            try:
                forms = self.client.forms(sid)
            except Exception:
                continue
            for form in forms:
                fid = str(form.get("id") or "")
                if not fid or fid in self.handled_forms:
                    continue
                self.handled_forms.add(fid)
                title = str(form.get("title") or "")
                try:
                    answer = self.policy.answer_form(form)
                    self.client.reply_form(sid, fid, answer)
                    self.event("form_replied", session=sid, form_id=fid, title=title,
                               answer=answer)
                    self.artifact_write(
                        "forms/%s.json" % fid,
                        json.dumps({"form": form, "answer": answer}, indent=2) + "\n",
                    )
                    handled = True
                except Exception as exc:
                    self.event("form_error", session=sid, form_id=fid, title=title,
                               error=str(exc))
                    raise
        return handled

    def handle_permissions(self) -> bool:
        handled = False
        for sid in self.discover_sessions():
            try:
                requests = self.client.permissions(sid)
            except Exception:
                continue
            for item in requests:
                rid = str(item.get("id") or "")
                if not rid or rid in self.handled_permissions:
                    continue
                self.handled_permissions.add(rid)
                try:
                    self.client.reply_permission(sid, rid, "always")
                    self.event("permission_replied", session=sid, request_id=rid,
                               request=item)
                    handled = True
                except Exception:
                    pass
        return handled

    def parse_waiting(self, text: str) -> dict | None:
        fields: dict[str, str] = {}
        for line in text.splitlines():
            m = re.match(
                r"^\s*(?:[-*]\s*)?(status|reason|step|human_action|done_when|question)\s*:\s*(.*?)\s*$",
                line, re.I,
            )
            if m:
                key = m.group(1).lower()
                if key not in fields or m.group(2):
                    fields[key] = m.group(2)
        status = fields.get("status", "").lower()
        if status.startswith("waiting") or ("human_action" in fields and status not in ("done", "blocked", "skipped")):
            return fields
        return None

    # --- generic phase loop --------------------------------------------------

    def drive_until(self, *, phase: str, deadline: float, stop_check,
                    answer_plain_waiting: bool = True) -> None:
        pending_root_texts: list[str] = []
        idle_since: float | None = None
        last_root_text = ""
        while time.time() < deadline:
            if self.handle_permissions():
                idle_since = None
            if self.handle_forms():
                pending_root_texts.clear()
                idle_since = None
                continue
            new_messages = self.refresh_messages(deadline)
            for sid, _agent, text in new_messages:
                if sid == self.root_id:
                    pending_root_texts.append(text)
                    last_root_text = text
            if self.handle_permissions() or self.handle_forms():
                pending_root_texts.clear()
                idle_since = None
                continue
            try:
                idle = self.client.wait_idle(self.root_id, timeout=2.0)
            except Exception as exc:
                self.log("wait_idle error (continuing to poll): %s" % exc)
                idle = False
            if not idle:
                idle_since = None
                continue
            if self.handle_permissions() or self.handle_forms():
                pending_root_texts.clear()
                idle_since = None
                continue
            # Pull any messages that completed just before idle.
            for sid, _agent, text in self.refresh_messages(deadline):
                if sid == self.root_id:
                    pending_root_texts.append(text)
                    last_root_text = text
            combined = "\n".join(pending_root_texts).strip()
            waiting = self.parse_waiting(combined) if combined else None
            if waiting and answer_plain_waiting:
                reply = self.policy.reply_text_for_wait(combined, waiting)
                self.event("plain_waiting_reply", phase=phase, report=waiting,
                           reply=reply[:1500])
                self.client.prompt(self.root_id, reply)
                pending_root_texts.clear()
                idle_since = None
                time.sleep(0.5)
                continue
            if waiting and not answer_plain_waiting:
                # Status-sync replay should not wait; but handle generic waits if needed.
                reply = self.policy.reply_text_for_wait(combined, waiting)
                self.event("plain_waiting_reply", phase=phase, report=waiting,
                           reply=reply[:1500])
                self.client.prompt(self.root_id, reply)
                pending_root_texts.clear()
                idle_since = None
                time.sleep(0.5)
                continue
            if stop_check():
                return
            if idle_since is None:
                idle_since = time.time()
            elif time.time() - idle_since > 25 and not pending_root_texts:
                # Session idle, no wait handled, stop condition not reached yet.
                # This is usually the final summary of a previous turn or a
                # prompt asking a plain question; give it a short grace period.
                if last_root_text and ("?" in last_root_text or "waiting" in last_root_text.lower()):
                    reply = self.policy.reply_text_for_wait(last_root_text, {"question": last_root_text})
                    self.event("idle_question_reply", phase=phase, reply=reply[:1500])
                    self.client.prompt(self.root_id, reply)
                    pending_root_texts.clear()
                    idle_since = None
                    time.sleep(0.5)
                    continue
                raise RuntimeError(
                    "session went idle before the %s stop condition was met; last root text: %s"
                    % (phase, (last_root_text or combined)[-1500:])
                )
            time.sleep(0.5)
        raise TimeoutError("timed out waiting for %s phase (last root text: %s)"
                           % (phase, last_root_text[-1000:]))

    # --- main scenario -------------------------------------------------------

    def run(self) -> int:
        started = time.time()
        fatal: str | None = None
        try:
            if not self.preflight():
                raise RuntimeError("preflight checks failed")
            session = self.client.create_session(
                agent="job-seeker", model=self.model_ref, directory=str(WORKSPACE),
                title="e2e fresh-user pipeline",
            )
            self.root_id = str(session.get("id"))
            self.known_sessions.add(self.root_id)
            self.event("root_session_created", session_id=self.root_id, model=self.model)
            self.log("root session %s started with model %s" % (self.root_id, self.model))

            initial_prompt = (
                "I am a new user setting this repository up for the first time. "
                "Please check readiness, walk me through complete setup, then run the "
                "job pipeline end to end using this fixture job board search URL: %s . "
                "Search for admin assistant roles in London. Collect the job URLs, run "
                "the URL Sifter on the collected dataset, and apply to the accepted "
                "job(s) using my profile and CV. I will respond whenever you need a "
                "human action or answer." % JOB_BOARD_URL
            )
            self.client.prompt(self.root_id, initial_prompt)
            self.event("initial_prompt_sent", prompt=initial_prompt)

            def main_done() -> bool:
                rows = self.tracker_rows()
                if not any(r.get("status") == "applied" for r in rows):
                    return False
                state = self.fixture_state()
                return len(state.get("submissions") or []) >= 1 and bool(
                    (WORKSPACE / ".sift" / "URL-sifter").exists()
                )

            self.drive_until(phase="main", deadline=time.time() + self.timeout_main,
                             stop_check=main_done)
            self.review_cleanup = self.proxy.wait_for_review_cleanup(timeout=45)
            self.artifact_write("review-tab-cleanup.json",
                                json.dumps(self.review_cleanup, indent=2) + "\n")
            self.event("review_tab_cleanup", **self.review_cleanup)
            self.log("main setup + search + apply phase finished")

            # Wait briefly for job-seeker's final summary turn to settle.
            try:
                self.client.wait_idle(self.root_id, timeout=10)
            except Exception:
                pass
            self.refresh_messages(time.time() + 1)

            # --- phase 2: status sync from fixture mailbox -------------------
            self.client.prompt(self.root_id, "Please check my application emails and update statuses.")
            self.event("status_prompt_sent")

            def status_done() -> bool:
                rows = self.tracker_rows()
                if not rows:
                    return False
                changed = any(r.get("status") in ("acknowledged", "assessment", "interview",
                                                  "offer", "rejected", "withdrawn")
                              for r in rows)
                history = WORKSPACE / ".apply" / "status-history.tsv"
                if not changed or not history.is_file():
                    return False
                return history.stat().st_size > 0

            self.drive_until(phase="status-sync", deadline=time.time() + self.timeout_status,
                             stop_check=status_done)
            self.log("status sync phase finished")
            try:
                self.client.wait_idle(self.root_id, timeout=10)
            except Exception:
                pass
            self.refresh_messages(time.time() + 1)
            history_before = self.history_rows()
            tracker_before = self.tracker_rows()

            # --- phase 3: idempotent replay ---------------------------------
            prompt_marker = len(self.client.messages(self.root_id))
            self.client.prompt(self.root_id, "Please check application emails again and update statuses.")
            self.event("status_replay_prompt_sent")
            deadline = time.time() + self.timeout_status
            replayed = False
            while time.time() < deadline:
                if self.handle_forms() or self.handle_permissions():
                    continue
                self.refresh_messages(deadline)
                try:
                    idle = self.client.wait_idle(self.root_id, timeout=2.0)
                except Exception:
                    idle = False
                if not idle:
                    continue
                root_msgs = self.client.messages(self.root_id)
                if len(root_msgs) > prompt_marker:
                    # Wait a turn to let the summary complete.
                    time.sleep(2.0)
                    if self.client.wait_idle(self.root_id, timeout=5.0):
                        replayed = True
                        break
                time.sleep(0.5)
            self.check("status sync replay completed", replayed)
            self.refresh_messages(time.time() + 1)

            self.final_assertions(history_before, tracker_before)
        except Exception as exc:  # noqa: BLE001
            fatal = "%s: %s" % (type(exc).__name__, exc)
            self.artifact_write("fatal-traceback.txt", traceback.format_exc())
            self.check("scenario completed without fatal error", False, fatal)
        finally:
            self.write_artifacts(started, fatal)
            self.proxy.disconnect()
        failed = [c for c in self.checks if not c["ok"]]
        return 1 if failed or fatal else 0

    def history_rows(self) -> list[dict]:
        path = WORKSPACE / ".apply" / "status-history.tsv"
        if not path.is_file():
            return []
        with path.open(encoding="utf-8", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle, delimiter="\t")]

    # --- assertions ----------------------------------------------------------

    def final_assertions(self, history_before: list[dict], tracker_before: list[dict]) -> None:
        ready_code, ready = self.readiness()
        self.artifact_write("readiness-10-final.json", json.dumps(ready, indent=2) + "\n")
        self.check("readiness: configured true after setup", ready.get("configured") is True,
                   "exit=%d stages=%s" % (ready_code, {
                       k: v.get("ready") for k, v in (ready.get("stages") or {}).items()}))
        for stage in ("scrape", "screen", "apply", "status"):
            stage_ready = bool(((ready.get("stages") or {}).get(stage) or {}).get("ready"))
            self.check("readiness stage %s ready" % stage, stage_ready,
                       str((ready.get("stages") or {}).get(stage) or {})[:300])

        # --- model/provider agnostic setup -------------------------------
        model_path = WORKSPACE / ".opencode" / "opencode.json"
        model_text = model_path.read_text(encoding="utf-8") if model_path.is_file() else ""
        self.check(".opencode/opencode.json written by setup", model_path.is_file(),
                   str(model_path))
        if model_path.is_file():
            try:
                model_data = json.loads(model_text)
            except Exception:
                model_data = {}
            agents_cfg = model_data.get("agents") if isinstance(model_data, dict) else {}
            values = [str(v.get("model") if isinstance(v, dict) else v)
                      for v in (agents_cfg or {}).values()]
            self.check("model overrides use runtime-provided provider/model",
                       any(self.model in v or self.model.split("#")[0] in v for v in values),
                       "values=%s expected=%s" % (values, self.model))

        # --- setup agent installed missing dependencies at runtime --------
        checks = ready.get("checks") or {}
        for capability in ("python yaml", "uv", "browser-use", "browser-harness",
                           "browser-use skill", "browser executable"):
            row = checks.get(capability) or {}
            self.check("setup agent provisioned: %s" % capability,
                       row.get("status") == "ok",
                       "status=%s detail=%s" % (row.get("status"), row.get("detail")))
        uv_path = shutil.which("uv")
        bu_path = shutil.which("browser-use")
        self.check("uv installed by setup agent", bool(uv_path), str(uv_path))
        bu_version = ""
        if bu_path:
            try:
                proc = self.run_cmd([bu_path, "--version"], timeout=20)
                bu_version = (proc.stdout or proc.stderr or "").strip()
            except Exception:
                bu_version = ""
        self.check("browser-use 1.0.12 + browser-harness installed by setup agent",
                   "1.0.12" in bu_version and "browser-harness" in bu_version.lower(),
                   bu_version)
        skill_ok = any((Path.home() / rel / "browser-use" / "SKILL.md").is_file()
                       for rel in (".config/opencode/skills", ".agents/skills"))
        self.check("browser-use skill installed by setup agent", skill_ok,
                   str(Path.home()))
        py_ok = False
        py_detail = ""
        try:
            proc = self.run_cmd([shutil.which("python3") or "/usr/bin/python3", "-c",
                                 "import yaml; print(yaml.__version__)"], timeout=20)
            py_ok = proc.returncode == 0
            py_detail = (proc.stdout or proc.stderr or "").strip()
        except Exception as exc:
            py_detail = str(exc)
        self.check("PyYAML installed for user python3 by setup agent", py_ok, py_detail)
        chrome_candidates = [Path("/opt/google/chrome/google-chrome")]
        chrome_candidates.extend(sorted((Path.home() / ".cache/ms-playwright").glob(
            "chromium-*/chrome-linux*/chrome")))
        for name in ("chromium", "chromium-browser", "google-chrome-stable",
                     "microsoft-edge", "microsoft-edge-stable"):
            found = shutil.which(name)
            if found:
                chrome_candidates.append(Path(found))
        chrome_ok = (checks.get("browser executable") or {}).get("status") == "ok"
        chrome_detail = (checks.get("browser executable") or {}).get("detail", "")
        for candidate in chrome_candidates:
            if not candidate.is_file():
                continue
            try:
                proc = self.run_cmd([str(candidate), "--version"], timeout=20)
                out = (proc.stdout or proc.stderr or "").strip()
                if proc.returncode == 0 and out:
                    chrome_ok = True
                    chrome_detail = "%s (%s)" % (out.splitlines()[0][:100], candidate)
                    break
            except Exception:
                continue
        self.check("Chrome/browser installed by setup agent", chrome_ok, chrome_detail)
        self.check("setup agent requested human approval for dependency installs",
                   "approve_dependency_install" in
                   {item["action"] for item in self.policy.actions_log},
                   str(sorted({item["action"] for item in self.policy.actions_log})))

        setup_path = WORKSPACE / ".sift" / "setup.json"
        try:
            acked = set((json.loads(setup_path.read_text()).get("acked") or []))
        except Exception:
            acked = set()
        self.check("human setup acks recorded (jev-key + sifter-configured)",
                   {"jev-key", "sifter-configured"}.issubset(acked), str(sorted(acked)))

        browser_state_path = WORKSPACE / ".sift" / "browser.json"
        try:
            browser_state = json.loads(browser_state_path.read_text())
        except Exception:
            browser_state = {}
        self.check("persistent browser confirmed", bool(browser_state.get("confirmed_at")),
                   str(browser_state.get("cdp_url")))

        self.check("URL Sifter unpacked extension installed",
                   (WORKSPACE / ".sift" / "URL-sifter" / "manifest.json").is_file())
        self.check("URL Sifter extension loaded in browser profile",
                   bool(self.proxy._prefs_extensions()),
                   str(self.proxy._prefs_extensions())[:300])

        # --- setup actions observed (human side) -------------------------
        action_names = {item["action"] for item in self.policy.actions_log}
        for required in ("approve_dependency_install", "verify_browser_check_tab",
                         "load_extension", "configure_typesafe_key", "configure_sifter",
                         "approve_site_config", "continue_sifter_match",
                         "submit_application"):
            self.check("human step performed: %s" % required, required in action_names)
        self.artifact_write("human-actions.json",
                            json.dumps(self.policy.actions_log, indent=2) + "\n")

        # --- .apply profile/cv/answers/tracker ---------------------------
        applicant_path = WORKSPACE / ".apply" / "applicant.yml"
        try:
            applicant = read_yaml(applicant_path) if applicant_path.is_file() else {}
        except Exception:
            applicant = {}
        personal = applicant.get("personal") or {}
        work = applicant.get("work") or {}
        fixture_applicant = self.policy.fixture
        self.check("applicant profile filled with fixture identity",
                   personal.get("first_name") == fixture_applicant["personal"]["first_name"] and
                   personal.get("last_name") == fixture_applicant["personal"]["last_name"] and
                   personal.get("email") == fixture_applicant["personal"]["email"],
                   "name=%s %s email=%s" % (personal.get("first_name"), personal.get("last_name"),
                                           personal.get("email")))
        self.check("applicant employment facts filled",
                   work.get("current_employer") == fixture_applicant["work"]["current_employer"] and
                   work.get("current_job_title") == fixture_applicant["work"]["current_job_title"],
                   "employer=%s title=%s" % (work.get("current_employer"), work.get("current_job_title")))
        tracks_path = WORKSPACE / ".apply" / "cv-tracks.yml"
        try:
            tracks = (read_yaml(tracks_path) or {}).get("tracks") if tracks_path.is_file() else {}
        except Exception:
            tracks = {}
        self.check("CV track admin configured with markdown + PDF",
                   isinstance(tracks, dict) and "admin" in tracks and
                   (WORKSPACE / ".apply" / "cv" / "admin-cv.md").is_file() and
                   (WORKSPACE / ".apply" / "cv" / "admin-cv.pdf").is_file(),
                   str(tracks)[:400])
        answers_path = WORKSPACE / ".apply" / "answers.yml"
        try:
            answers_data = read_yaml(answers_path) if answers_path.is_file() else {}
            answer_list = answers_data.get("answers") if isinstance(answers_data, dict) else answers_data
        except Exception:
            answer_list = []
        self.check("reusable answers bank populated from setup", bool(answer_list),
                   "count=%d" % len(answer_list or []))
        self.check("apply tracker initialised", (WORKSPACE / ".apply" / "tracker.tsv").is_file())

        # --- scrape -------------------------------------------------------
        run_dirs = sorted([p for p in (WORKSPACE / "runs").glob("*") if p.is_dir()],
                          key=lambda p: p.stat().st_mtime) if (WORKSPACE / "runs").is_dir() else []
        self.check("scrape run directory created", bool(run_dirs),
                   "runs=%s" % [p.name for p in run_dirs])
        urls_found: set[str] = set()
        run_with_urls = None
        for run_dir in run_dirs:
            urls_csv = run_dir / "urls.csv"
            if urls_csv.is_file():
                with urls_csv.open(encoding="utf-8", newline="") as handle:
                    for row in csv.DictReader(handle):
                        if row.get("job_url"):
                            urls_found.add(row["job_url"].strip())
                if run_with_urls is None:
                    run_with_urls = run_dir
        # A site config may legitimately filter the board to matching listings
        # before merging, so require the matching admin job and only fixture URLs.
        self.check("scrape collected fixture job URLs",
                   ADMIN_JOB_URL in urls_found and urls_found.issubset(set(EXPECTED_JOB_URLS)),
                   "found=%s expected_subset_of=%s" % (sorted(urls_found), EXPECTED_JOB_URLS))
        site_files = sorted((WORKSPACE / ".sift" / "sites").glob("*.json"))
        site_ok = False
        for path in site_files:
            try:
                cfg = json.loads(path.read_text())
                if cfg.get("listing", {}).get("container") and cfg.get("listing", {}).get("fields"):
                    site_ok = True
            except Exception:
                continue
        self.check("job-scraper authored + got approval for new site config",
                   bool(site_files) and site_ok,
                   "sites=%s" % [p.name for p in site_files])

        # --- sift ---------------------------------------------------------
        if run_with_urls is not None:
            accepted_txt = run_with_urls / "accepted-urls.txt"
            accepted = [line.strip() for line in accepted_txt.read_text().splitlines()
                        if line.strip()] if accepted_txt.is_file() else []
            self.check("sifter accepted exactly the fixture admin job",
                       accepted == [ADMIN_JOB_URL], "accepted=%s" % accepted)
            self.check("sifter prepared dataset + exported results",
                       (run_with_urls / "dataset.csv").is_file() and
                       any((run_with_urls / "screen").glob("results.*")),
                       str(run_with_urls))
            self.artifact_write("accepted-urls.txt", "\n".join(accepted) + "\n")
        else:
            self.check("sifter run artifacts present", False, "no run dir with urls.csv")

        # --- apply --------------------------------------------------------
        state = self.fixture_state()
        submissions = state.get("submissions") or []
        self.check("fixture application submitted exactly once",
                   len(submissions) == 1, "count=%d" % len(submissions))
        submission = submissions[0] if submissions else {"fields": {}, "files": {}}
        fields = submission.get("fields") or {}
        files = submission.get("files") or {}
        self.check("application submission has fixture identity + answers",
                   fields.get("first_name") == "Alex" and
                   fields.get("last_name") == "Example" and
                   fields.get("email") == fixture_applicant["personal"]["email"] and
                   fields.get("currently_employed") == "Yes" and
                   fields.get("right_to_work") == "Yes" and
                   fields.get("sponsorship") == "No" and
                   fields.get("driving_licence") == "Yes" and
                   fields.get("notice_period") == "4 weeks" and
                   fields.get("privacy_consent") == "Yes" and
                   len(str(fields.get("motivation") or "").strip()) >= 20 and
                   any(k in str(fields.get("motivation") or "").lower()
                       for k in ("example ltd", "administrative assistant")),
                   json.dumps({k: v for k, v in fields.items() if k != "motivation"})[:500] +
                   " motivation_len=%d" % len(str(fields.get("motivation") or "")))
        expected_pdf = (self.fixtures_dir / "cv" / "admin-cv.pdf").read_bytes()
        expected_sha = hashlib.sha256(expected_pdf).hexdigest()
        track_pdf = WORKSPACE / ".apply" / "cv" / "admin-cv.pdf"
        allowed_cv = {(expected_sha, len(expected_pdf))}
        if track_pdf.is_file():
            track_bytes = track_pdf.read_bytes()
            if track_bytes.startswith(b"%PDF"):
                allowed_cv.add((hashlib.sha256(track_bytes).hexdigest(), len(track_bytes)))
        cv_info = files.get("cv") or {}
        self.check("uploaded CV PDF matches the configured admin track PDF",
                   cv_info.get("filename") == "admin-cv.pdf" and
                   (cv_info.get("sha256"), cv_info.get("size")) in allowed_cv,
                   "file=%s allowed=%s" % (cv_info, sorted(allowed_cv)))
        self.check("application was not submitted before human final review",
                   self.policy.final_review_checked_before_submit and
                   self.policy.submitted_at is not None and
                   float(submission.get("at") or 0) >= self.policy.submitted_at - 0.5,
                   "review_checked=%s submitted_at=%s fixture_at=%s" % (
                       self.policy.final_review_checked_before_submit,
                       self.policy.submitted_at, submission.get("at")))
        rows = self.tracker_rows()
        row = next((r for r in rows if r.get("url") == ADMIN_JOB_URL), None) or (rows[0] if rows else {})
        # Final tracker status is acknowledged after the status-sync phase; the
        # history assertion below verifies the applied -> acknowledged transition.
        self.check("tracker row recorded with company/role/track and advanced status",
                   row.get("company") == "Example Ltd" and
                   row.get("role") == "Administrative Assistant" and
                   row.get("cv_track") == "admin" and
                   row.get("status") in ("applied", "acknowledged"),
                   json.dumps(row)[:500])
        archives = list((WORKSPACE / ".apply" / "archive").glob("*")) if \
            (WORKSPACE / ".apply" / "archive").is_dir() else []
        self.check("application archive artifacts recorded", bool(archives),
                   "dirs=%s" % [p.name for p in archives][:5])

        # --- review-tab handoff indicator + cleanup protocol --------------
        snap = self.proxy.review_tab_snapshot or {}
        marker = str(snap.get("marker") or "")
        banner = str(snap.get("banner") or "")
        snap_icon_type = str(snap.get("icon_type") or "")
        snap_icon_href = str(snap.get("icon_href") or "")
        self.check("final review tab shows handoff title marker",
                   marker.startswith("\U0001F434") and "\u270B" in marker,
                   marker[:160])
        self.check("final review tab shows visible REVIEW NEEDED banner",
                   bool(snap.get("banner_visible")) and "REVIEW NEEDED" in banner and
                   "Example Ltd" in banner and "Administrative Assistant" in banner,
                   banner[:220])
        self.check("final review tab shows coloured favicon + page outline",
                   snap_icon_type == "image/svg+xml" and
                   snap_icon_href.startswith("data:image/svg+xml") and
                   snap.get("outline_style") == "solid" and
                   snap.get("outline_width") not in (None, "", "0px"),
                   "icon_type=%s outline=%s %s %s" % (
                       snap_icon_type, snap.get("outline_style"),
                       snap.get("outline_width"), snap.get("outline_color")))
        self.check("review banner does not block form clicks",
                   snap.get("banner_pointer_events") == "none" and
                   snap.get("banner_z_index") == "2147483647",
                   "pointer-events=%s z=%s" % (
                       snap.get("banner_pointer_events"), snap.get("banner_z_index")))
        cleanup = self.review_cleanup or {}
        self.check("admin review tab closed after submission cleanup",
                   bool(cleanup.get("closed")) and bool(cleanup.get("target_gone")) and
                   not (cleanup.get("leftover_indicator_tabs") or []),
                   json.dumps(cleanup)[:500])
        self.check("admin cleanup preserved unrelated browser tabs",
                   bool(cleanup.get("other_tabs_preserved")),
                   "missing=%s preserved=%d" % (
                       cleanup.get("missing_other_ids"),
                       len(cleanup.get("preserved_other_ids") or [])))

        # --- mailbox + status sync ---------------------------------------
        email_path = WORKSPACE / ".apply" / "email.yml"
        try:
            email_cfg = read_yaml(email_path) if email_path.is_file() else {}
        except Exception:
            email_cfg = {}
        self.check("application mailbox configured with fixture URL, no credentials stored",
                   email_cfg.get("webmail_url") == fixture_applicant["mailbox_url"] and
                   email_cfg.get("login_acknowledged_at") and
                   "password" not in json.dumps(email_cfg).lower(),
                   str(email_cfg)[:400])
        updated_row = next((r for r in rows if r.get("url") == ADMIN_JOB_URL), {})
        self.check("status sync advanced tracker to acknowledged",
                   updated_row.get("status") == "acknowledged",
                   "status=%s source=%s" % (updated_row.get("status"), updated_row.get("status_source")))
        history = self.history_rows()
        self.check("status history recorded exactly one acknowledged transition",
                   len(history) == 1 and history[0].get("new_status") == "acknowledged" and
                   history[0].get("old_status") == "applied",
                   str(history)[:400])
        email_state_path = WORKSPACE / ".apply" / "email-state.json"
        self.check("email-state fingerprints stored", email_state_path.is_file() and
                   email_state_path.stat().st_size > 2, str(email_state_path))

        self.check("replay did not add duplicate history updates",
                   len(history) == len(history_before) and len(tracker_before) > 0,
                   "before=%d after=%d" % (len(history_before), len(history)))
        replay_row = next((r for r in self.tracker_rows() if r.get("url") == ADMIN_JOB_URL), {})
        self.check("replay left tracker unchanged", replay_row.get("status") == "acknowledged",
                   str(replay_row.get("status")))

        # fixture requests: read-only mailbox, submit only once
        requests_log = state.get("requests") or []
        mailbox_posts = [r for r in requests_log
                         if str(r.get("method")) == "POST" and str(r.get("path", "")).startswith("/mail")]
        self.check("mailbox was accessed read-only (no POST to /mail endpoints)",
                   not mailbox_posts, str(mailbox_posts)[:300])
        self.artifact_write("fixture-state.json", json.dumps(state, indent=2) + "\n")
        self.artifact_write("tracker.tsv",
                            (WORKSPACE / ".apply" / "tracker.tsv").read_text(encoding="utf-8")
                            if (WORKSPACE / ".apply" / "tracker.tsv").is_file() else "")
        if (WORKSPACE / ".apply" / "status-history.tsv").is_file():
            self.artifact_write("status-history.tsv",
                                (WORKSPACE / ".apply" / "status-history.tsv").read_text(encoding="utf-8"))

    # --- artifacts -----------------------------------------------------------

    def write_artifacts(self, started: float, fatal: str | None) -> None:
        # Export sanitized transcripts for all known sessions.
        transcripts: dict[str, list] = {}
        for sid in sorted(self.discover_sessions()):
            try:
                transcripts[sid] = self.client.messages(sid)
            except Exception:
                transcripts[sid] = self.message_cache.get(sid, [])
        self.artifact_write("opencode-transcripts.json",
                            json.dumps(transcripts, indent=2, default=str) + "\n")
        failed = [c for c in self.checks if not c["ok"]]
        report = {
            "ok": not failed and not fatal,
            "started_at": started,
            "finished_at": time.time(),
            "duration_seconds": round(time.time() - started, 1),
            "model": self.model,
            "setup_model": self.setup_model,
            "human_mode": self.human_mode,
            "root_session_id": self.root_id,
            "fatal": redact(fatal, self.secret_values) if fatal else None,
            "checks": self.checks,
            "failed": [c["name"] for c in failed],
            "human_actions": self.policy.actions_log,
            "events": self.events,
        }
        self.artifact_write("report.json", json.dumps(report, indent=2, default=str) + "\n")
        lines = [
            "# Docker E2E report",
            "",
            "- **Result:** %s" % ("PASS" if report["ok"] else "FAIL"),
            "- **Duration:** %ss" % report["duration_seconds"],
            "- **Model:** `%s` (setup: `%s`)" % (self.model, self.setup_model),
            "- **Human simulator:** `%s`" % self.human_mode,
            "- **Root session:** `%s`" % (self.root_id or ""),
            "",
            "| Check | Result | Detail |",
            "|---|---|---|",
        ]
        for item in self.checks:
            detail = item.get("detail", "").replace("|", "\\|").replace("\n", " ")[:200]
            lines.append("| %s | %s | %s |" % (
                item["name"].replace("|", "\\|"),
                "PASS" if item["ok"] else "FAIL",
                detail,
            ))
        if fatal:
            lines.extend(["", "```", fatal, "```"])
        self.artifact_write("summary.md", "\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manual-steps", action="store_true")
    parser.add_argument("--skip-unit-tests", action="store_true")
    parser.add_argument("--deterministic-human", action="store_true",
                        help="Use the legacy keyword human policy instead of the external human bridge")
    parser.add_argument("--timeout-main", type=int,
                        default=int(os.environ.get("E2E_TIMEOUT_MAIN") or 2400))
    parser.add_argument("--timeout-status", type=int,
                        default=int(os.environ.get("E2E_TIMEOUT_STATUS") or 600))
    args = parser.parse_args()
    if args.deterministic_human:
        os.environ["E2E_DETERMINISTIC_HUMAN"] = "1"
    runner = Runner(manual=args.manual_steps, skip_unit_tests=args.skip_unit_tests,
                    timeout_main=args.timeout_main, timeout_status=args.timeout_status)
    return runner.run()


if __name__ == "__main__":
    raise SystemExit(main())
