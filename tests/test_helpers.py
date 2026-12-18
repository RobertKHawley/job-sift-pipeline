#!/usr/bin/env python3
"""Offline tests for the deterministic helpers (no browser or network needed)."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="coi-test-")
        base = Path(self.tmp.name)
        self.home = base / "sift-home"
        self.apply_home = base / "apply-home"
        self.runs = base / "runs"
        self.env = dict(os.environ)
        self.env["SIFT_HOME"] = str(self.home)
        self.env["APPLY_HOME"] = str(self.apply_home)
        self.env["CAREER_OPS_INC_RUNS"] = str(self.runs)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, check=True):
        proc = subprocess.run(
            [sys.executable, *[str(a) for a in args]],
            cwd=str(ROOT), env=self.env, capture_output=True, text=True,
        )
        if check and proc.returncode != 0:
            self.fail("command failed (%d): %s\n%s\n%s" % (
                proc.returncode, " ".join(map(str, args)), proc.stdout, proc.stderr))
        return proc

    def test_config_init(self):
        proc = self.run_cli(SCRIPTS / "readiness.py", "--init-config")
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "created")
        self.assertTrue((self.home / "config.yml").is_file())
        again = json.loads(self.run_cli(SCRIPTS / "readiness.py", "--init-config").stdout)
        self.assertEqual(again["status"], "exists")

    def test_scrape_init_merge_and_dedupe(self):
        init = json.loads(self.run_cli(
            SCRIPTS / "scrape.py", "init", "--run-id", "r1", "--label", "test").stdout)
        self.assertEqual(init["run_id"], "r1")
        search_dir = self.runs / "r1" / "scrapes" / "demo" / "s1"
        search_dir.mkdir(parents=True)
        rows = [
            {"job_url": "https://example.com/jobs/1?utm_source=x", "_key": "a"},
            {"job_url": "https://example.com/jobs/2", "_key": "b"},
            {"job_url": "https://example.com/jobs/1", "_key": "c"},
        ]
        (search_dir / "urls.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        merged = json.loads(self.run_cli(
            SCRIPTS / "scrape.py", "merge", "--run-id", "r1",
            "--extra-url", "https://example.com/jobs/3",
            "--extra-url", "not-a-url",
        ).stdout)
        self.assertEqual(merged["count"], 3)
        self.assertEqual(merged["duplicates"], 1)
        self.assertEqual(merged["invalid"], 1)
        with (self.runs / "r1" / "urls.csv").open(encoding="utf-8") as handle:
            urls = [row["job_url"] for row in csv.DictReader(handle)]
        self.assertEqual(len(urls), 3)

    def test_dry_run_shipped_site(self):
        self.run_cli(SCRIPTS / "scrape.py", "init", "--run-id", "dry")
        proc = self.run_cli(
            SCRIPTS / "scrape.py", "run", "indeed-uk", "--run-id", "dry",
            "--query", "admin", "--location", "London", "--dry-run")
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "dry-run")
        self.assertIn("uk.indeed.com/jobs", data["start_url"])

    def test_local_site_requires_confirmation(self):
        self.run_cli(SCRIPTS / "scrape.py", "init", "--run-id", "local")
        sites = self.home / "sites"
        sites.mkdir(parents=True)
        (sites / "example.json").write_text(json.dumps({
            "name": "example",
            "start_url": "https://example.com/jobs",
            "listing": {"container": "li", "fields": {"job_url": "a@href"}},
        }), encoding="utf-8")
        proc = self.run_cli(
            SCRIPTS / "scrape.py", "run", "example", "--run-id", "local", check=False)
        self.assertEqual(proc.returncode, 4)
        self.assertEqual(json.loads(proc.stdout)["status"], "needs_confirmation")

    def test_sifter_prepare_and_extract(self):
        self.run_cli(SCRIPTS / "scrape.py", "init", "--run-id", "r2")
        urls = self.runs / "r2" / "urls.csv"
        urls.write_text(
            "job_url\n"
            "https://example.com/jobs/1?utm_source=a\n"
            "https://example.com/jobs/1\n"
            "https://example.com/jobs/2\n", encoding="utf-8")
        prepared = json.loads(self.run_cli(
            SCRIPTS / "sifter.py", "prepare", "--dataset", urls, "--run-id", "r2").stdout)
        self.assertEqual(prepared["rows_out"], 2)
        self.assertEqual(prepared["duplicates"], 1)

        export = Path(self.tmp.name) / "export.tsv"
        with export.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["STATUS", "JOB_URL", "CHECK"],
                                    delimiter="\t")
            writer.writeheader()
            writer.writerows([
                {"STATUS": "Matched", "JOB_URL": "https://example.com/jobs/1", "CHECK": "yes"},
                {"STATUS": "Skipped", "JOB_URL": "https://example.com/jobs/2", "CHECK": "no"},
                {"STATUS": "Error", "JOB_URL": "https://example.com/jobs/3", "CHECK": "?"},
            ])
        extracted = json.loads(self.run_cli(
            SCRIPTS / "sifter.py", "extract", "--export", export, "--run-id", "r2").stdout)
        self.assertEqual(extracted["counts"],
                         {"matched": 1, "skipped": 1, "blocked": 1, "unknown": 0})
        self.assertEqual(extracted["accepted_urls"], ["https://example.com/jobs/1"])
        self.assertTrue((self.runs / "r2" / "accepted-urls.txt").is_file())
        self.assertTrue((self.runs / "r2" / "screen" / "results.tsv").is_file())

    def test_human_wait_request_status_clear(self):
        self.run_cli(SCRIPTS / "scrape.py", "init", "--run-id", "w1")
        requested = json.loads(self.run_cli(
            SCRIPTS / "human_wait.py", "request", "--run-id", "w1",
            "--agent", "job-scraper", "--step", "login:indeed-uk",
            "--reason", "login",
            "--human-action", "Log in to Indeed in the visible browser tab",
            "--steps", "Switch to the browser window",
            "--steps", "Sign in to Indeed",
            "--done-when", "You can see the job results page",
        ).stdout)
        self.assertEqual(requested["status"], "waiting")
        self.assertEqual(requested["reason"], "login")
        waiting_file = self.runs / "w1" / "waiting.json"
        self.assertTrue(waiting_file.is_file())
        current = json.loads(self.run_cli(
            SCRIPTS / "human_wait.py", "status", "--run-id", "w1").stdout)
        self.assertEqual(current["human_action"],
                         "Log in to Indeed in the visible browser tab")
        cleared = json.loads(self.run_cli(
            SCRIPTS / "human_wait.py", "clear", "--run-id", "w1").stdout)
        self.assertEqual(cleared["status"], "cleared")
        self.assertFalse(waiting_file.exists())
        self.assertTrue((self.runs / "w1" / "waiting-log.jsonl").is_file())

    def test_readiness_unconfigured_shape(self):
        proc = self.run_cli(SCRIPTS / "readiness.py", check=False)
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["configured"])
        for stage in ("scrape", "screen", "apply"):
            self.assertIn(stage, data["stages"])
        self.assertEqual(data["checks"]["cv tracks"]["status"], "missing")

    def test_cv_tracks_validation(self):
        self.apply_home.mkdir(parents=True)
        cv_dir = self.apply_home / "cv"
        cv_dir.mkdir(parents=True)
        cv_file = cv_dir / "admin-cv.md"
        pdf_file = cv_dir / "admin-cv.pdf"
        cv_file.write_text("# Admin CV\n", encoding="utf-8")
        pdf_file.write_bytes(b"%PDF-1.4\n")
        tracks = self.apply_home / "cv-tracks.yml"
        tracks.write_text(json.dumps({
            "tracks": {
                "admin": {"cv": str(cv_file), "pdf": str(pdf_file),
                          "when": "administrative roles"},
            }
        }), encoding="utf-8")
        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["cv tracks"]["status"], "ok")
        self.assertIn("admin ->", report["checks"]["cv tracks"]["detail"])
        pdf_file.unlink()
        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["cv tracks"]["status"], "missing")
        self.assertIn("no CV PDF", report["checks"]["cv tracks"]["detail"])

    def test_apply_init_store_answers_and_tracker(self):
        # Seed old .sift CV data to exercise migration to .apply/
        (self.home / "cv").mkdir(parents=True)
        (self.home / "cv" / "admin-cv.md").write_text("# Admin\n", encoding="utf-8")
        (self.home / "cv" / "admin-cv.pdf").write_bytes(b"%PDF-1.4\n")
        (self.home / "cv-tracks.yml").write_text(
            "tracks:\n  admin:\n    cv: .sift/cv/admin-cv.md\n"
            "    when: administrative roles\n", encoding="utf-8")
        init = json.loads(self.run_cli(
            SCRIPTS / "readiness.py", "--init-apply", "--migrate-sift-cv").stdout)
        self.assertEqual(init["status"], "initialised")
        self.assertTrue((self.apply_home / "cv" / "admin-cv.pdf").is_file())
        tracks = (self.apply_home / "cv-tracks.yml").read_text(encoding="utf-8")
        self.assertIn(".apply/cv/admin-cv.md", tracks)
        self.assertIn("pdf:", tracks)

        # Applicant profile validation
        applicant = self.apply_home / "applicant.yml"
        applicant.write_text(json.dumps({
            "personal": {"first_name": "Alex", "last_name": "Example",
                         "email": "alex@example.com"},
            "work": {"notice_period": "Immediate", "currently_employed": True},
        }), encoding="utf-8")
        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["applicant profile"]["status"], "ok")

        # Record reusable + sensitive answers and export context
        rec = json.loads(self.run_cli(
            SCRIPTS / "apply_store.py", "record",
            "--question", "Do you have a full UK driving licence?",
            "--answer", "No", "--field-type", "yesno",
            "--alias", "Full UK driving licence",
        ).stdout)
        self.assertEqual(rec["status"], "recorded")
        self.assertFalse(rec["entry"]["confirm_each_time"])
        sensitive = json.loads(self.run_cli(
            SCRIPTS / "apply_store.py", "record",
            "--question", "What are your salary expectations?",
            "--answer", "£30,000", "--field-type", "text",
        ).stdout)
        self.assertTrue(sensitive["entry"]["confirm_each_time"])
        found = json.loads(self.run_cli(
            SCRIPTS / "apply_store.py", "lookup",
            "--label", "Full UK driving licence").stdout)
        self.assertGreaterEqual(found["matches"][0]["score"], 80)
        context = json.loads(self.run_cli(
            SCRIPTS / "apply_store.py", "export-context").stdout)
        self.assertEqual(context["status"], "exported")
        ctx = json.loads((self.apply_home / "context.json").read_text(encoding="utf-8"))
        self.assertEqual(len(ctx["answers"]), 2)
        self.assertIn("admin", ctx["tracks"])

        # Tracker upsert + set-status
        row = json.loads(self.run_cli(
            SCRIPTS / "apply_tracker.py", "upsert",
            "--url", "https://example.com/jobs/1",
            "--company", "Example Ltd", "--role", "Admin Assistant",
            "--cv-track", "admin", "--status", "prepared",
        ).stdout)["row"]
        self.assertEqual(row["status"], "prepared")
        updated = json.loads(self.run_cli(
            SCRIPTS / "apply_tracker.py", "set-status",
            "--url", "https://example.com/jobs/1", "--status", "applied",
        ).stdout)["row"]
        self.assertEqual(updated["status"], "applied")
        self.assertEqual(updated["id"], row["id"])

    def test_tab_utils_cleanup_only_own_tabs(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("tab_utils", SCRIPTS / "tab_utils.py")
        tab_utils = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(tab_utils)
        tabs = [
            {"targetId": "a", "owner": "you", "mark": "deliverable"},
            {"targetId": "b", "owner": "you"},
            {"targetId": "user", "owner": None},
            {"targetId": "other", "owner": "taken"},
        ]
        closed, marks = [], {}

        def mark_tab(tab, mark):
            tid = tab.get("targetId") if isinstance(tab, dict) else tab
            marks[tid] = mark

        def close_tab(tab):
            tid = tab.get("targetId") if isinstance(tab, dict) else tab
            closed.append(tid)

        helpers = {
            "list_tabs": lambda: list(tabs),
            "mark_tab": mark_tab,
            "close_tab": close_tab,
            "current_tab": lambda: {"targetId": "b"},
        }
        self.assertEqual(tab_utils.current_tab_id(helpers), "b")
        result = tab_utils.cleanup(helpers, keep="b", mark_kept="handoff")
        self.assertEqual(result, {"closed": 1, "kept": 1})
        self.assertEqual(closed, ["a"])
        self.assertIsNone(marks["a"])
        self.assertEqual(marks["b"], "handoff")
        self.assertNotIn("user", closed)
        self.assertNotIn("other", closed)

        closed.clear()
        marks.clear()
        tabs[:] = [t for t in tabs if t["targetId"] != "a"]
        result = tab_utils.cleanup_all(helpers)
        self.assertEqual(result, {"closed": 1, "kept": 0})
        self.assertEqual(closed, ["b"])
        self.assertIsNone(marks["b"])

        # A non-owned keep id must never make cleanup close our own tab(s).
        tabs[:] = [
            {"targetId": "own1", "owner": "you"},
            {"targetId": "own2", "owner": "you"},
            {"targetId": "user", "owner": None},
        ]
        closed.clear()
        marks.clear()
        helpers["current_tab"] = lambda: {"targetId": "own2"}
        result = tab_utils.cleanup(helpers, keep="user", mark_kept="handoff")
        self.assertTrue(result.get("keep_ignored"))
        self.assertEqual(closed, ["own1"])
        self.assertEqual(result["kept"], 1)
        self.assertEqual(marks.get("own2"), "handoff")
        self.assertNotIn("user", closed)

    def test_apply_flow_ignores_non_owned_tabs(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("apply_flow", SCRIPTS / "apply_flow.py")
        apply_flow = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(apply_flow)
        tabs = [
            {"targetId": "old-user", "owner": None, "url": "https://user.example"},
            {"targetId": "other", "owner": "taken", "url": ""},
        ]
        switched = []

        def close_tab(tab):
            tid = tab.get("targetId") if isinstance(tab, dict) else tab
            tabs[:] = [t for t in tabs if t["targetId"] != tid]
            return tid

        def new_tab(url):
            tabs.append({"targetId": "new-own", "owner": "you", "url": url})
            return "new-own"

        helpers = {
            "list_tabs": lambda: [dict(t) for t in tabs],
            "switch_tab": lambda tab: switched.append(
                tab.get("targetId") if isinstance(tab, dict) else tab),
            "new_tab": new_tab,
            "goto_url": lambda url: None,
            "wait_for_load": lambda: None,
            "current_tab": lambda: next((t for t in tabs if t["targetId"] == "new-own"), {}),
            "mark_tab": lambda tab, mark: None,
            "close_tab": close_tab,
        }
        tab_id, resumed = apply_flow._prepare_tab(
            helpers, "https://job.example", {"tab_id": "old-user"})
        self.assertEqual(tab_id, "new-own")
        self.assertFalse(resumed)
        self.assertNotIn("old-user", switched)
        self.assertTrue(any(t["targetId"] == "old-user" for t in tabs))

        # Newly opened own tab is adopted; the previous own tab closes; user tab stays.
        tabs[:] = [
            {"targetId": "a", "owner": "you"},
            {"targetId": "b", "owner": "you"},
            {"targetId": "u", "owner": None},
        ]
        helpers["current_tab"] = lambda: {"targetId": "b"}
        state = {"tab_id": "a"}
        chosen = apply_flow._adopt_new_own_tab(helpers, state, previous_id="a")
        self.assertEqual(chosen, "b")
        self.assertEqual(state["tab_id"], "b")
        # After the new own tab is confirmed, only the old own tab closes;
        # the new own tab and the user tab stay open.
        self.assertFalse(any(t["targetId"] == "a" for t in tabs))
        self.assertTrue(any(t["targetId"] == "b" for t in tabs))
        self.assertTrue(any(t["targetId"] == "u" for t in tabs))

    def test_tab_lifecycle_closes_before_open_and_keeps_state_tab(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("apply_flow", SCRIPTS / "apply_flow.py")
        apply_flow = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(apply_flow)
        events = []
        tabs = [
            {"targetId": "stale-own", "owner": "you"},
            {"targetId": "user", "owner": None},
        ]

        def mark_tab(tab, mark):
            tid = tab.get("targetId") if isinstance(tab, dict) else tab
            events.append(("mark", tid, mark))

        def close_tab(tab):
            tid = tab.get("targetId") if isinstance(tab, dict) else tab
            events.append(("close", tid))
            tabs[:] = [t for t in tabs if t["targetId"] != tid]
            return tid

        def new_tab(url):
            events.append(("new", url))
            tabs.append({"targetId": "fresh", "owner": "you", "url": url})
            return "fresh"

        helpers = {
            "list_tabs": lambda: [dict(t) for t in tabs],
            "switch_tab": lambda tab: events.append((
                "switch", tab.get("targetId") if isinstance(tab, dict) else tab)),
            "new_tab": new_tab,
            "goto_url": lambda url: None,
            "wait_for_load": lambda: None,
            "current_tab": lambda: {"targetId": "fresh"},
            "mark_tab": mark_tab,
            "close_tab": close_tab,
        }
        # Stale state id points at a user tab: ignored. Automatic cleanup closes
        # the old own tab completely BEFORE the new own tab is opened; user tab
        # stays untouched.
        tab_id, resumed = apply_flow._prepare_tab(
            helpers, "https://job.example", {"tab_id": "user"})
        self.assertEqual(tab_id, "fresh")
        self.assertFalse(resumed)
        self.assertLess(events.index(("close", "stale-own")),
                        events.index(("new", "https://job.example")))
        self.assertFalse(any(t["targetId"] == "stale-own" for t in tabs))
        self.assertTrue(any(t["targetId"] == "fresh" for t in tabs))
        self.assertTrue(any(t["targetId"] == "user" for t in tabs))

        # _keep_tab trusts the verified state tab over a lagging current_tab();
        # it marks it but closes nothing.
        events.clear()
        tabs[:] = [
            {"targetId": "old-own", "owner": "you"},
            {"targetId": "new-own", "owner": "you"},
        ]
        helpers["current_tab"] = lambda: {"targetId": "old-own"}
        state = {"tab_id": "new-own"}
        apply_flow._keep_tab(helpers, state, mark="handoff")
        self.assertTrue(any(t["targetId"] == "new-own" for t in tabs))
        self.assertTrue(any(t["targetId"] == "old-own" for t in tabs))
        self.assertFalse([e for e in events if e[0] == "close"])
        self.assertIn(("mark", "new-own", "handoff"), events)

        # A page-opened tab that registers late is still adopted after polling;
        # once confirmed, the old tab closes but the new tab stays.
        events.clear()
        tabs[:] = [{"targetId": "a", "owner": "you"}]
        polls = {"n": 0}

        def delayed_list_tabs():
            polls["n"] += 1
            if polls["n"] >= 3 and not any(t["targetId"] == "b" for t in tabs):
                tabs.append({"targetId": "b", "owner": "you"})
            return [dict(t) for t in tabs]

        def delayed_current_tab():
            return {"targetId": "b"} if any(t["targetId"] == "b" for t in tabs) else {"targetId": "a"}

        helpers["list_tabs"] = delayed_list_tabs
        helpers["current_tab"] = delayed_current_tab
        state = {"tab_id": "a"}
        chosen = apply_flow._adopt_new_own_tab(
            helpers, state, previous_id="a", wait_seconds=1.0)
        self.assertEqual(chosen, "b")
        self.assertEqual(state["tab_id"], "b")
        self.assertFalse(any(t["targetId"] == "a" for t in tabs))
        self.assertTrue(any(t["targetId"] == "b" for t in tabs))
        self.assertIn(("close", "a"), events)
        self.assertNotIn(("close", "b"), events)

    def test_status_sync_mailbox_config_and_readiness(self):
        self.apply_home.mkdir(parents=True)
        applicant = self.apply_home / "applicant.yml"
        applicant.write_text(json.dumps({
            "personal": {"first_name": "Alex", "last_name": "Example",
                         "email": "alex@gmail.com"},
            "work": {"currently_employed": True},
        }), encoding="utf-8")

        status = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "status").stdout)
        self.assertEqual(status["status"], "needs_setup")
        self.assertEqual(status["webmail_url"], "https://mail.google.com/")
        self.assertEqual(status["provider"], "gmail")
        self.assertFalse(status["ready"])

        configured = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "configure").stdout)
        self.assertEqual(configured["status"], "configured")
        self.assertEqual(configured["webmail_url"], "https://mail.google.com/")
        self.assertFalse(configured["login_acknowledged"])
        import yaml
        cfg = yaml.safe_load((self.apply_home / "email.yml").read_text(encoding="utf-8"))
        self.assertEqual(set(cfg), {
            "email", "webmail_url", "provider", "source", "configured_at",
            "login_acknowledged_at",
        })
        self.assertNotIn("password", json.dumps(cfg).lower())

        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["application mailbox"]["status"], "missing")
        self.assertIn("login", report["checks"]["application mailbox"]["fix"].lower())

        acked = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "ack-login").stdout)
        self.assertTrue(acked["ready"])
        self.assertEqual(acked["status"], "ready")
        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["application mailbox"]["status"], "ok")
        self.assertIn("status", report["stages"])
        self.assertIn("status", report["optional_stages"])

        # Unknown custom domain needs an explicit URL, then remembers it.
        applicant.write_text(json.dumps({
            "personal": {"first_name": "Alex", "last_name": "Example",
                         "email": "alex@custom-domain.example"},
            "work": {"currently_employed": True},
        }), encoding="utf-8")
        custom = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "status").stdout)
        self.assertEqual(custom["status"], "email_mismatch")
        proc = self.run_cli(SCRIPTS / "status_sync.py", "configure", check=False)
        self.assertEqual(proc.returncode, 2)
        custom = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "configure",
            "--webmail-url", "https://mail.custom-domain.example/").stdout)
        self.assertEqual(custom["status"], "configured")
        self.assertTrue(custom["webmail_url"].startswith("https://mail.custom-domain.example"))

    def test_status_sync_candidates_automatic_updates_and_review(self):
        import datetime
        self.apply_home.mkdir(parents=True)
        (self.apply_home / "applicant.yml").write_text(json.dumps({
            "personal": {"first_name": "Alex", "last_name": "Example",
                         "email": "alex@gmail.com"},
            "work": {"currently_employed": True},
        }), encoding="utf-8")
        self.run_cli(SCRIPTS / "status_sync.py", "configure")
        self.run_cli(SCRIPTS / "status_sync.py", "ack-login")
        today = datetime.date.today().isoformat()

        def add(url, company, role, status):
            proc = self.run_cli(
                SCRIPTS / "apply_tracker.py", "upsert", "--url", url,
                "--company", company, "--role", role, "--status", status,
                "--notes", "keep me")
            return json.loads(proc.stdout)["row"]

        first = add("https://example.com/1", "Example Ltd", "Admin Assistant", "applied")
        second = add("https://example.com/2", "Example Ltd", "Data Analyst", "applied")
        add("https://example.com/3", "Other Co", "Admin Assistant", "prepared")
        add("https://example.com/4", "Terminal Co", "Admin Assistant", "rejected")

        queue = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "queue").stdout)
        self.assertEqual(queue["status"], "ready")
        self.assertEqual(queue["count"], 2)
        self.assertEqual({a["tracker_id"] for a in queue["applications"]},
                         {first["id"], second["id"]})
        self.assertEqual(queue["mailbox_scan"], {
            "folder": "primary", "days": 7, "mode": "unread", "unread_only": True,
        })
        queue_all = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "queue", "--mode", "all").stdout)
        self.assertEqual(queue_all["mailbox_scan"], {
            "folder": "primary", "days": 7, "mode": "all", "unread_only": False,
        })

        candidates = [
            {"tracker_id": first["id"], "outcome": "acknowledged",
             "confidence": "high", "email_date": today,
             "sender": "jobs@example.com", "subject": "Application received",
             "message_id": "m1"},
            {"tracker_id": first["id"], "outcome": "acknowledged",
             "confidence": "high", "email_date": today,
             "sender": "jobs@example.com", "subject": "Application received",
             "message_id": "m1"},
            {"tracker_id": first["id"], "outcome": "interview",
             "confidence": "medium", "email_date": today,
             "sender": "jobs@example.com", "subject": "Interview?",
             "message_id": "m-low"},
            {"company": "Example Ltd", "outcome": "interview",
             "confidence": "high", "email_date": today,
             "sender": "jobs@example.com", "subject": "Interview invitation",
             "message_id": "m-ambig"},
            {"tracker_id": second["id"], "outcome": "interview",
             "confidence": "high", "email_date": today,
             "sender": "jobs@example.com", "subject": "Interview invitation",
             "message_id": "m2"},
            {"tracker_id": second["id"], "outcome": "acknowledged",
             "confidence": "high", "email_date": today,
             "sender": "jobs@example.com", "subject": "Application received",
             "message_id": "m3"},
            {"tracker_id": first["id"], "outcome": "rejected",
             "confidence": "high", "email_date": "2020-01-01",
             "sender": "jobs@example.com", "subject": "Old rejection",
             "message_id": "m-old"},
            {"tracker_id": second["id"], "outcome": "rejected",
             "confidence": "high", "email_date": today,
             "sender": "jobs@example.com", "subject": "Not moving forward",
             "message_id": "m4"},
            {"tracker_id": second["id"], "outcome": "interview",
             "confidence": "high", "email_date": today,
             "sender": "jobs@example.com", "subject": "Late interview",
             "message_id": "m5"},
        ]
        cand_file = Path(self.tmp.name) / "candidates.json"
        scanned = [{
            "message_id": "newsletter-1",
            "sender": "news@example.com",
            "subject": "Weekly digest",
            "email_date": today,
        }]
        cand_file.write_text(json.dumps({
            "candidates": candidates, "scanned": scanned,
        }), encoding="utf-8")
        result = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "apply-candidates",
            "--file", cand_file).stdout)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary"]["updated"], 3)
        self.assertEqual(result["summary"]["duplicates"], 1)
        self.assertEqual(result["summary"]["review"], 2)
        self.assertEqual(result["summary"]["unchanged"], 2)
        self.assertEqual(result["summary"]["ignored"], 1)
        self.assertEqual(result["summary"]["scanned_added"], 1)
        self.assertEqual(result["summary"]["scanned_duplicates"], 0)
        review_reasons = {item["reason"] for item in result["review"]}
        self.assertEqual(review_reasons,
                         {"needs_confirmation", "ambiguous_application_match"})
        unchanged_reasons = {item["reason"] for item in result["unchanged"]}
        self.assertEqual(unchanged_reasons,
                         {"not_an_advance", "older_than_current_status"})

        rows = {row["id"]: row for row in json.loads(self.run_cli(
            SCRIPTS / "apply_tracker.py", "list").stdout)["rows"]}
        self.assertEqual(rows[first["id"]]["status"], "acknowledged")
        self.assertEqual(rows[first["id"]]["status_source"], "email")
        self.assertEqual(rows[first["id"]]["status_updated"], today)
        self.assertEqual(rows[first["id"]]["date"], today)
        self.assertEqual(rows[first["id"]]["notes"], "keep me")
        self.assertEqual(rows[second["id"]]["status"], "rejected")

        history = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "history").stdout)
        self.assertEqual(history["count"], 3)
        self.assertTrue((self.apply_home / "email-state.json").is_file())

        # Replaying the same messages does not apply changes twice.
        replay = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "apply-candidates",
            "--file", cand_file).stdout)
        self.assertEqual(replay["summary"]["updated"], 0)
        self.assertGreaterEqual(replay["summary"]["duplicates"], 3)
        self.assertEqual(replay["summary"]["scanned_added"], 0)
        self.assertEqual(replay["summary"]["scanned_duplicates"], 1)
        history_again = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "history").stdout)
        self.assertEqual(history_again["count"], 3)
        queue_after = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "queue").stdout)
        self.assertIn("newsletter-1",
                      {m["message_id"] for m in queue_after["seen_messages"]})

    def test_apply_flow_matching_helpers(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("apply_flow", SCRIPTS / "apply_flow.py")
        apply_flow = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(apply_flow)
        context = {
            "applicant": {
                "personal": {"first_name": "Alex", "last_name": "Example",
                             "email": "alex@example.com", "address_line1": "1 Example Street",
                             "city": "Exampletown", "postcode": "EX1 2AB"},
                "work": {"notice_period": "Immediate", "currently_employed": True,
                         "current_employer": "Acme Ltd", "current_job_title": "Data Analyst",
                         "authorized_in": ["United Kingdom"], "needs_sponsorship": False},
            },
            "answers": [
                {"question": "Do you have a full UK driving licence?",
                 "aliases": ["Full UK driving licence"], "answer": "No",
                 "confirm_each_time": False, "sensitive": False},
                {"question": "What are your salary expectations?", "aliases": [],
                 "answer": "£30,000", "confirm_each_time": True, "sensitive": True},
            ],
            "tracks": {
                "data": {"when": "data analytics roles"},
                "admin": {"when": "administrative office roles"},
            },
            "rules": [
                {"track": "any", "question": "Privacy policy consent",
                 "rule": "Automatically accept/agree to privacy policies without asking."},
                {"track": "admin", "question": "Salary Expectations",
                 "rule": "Do not state a salary expectation unless the JD states one."},
            ],
        }
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f1", "label": "First name", "type": "text", "options": []}, context)
        self.assertEqual(value, "Alex")
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f2", "label": "Full UK driving licence", "type": "radio",
             "options": [{"value": "Yes", "text": "Yes"}, {"value": "No", "text": "No"}]},
            context)
        self.assertEqual(value, "No")
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f3", "label": "What are your salary expectations?", "type": "text",
             "options": []}, context)
        self.assertEqual(value, "£30,000")
        self.assertEqual(reason, "stored-answer")
        # Ordinary employment facts are filled automatically.
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f4", "label": "Are you currently employed?", "type": "radio",
             "options": [{"value": "Yes", "text": "Yes"}, {"value": "No", "text": "No"}]},
            context)
        self.assertEqual(value, "Yes")
        self.assertTrue(reason.startswith("applicant:"))
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f5", "label": "Current employer name", "type": "text", "options": []},
            context)
        self.assertEqual(value, "Acme Ltd")
        # Autocomplete and derived full name/address.
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f6", "label": "Name", "type": "text", "options": [],
             "autocomplete": "name"}, context)
        self.assertEqual(value, "Alex Example")
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f7", "label": "Full address", "type": "textarea", "options": []},
            context)
        self.assertIn("Exampletown", value)
        # Applicant rule auto-accept, and admin salary rule blocks auto-fill.
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f8", "label": "Privacy policy consent", "type": "checkbox", "options": []},
            context)
        self.assertEqual(value, "Yes")
        self.assertEqual(reason, "rule:auto-accept")
        value, entry, reason = apply_flow.resolve_value(
            {"uid": "f9", "label": "What are your salary expectations?", "type": "text",
             "options": []}, context, track="admin")
        self.assertIsNone(value)
        self.assertEqual(reason, "rule_no_answer")
        track, _ = apply_flow.choose_track(context, None, "HR Advisor administrative role")
        self.assertEqual(track, "admin")
        self.assertFalse(apply_flow._is_reusable_question("Why do you want to work here?"))
        self.assertFalse(apply_flow._is_reusable_question("Why do you want to work for this company?"))
        self.assertTrue(apply_flow._is_reusable_question("Do you have a driving licence?"))
        self.assertTrue(apply_flow._is_reusable_question("Are you currently employed?"))
        self.assertTrue(apply_flow._is_reusable_question("What is your current company?"))


if __name__ == "__main__":
    unittest.main()
