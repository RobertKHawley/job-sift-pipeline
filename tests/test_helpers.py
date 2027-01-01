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
            tabs[:] = [t for t in tabs if t.get("targetId") != tid]
            return tid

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

        # mark_handoff keeps one own tab, closes extras, names the session, and
        # injects the review banner/favicon only into the kept handoff tab.
        tabs[:] = [
            {"targetId": "old", "owner": "you"},
            {"targetId": "handoff", "owner": "you"},
            {"targetId": "user", "owner": None},
            {"targetId": "other", "owner": "taken"},
        ]
        closed.clear()
        marks.clear()
        names, injected = [], []

        def js(expression, target_id=None):
            injected.append((target_id, expression))
            return True

        helpers["js"] = js
        helpers["name_session"] = lambda name: names.append(name) or name
        helpers["current_tab"] = lambda: {"targetId": "handoff"}
        result = tab_utils.mark_handoff(
            helpers, keep="handoff",
            label="Example Retail Ltd — Store Manager (Leeds)",
            kind="review",
        )
        self.assertEqual(closed, ["old"])
        self.assertNotIn("user", closed)
        self.assertNotIn("other", closed)
        self.assertEqual(result["tab_id"], "handoff")
        self.assertTrue(result["indicator"])
        self.assertEqual(marks["handoff"], "handoff")
        self.assertEqual(len(names), 1)
        self.assertLessEqual(len(names[0]), 16)
        self.assertTrue(names[0].startswith("R-"))
        self.assertEqual(len(injected), 1)
        self.assertEqual(injected[0][0], "handoff")
        self.assertIn("REVIEW NEEDED", injected[0][1])
        self.assertIn("Example Retail Ltd", injected[0][1])
        self.assertIn("apply-handoff-indicator", injected[0][1])
        self.assertIn("rel~=\"icon\"", injected[0][1])

        # finish() closes every remaining own tab and touches nothing else.
        closed.clear()
        marks.clear()
        result = tab_utils.finish(helpers)
        self.assertEqual(result, {"closed": 1, "kept": 0})
        self.assertEqual(closed, ["handoff"])
        self.assertNotIn("user", closed)
        self.assertNotIn("other", closed)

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
        # it keeps + marks that tab and closes extra own tabs.
        events.clear()
        tabs[:] = [
            {"targetId": "old-own", "owner": "you"},
            {"targetId": "new-own", "owner": "you"},
        ]
        helpers["current_tab"] = lambda: {"targetId": "old-own"}
        state = {"tab_id": "new-own"}
        apply_flow._keep_tab(helpers, state, mark="handoff",
                             label="Example Co — Admin")
        self.assertTrue(any(t["targetId"] == "new-own" for t in tabs))
        self.assertFalse(any(t["targetId"] == "old-own" for t in tabs))
        self.assertIn(("close", "old-own"), events)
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
            "folder": "inbox", "days": 30, "mode": "unread", "unread_only": True,
            "use_search_bar": False, "inspect_all_unread": True,
            "skip_seen_messages": False, "leave_opened_read": False,
            "restore_unread_handoff": True,
        })
        queue_all = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "queue", "--mode", "all").stdout)
        self.assertEqual(queue_all["mailbox_scan"], {
            "folder": "inbox", "days": 30, "mode": "all", "unread_only": False,
            "use_search_bar": False, "inspect_all_unread": True,
            "skip_seen_messages": True, "leave_opened_read": False,
            "restore_unread_handoff": True,
        })
        queue_week = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "queue", "--days", "7").stdout)
        self.assertEqual(queue_week["mailbox_scan"]["days"], 7)
        queue_all_time = json.loads(self.run_cli(
            SCRIPTS / "status_sync.py", "queue", "--days", "0").stdout)
        self.assertEqual(queue_all_time["mailbox_scan"]["days"], 0)
        bad_days = self.run_cli(
            SCRIPTS / "status_sync.py", "queue", "--days", "-1", check=False)
        self.assertEqual(bad_days.returncode, 2)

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
            "was_unread": True,
            "irrelevant": True,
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
        email_state = json.loads(
            (self.apply_home / "email-state.json").read_text(encoding="utf-8"))
        scanned_record = next(
            record for record in email_state["scanned"].values()
            if record.get("message_id") == "newsletter-1")
        self.assertTrue(scanned_record["was_unread"])
        self.assertTrue(scanned_record["irrelevant"])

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


    def test_apply_flow_submission_guard_checkpoints_and_unexpected_submit(self):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("apply_flow", SCRIPTS / "apply_flow.py")
        apply_flow = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(apply_flow)

        context = {
            "applicant": {
                "personal": {"first_name": "Alex", "last_name": "Example",
                             "email": "alex@example.com"},
                "work": {"currently_employed": False, "employment_status": "Unemployed"},
            },
            "answers": [],
            "tracks": {"admin": {"cv": "", "pdf": "", "when": "admin roles"}},
            "rules": [],
            "preferences": {"applications": {
                "stop_before_submit": True, "auto_skip_dead_jobs": True,
                "dedupe_by_company_role": False, "auto_create_accounts": False,
            }, "answers": {}},
        }
        page1 = {
            "url": "https://www.jobs.service.gov.uk/jobs/123/your-details",
            "host": "www.jobs.service.gov.uk", "title": "Admin Officer - Example Ltd",
            "text": "Your details", "fields": [
                {"uid": "f0", "type": "text", "label": "First name", "options": []},
            ], "files": [], "buttons": [{"text": "Continue"}],
        }
        page2 = {
            "url": "https://www.jobs.service.gov.uk/jobs/123/cover-message",
            "host": "www.jobs.service.gov.uk", "title": "Admin Officer - Example Ltd",
            "text": "Include a message or covering letter",
            "fields": [{"uid": "f1", "type": "text", "label": "First name",
                        "options": []}],
            "files": [], "buttons": [{"text": "Continue"}],
        }
        helpers = {"list_tabs": lambda: [], "wait_for_load": lambda: None,
                   "capture_screenshot": lambda *a, **k: None}

        def prepare_tab(*_a, **_k):
            return ("tab-1", False)

        with mock.patch.object(apply_flow, "_apply_home", return_value=self.apply_home), \
                mock.patch.object(apply_flow, "_ensure_context", return_value=context), \
                mock.patch.object(apply_flow, "_prepare_tab", side_effect=prepare_tab), \
                mock.patch.object(apply_flow, "_keep_tab", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_adopt_new_own_tab", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_sleep", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_fill", return_value=[{"uid": "f0", "ok": True}]), \
                mock.patch.object(apply_flow, "_click", return_value={"clicked": True}) as click_mock, \
                mock.patch.object(apply_flow, "_page", side_effect=[page1, page1, page1, page2, page2]):
            result = apply_flow.run("https://www.jobs.service.gov.uk/jobs/123",
                                    track="admin", helpers=helpers)
        self.assertEqual(result["status"], "ready_for_review")
        self.assertEqual(result["final_url"], page2["url"])
        # The final Continue on /cover-message must never be clicked.
        self.assertEqual(click_mock.call_count, 1)
        self.assertFalse(click_mock.call_args.kwargs.get("allow_entry"))
        archive = Path(result["archive_dir"])
        self.assertIn("First name", (archive / "answers.md").read_text(encoding="utf-8"))

        # A confirmation page reached after filling is reported as an unexpected
        # submission, never as normal ready_for_review.
        confirm = {
            "url": "https://www.jobs.service.gov.uk/jobs/123/application-complete",
            "host": "www.jobs.service.gov.uk", "title": "Application sent",
            "text": "Application sent", "fields": [], "files": [],
            "buttons": [],
        }
        with mock.patch.object(apply_flow, "_apply_home", return_value=self.apply_home), \
                mock.patch.object(apply_flow, "_ensure_context", return_value=context), \
                mock.patch.object(apply_flow, "_prepare_tab", side_effect=prepare_tab), \
                mock.patch.object(apply_flow, "_keep_tab", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_adopt_new_own_tab", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_sleep", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_fill", return_value=[{"uid": "f0", "ok": True}]), \
                mock.patch.object(apply_flow, "_click", return_value={"clicked": True}), \
                mock.patch.object(apply_flow, "_page", side_effect=[page1, page1, page1, confirm]):
            result2 = apply_flow.run("https://www.jobs.service.gov.uk/jobs/999",
                                     track="admin", helpers=helpers)
        self.assertEqual(result2["status"], "submitted_unexpectedly")
        self.assertTrue(result2["submitted"])

        # Mid-step fallback still preserves the values already filled.
        stuck = {"url": "https://example.com/apply/next", "host": "example.com",
                 "title": "Apply", "text": "Almost done", "fields": [], "files": [],
                 "buttons": [{"text": "Back"}]}
        with mock.patch.object(apply_flow, "_apply_home", return_value=self.apply_home), \
                mock.patch.object(apply_flow, "_ensure_context", return_value=context), \
                mock.patch.object(apply_flow, "_prepare_tab", side_effect=prepare_tab), \
                mock.patch.object(apply_flow, "_keep_tab", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_adopt_new_own_tab", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_sleep", lambda *a, **k: None), \
                mock.patch.object(apply_flow, "_fill", return_value=[{"uid": "f0", "ok": True}]), \
                mock.patch.object(apply_flow, "_click", return_value={"clicked": True}), \
                mock.patch.object(apply_flow, "_page", side_effect=[page1, page1, page1, stuck]):
            result3 = apply_flow.run("https://example.com/job/42", track="admin",
                                     helpers=helpers)
        self.assertEqual(result3["status"], "fallback_needed")
        self.assertEqual(result3["filled"][0]["label"], "First name")
        answers = (Path(result3["archive_dir"]) / "answers.md").read_text(encoding="utf-8")
        self.assertIn("Alex", answers)

    def test_apply_flow_matcher_no_false_positive_and_structured_facts(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("apply_flow", SCRIPTS / "apply_flow.py")
        apply_flow = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(apply_flow)
        context = {
            "applicant": {
                "personal": {
                    "first_name": "Alex", "last_name": "Example", "title": "Mr",
                    "date_of_birth": "1990-01-01",
                    "driving_licence": {"full_uk": True, "endorsements": False},
                    "owns_car": False,
                },
                "work": {
                    "referees": [{"company": "Acme", "name": "Jane Ref",
                                  "position": "HR Manager", "email": "jane@acme.test",
                                  "phone": "0123", "address": "1 Main St",
                                  "postcode": "AB1 2CD"}],
                    "education": [{"qualification": "GCSE Mathematics",
                                   "grade": "A", "institution": "Example School"}],
                    "employment_history": [{"company": "Old Co", "job_title": "Admin",
                                            "address": "2 Old Road",
                                            "phone": "0456"}],
                },
            },
            "answers": [
                {"question": "Age", "aliases": ["Age group"], "answer": "30-34",
                 "reusable": True},
            ],
            "tracks": {"admin": {"when": "admin"}},
            "rules": [],
        }
        # "Age" must not match a free-text covering message.
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f1", "type": "textarea", "label": "Include a message or covering letter",
             "options": []}, context)
        self.assertIsNone(value)
        self.assertEqual(reason, "unknown")
        # Structured applicant facts still fill.
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f2", "type": "text", "label": "Driving licence", "options": []}, context)
        self.assertEqual(value, "Yes")
        self.assertTrue(reason.startswith("applicant:"))
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f3", "type": "text", "label": "Referee name", "options": []}, context)
        self.assertEqual(value, "Jane Ref")
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f4", "type": "text", "label": "Referee email", "options": []}, context)
        self.assertEqual(value, "jane@acme.test")
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f5", "type": "text", "label": "Qualification", "options": []}, context)
        self.assertEqual(value, "GCSE Mathematics")
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f6", "type": "text", "label": "Title", "options": []}, context)
        self.assertEqual(value, "Mr")
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f7", "type": "text", "label": "Date of birth", "options": []}, context)
        self.assertEqual(value, "1990-01-01")

    def test_accounts_vault_mailbox_queue_and_profile_import(self):
        # Preferences init + context export contains defaults, not credentials.
        self.run_cli(SCRIPTS / "apply_store.py", "init")
        self.assertTrue((self.apply_home / "preferences.yml").is_file())
        set_out = json.loads(self.run_cli(
            SCRIPTS / "apply_accounts.py", "set", "--domain", "example.com",
            "--email", "alex@example.com", "--generate",
        ).stdout)
        self.assertEqual(set_out["status"], "stored")
        self.assertNotIn("password", set_out["account"])
        accounts_file = self.apply_home / "accounts.json"
        self.assertEqual(accounts_file.stat().st_mode & 0o777, 0o600)
        raw = json.loads(accounts_file.read_text(encoding="utf-8"))
        secret = raw["accounts"]["example.com"]["password"]
        self.assertGreaterEqual(len(secret), 12)
        got = json.loads(self.run_cli(
            SCRIPTS / "apply_accounts.py", "get", "--domain", "example.com").stdout)
        self.assertNotIn(secret, json.dumps(got))
        listed = json.loads(self.run_cli(SCRIPTS / "apply_accounts.py", "list").stdout)
        self.assertNotIn(secret, json.dumps(listed))
        context = json.loads(self.run_cli(
            SCRIPTS / "apply_store.py", "export-context").stdout)
        ctx_text = (self.apply_home / "context.json").read_text(encoding="utf-8")
        self.assertNotIn(secret, ctx_text)
        self.assertIn("preferences", json.loads(ctx_text))
        self.assertEqual(context["status"], "exported")
        migrated = self.run_cli(
            SCRIPTS / "apply_accounts.py", "migrate-legacy", "--path",
            str(Path(self.tmp.name) / "missing.json"), check=False)
        self.assertEqual(json.loads(migrated.stdout)["status"], "error")

        # Mailbox verification extraction returns only link/code candidates.
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "mailbox_verify", SCRIPTS / "mailbox_verify.py")
        mailbox_verify = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mailbox_verify)
        found = mailbox_verify.extract_verification(
            "Please verify your email at https://portal.example.com/verify?token=abc123 "
            "or enter code 482913.", "portal.example.com")
        self.assertEqual(found["status"], "found")
        self.assertTrue(any("verify" in link for link in found["links"]))
        self.assertIn("482913", found["codes"])
        newsletter = mailbox_verify.extract_verification(
            "Weekly newsletter: featured jobs at https://example.com/jobs", "example.com")
        self.assertEqual(newsletter["status"], "not_found")

        # Persistent apply queue claim/update/status.
        urls_file = Path(self.tmp.name) / "accepted.txt"
        urls_file.write_text(
            "https://example.com/jobs/1\nhttps://example.com/jobs/2\n", encoding="utf-8")
        q_init = json.loads(self.run_cli(
            SCRIPTS / "apply_queue.py", "init", "--run-id", "run1",
            "--urls-file", str(urls_file)).stdout)
        self.assertEqual(q_init["count"], 2)
        claimed = json.loads(self.run_cli(
            SCRIPTS / "apply_queue.py", "claim", "--slot", "2").stdout)
        self.assertEqual(claimed["status"], "claimed")
        self.assertEqual(claimed["item"]["url"], "https://example.com/jobs/1")
        self.assertEqual(claimed["item"]["slot"], "2")
        # Duplicate preflight: tracker already has job 2 -> claim skips it.
        self.run_cli(SCRIPTS / "apply_tracker.py", "upsert",
                     "--url", "https://example.com/jobs/2",
                     "--company", "Example", "--role", "Admin", "--status", "applied")
        dup = json.loads(self.run_cli(
            SCRIPTS / "apply_queue.py", "claim", "--slot", "2").stdout)
        self.assertEqual(dup["status"], "duplicate")
        self.run_cli(SCRIPTS / "apply_queue.py", "update",
                     "--url", "https://example.com/jobs/1", "--status", "done")
        status = json.loads(self.run_cli(SCRIPTS / "apply_queue.py", "status").stdout)
        self.assertEqual(status["counts"].get("done"), 1)
        self.assertEqual(status["counts"].get("duplicate"), 1)

        # Career-ops profile import proposes/applies referee pool, education and
        # employment history.
        career = Path(self.tmp.name) / "career-ops"
        (career / "config").mkdir(parents=True)
        (career / "config" / "profile.yml").write_text(json.dumps({
            "candidate": {"full_name": "Alex Example", "email": "alex@example.com",
                          "phone": "+44 7000 000000"},
            "application_details": {
                "title": "Mr",
                "referee_pool": [{"company": "Acme Ltd", "name": "Jane Ref",
                                  "job_title": "HR Manager", "telephone": "0123",
                                  "email": "jane@acme.test", "address": "1 Main St"}],
                "qualifications": [{"name": "GCSE Mathematics", "grade": "A",
                                    "institution": "Example School", "year": "2012"}],
                "employment_financials": [{"company": "Old Co", "role": "Admin",
                                           "start": "2021-01", "end": "2022-02",
                                           "salary": "£25,000"}],
            },
        }), encoding="utf-8")
        env = dict(self.env)
        env["CAREER_OPS_DIR"] = str(career)
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "apply_store.py"), "import-profile"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        imported = json.loads(proc.stdout)
        self.assertEqual(imported["status"], "imported")
        listed = json.loads(self.run_cli(SCRIPTS / "apply_store.py", "list").stdout)
        work = listed["applicant"]["work"]
        self.assertEqual(work["referees"][0]["name"], "Jane Ref")
        self.assertEqual(work["education"][0]["qualification"], "GCSE Mathematics")
        self.assertEqual(work["employment_history"][0]["company"], "Old Co")


if __name__ == "__main__":
    unittest.main()
