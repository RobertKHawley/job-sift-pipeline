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
        self.runs = base / "runs"
        self.env = dict(os.environ)
        self.env["SIFT_HOME"] = str(self.home)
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
        cv_dir = self.home / "cv"
        cv_dir.mkdir(parents=True)
        cv_file = cv_dir / "admin-cv.md"
        cv_file.write_text("# Admin CV\n", encoding="utf-8")
        tracks = self.home / "cv-tracks.yml"
        tracks.write_text(json.dumps({
            "tracks": {
                "admin": {"cv": str(cv_file), "when": "administrative roles"},
            }
        }), encoding="utf-8")
        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["cv tracks"]["status"], "ok")
        self.assertIn("admin ->", report["checks"]["cv tracks"]["detail"])
        cv_file.unlink()
        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["cv tracks"]["status"], "missing")
        self.assertIn("no CV file", report["checks"]["cv tracks"]["detail"])


if __name__ == "__main__":
    unittest.main()
