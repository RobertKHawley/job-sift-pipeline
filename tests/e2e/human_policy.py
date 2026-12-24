#!/usr/bin/env python3
"""Deterministic fake-human policy for the E2E test.

Maps the pipeline's waiting reports/questions to fixture facts and performs the
corresponding human-side browser/file actions through ``HumanProxy``.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


class HumanPolicy:
    def __init__(self, proxy, fixtures_dir: Path, workspace: Path,
                 artifacts: Path, env: dict | None = None):
        self.proxy = proxy
        self.fixtures_dir = Path(fixtures_dir)
        self.workspace = Path(workspace)
        self.artifacts = Path(artifacts)
        self.env = env or os.environ
        self.fixture = json.loads((self.fixtures_dir / "applicant.json").read_text(encoding="utf-8"))
        self.preset_text = (self.fixtures_dir / "preset.json").read_text(encoding="utf-8")
        self.model = self.env.get("OPENCODE_MODEL", "")
        self.setup_model = self.env.get("OPENCODE_SETUP_MODEL") or self.model
        self.actions_log: list[dict] = []
        self._last_reply: str | None = None
        self._repeat_count = 0
        self.final_review_checked_before_submit = False
        self.submitted_at: float | None = None

    # --- fixture text --------------------------------------------------------

    def _facts_summary(self) -> str:
        p = self.fixture["personal"]
        w = self.fixture["work"]
        return (
            "Here are my details: Name: {full_name}; Email: {email}; Phone: {phone}; "
            "Address: {address_line1}, {city}, {county}, {postcode}, {country}; "
            "LinkedIn: {linkedin}; Website: {website}; Currently employed: Yes as "
            "{current_job_title} at {current_employer} since {current_start_date} "
            "({employment_type}); Previous employer: {previous}; Right to work in the "
            "United Kingdom: Yes; Sponsorship required: No; Notice period: {notice}; "
            "Available from: {available}; Salary expectation: {salary}; Full UK driving "
            "licence: Yes; Happy with hybrid/remote: Yes; Willing to relocate: No; "
            "How heard: Company website; Privacy policy consent: Yes."
        ).format(
            full_name=p["full_name"], email=p["email"], phone=p["phone"],
            address_line1=p["address_line1"], city=p["city"], county=p["county"],
            postcode=p["postcode"], country=p["country"], linkedin=p["linkedin"],
            website=p["website"], current_job_title=w["current_job_title"],
            current_employer=w["current_employer"], current_start_date=w["current_start_date"],
            employment_type=w["employment_type"],
            previous="; ".join(w.get("previous_employers") or []),
            notice=w["notice_period"], available=w["available_from"],
            salary=w["salary_expectation"],
        )

    def answer_for(self, text: str) -> str:
        t = _norm(text).lower()
        p = self.fixture["personal"]
        w = self.fixture["work"]
        answers: list[str] = []

        def add(label: str, value: str) -> None:
            if value:
                answers.append("%s: %s" % (label, value))

        if any(k in t for k in ("which model", "model and", "model/thinking", "thinking effort",
                                "model override", "models and effort", "provider/model",
                                "which provider", "per-user model", "model choice",
                                "models to use", "model for", "model config")) or \
                ("model" in t and any(k in t for k in ("choose", "preferred", "which", "override"))):
            mapping = (
                "Use model %s for job-setup, and %s for job-seeker, job-scraper, job-sifter, "
                "job-administrator, and job-status. Write that into .opencode/opencode.json."
                % (self.setup_model, self.model)
            )
            add("Model configuration", mapping)
        if "career-ops" in t or ("optional" in t and "backup" in t):
            add("Career-ops backup", "No thanks, skip career-ops. Do not install it.")
        if any(k in t for k in ("cv track", "cv tracks", "cv-tracks", "which cv", "your cv",
                                "resume", "cv markdown", "cv pdf", ".apply/cv")):
            track = self.fixture["cv_tracks"]["admin"]
            add("CV tracks", "Use one CV track named admin for %s, with markdown %s and PDF %s."
                % (track["when"], track["cv"], track["pdf"]))
        if any(k in t for k in ("webmail url", "mailbox url", "email url", "webmail address",
                                "email provider url", "what is the webmail")):
            # A direct answer is expected here; return only the URL.
            return self.fixture["mailbox_url"]
        if any(k in t for k in ("standing rule", "rules.yml", "any rules", "special rules")):
            add("Rules", self.fixture["rules"])

        # Essay / application-specific question (must come before generic fields).
        if any(k in t for k in ("why do you want", "why example", "motivation", "why are you applying",
                                "why this role", "why us")):
            add("Motivation", self.fixture["essay_answers"]["why_example_ltd"])

        # Personal details.
        if re.search(r"\bfirst name\b|\bgiven name\b|\bforename\b", t):
            add("First name", p["first_name"])
        if re.search(r"\blast name\b|\bsurname\b|\bfamily name\b", t):
            add("Last name", p["last_name"])
        if re.search(r"\b(full name|your name|legal name|preferred name|known as)\b", t) and not \
                re.search(r"\bfirst name\b|\blast name\b", t):
            add("Full name", p["full_name"])
        if re.search(r"\bemail\b|\be-mail\b", t) and "mailbox" not in t and "webmail" not in t:
            add("Email", p["email"])
        if re.search(r"\bphone\b|\bmobile\b|\btelephone\b|\bcontact number\b", t):
            add("Phone", p["phone"])
        if re.search(r"\blinkedin\b", t):
            add("LinkedIn", p["linkedin"])
        if re.search(r"\bwebsite\b|\bportfolio\b", t):
            add("Website", p["website"])
        if re.search(r"\baddress line 1\b|\bstreet address\b|\baddress 1\b", t):
            add("Address line 1", p["address_line1"])
        if re.search(r"\bcity\b|\btown\b", t):
            add("City", p["city"])
        if re.search(r"\bcounty\b|\bstate\b|\bregion\b", t):
            add("County", p["county"])
        if re.search(r"\bpostcode\b|\bpostal code\b|\bzip\b", t):
            add("Postcode", p["postcode"])
        if re.search(r"\bcountry\b", t):
            add("Country", p["country"])
        if re.search(r"\b(full address|home address|postal address|your address)\b", t) and not \
                re.search(r"\baddress line 1\b|\bstreet address\b", t):
            add("Full address", "%s, %s, %s, %s, %s" % (
                p["address_line1"], p["city"], p["county"], p["postcode"], p["country"]))

        # Employment facts.
        if any(k in t for k in ("currently employed", "are you employed", "currently working",
                                "currently in employment", "employment status")):
            add("Employment", "Yes, currently employed as %s at %s." % (
                w["current_job_title"], w["current_employer"]))
        if any(k in t for k in ("current employer", "present employer", "employer name",
                                "current company", "company you work for")):
            add("Current employer", w["current_employer"])
        if any(k in t for k in ("current job title", "current role", "present job title",
                                "current position", "current title")):
            add("Current job title", w["current_job_title"])
        if any(k in t for k in ("start date at current", "current role start", "when did you start",
                                "start date")):
            add("Start date", w["current_start_date"])
        if any(k in t for k in ("employment type", "contract type", "full time or part time")):
            add("Employment type", w["employment_type"])
        if any(k in t for k in ("previous employer", "employment history", "previous employment")):
            add("Previous employers", "; ".join(w.get("previous_employers") or []))
        if any(k in t for k in ("right to work", "authorized to work", "authorised to work",
                                "legally authorized", "legally authorised", "work authorization",
                                "work authorisation")):
            add("Right to work", "Yes, I have the right to work in the United Kingdom.")
        if any(k in t for k in ("sponsorship", "visa")):
            add("Sponsorship", "No, I do not require sponsorship.")
        if "driving licen" in t:
            add("Driving licence", "Yes, I have a full clean UK driving licence.")
        if "notice period" in t or ("privacy" not in t and "notice" in t and
                                    any(k in t for k in ("your notice", "how much notice",
                                                         "what notice", "give notice"))):
            add("Notice period", w["notice_period"])
        if any(k in t for k in ("available from", "availability", "earliest start")):
            add("Available from", w["available_from"])
        if any(k in t for k in ("salary", "compensation", "pay expectation", "desired pay")):
            add("Salary expectation", w["salary_expectation"])
        if any(k in t for k in ("remote", "hybrid")):
            add("Remote/hybrid", "Yes, happy with hybrid or remote working.")
        if "relocat" in t:
            add("Relocation", "No, I am not willing to relocate.")
        if any(k in t for k in ("how did you hear", "heard about", "find out about")):
            add("How heard", "Company website")
        if any(k in t for k in ("privacy policy", "privacy notice", "consent")):
            add("Privacy consent", "Yes, I agree and consent to the privacy policy and applicant privacy notice.")

        if not answers:
            return ""
        # Deduplicate labels while preserving order.
        seen = set()
        unique = []
        for line in answers:
            label = line.split(":", 1)[0]
            if label in seen:
                continue
            seen.add(label)
            unique.append(line)
        return "\n".join(unique)

    # --- actions -------------------------------------------------------------

    def _record(self, action: str, text: str, result: str) -> None:
        entry = {"at": time.time(), "action": action, "waiting_text": _norm(text)[:1500],
                 "result": result[:500]}
        self.actions_log.append(entry)
        print("[human-policy] %s -> %s" % (action, result[:200]), flush=True)

    def _wants_cv_files(self, t: str) -> bool:
        if "cv" in t and any(k in t for k in (
            "file", "pdf", "markdown", "track", ".apply/cv", "provide", "add", "place",
            "put", "upload", "resume", "where", "ensure", "copy",
        )):
            return True
        return any(k in t for k in (".apply/cv", "cv-tracks"))

    def handle_text(self, text: str, report: dict | None = None,
                    *, allow_action: bool = True) -> dict:
        """Either perform a human action or answer a question.

        Returns {"kind": "action"|"answer"|"none", "reply": str}.
        """
        t = _norm(text).lower()
        report = report or {}

        if allow_action:
            # 1. Browser check tab visibility.
            if ("job pipeline browser check" in t or "check tab" in t or
                    ("can you see" in t and ("tab" in t or "browser" in t)) or
                    "browser check" in t):
                result = self.proxy.wait_for_check_tab()
                if not result.get("visible"):
                    raise RuntimeError("browser check tab is not visible on the desktop: %s"
                                       % result.get("titles"))
                self._record("verify_browser_check_tab", text,
                             "visible window + screenshot %s" % result.get("screenshot"))
                return {"kind": "action",
                        "reply": "Yes, I can see the tab titled 'job pipeline browser check'."}

            # 2. Load/reload unpacked extension in chrome://extensions.
            if ("chrome://extensions" in t or "load unpacked" in t or
                    "unpacked" in t and "url sifter" in t or
                    ("developer mode" in t and ("extension" in t or "url sifter" in t)) or
                    ("load" in t and "url sifter" in t and "extension" in t) or
                    ("reload" in t and "url sifter" in t and "extension" in t)):
                ext_id = self.proxy.load_extension()
                self._record("load_extension", text, "loaded extension %s" % ext_id)
                return {"kind": "action",
                        "reply": "Done — the URL Sifter extension is loaded in the persistent browser."}

            # 3. TypeSafe / Jev API key + Test connection.
            if ((("typesafe" in t or "jev" in t) and ("api key" in t or "key" in t)) or
                    "test connection" in t) and not any(
                        k in t for k in ("checks", "expressions", "thresholds", "presets",
                                         "configure the sifter", "configure url sifter")):
                api_key = self.env.get("TYPESAFE_API_KEY") or self.env.get("JEV_API_KEY") or ""
                self.proxy.configure_extension_settings(api_key)
                self._record("configure_typesafe_key", text, "saved key and connection test passed")
                return {"kind": "action",
                        "reply": "Done — I saved the TypeSafe API key in URL Sifter and Test connection succeeds."}

            # 4. Human configures screening checks/expressions/targets/run behavior.
            if any(k in t for k in ("configure url sifter", "configure the sifter",
                                    "configure sifter", "screening checks", "screening configuration",
                                    "checks/expressions", "checks, expressions", "thresholds",
                                    "run behavior", "presets", "configure the screening")):
                self.proxy.import_sifter_preset(self.preset_text)
                self._record("configure_sifter", text, "imported fixture preset through Presets UI")
                return {"kind": "action",
                        "reply": "Done — I configured URL Sifter with checks and thresholds in the extension UI."}

            # 5. CV files.
            if self._wants_cv_files(t):
                copied = self.proxy.copy_cv_fixtures()
                track = self.fixture["cv_tracks"]["admin"]
                self._record("copy_cv_fixtures", text, json.dumps(copied))
                return {"kind": "action",
                        "reply": ("Done — I added my CV files at %s and %s. Use track admin (%s)."
                                  % (track["cv"], track["pdf"], track["when"]))}

            # 6. Mailbox open/verify inbox vs webmail URL question vs opt-in question.
            if any(k in t for k in ("mailbox", "webmail", "inbox")) and any(
                    k in t for k in ("sign in", "log in", "login", "visible", "open the",
                                     "in the browser", "in the visible", "verify the inbox")):
                self.proxy.verify_mailbox()
                self._record("verify_mailbox", text, "mock inbox visible")
                return {"kind": "action",
                        "reply": "Done — the mailbox inbox is visible in the browser."}
            if any(k in t for k in ("mailbox", "webmail", "inbox")) and (
                    "url" in t or "address" in t):
                url = self.fixture["mailbox_url"]
                self._record("provide_mailbox_url", text, url)
                return {"kind": "answer", "reply": url}
            if any(k in t for k in ("mailbox", "webmail", "inbox")) and any(
                    k in t for k in ("set up", "configure", "optional", "want", "should")):
                self._record("confirm_mailbox_setup", text, "yes")
                return {"kind": "answer",
                        "reply": "Yes, please set up the application mailbox for status sync. "
                                 "Use webmail URL %s." % self.fixture["mailbox_url"]}

            # 7. New site config approval.
            if any(k in t for k in ("new site config", ".sift/sites", "accept-new-site",
                                    "sitemap", "site config")) and any(
                    k in t for k in ("approve", "approval", "confirm", "accept", "question")):
                sites = sorted((self.workspace / ".sift" / "sites").glob("*.json"))
                if not sites:
                    raise RuntimeError("asked to approve a new site config but no .sift/sites/*.json exists")
                self._record("approve_site_config", text, "approved %s" % [p.name for p in sites])
                return {"kind": "action", "reply": "Approved — proceed with this site config."}

            # 8. Paused sifter match review.
            if any(k in t for k in ("review the matched page", "paused on a match",
                                    "continue when ready", "skip match", "matched page",
                                    "match review", "paused on match")):
                self.proxy.continue_sifter_paused_match()
                self._record("continue_sifter_match", text, "clicked Continue")
                return {"kind": "action",
                        "reply": "Done — I reviewed the match and clicked Continue in URL Sifter."}

            # 9. Final application review / Submit.
            if any(k in t for k in ("final-review", "final review", "review the application",
                                    "submit it yourself", "submit the application",
                                    "have submitted the application", "submit yourself",
                                    "human_action: review the completed application")):
                before = self.proxy.fixture_state()
                if before.get("submissions"):
                    raise RuntimeError("fixture already has a submission before final review")
                self.final_review_checked_before_submit = True
                self.submitted_at = time.time()
                result = self.proxy.submit_application()
                self._record("submit_application", text,
                             "clicked Submit; submission %s" % result["submission"]["id"])
                return {"kind": "action",
                        "reply": "Submitted — I reviewed and submitted the application in the browser."}

            # 10. Consent to the setup agent installing missing dependencies.
            install_terms = ("install", "download", "apt-get", "apt install", "package",
                             "dependency", "dependencies", "uv ", "browser-use",
                             "browser-harness", "pyyaml", "python3-yaml", "chrome",
                             "chromium", "sudo")
            permission_terms = ("approve", "approval", "permission", "consent", "may i",
                                "can i", "should i", "would you like", "do you want",
                                "want me", "shall i", "allow", "authorize", "authorise",
                                "go ahead", "ok to", "confirm", "proceed", "?", "question")
            if any(k in t for k in install_terms) and any(k in t for k in permission_terms):
                self._record("approve_dependency_install", text,
                             "approved dependency/browser installation")
                return {"kind": "action",
                        "reply": "Approved — yes, please download and install the missing "
                                 "dependency yourself. You may use sudo if needed."}

        # Questions / answers.
        answer = self.answer_for(text)
        if answer:
            return {"kind": "answer", "reply": answer}
        if report.get("question"):
            # Generic fixture facts fallback for an unrecognised phrasing.
            fallback = self._facts_summary()
            return {"kind": "answer", "reply": fallback}
        if any(k in t for k in ("reply done", "tell me when", "let me know when", "waiting for you")):
            return {"kind": "answer", "reply": "done"}
        return {"kind": "none", "reply": ""}

    # --- form handling -------------------------------------------------------

    def _choose_option(self, field: dict, desired: str, *, confirmation: bool) -> str:
        options = field.get("options") or []
        if not options:
            return desired
        def labels(o):
            return (str(o.get("label") or o.get("value") or "")).lower()
        def values(o):
            return str(o.get("value") or o.get("label") or "")
        if confirmation:
            for pattern in (r"done|continue|approve|confirm|proceed", r"\byes\b"):
                for opt in options:
                    if re.search(pattern, labels(opt)) and not re.search(r"cancel|stop|skip|reject|no\b", labels(opt)):
                        return values(opt)
        # exact / substring match of answer, then yes/no heuristics
        desired_low = desired.lower()
        for opt in options:
            if labels(opt) == desired_low or values(opt).lower() == desired_low:
                return values(opt)
        for opt in options:
            if labels(opt) and (labels(opt) in desired_low or desired_low in labels(opt)):
                return values(opt)
        if re.match(r"^\s*(no|false)\b", desired_low):
            for opt in options:
                if re.match(r"^\s*(no|false)\b", labels(opt)):
                    return values(opt)
        if re.match(r"^\s*(yes|true)\b", desired_low):
            for opt in options:
                if re.match(r"^\s*(yes|true|i agree|agree)\b", labels(opt)):
                    return values(opt)
        for opt in options:
            if re.search(r"done|continue|approve|confirm", labels(opt)) and not re.search(r"cancel|stop|skip", labels(opt)):
                return values(opt)
        return values(options[0])

    def answer_form(self, form: dict) -> dict:
        fields = form.get("fields") or []
        title = str(form.get("title") or "")
        metadata_text = json.dumps(form.get("metadata") or {}, ensure_ascii=False, sort_keys=True)
        descriptions = [str(f.get("title") or "") + " " + str(f.get("description") or "") +
                        " " + " ".join(str(o.get("label") or o.get("value") or "")
                                       for o in (f.get("options") or []))
                        for f in fields]
        combined = _norm(title + " " + metadata_text + " " + " ".join(descriptions))

        decision = self.handle_text(combined, allow_action=True)
        if decision["kind"] == "none" and len(fields) == 1:
            decision = self.handle_text(_norm(title + " " + descriptions[0] +
                                              " " + str(fields[0].get("key") or "")))

        answer: dict = {}
        for field in fields:
            key = str(field.get("key") or "answer")
            ftype = str(field.get("type") or "string")
            field_text = _norm(title + " " + str(field.get("title") or "") + " " +
                               str(field.get("description") or ""))
            if ftype == "boolean":
                if decision["kind"] == "action":
                    answer[key] = True
                else:
                    field_answer = self.answer_for(field_text) or decision["reply"] or "Yes"
                    answer[key] = not bool(re.match(r"^\s*(no|false)\b", field_answer.lower()))
                continue
            if ftype == "multiselect":
                opts = field.get("options") or []
                if opts:
                    answer[key] = [self._choose_option(field, decision["reply"] or "Yes",
                                                       confirmation=decision["kind"] == "action")]
                else:
                    answer[key] = []
                continue
            desired = decision["reply"] if decision["reply"] else self.answer_for(field_text)
            if not desired and len(fields) > 1:
                desired = self.answer_for(field_text)
            if not desired:
                desired = self._facts_summary() if decision["kind"] != "action" else "Done — continue"
            if field.get("options"):
                desired = self._choose_option(field, desired, confirmation=decision["kind"] == "action")
            elif ftype in ("number",):
                m = re.search(r"-?\d+(?:\.\d+)?", desired)
                desired = float(m.group(0)) if m else 0
            elif ftype == "integer":
                m = re.search(r"-?\d+", desired)
                desired = int(m.group(0)) if m else 0
            answer[key] = desired

        # Guard against an accidental infinite loop on the same pending form,
        # without counting identical confirmations across distinct forms.
        reply_sig = "%s|%s" % (str(form.get("id") or ""), json.dumps(answer, sort_keys=True))
        if reply_sig == self._last_reply:
            self._repeat_count += 1
            if self._repeat_count >= 4:
                raise RuntimeError("human policy repeated the same answer 4 times to: %s"
                                   % combined[:500])
        else:
            self._last_reply = reply_sig
            self._repeat_count = 0
        self._record("form_reply", combined, reply_sig)
        return answer

    def reply_text_for_wait(self, text: str, report: dict | None = None) -> str:
        decision = self.handle_text(text, report=report)
        if decision["kind"] == "none":
            if report and report.get("question"):
                return self._facts_summary()
            if any(k in text.lower() for k in ("waiting for you", "reply done", "let me know",
                                               "tell me when", "when finished", "when done")):
                return "done"
            return "done"
        return decision["reply"]
