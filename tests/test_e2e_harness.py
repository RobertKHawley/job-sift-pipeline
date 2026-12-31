#!/usr/bin/env python3
"""Offline tests for the Docker E2E harness helpers (no Docker/browser/network)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
E2E = ROOT / "tests" / "e2e"
sys.path.insert(0, str(E2E))

import fixture_server  # noqa: E402
from human_bridge import HumanBridgePolicy  # noqa: E402
from human_policy import HumanPolicy  # noqa: E402


class FakeProxy:
    def __init__(self):
        self.calls = []

    def wait_for_check_tab(self):
        self.calls.append("check")
        return {"visible": True, "screenshot": "shot.png",
                "titles": ["job pipeline browser check - Google Chrome"]}

    def load_extension(self):
        self.calls.append("load")
        return "abcdefghijklmnopabcdefghijklmnop"

    def configure_extension_settings(self, key):
        assert key
        self.calls.append("settings")
        return {"configured": True}

    def import_sifter_preset(self, text):
        assert "Administrative Assistant" in text
        self.calls.append("preset")
        return {"imported": True}

    def copy_cv_fixtures(self):
        self.calls.append("cv")
        return {"copied": ["admin-cv.md", "admin-cv.pdf"]}

    def verify_mailbox(self):
        self.calls.append("mail")
        return {"visible": True}

    def continue_sifter_paused_match(self):
        self.calls.append("continue")
        return {"continued": True}

    def fixture_state(self):
        return {"submissions": []}

    def submit_application(self):
        self.calls.append("submit")
        return {"submitted": True, "submission": {"id": "sub-001"}}


class E2EHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), fixture_server.Handler)
        cls.port = cls.server.server_address[1]
        cls.base = "http://127.0.0.1:%d" % cls.port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return resp.read().decode("utf-8")

    def test_fixture_board_jobs_form_and_submit(self):
        health = json.loads(self.get("/health"))
        self.assertEqual(health["status"], "ok")
        board1 = self.get("/board?q=admin&location=London&page=1")
        self.assertIn("/jobs/admin-assistant-example", board1)
        self.assertIn('class="next"', board1)
        board2 = self.get("/board?q=admin&location=London&page=2")
        self.assertIn("/jobs/software-engineer-sample", board2)
        self.assertNotIn('class="next"', board2)
        job = self.get("/jobs/admin-assistant-example")
        self.assertIn("<title>Administrative Assistant - Example Ltd</title>", job)
        self.assertIn('href="/apply/admin-assistant-example"', job)
        form = self.get("/apply/admin-assistant-example")
        self.assertIn('name="motivation"', form)
        self.assertIn('name="cv"', form)
        self.assertIn("Submit application", form)
        mail = self.get("/mail/")
        self.assertIn("Primary", mail)
        self.assertIn("Application received - Administrative Assistant", mail)

        pdf = (E2E / "fixtures" / "cv" / "admin-cv.pdf").read_bytes()
        boundary = "----e2e" + uuid.uuid4().hex
        chunks = []
        fields = {
            "job_slug": "admin-assistant-example", "first_name": "Alex",
            "last_name": "Example", "email": "alex.example@fixture.test",
            "motivation": "I want to work for Example Ltd.", "privacy_consent": "Yes",
        }
        for key, value in fields.items():
            chunks.append(
                ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                 % (boundary, key, value)).encode("utf-8"))
        chunks.append(
            ('--%s\r\nContent-Disposition: form-data; name="cv"; filename="admin-cv.pdf"\r\n'
             'Content-Type: application/pdf\r\n\r\n' % boundary).encode("utf-8")
            + pdf + b"\r\n")
        chunks.append(("--%s--\r\n" % boundary).encode("utf-8"))
        req = urllib.request.Request(
            self.base + "/submit", data=b"".join(chunks), method="POST",
            headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertIn("Application submitted successfully", resp.read().decode("utf-8"))
        state = json.loads(self.get("/__admin/state"))
        submission = state["submissions"][-1]
        self.assertEqual(submission["fields"]["first_name"], "Alex")
        self.assertEqual(submission["files"]["cv"]["sha256"], hashlib.sha256(pdf).hexdigest())
        req = urllib.request.Request(self.base + "/__admin/reset", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(json.loads(resp.read())["status"], "reset")

    def test_review_tab_indicator_and_cleanup_validation(self):
        from human_proxy import HumanProxy
        with tempfile.TemporaryDirectory() as tmp:
            proxy = HumanProxy(artifacts=Path(tmp), workspace=Path(tmp))
            snapshot = {
                "found": True,
                "marker": "\U0001F434R-ExampleLtd\u270B Apply for Administrative Assistant - Example Ltd",
                "banner": "\u270B REVIEW NEEDED · Example Ltd — Apply for Administrative "
                          "Assistant · Check this tab, then reply done",
                "banner_visible": True,
                "banner_pointer_events": "none",
                "banner_z_index": "2147483647",
                "icon_type": "image/svg+xml",
                "icon_href": "data:image/svg+xml;charset=utf-8,%3Csvg%3E",
                "outline_style": "solid",
                "outline_width": "3px",
                "outline_color": "rgb(180, 83, 9)",
            }
            self.assertEqual(proxy._validate_review_indicator(snapshot), [])
            missing = dict(snapshot, banner_visible=False, banner_pointer_events="auto",
                           icon_type="", marker="Apply")
            problems = proxy._validate_review_indicator(missing)
            for expected in ("handoff mark", "banner is not visible", "pointer-events",
                             "coloured favicon"):
                self.assertTrue(any(expected in p for p in problems), problems)

            proxy.review_target_id = "review-tab"
            proxy.review_other_target_ids = ["user-tab", "sifter-tab"]
            tabs = [
                {"id": "user-tab", "type": "page", "webSocketDebuggerUrl": "",
                 "title": "Inbox", "url": "http://fixtures/mail/"},
                {"id": "sifter-tab", "type": "page", "webSocketDebuggerUrl": "",
                 "title": "\U0001F434R-AdminAsst\u270B URL Sifter",
                 "url": "chrome-extension://x"},
            ]
            proxy._page_targets = lambda: list(tabs)
            result = proxy.wait_for_review_cleanup(timeout=0.2)
            self.assertTrue(result["closed"])
            self.assertTrue(result["target_gone"])
            self.assertTrue(result["other_tabs_preserved"])
            self.assertEqual(result["leftover_indicator_tabs"], [])

    def test_human_policy_actions_and_answers(self):
        env = dict(os.environ)
        env["TYPESAFE_API_KEY"] = "sk-test"
        env["OPENCODE_MODEL"] = "provider/text-model#low"
        env["OPENCODE_SETUP_MODEL"] = "provider/text-model#high"
        proxy = FakeProxy()
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".sift" / "sites").mkdir(parents=True)
            (workspace / ".sift" / "sites" / "localboard.json").write_text("{}", encoding="utf-8")
            policy = HumanPolicy(proxy, E2E / "fixtures", workspace, Path(tmp), env)
            cases = {
                "Can you see a tab titled 'job pipeline browser check'?": "check",
                "Open chrome://extensions, enable Developer mode, Load unpacked .sift/URL-sifter": "load",
                "URL Sifter -> Settings -> TypeSafe / Jev -> API key -> Test connection": "settings",
                "Configure the screening checks/expressions/targets/run behavior in the extension UI": "preset",
                "Please add your CV PDF and markdown under .apply/cv": "cv",
                "Please sign in to the application mailbox in the visible browser so the inbox is visible": "mail",
                "Approve this new site config .sift/sites/localboard.json?": "approve_site_config",
                "May I install the missing dependencies PyYAML, uv, browser-use and Google Chrome?": "approve_dependency_install",
                "Screening paused on a match. Review the matched page and click Continue when ready.": "continue",
                "Review the completed application in the visible browser and submit it yourself if happy": "submit",
            }
            for text, expected in cases.items():
                reply = policy.handle_text(text, {"question": text})
                self.assertEqual(reply["kind"], "action", text)
            self.assertEqual(proxy.calls, ["check", "load", "settings", "preset", "cv", "mail",
                                           "continue", "submit"])
            self.assertEqual({a["action"] for a in policy.actions_log},
                             {"verify_browser_check_tab", "load_extension",
                              "configure_typesafe_key", "configure_sifter", "copy_cv_fixtures",
                              "verify_mailbox", "approve_site_config",
                              "approve_dependency_install",
                              "continue_sifter_match", "submit_application"})

            self.assertEqual(policy.answer_for("What is the webmail URL?") ,
                             "http://fixtures:8080/mail/")
            privacy = policy.answer_for("Do you consent to the privacy policy and applicant privacy notice?")
            self.assertIn("Privacy consent", privacy)
            self.assertNotIn("Notice period", privacy)
            facts = policy.answer_for("Please provide first name, email, phone and postcode")
            for expected in ("Alex", "alex.example@fixture.test", "07700 900123", "FX1 2AB"):
                self.assertIn(expected, facts)
            model_answer = policy.answer_for("Which model and thinking effort do you want?")
            self.assertIn("provider/text-model#low", model_answer)
            self.assertIn("provider/text-model#high", model_answer)
            essay = policy.answer_for("Why do you want to work for Example Ltd?")
            self.assertIn("Example Ltd", essay)

            form = {
                "id": "f1",
                "title": "Can you see a tab titled 'job pipeline browser check'?",
                "fields": [{"key": "answer", "type": "string", "title": "Reply",
                            "options": [{"value": "done", "label": "Done — continue"},
                                        {"value": "cancel", "label": "Cancel"}]}],
            }
            self.assertEqual(policy.answer_form(form), {"answer": "done"})
            form_url = {"id": "f2", "title": "Mailbox setup",
                        "fields": [{"key": "url", "type": "string", "title": "Webmail URL"}]}
            self.assertEqual(policy.answer_form(form_url),
                             {"url": "http://fixtures:8080/mail/"})

    def test_apply_flow_fixture_form_matching(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import apply_flow
        fixture = json.loads((E2E / "fixtures" / "applicant.json").read_text())
        context = {
            "applicant": {"personal": fixture["personal"], "work": fixture["work"]},
            "answers": fixture["answers"],
            "rules": [],
            "tracks": {"admin": fixture["cv_tracks"]["admin"]},
        }
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f1", "label": "Start date at current employer",
             "name": "current_start_date", "type": "text"}, context, track="admin")
        self.assertEqual(value, "2022-03-01")
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f2",
             "label": "Why do you want to work for Example Ltd? motivation",
             "name": "motivation", "type": "textarea"}, context, track="admin")
        self.assertIsNone(value)
        self.assertEqual(reason, "unknown")
        value, _, _ = apply_flow.resolve_value(
            {"uid": "f3", "label": "Do you have a full UK driving licence? driving_licence",
             "name": "driving_licence", "type": "select"}, context, track="admin")
        self.assertEqual(value, "Yes")
        # With no stored privacy answer, "privacy notice" must not match the
        # notice-period field.
        without_privacy = dict(context)
        without_privacy["answers"] = [a for a in context["answers"]
                                      if "privacy" not in str(a.get("question", "")).lower()]
        value, _, reason = apply_flow.resolve_value(
            {"uid": "f4", "label": "Privacy policy consent — I agree to the privacy policy "
             "and applicant privacy notice. privacy_consent", "name": "privacy_consent",
             "type": "checkbox"}, without_privacy, track="admin")
        self.assertIsNone(value)
        self.assertEqual(reason, "unknown")
        self.assertIn("agree|consent", apply_flow.FILL_JS)

    def test_external_human_bridge_form_round_trip(self):
        import time
        env = dict(os.environ)
        env["TYPESAFE_API_KEY"] = "sk-test"
        env["OPENCODE_MODEL"] = "provider/model#low"
        env["OPENCODE_SETUP_MODEL"] = "provider/model#high"
        proxy = FakeProxy()
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".sift" / "sites").mkdir(parents=True)
            (workspace / ".sift" / "sites" / "localboard.json").write_text("{}", encoding="utf-8")
            bridge = Path(tmp) / "bridge"
            policy = HumanBridgePolicy(proxy, E2E / "fixtures", workspace, Path(tmp),
                                       env, bridge_dir=bridge)
            form = {
                "id": "f1", "title": "Questions",
                "fields": [{"key": "q0", "type": "string", "title": "Install dependencies?",
                            "description": "Approve installing missing dependencies?",
                            "options": [{"value": "Done — continue", "label": "Done — continue"},
                                        {"value": "Cancel", "label": "Cancel"}]}],
            }

            def respond():
                req_path = None
                for _ in range(100):
                    matches = list(bridge.glob("request-req-*.json"))
                    if matches:
                        req_path = matches[0]
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(req_path)
                request = json.loads(req_path.read_text(encoding="utf-8"))
                self.assertEqual(request["kind"], "form")
                self.assertIn("approve_install", request["allowed_tools"])
                self.assertNotIn("sk-test", req_path.read_text(encoding="utf-8"))
                (bridge / ("response-%s.json" % request["id"])).write_text(
                    json.dumps({"tools": ["approve_install"],
                                "form_answers": {"q0": "Done — continue"},
                                "reply": "Approved"}), encoding="utf-8")

            import threading
            thread = threading.Thread(target=respond, daemon=True)
            thread.start()
            answers = policy.answer_form(form)
            thread.join(timeout=5)
            self.assertEqual(answers, {"q0": "Done — continue"})
            self.assertIn("approve_dependency_install",
                          {item["action"] for item in policy.actions_log})

            # Second form: final submission tool must be executed by proxy.
            def respond_submit():
                for _ in range(100):
                    matches = sorted(bridge.glob("request-req-*.json"))
                    if len(matches) >= 2:
                        req_path = matches[-1]
                        break
                    time.sleep(0.05)
                else:
                    self.fail("second request not written")
                request = json.loads(req_path.read_text(encoding="utf-8"))
                (bridge / ("response-%s.json" % request["id"])).write_text(
                    json.dumps({"tools": ["submit_application"],
                                "form_answers": {"q0": "Done — continue"},
                                "reply": "Submitted"}), encoding="utf-8")

            thread = threading.Thread(target=respond_submit, daemon=True)
            thread.start()
            answers = policy.answer_form(form)
            thread.join(timeout=5)
            self.assertEqual(answers, {"q0": "Done — continue"})
            self.assertTrue(policy.final_review_checked_before_submit)
            self.assertIsNotNone(policy.submitted_at)
            self.assertIn("submit_application",
                          {item["action"] for item in policy.actions_log})

    def test_driver_helpers(self):
        import run_e2e
        self.assertEqual(run_e2e.parse_model_ref("provider/model#low"),
                         {"providerID": "provider", "id": "model", "variant": "low"})
        self.assertEqual(run_e2e.parse_model_ref("openrouter/org/model"),
                         {"providerID": "openrouter", "id": "org/model"})
        with self.assertRaises(ValueError):
            run_e2e.parse_model_ref("no-provider")
        holder = type("Holder", (), {"parse_waiting": run_e2e.Runner.parse_waiting})()
        report = holder.parse_waiting(
            "status: waiting\nreason: setup\nstep: browser-check\n"
            "human_action: Can you see the tab?\ndone_when: yes\n")
        self.assertEqual(report["status"], "waiting")
        self.assertEqual(report["step"], "browser-check")
        self.assertIsNone(holder.parse_waiting("status: done\nsummary: finished\n"))

    def test_readiness_reports_dependency_checks(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["SIFT_HOME"] = str(Path(tmp) / "sift")
            env["APPLY_HOME"] = str(Path(tmp) / "apply")
            env["CAREER_OPS_INC_RUNS"] = str(Path(tmp) / "runs")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "readiness.py")],
                cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
            data = json.loads(proc.stdout)
        for capability in ("python yaml", "uv", "browser-use", "browser-harness",
                           "browser-use skill", "browser executable"):
            self.assertIn(capability, data["checks"])
            self.assertIn(data["checks"][capability]["status"], ("ok", "missing"))

    def test_e2e_fixtures_and_exclusions(self):
        preset = json.loads((E2E / "fixtures" / "preset.json").read_text())
        self.assertEqual(preset["app"], "url-sifter")
        self.assertEqual(preset["config"]["urlColumnName"], "job_url")
        check = preset["config"]["checks"][0]
        self.assertEqual(check["targetId"], "page")
        self.assertGreater(check["yesThreshold"], check["noThreshold"])
        applicant = json.loads((E2E / "fixtures" / "applicant.json").read_text())
        self.assertEqual(applicant["personal"]["email"], "alex.example@fixture.test")
        self.assertTrue(applicant["answers"])
        self.assertTrue((E2E / "fixtures" / "cv" / "admin-cv.pdf").read_bytes().startswith(b"%PDF"))

        spec = importlib.util.spec_from_file_location(
            "prepare_workspace", E2E / "prepare_workspace.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        for private in (".sift/config.yml", ".apply/applicant.yml", "runs/r1/urls.csv",
                        ".opencode/opencode.json", "career-ops/x", ".env", ".env.local"):
            self.assertTrue(module.is_excluded(private), private)
        for public in ("tests/e2e/run_e2e.py", "scripts/readiness.py", "README.md"):
            self.assertFalse(module.is_excluded(public), public)


if __name__ == "__main__":
    unittest.main()
