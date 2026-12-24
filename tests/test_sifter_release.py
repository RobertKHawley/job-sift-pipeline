#!/usr/bin/env python3
"""Offline tests for the URL Sifter release installer and export extraction."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sifter_release  # noqa: E402


def make_archive(path: Path, version: str = "0.1.0", name: str = "URL Sifter",
                 extra: dict | None = None) -> Path:
    files = {
        "manifest.json": json.dumps({
            "manifest_version": 3,
            "name": name,
            "version": version,
        }),
        "app.html": "<!doctype html><title>URL Sifter</title>",
        "assets/app.js": "console.log('sifter');",
    }
    if extra:
        files.update(extra)
    with zipfile.ZipFile(path, "w") as archive:
        for member, content in files.items():
            archive.writestr(member, content)
    return path


def write_sums(archive: Path, digest: str | None = None) -> Path:
    if digest is None:
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    sums = archive.with_name("SHA256SUMS")
    sums.write_text("%s  %s\n" % (digest, archive.name), encoding="utf-8")
    return sums


class ReleaseInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="url-sifter-release-test-")
        self.base = Path(self.tmp.name)
        self.home = self.base / "sift-home"
        self.runs = self.base / "runs"
        self.apply_home = self.base / "apply-home"
        self.env = dict(os.environ)
        self.env["SIFT_HOME"] = str(self.home)
        self.env["CAREER_OPS_INC_RUNS"] = str(self.runs)
        self.env["APPLY_HOME"] = str(self.apply_home)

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

    def test_install_from_release_archive_and_idempotency(self):
        archive = make_archive(self.base / "url-sifter-0.1.0-chrome.zip")
        write_sums(archive)

        installed = json.loads(self.run_cli(
            SCRIPTS / "readiness.py", "--install-extension",
            "--extension-archive", archive,
        ).stdout)
        self.assertEqual(installed["status"], "installed")
        self.assertEqual(installed["version"], "0.1.0")
        self.assertEqual(installed["source"], "local-archive")
        target = self.home / "URL-sifter"
        self.assertEqual(Path(installed["path"]), target)
        self.assertTrue((target / "manifest.json").is_file())
        self.assertTrue((target / "assets" / "app.js").is_file())
        metadata = json.loads((self.home / "extension-release.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["version"], "0.1.0")
        self.assertEqual(metadata["sha256"], installed["sha256"])
        config = (self.home / "config.yml").read_text(encoding="utf-8")
        self.assertIn(str(target), config)

        marker = target / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        again = json.loads(self.run_cli(
            SCRIPTS / "readiness.py", "--install-extension",
            "--extension-archive", archive,
        ).stdout)
        self.assertEqual(again["status"], "up_to_date")
        self.assertTrue(marker.is_file())

        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["extension"]["path"], str(target))
        self.assertEqual(report["extension"]["version"], "0.1.0")
        self.assertIn("release", report["extension"]["source"])
        # Installed but not loaded in a browser profile yet.
        self.assertEqual(report["checks"]["extension"]["status"], "missing")
        self.assertIn("Load unpacked", report["checks"]["extension"]["fix"])

    def test_install_rejects_checksum_mismatch(self):
        archive = make_archive(self.base / "url-sifter-0.1.0-chrome.zip")
        write_sums(archive, digest="0" * 64)
        proc = self.run_cli(
            SCRIPTS / "readiness.py", "--install-extension",
            "--extension-archive", archive, check=False)
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "blocked")
        self.assertIn("SHA-256 mismatch", data["reason"])
        self.assertFalse((self.home / "URL-sifter").exists())

    def test_install_rejects_unsafe_or_wrong_archive(self):
        unsafe = make_archive(self.base / "unsafe.zip",
                              extra={"../escape.txt": "bad"})
        sums = write_sums(unsafe)
        self.assertTrue(sums.is_file())
        proc = self.run_cli(
            SCRIPTS / "readiness.py", "--install-extension",
            "--extension-archive", unsafe, check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("unsafe archive entry", json.loads(proc.stdout)["reason"])
        self.assertFalse((self.home / "URL-sifter").exists())

        wrong_name = make_archive(self.base / "wrong.zip", name="Other Extension")
        write_sums(wrong_name)
        proc = self.run_cli(
            SCRIPTS / "readiness.py", "--install-extension",
            "--extension-archive", wrong_name, check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("manifest name", json.loads(proc.stdout)["reason"])

    def test_install_latest_uses_github_release_and_verifies(self):
        archive = make_archive(self.base / "url-sifter-0.2.0-chrome.zip", version="0.2.0")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        release = {
            "tag_name": "v0.2.0",
            "draft": False,
            "prerelease": False,
            "assets": [
                {"name": "SHA256SUMS",
                 "browser_download_url": "https://example.invalid/SHA256SUMS"},
                {"name": "url-sifter-0.2.0-chrome.zip",
                 "browser_download_url": "https://example.invalid/chrome.zip"},
            ],
        }
        sums_text = "%s  url-sifter-0.2.0-chrome.zip\n" % digest

        def fake_download(url, dest, token=None, timeout=120):
            self.assertEqual(url, "https://example.invalid/chrome.zip")
            dest.write_bytes(archive.read_bytes())

        with mock.patch.object(sifter_release, "fetch_latest_release",
                               return_value=release) as fetch, \
                mock.patch.object(sifter_release, "_download_bytes",
                                  return_value=sums_text.encode("utf-8")), \
                mock.patch.object(sifter_release, "_download_file",
                                  side_effect=fake_download) as download:
            first = sifter_release.install_latest(self.home)
            self.assertEqual(first["status"], "installed")
            self.assertEqual(first["version"], "0.2.0")
            self.assertEqual(first["tag"], "v0.2.0")
            self.assertEqual(first["source"], "github-release")
            self.assertEqual(download.call_count, 1)
            second = sifter_release.install_latest(self.home)
            self.assertEqual(second["status"], "up_to_date")
            self.assertEqual(second["version"], "0.2.0")
            self.assertEqual(download.call_count, 1)
            self.assertEqual(fetch.call_count, 2)

    def test_bad_remote_checksum_is_rejected(self):
        archive = make_archive(self.base / "url-sifter-0.2.0-chrome.zip", version="0.2.0")
        release = {
            "tag_name": "v0.2.0",
            "assets": [
                {"name": "SHA256SUMS",
                 "browser_download_url": "https://example.invalid/SHA256SUMS"},
                {"name": "url-sifter-0.2.0-chrome.zip",
                 "browser_download_url": "https://example.invalid/chrome.zip"},
            ],
        }

        def fake_download(url, dest, token=None, timeout=120):
            dest.write_bytes(archive.read_bytes())

        with mock.patch.object(sifter_release, "fetch_latest_release",
                               return_value=release), \
                mock.patch.object(
                    sifter_release, "_download_bytes",
                    return_value=("%s  url-sifter-0.2.0-chrome.zip\n" % ("f" * 64)).encode()), \
                mock.patch.object(sifter_release, "_download_file",
                                  side_effect=fake_download):
            with self.assertRaises(sifter_release.ReleaseError) as ctx:
                sifter_release.install_latest(self.home)
            self.assertIn("SHA-256 mismatch", str(ctx.exception))
        self.assertFalse((self.home / "URL-sifter").exists())

    def test_store_installed_extension_is_detected_without_unpacked_dir(self):
        self.run_cli(SCRIPTS / "readiness.py", "--init-config")
        prefs_dir = self.home / "browser-profile" / "Default"
        prefs_dir.mkdir(parents=True)
        ext_id = "abcdefghijklmnopabcdefghijklmnop"
        (prefs_dir / "Preferences").write_text(json.dumps({
            "extensions": {"settings": {ext_id: {
                "path": "",
                "manifest": {"name": "URL Sifter", "version": "0.1.0"},
            }}},
        }), encoding="utf-8")
        report = json.loads(self.run_cli(SCRIPTS / "readiness.py", check=False).stdout)
        self.assertEqual(report["checks"]["extension"]["status"], "ok")
        self.assertIn("URL Sifter 0.1.0", report["checks"]["extension"]["detail"])
        self.assertIn("browser profile install", report["checks"]["extension"]["detail"])
        self.assertEqual(report["extension"]["detected_id"], ext_id)
        self.assertEqual(report["extension"]["version"], "0.1.0")
        self.assertEqual(report["extension"]["source"], "browser profile install")
        recorded = json.loads(self.run_cli(
            SCRIPTS / "readiness.py", "--use-detected-extension-id").stdout)
        self.assertEqual(recorded["extension_id"], ext_id)


class SifterExportV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sifter-export-test-")
        self.base = Path(self.tmp.name)
        self.home = self.base / "sift-home"
        self.runs = self.base / "runs"
        self.env = dict(os.environ)
        self.env["SIFT_HOME"] = str(self.home)
        self.env["CAREER_OPS_INC_RUNS"] = str(self.runs)

    def tearDown(self):
        self.tmp.cleanup()

    def extract(self, export: Path, run_id: str) -> dict:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "sifter.py"), "extract",
             "--export", str(export), "--run-id", run_id],
            cwd=str(ROOT), env=self.env, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            self.fail("extract failed (%d)\n%s\n%s" % (
                proc.returncode, proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def test_v010_tsv_export_status_and_url_columns(self):
        export = self.base / "url-screening-2026-12-23.tsv"
        export.write_text(
            "Destination\t__row\t__status\t__status_label\t__url\t__prefilter_status\t__page_status\n"
            "https://example.com/jobs/1\t1\tmatched\tMatched\thttps://example.com/jobs/1\tpassed\tmatched\n"
            "https://example.com/jobs/2\t2\tfiltered_out\tFiltered out\thttps://example.com/jobs/2\tfiltered\t\n"
            "https://example.com/jobs/3\t3\terror\tError\thttps://example.com/jobs/3\t\t\n"
            "https://example.com/jobs/4\t4\tblocked\tSite interrupted\thttps://example.com/jobs/4\tpassed\tblocked\n"
            "https://example.com/jobs/5\t5\tnot_screened\tNot screened\thttps://example.com/jobs/5\t\t\n",
            encoding="utf-8",
        )
        data = self.extract(export, "tsv-v010")
        self.assertEqual(data["counts"],
                         {"matched": 1, "skipped": 1, "blocked": 2, "unknown": 1})
        self.assertEqual(data["accepted_urls"], ["https://example.com/jobs/1"])

    def test_v2_json_export_extracts_nested_rows(self):
        export = self.base / "url-screening-2026-12-23.json"
        export.write_text(json.dumps({
            "app": "url-sifter",
            "version": 2,
            "columns": ["Link"],
            "rows": [
                {"row": 1, "data": {"Link": "https://example.com/jobs/a"},
                 "status": "matched",
                 "prefilter": {"status": "passed"},
                 "page": {"status": "matched"}},
                {"row": 2, "data": {"Link": "https://example.com/jobs/b"},
                 "status": "skipped",
                 "prefilter": {"status": "passed"},
                 "page": {"status": "skipped"}},
                {"row": 3, "data": {"Link": "https://example.com/jobs/c"},
                 "status": "filtered_out",
                 "prefilter": {"status": "filtered"},
                 "page": {"status": "not_queued"}},
                {"row": 4, "data": {"Link": "https://example.com/jobs/d"},
                 "status": "error",
                 "prefilter": {"status": "passed"},
                 "page": {"status": "error"}},
            ],
        }), encoding="utf-8")
        data = self.extract(export, "json-v2")
        self.assertEqual(data["counts"],
                         {"matched": 1, "skipped": 2, "blocked": 1, "unknown": 0})
        self.assertEqual(data["accepted_urls"], ["https://example.com/jobs/a"])

    def test_v2_json_uses_visited_url_when_data_has_no_url_column(self):
        export = self.base / "url-screening-2026-12-23.json"
        export.write_text(json.dumps({
            "app": "url-sifter",
            "version": 2,
            "columns": ["Title"],
            "rows": [
                {"row": 1, "data": {"Title": "Role"},
                 "status": "matched",
                 "page": {"status": "matched",
                          "visitedUrl": "https://example.com/jobs/visited"}},
            ],
        }), encoding="utf-8")
        data = self.extract(export, "json-v2-visited")
        # No dataset URL column, but visitedUrl gives the accepted row URL.
        self.assertEqual(data["accepted_urls"], ["https://example.com/jobs/visited"])


if __name__ == "__main__":
    unittest.main()
