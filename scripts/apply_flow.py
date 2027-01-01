#!/usr/bin/env python3
"""Fast, deterministic apply helper executed inside the browser-use harness.

Usage inside browser-use (via scripts/bu.sh job-administrator):

    import sys; sys.path.insert(0, "scripts")
    import apply_flow
    print(json.dumps(apply_flow.run(
        url="https://...", track=None, helpers=globals(),
        supplied_answers_file=".apply/archive/.../supplied.json",
    ), indent=2))

It reads `.apply/context.json` (applicant facts, answers bank, CV tracks,
preferences), navigates the posting/form in the shared browser, fills known
fields, uploads the selected PDF CV, advances simple step pages, and stops at
final review. It never clicks Submit/Send/Apply or a final “Continue” that
submits a multi-step application; if a confirmation page is reached it returns
`submitted_unexpectedly`. Unknown fields are returned to the agent for the
human; dead/closed/already-applied/duplicate postings and hard flows return
structured statuses for safe handling.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import apply_accounts  # noqa: E402
import apply_tracker  # noqa: E402
import tab_utils  # noqa: E402

DEFAULT_PREFERENCES = {
    "applications": {
        "max_concurrent": 5,
        "stop_before_submit": True,
        "submission_mode": "human_only",
        "effort_checkin": True,
        "auto_create_accounts": False,
        "verify_email_from_mailbox": True,
        "auto_skip_dead_jobs": True,
        "dedupe_by_company_role": True,
    },
    "answers": {
        "ask_only": ["sensitive", "legal", "salary", "unknown_factual"],
        "batch_questions": True,
        "essay_source": "career_ops",
        "allow_best_effort": True,
    },
    "status": {
        "leave_opened_read": False,
    },
}

FINAL_PATH_RE = re.compile(
    r"/(?:cover-message|cover_letter|cover-letter|review|check-your-answers|"
    r"declaration|summary|submit|application-complete|application-sent)"
    r"(?:/|$|\?|[&#])", re.I)
FINAL_TEXT_MARKERS = (
    "declaration", "send application", "submit application", "review your application",
    "check your answers", "application summary", "include a message",
    "covering letter", "cover letter", "i agree and accept the above",
)
CONFIRMATION_TEXT_MARKERS = (
    "application sent", "application submitted successfully", "you have already applied",
    "you have already applied for this job", "already applied for this job",
    "thank you for applying", "your application has been submitted",
)
UNAVAILABLE_MARKERS = (
    "this job has been removed by the employer", "job not available",
    "this job is no longer available", "job is no longer available",
    "no longer available", "the page you are looking for doesn't exist",
    "not found: job_posting", "vacancy closed", "position has been filled",
)
ESSAY_FIELD_MARKERS = (
    "cover letter", "covering letter", "cover message", "supporting information",
    "supporting statement", "personal statement", "motivation", "why do you",
    "why are you", "why would you", "what attracts", "what interests",
    "tell us why", "tell us about", "additional information", "anything else",
)
STOP_WORDS = {
    "a", "an", "the", "and", "or", "to", "of", "for", "in", "on", "at",
    "is", "are", "am", "be", "with", "have", "has", "do", "does", "did",
    "you", "your", "i", "my", "me", "we", "us", "this", "that", "it",
    "will", "would", "can", "could", "should", "please", "about", "as",
    "by", "from", "what", "how", "why", "when", "where", "which",
}


def cleanup(helpers: dict) -> dict:
    """Close all own job-administrator tabs (call after submission/cancel)."""
    return tab_utils.cleanup_all(helpers)


TITLE_MARKER_RE = re.compile(r"^\s*\U0001F434\S*[\u270B\U0001F4CC]?\s*")


def _clean_handoff_part(value) -> str:
    return TITLE_MARKER_RE.sub("", str(value or "")).strip()


def _handoff_label(result: dict, state: dict) -> str:
    """Human-readable label for the tab banner/title marker."""
    company = _clean_handoff_part(result.get("company"))
    role = _clean_handoff_part(result.get("role"))
    if company and role:
        return "%s — %s" % (company, role)
    if company or role:
        return company or role
    title = _clean_handoff_part(result.get("page_title") or state.get("page_title"))
    title = re.sub(r"^\s*Apply\s+for\s+", "", title, flags=re.I).strip()
    if title:
        return title[:120]
    url = str(result.get("url") or state.get("url") or "")
    try:
        from urllib.parse import urlparse
        return urlparse(url).netloc or "Application"
    except Exception:
        return "Application"


def _keep_tab(helpers: dict, state: dict, mark: str = "handoff",
              label: str = "", kind: str = "review") -> None:
    """Keep one active own tab for handoff, close extra own tabs, mark and annotate it."""
    try:
        own = tab_utils.own_tabs(helpers)
        own_ids = [tab_utils._target_id(tab) for tab in own]
        keep = None
        # Prefer the verified state tab; current_tab() can lag/point at an old tab.
        for candidate in (state.get("tab_id"), tab_utils.current_tab_id(helpers)):
            if candidate and candidate in own_ids:
                keep = candidate
                break
        if keep is None and own_ids:
            keep = own_ids[-1]
        if keep:
            tab_utils.mark_handoff(helpers, keep=keep, label=label, mark=mark, kind=kind)
            state["tab_id"] = keep
    except Exception:
        pass


def _adopt_new_own_tab(helpers: dict, state: dict, previous_id: str | None = None,
                       wait_seconds: float = 2.5) -> str | None:
    """Wait briefly for a newly opened own tab (never a user/other-agent tab)
    and adopt it once confirmed. Never closes any tab."""
    try:
        prev = previous_id or state.get("tab_id")
        deadline = time.time() + max(0.0, wait_seconds)
        while True:
            own = tab_utils.own_tabs(helpers)
            own_ids = [tab_utils._target_id(tab) for tab in own]
            current = tab_utils.current_tab_id(helpers)
            chosen = None
            if current and current != prev and current in own_ids:
                chosen = current
            else:
                others = [t for t in own if tab_utils._target_id(t) != prev]
                if others:
                    chosen = tab_utils._target_id(others[-1])
            if chosen:
                switch_tab = helpers.get("switch_tab")
                if switch_tab and chosen != current:
                    switch_tab(chosen)
                state["tab_id"] = chosen
                # Close only the old previous own tab, after the new own tab is
                # confirmed adopted. Never touch the new tab or non-owned tabs.
                if prev and prev != chosen:
                    prev_tab = next(
                        (t for t in own if tab_utils._target_id(t) == prev), None)
                    if prev_tab is not None:
                        try:
                            if helpers.get("mark_tab"):
                                helpers["mark_tab"](prev_tab, None)
                        except Exception:
                            pass
                        try:
                            if helpers.get("close_tab"):
                                helpers["close_tab"](prev_tab)
                        except Exception:
                            pass
                return chosen
            if time.time() >= deadline:
                return None
            _sleep(0.2)
    except Exception:
        return None


def _apply_home() -> Path:
    override = os.environ.get("APPLY_HOME") or os.environ.get("CAREER_OPS_INC_APPLY_HOME")
    return Path(override).expanduser().resolve() if override else (ROOT / ".apply")


def _ensure_context() -> dict:
    context_path = _apply_home() / "context.json"
    try:
        # Always refresh so newly recorded answers, applicant facts and rules apply.
        subprocess.run(["python3", str(HERE / "apply_store.py"), "export-context"],
                       cwd=str(ROOT), capture_output=True, text=True, timeout=20)
        return json.loads(context_path.read_text(encoding="utf-8"))
    except Exception:
        try:
            return json.loads(context_path.read_text(encoding="utf-8"))
        except Exception:
            return {"applicant": {}, "answers": [], "tracks": {}, "rules": [],
                    "preferences": DEFAULT_PREFERENCES}


def _preferences(context: dict) -> dict:
    prefs = {"applications": dict(DEFAULT_PREFERENCES["applications"]),
             "answers": dict(DEFAULT_PREFERENCES["answers"])}
    raw = context.get("preferences")
    if isinstance(raw, dict):
        for section in ("applications", "answers"):
            value = raw.get(section)
            if isinstance(value, dict):
                prefs[section].update(value)
    return prefs


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _page_text_lower(page: dict) -> str:
    return " ".join(str(page.get(k) or "") for k in ("text", "title", "url")).lower()


def _is_unavailable_page(page: dict) -> str | None:
    low = _page_text_lower(page)
    for marker in UNAVAILABLE_MARKERS:
        if marker in low:
            return marker
    return None


def _is_confirmation_page(page: dict) -> bool:
    url = str(page.get("url") or "").lower()
    if re.search(r"/(?:application-complete|application-sent|application-submitted)(?:/|$|\?)",
                 url):
        return True
    low = " ".join(str(page.get(k) or "") for k in ("text", "title")).lower()
    return any(marker in low for marker in CONFIRMATION_TEXT_MARKERS)


def _is_already_applied_page(page: dict) -> bool:
    low = _page_text_lower(page)
    return ("you have already applied" in low or "already applied for this job" in low)


def _is_final_page(page: dict, buttons: list[dict] | None = None) -> bool:
    url = str(page.get("url") or "")
    if FINAL_PATH_RE.search(url):
        return True
    low = " ".join(str(page.get(k) or "") for k in ("text", "title")).lower()
    if any(marker in low for marker in FINAL_TEXT_MARKERS):
        return True
    host = str(page.get("host") or url).lower()
    if ("jobs.service.gov.uk" in host or "jobs.service.gov.uk" in url.lower()) and (
            "/cover-message" in url.lower() or "/application-complete" in url.lower()):
        return True
    return False


def _is_essay_field(field: dict) -> bool:
    norm_label = _norm(" ".join(str(field.get(k) or "") for k in
                                ("label", "placeholder", "name", "id")))
    if not norm_label:
        return False
    if str(field.get("type") or "").lower() == "textarea":
        return True
    return any(marker in norm_label for marker in ESSAY_FIELD_MARKERS)


def archive_dir_for(url: str) -> Path:
    host = re.sub(r"[^a-z0-9]+", "-", (url.split("//")[-1].split("/")[0] or "site").lower()).strip("-")
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    return _apply_home() / "archive" / ("%s-%s-%s" % (datetime.date.today().isoformat(), host or "site", digest))


def choose_track(context: dict, explicit: str | None, text: str) -> tuple[str | None, dict]:
    tracks = context.get("tracks") or {}
    if explicit:
        return (explicit, tracks.get(explicit, {})) if explicit in tracks else (None, {})
    if len(tracks) == 1:
        name = next(iter(tracks))
        return name, tracks[name]
    haystack = _norm(text)
    best, best_score = None, 0
    for name, spec in tracks.items():
        words = set()
        for key in ("name", "when"):
            words.update(w for w in _norm(str(spec.get(key) or name)).split() if len(w) > 2)
        score = 0
        for word in words:
            if word in haystack:
                score += len(word)
        if score > best_score:
            best, best_score = name, score
    if best and best_score >= 4:
        return best, tracks[best]
    return None, {}


def _value_to_string(value) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value if str(item).strip())
    return str(value)


def _flatten_applicant(app: dict) -> dict:
    facts = {}
    for section_name, section in (app or {}).items():
        if isinstance(section, dict):
            for key, value in section.items():
                if isinstance(value, (str, int, float, bool)) or value is None or (
                        isinstance(value, (list, tuple)) and all(
                            isinstance(item, (str, int, float, bool)) for item in value)):
                    facts[str(key)] = value
        elif isinstance(section, (str, int, float, bool)):
            facts[str(section_name)] = section
    personal = app.get("personal") if isinstance(app, dict) else {} or {}
    first = str(facts.get("first_name") or "").strip()
    last = str(facts.get("last_name") or "").strip()
    if not str(facts.get("full_name") or "").strip() and (first or last):
        facts["full_name"] = ("%s %s" % (first, last)).strip()
    if not facts.get("first_name") and facts.get("full_name") and last:
        facts["first_name"] = str(facts["full_name"]).replace(last, "").strip()
    if not facts.get("address"):
        parts = [str(facts.get(k) or "").strip() for k in
                 ("address_line1", "address_line2", "city", "county", "postcode", "country")]
        parts = [part for part in parts if part]
        if parts:
            facts["address"] = ", ".join(parts)
    # Derived employment / work answers
    employed = facts.get("currently_employed")
    status = str(facts.get("employment_status") or "").strip()
    if employed is None and status:
        low = status.lower()
        employed = not any(word in low for word in
                           ("unemployed", "student", "not working", "seeking",
                            "between", "career break", "retired"))
    if employed is not None and isinstance(employed, str):
        low = employed.strip().lower()
        if low in ("yes", "true", "1", "y", "employed"):
            employed = True
        elif low in ("no", "false", "0", "n", "unemployed"):
            employed = False
    facts["currently_employed"] = employed
    if not status and employed is not None:
        facts["employment_status"] = "Employed" if employed else "Unemployed"
    auth = facts.get("work_authorization_answer")
    if not str(auth or "").strip():
        authorized = facts.get("authorized_in")
        if authorized:
            facts["work_authorization_answer"] = "Yes"
    sponsorship = facts.get("sponsorship_answer")
    if not str(sponsorship or "").strip() and facts.get("needs_sponsorship") is not None:
        facts["sponsorship_answer"] = "Yes" if facts.get("needs_sponsorship") else "No"
    # Structured facts added for routine application questions.
    licence = personal.get("driving_licence") if isinstance(personal, dict) else None
    if isinstance(licence, dict):
        if "full_uk" in licence:
            facts.setdefault("driving_licence", "Yes" if licence.get("full_uk") else "No")
            facts.setdefault("driving_licence_full_uk",
                             "Yes" if licence.get("full_uk") else "No")
        if "endorsements" in licence:
            facts.setdefault("licence_endorsements",
                             "Yes" if licence.get("endorsements") else "No")
    elif licence is not None:
        facts.setdefault("driving_licence", "Yes" if licence else "No")
    if "owns_car" in personal and isinstance(personal, dict):
        facts["owns_car"] = "Yes" if personal.get("owns_car") else "No"
    if "title" in personal and isinstance(personal, dict):
        facts["title"] = personal.get("title")
    if "date_of_birth" in personal and isinstance(personal, dict):
        facts["date_of_birth"] = personal.get("date_of_birth")
        facts["dob"] = personal.get("date_of_birth")
    gender_birth = personal.get("gender_assigned_at_birth") if isinstance(personal, dict) else ""
    if gender_birth:
        facts["gender_assigned_at_birth"] = gender_birth
    work_section = app.get("work") if isinstance(app, dict) else {}
    work_section = work_section if isinstance(work_section, dict) else {}
    for key in ("referees", "employment_history", "education", "previous_employers"):
        if work_section.get(key):
            facts[key] = work_section.get(key)
    # Flatten referee/education/employment blocks for common form labels.
    for prefix in ("referee", "referees"):
        entries = work_section.get("referees") or personal.get("referees") or []
        if isinstance(entries, list):
            for index, item in enumerate(entries, 1):
                if not isinstance(item, dict):
                    continue
                for field_key, value in item.items():
                    if isinstance(value, (str, int, float, bool)):
                        facts["%s_%d_%s" % (prefix, index, field_key)] = value
                if prefix == "referee":
                    for field_key, value in item.items():
                        if isinstance(value, (str, int, float, bool)):
                            facts.setdefault("referee_%s" % field_key, value)
    entries = work_section.get("employment_history") or []
    if isinstance(entries, list):
        for index, item in enumerate(entries, 1):
            if not isinstance(item, dict):
                continue
            for field_key, value in item.items():
                if isinstance(value, (str, int, float, bool)):
                    facts["employer_%d_%s" % (index, field_key)] = value
                if index == 1:
                    facts.setdefault("previous_employer_%s" % field_key, value)
                    facts.setdefault("employer_%s" % field_key, value)
    entries = work_section.get("education") or []
    if isinstance(entries, list):
        for index, item in enumerate(entries, 1):
            if not isinstance(item, dict):
                continue
            for field_key, value in item.items():
                if isinstance(value, (str, int, float, bool)):
                    facts["education_%d_%s" % (index, field_key)] = value
                if index == 1:
                    facts.setdefault("education_%s" % field_key, value)
    if "over_18" in personal and isinstance(personal, dict):
        facts["over_18"] = "Yes" if personal.get("over_18") else "No"
    if "right_to_work" in work_section:
        facts.setdefault("right_to_work_uk", work_section.get("right_to_work"))
    return facts


AUTOCOMPLETE_MAP = {
    "given name": "first_name", "family name": "last_name", "name": "full_name",
    "email": "email", "tel": "phone", "tel national": "phone",
    "postal code": "postcode", "address line1": "address_line1",
    "address line2": "address_line2", "address level2": "city",
    "address level1": "county", "country": "country", "country name": "country",
    "url": "website", "organization": "current_employer",
    "organization title": "current_job_title",
}


def _field_keywords(field: dict, facts: dict | None = None) -> list[str]:
    text = _norm(" ".join(str(field.get(k) or "") for k in
                          ("label", "placeholder", "name", "id", "autocomplete")))
    keys = []
    auto = _norm(field.get("autocomplete") or "")
    if auto in AUTOCOMPLETE_MAP:
        keys.append(AUTOCOMPLETE_MAP[auto])
    rules = [
        ("first_name", ("first name", "given name", "forename", "firstname")),
        ("middle_name", ("middle name", "middle initial")),
        ("last_name", ("last name", "surname", "family name", "lastname")),
        ("preferred_name", ("preferred name", "known as", "nickname")),
        ("full_name", ("full name", "your name", "candidate name", "legal name")),
        ("email", ("email", "e mail", "email address")),
        ("phone", ("phone", "mobile", "telephone", "contact number")),
        ("postcode", ("postcode", "postal code", "zip code", "zip")),
        ("address_line1", ("address line 1", "address line1", "address 1", "street address",
                           "home address", "postal address")),
        ("address_line2", ("address line 2", "address line2", "address 2")),
        ("city", ("city", "town")),
        ("county", ("county", "state", "region")),
        ("country", ("country",)),
        ("linkedin", ("linkedin",)),
        ("website", ("website", "portfolio", "personal site")),
        ("address", ("full address", "your address")),
        ("currently_employed", ("currently employed", "are you employed", "currently working",
                                "currently in employment", "do you currently work",
                                "are you currently working")),
        ("employment_status", ("employment status", "current employment status",
                               "what is your employment status")),
        ("current_employer", ("current employer", "present employer", "employer name",
                              "current company", "company you work for")),
        ("current_job_title", ("current job title", "current role", "present job title",
                               "current position", "current title")),
        ("current_start_date", ("start date at current", "current role start",
                                "when did you start", "start date")),
        ("employment_type", ("employment type", "contract type", "full time or part time")),
        ("salary_expectation", ("salary", "compensation", "pay expectation", "desired pay")),
        ("notice_period", ("notice period", "your notice", "how much notice",
                           "give notice", "notice required")),
        ("available_from", ("available from", "availability", "earliest start")),
        ("work_authorization_answer", ("right to work", "authorized to work", "authorised to work",
                                       "legally authorized", "legally authorised", "work authorization",
                                       "work authorisation")),
        ("sponsorship_answer", ("sponsorship", "require sponsorship", "need sponsorship")),
        ("hear_about_us", ("how did you hear", "heard about", "source")),
        ("previous_employers", ("previous employer", "previous employers", "employment history")),
        ("date_of_birth", ("date of birth", "dob")),
        ("gender_assigned_at_birth", ("gender assigned at birth", "sex assigned at birth",
                                      "gender at birth", "assigned at birth")),
        ("driving_licence", ("driving licence", "driving license", "full uk licence")),
        ("owns_car", ("car owner", "own a car", "owns a car")),
        ("licence_endorsements", ("endorsements", "driving endorsements")),
        ("nationality", ("nationality", "country of citizenship")),
        ("right_to_work_uk", ("right to work", "eligible to work")),
        ("over_18", ("over 18", "aged 18", "18 years old", "18 or over")),
        ("languages", ("languages", "language skills")),
        ("voluntary_experience", ("voluntary work", "voluntary experience")),
        ("referee_name", ("referee name", "referee full name")),
        ("referee_company", ("referee company", "referee employer", "referee organisation")),
        ("referee_position", ("referee position", "referee job title", "referee role")),
        ("referee_address", ("referee address",)),
        ("referee_postcode", ("referee postcode",)),
        ("referee_email", ("referee email",)),
        ("referee_phone", ("referee phone", "referee telephone")),
        ("referee_relationship", ("referee relationship",)),
        ("education_qualification", ("qualification", "education", "degree", "gcse", "a level")),
        ("education_grade", ("grade", "result")),
        ("education_institution", ("institution", "school", "college", "university")),
        ("employer_phone", ("employer phone", "employer telephone")),
        ("employer_address", ("employer address",)),
        ("jobs_gaps_employment", ("gaps in employment", "employment gaps")),
    ]
    found = []
    norm_text = _norm(" ".join(str(field.get(k) or "") for k in
                               ("label", "placeholder", "name", "id", "autocomplete")))
    if (norm_text in ("title", "your title", "honorific", "salutation", "prefix")
            or (norm_text.endswith(" title") and "job title" not in norm_text
                and "position title" not in norm_text
                and "role title" not in norm_text)):
        found.append((12, -1, "title"))
    for order, (key, needles) in enumerate(rules):
        if key in keys:
            continue
        matched = [needle for needle in needles if needle in text]
        if matched:
            # Prefer the most specific (longest) matching phrase so e.g.
            # "Start date at current employer" is not treated as current employer.
            found.append((max(len(needle) for needle in matched), order, key))
    found.sort(key=lambda item: (-item[0], item[1]))
    keys.extend(key for _length, _order, key in found)
    return keys


def _matching_rule(context: dict, label: str, track: str | None = None) -> dict | None:
    norm_label = _norm(label)
    if not norm_label:
        return None
    for rule in context.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        rule_track = _norm(rule.get("track") or "any")
        if rule_track not in ("any", "", _norm(track or "")):
            continue
        question = _norm(rule.get("question") or "")
        if not question:
            continue
        if question == norm_label or question in norm_label or norm_label in question:
            return rule
    return None


def resolve_value(field: dict, context: dict, supplied: dict | None = None,
                  track: str | None = None) -> tuple[str | None, dict | None, str]:
    """Return (value, answer_entry_or_None, reason)."""
    supplied = supplied or {}
    label = str(field.get("label") or "")
    uid = str(field.get("uid") or "")
    for candidate in (uid, label, _norm(label)):
        if candidate in supplied:
            return str(supplied[candidate]), {"question": label, "confirm_each_time": False,
                                              "source": "human-this-run"}, "supplied"
    rule = _matching_rule(context, label, track)
    if rule:
        rule_text = str(rule.get("rule") or "").lower()
        if "answer" in rule and str(rule.get("answer") or "").strip():
            return str(rule["answer"]), {"rule": rule}, "rule:answer"
        if any(word in rule_text for word in ("automatically accept", "auto-accept", "auto accept",
                                              "automatically agree")):
            return "Yes", {"rule": rule}, "rule:auto-accept"
        if ("do not state" in rule_text or "don't state" in rule_text) and any(
                word in _norm(label) for word in ("salary", "compensation", "pay expectation")):
            return None, {"rule": rule, "question": label}, "rule_no_answer"
    facts = _flatten_applicant(context.get("applicant") or {})
    # stored answers (aliases/question) — always fill stored matches, including
    # answers flagged sensitive/confirm_each_time (the human reviews before Submit)
    norm_label = _norm(label)
    allow_stored = not _is_essay_field(field)
    best = None
    best_score = 0
    if allow_stored:
        for entry in context.get("answers") or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("reusable") is False:
                continue
            names = [entry.get("question")] + list(entry.get("aliases") or [])
            for name in names:
                n = _norm(name)
                if not n:
                    continue
                score = 0
                if n == norm_label:
                    score = 100
                else:
                    # Only phrase-match on token boundaries and only when the
                    # stored phrase is long enough to be unambiguous. This
                    # prevents e.g. stored "Age" matching "message".
                    n_tokens = n.split()
                    label_tokens = norm_label.split()
                    if len(n_tokens) >= 2 or len(n) >= 12:
                        if re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])",
                                     norm_label):
                            score = 80
                        elif len(label_tokens) >= 2 and len(norm_label) >= 12 and re.search(
                                r"(?<![a-z0-9])" + re.escape(norm_label) + r"(?![a-z0-9])", n):
                            score = 80
                    if not score:
                        a = {w for w in n_tokens if w not in STOP_WORDS and len(w) >= 2}
                        b = {w for w in label_tokens if w not in STOP_WORDS and len(w) >= 2}
                        if a and b:
                            overlap = a & b
                            if overlap:
                                score = int(70 * len(overlap) / max(1, len(a | b)))
                                if len(overlap) >= 2:
                                    score = max(score, 65)
                if score > best_score:
                    best, best_score = entry, score
    if best is not None and best_score >= 60:
        answer = best.get("answer")
        if answer not in (None, ""):
            return _value_to_string(answer), best, "stored-answer"
    for key in _field_keywords(field, facts):
        value = facts.get(key)
        if value not in (None, "", []):
            return _value_to_string(value), None, "applicant:" + key
    return None, best, "unknown"


def _js_helpers(helpers: dict):
    return helpers


def _call(helpers: dict, name: str, *args, **kwargs):
    func = helpers.get(name)
    if func is None:
        raise RuntimeError("browser-use helper %r is unavailable" % name)
    return func(*args, **kwargs)


PAGE_JS = r"""
(() => {
  const visible = (el) => {
    if (!el) return false;
    const s = window.getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
  };
  const labelOf = (el) => {
    if (!el) return '';
    const parts = [];
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) parts.push(l.innerText || l.textContent || '');
    }
    const wrap = el.closest ? el.closest('label') : null;
    if (wrap) parts.push(wrap.innerText || wrap.textContent || '');
    if (el.getAttribute) {
      for (const attr of ['aria-label', 'placeholder', 'title', 'name', 'id', 'autocomplete']) {
        const v = el.getAttribute(attr);
        if (v) parts.push(v);
      }
      const by = el.getAttribute('aria-labelledby');
      if (by) for (const id of by.split(/\s+/)) {
        const n = document.getElementById(id);
        if (n) parts.push(n.innerText || n.textContent || '');
      }
    }
    return parts.join(' ').replace(/\s+/g, ' ').trim();
  };
  const text = ((document.body && document.body.innerText) || '').slice(0, 2500);
  const lower = text.toLowerCase();
  const url = (location.href || '').toLowerCase();
  const title = (document.title || '').toLowerCase();
  const password = Array.from(document.querySelectorAll('input[type="password"]')).some(visible);
  const challengeMarkers = ['verify you are human','checking your browser','attention required',
    'unusual traffic','just a moment','are you a robot','human verification','complete the security check',
    'please complete the captcha','access denied'];
  const challenge = challengeMarkers.find(m => lower.includes(m) || title.includes(m)) || null;
  const frames = Array.from(document.querySelectorAll('iframe')).length;
  const authUrl = /(\/auth(?:\/|\?|$|[&#])|[\/.?&](?:login|signin|sign-in|sign_up|register)(?:[\/?&=#]|$)|secure\.indeed\.com|accounts\.google\.|login\.microsoftonline\.)/.test(url);
  const loginMarkers = ['sign in to continue','log in to continue','sign in to your account',
    'log in to your account','enter your password','create an account','register to apply','sign in to apply'];
  const loginHit = loginMarkers.find(m => lower.includes(m)) || null;
  const login = authUrl || password || (loginHit && !document.querySelector('form input:not([type="hidden"]):not([type="password"])'));
  const passwordInputs = Array.from(document.querySelectorAll('input[type="password"]')).filter(visible).length;
  const createAccount = /(create (?:an |your )?account|register|sign up|signup|new account|join now)/i.test(lower)
    || passwordInputs > 1;
  const verifyEmail = /(verify your email|check your email|verification (?:link|code)|confirm your email|we(?:'| ha)ve sent.*email|activation link|enter the code)/i.test(lower);
  const fields = [];
  const files = [];
  let idx = 0;
  const controls = Array.from(document.querySelectorAll('input, select, textarea'));
  const radioGroups = new Map();
  for (const el of controls) {
    if (!visible(el)) continue;
    const type = (el.getAttribute('type') || el.tagName || '').toLowerCase();
    if (['hidden','submit','button','reset','image'].includes(type)) continue;
    const groupName = (type === 'radio' && el.name) ? el.name : null;
    if (groupName) {
      if (!radioGroups.has(groupName)) radioGroups.set(groupName, []);
      radioGroups.get(groupName).push(el);
      continue;
    }
    let uid = 'f' + idx++;
    el.setAttribute('data-apply-field', uid);
    const ff = Array.from(el.classList || []).find(c => c.startsWith('form-field'));
    const field = {
      uid, tag: el.tagName.toLowerCase(), type: type || el.tagName.toLowerCase(),
      name: el.getAttribute('name') || '', id: el.id || '',
      label: labelOf(el).slice(0, 220),
      required: !!(el.required || el.getAttribute('aria-required') === 'true'),
      current: (type === 'checkbox') ? (el.checked ? 'Yes' : 'No') : (el.value || ''),
      maxlength: el.getAttribute('maxlength') || null,
      autocomplete: el.getAttribute('autocomplete') || '',
      options: [], step: window.__applyStep || 1
    };
    if (el.tagName.toLowerCase() === 'select') {
      field.options = Array.from(el.options || []).map(o => ({value: o.value, text: (o.textContent || '').trim()}));
    }
    if (type === 'file') files.push(field);
    fields.push(field);
  }
  for (const [name, group] of radioGroups.entries()) {
    const uid = 'r' + idx++;
    for (const el of group) el.setAttribute('data-apply-radio', uid);
    const options = group.map(el => ({
      value: el.value || '',
      text: (labelOf(el) || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 140)
    }));
    fields.push({
      uid, tag: 'input', type: 'radio', name, id: '',
      label: (options.map(o => o.text).join(' | ')).slice(0, 240),
      required: group.some(el => el.required || el.getAttribute('aria-required') === 'true'),
      current: (group.find(el => el.checked) || {}).value || '',
      maxlength: null, autocomplete: '', options, step: window.__applyStep || 1
    });
  }
  const buttons = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], a[role="button"], a'))
    .filter(visible)
    .map(el => ({tag: el.tagName.toLowerCase(), text: (el.innerText || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 120),
                 href: el.href || '', type: (el.getAttribute('type') || '').toLowerCase()}))
    .filter(b => b.text && b.text.length <= 90)
    .slice(0, 60);
  return {
    url: location.href, title: document.title, text: text.slice(0, 1200),
    challenge, login, password, authUrl, frames, host: location.hostname,
    createAccount, verifyEmail, passwordInputs,
    fields, files, buttons, claims: document.querySelectorAll('input[type="file"]').length
  };
})()
"""

CLICK_JS = r"""
((labelPattern, allowEntry) => {
  const re = new RegExp(labelPattern, 'i');
  const visible = (el) => {
    if (!el) return false;
    const s = window.getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
  };
  const els = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], a, [role="button"]')).filter(visible);
  for (const el of els) {
    const text = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').replace(/\s+/g, ' ').trim();
    if (!re.test(text)) continue;
    const finalLike = /(^|\b)(submit|send application|submit application|send|apply now|confirm|finish|complete)(\b|$)/i.test(text)
      && !/company site|company website/i.test(text);
    if (!allowEntry && finalLike) {
      return {clicked: false, blocked: true, reason: 'final_control', text, href: el.href || ''};
    }
    if (el.tagName.toLowerCase() === 'a' && el.href && !/^javascript:/i.test(el.href)) {
      return {clicked: false, href: el.href, text};
    }
    el.click();
    return {clicked: true, text};
  }
  return {clicked: false, text: ''};
})(%s, %s)
"""

FILL_JS = r"""
((actions) => {
  const setValue = (el, value) => {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    if (setter) setter.call(el, value); else el.value = value;
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    el.dispatchEvent(new Event('blur', {bubbles: true}));
  };
  const norm = (s) => (s || '').toString().toLowerCase().replace(/\s+/g, ' ').trim();
  const results = [];
  for (const action of actions) {
    const {uid, value} = action;
    if (action.kind === 'radio') {
      const group = Array.from(document.querySelectorAll('input[type="radio"][data-apply-radio="' + uid + '"]'));
      const want = norm(value);
      let hit = group.find(el => norm(el.value) === want);
      if (!hit) hit = group.find(el => {
        const lab = el.closest('label')?.innerText || el.getAttribute('aria-label') || '';
        return norm(lab) === want || norm(lab).includes(want) || want.includes(norm(lab));
      });
      if (hit) { hit.click(); results.push({uid, ok: true}); }
      else results.push({uid, ok: false, reason: 'no matching option'});
      continue;
    }
    const el = document.querySelector('[data-apply-field="' + uid + '"]');
    if (!el) { results.push({uid, ok: false, reason: 'missing element'}); continue; }
    if (el.tagName.toLowerCase() === 'select') {
      const want = norm(value);
      const opts = Array.from(el.options);
      let hit = opts.find(o => norm(o.value) === want);
      if (!hit) hit = opts.find(o => norm(o.textContent) === want);
      if (!hit) hit = opts.find(o => norm(o.textContent).includes(want) || want.includes(norm(o.textContent)));
      if (!hit && /^(yes|no|true|false)$/i.test(value)) {
        const yn = /^(yes|true)$/i.test(value);
        hit = opts.find(o => yn ? /^(yes|true)/i.test(norm(o.textContent) || norm(o.value)) : /^(no|false)/i.test(norm(o.textContent) || norm(o.value)));
      }
      if (hit) {
        el.value = hit.value;
        if (el.selectedIndex !== undefined) {
          for (let i = 0; i < el.options.length; i++) el.options[i].selected = (i === hit.index);
        }
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        results.push({uid, ok: true});
      } else results.push({uid, ok: false, reason: 'no matching option'});
      continue;
    }
    if (el.type === 'checkbox') {
      const raw = String(value).trim().toLowerCase();
      const negative = /^(no|false|0|n|off|unchecked)\b/.test(raw) ||
        /\b(do not|don't|disagree|decline|never|not agree|not consent)\b/.test(raw);
      const check = negative ? false : (
        /^(yes|true|1|y|on|checked)\b/.test(raw) ||
        /\b(agree|consent|accept|confirm|confirmed)\b/.test(raw)
      );
      if (el.checked !== check) el.click();
      results.push({uid, ok: true});
      continue;
    }
    if (el.type === 'file') { results.push({uid, ok: false, reason: 'file handled separately'}); continue; }
    setValue(el, String(value));
    results.push({uid, ok: true});
  }
  return results;
})(%s)
"""


def _page(helpers: dict) -> dict:
    try:
        return _call(helpers, "js", PAGE_JS) or {}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def _click(helpers: dict, pattern: str, allow_entry: bool = False) -> dict:
    try:
        return _call(helpers, "js",
                     CLICK_JS % (json.dumps(pattern), json.dumps(bool(allow_entry)))) or {}
    except Exception as exc:  # noqa: BLE001
        return {"clicked": False, "error": str(exc)}


def _fill(helpers: dict, actions: list[dict]) -> list[dict]:
    try:
        return _call(helpers, "js", FILL_JS % json.dumps(actions)) or []
    except Exception as exc:  # noqa: BLE001
        return [{"ok": False, "reason": str(exc)}]


def _sleep(seconds: float) -> None:
    try:
        time.sleep(seconds)
    except Exception:
        pass


def _prepare_tab(helpers: dict, url: str, state: dict):
    """Reuse a saved own tab or open a new one; returns (tab_id, resumed)."""
    list_tabs = helpers.get("list_tabs")
    switch_tab = helpers.get("switch_tab")
    tab_id = state.get("tab_id")
    own = tab_utils.own_tabs(helpers)
    own_ids = [tab_utils._target_id(tab) for tab in own]
    if tab_id and tab_id in own_ids and switch_tab:
        try:
            tab = next(t for t in own if tab_utils._target_id(t) == tab_id)
            switch_tab(tab)
            return tab_id, True
        except Exception:
            pass
    if state.get("final_url") and switch_tab:
        match = next((t for t in own if t.get("url") == state.get("final_url")), None)
        if match:
            try:
                tid = tab_utils._target_id(match)
                switch_tab(match)
                return tid, True
            except Exception:
                pass
    # Automatic cleanup: close all old own tabs and wait until the browser
    # confirms they are gone BEFORE opening the new tab.
    cleanup_info = tab_utils.cleanup_before_new_tab(helpers)
    if cleanup_info.get("remaining", 0) != 0:
        raise RuntimeError("tab cleanup did not finish before opening a new tab: %s"
                           % cleanup_info)
    try:
        tab_id = _call(helpers, "new_tab", url)
    except Exception:
        if helpers.get("goto_url"):
            _call(helpers, "goto_url", url)
            tab_id = None
        else:
            raise
    _sleep(1.0)
    try:
        _call(helpers, "wait_for_load")
    except Exception:
        pass
    return tab_id, False


def _track_by_name(context: dict, name: str | None) -> dict:
    tracks = context.get("tracks") or {}
    if name and name in tracks:
        return tracks[name]
    return {}


AUTH_JS = r"""
((cfg) => {
  const visible = (el) => {
    if (!el) return false;
    const s = window.getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
  };
  const setValue = (el, value) => {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    if (setter) setter.call(el, value); else el.value = value;
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    el.dispatchEvent(new Event('blur', {bubbles: true}));
  };
  const desc = (el) => ((el.getAttribute('autocomplete') || '') + ' ' + (el.name || '') + ' ' +
    (el.id || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' +
    (el.labels ? Array.from(el.labels).map(l => l.innerText || '').join(' ') : '')).toLowerCase();
  const inputs = Array.from(document.querySelectorAll('input')).filter(visible);
  const passwords = inputs.filter(el => (el.type || '').toLowerCase() === 'password');
  if (!passwords.length) return {ok: false, reason: 'no_password_field'};
  const email = inputs.find(el => (el.type || '').toLowerCase() === 'email'
    || /e.?mail|username|user name/.test(desc(el)));
  if (email && cfg.email) setValue(email, cfg.email);
  passwords.forEach(el => setValue(el, cfg.password));
  if (cfg.create) {
    for (const el of inputs.filter(e => (e.type || '').toLowerCase() === 'checkbox')) {
      const d = desc(el);
      if (/terms|agree|consent|privacy|accept/.test(d) && !el.checked) el.click();
    }
  }
  const buttons = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]'))
    .filter(visible);
  const re = cfg.create
    ? /create (?:an |your )?account|register|sign ?up|continue|submit/i
    : /sign ?in|log ?in|continue|next|submit/i;
  const pick = buttons.find(b => re.test(((b.innerText || b.value || b.getAttribute('aria-label') || '') + '').trim()));
  if (!pick) return {ok: false, reason: 'no_auth_button'};
  const text = (pick.innerText || pick.value || '').trim();
  if (/send application|submit application|apply now/i.test(text)) return {ok: false, reason: 'refused_final'};
  pick.click();
  return {ok: true, action: cfg.create ? 'create_account' : 'sign_in', button: text};
})(%s)
"""


def _auth_reason(page: dict) -> str:
    if page.get("challenge"):
        return "challenge"
    if page.get("verifyEmail"):
        return "verify_email"
    if page.get("createAccount"):
        return "create_account"
    return "login"


def _attempt_auth(helpers: dict, page: dict, context: dict, state: dict,
                  archive: Path, prefs: dict) -> dict | None:
    """Try stored-credential sign-in or automatic account creation.

    Returns a waiting result dict if the human/mailbox step is still required,
    or None if an attempt was made/skipped and the caller should re-check page.
    """
    import urllib.parse
    reason = _auth_reason(page)
    if reason == "challenge":
        return None
    parsed = urllib.parse.urlsplit(str(page.get("url") or ""))
    domain = apply_accounts.normalise_domain(parsed.hostname or page.get("host") or "")
    applicant = context.get("applicant") or {}
    personal = applicant.get("personal") if isinstance(applicant, dict) else {}
    email = str((personal or {}).get("email") or "").strip()
    saved = apply_accounts.get_secret(domain) if domain else None
    auto_create = bool((prefs.get("applications") or {}).get("auto_create_accounts"))
    if reason == "verify_email":
        return {
            "status": "waiting_login", "reason": "verify_email", "domain": domain,
            "url": page.get("url", ""), "archive_dir": str(archive),
            "page_title": page.get("title", ""),
            "has_saved_account": bool(saved),
            "human_action": "Complete the email verification for this employer account.",
            "done_when": "The application form is visible after verification.",
            "verification": {
                "method": "mailbox_verify",
                "helper": "scripts/mailbox_verify.py",
                "mailbox": "configured .apply/email.yml",
            },
        }
    create = reason == "create_account"
    if create and not saved and not auto_create:
        return {
            "status": "waiting_login", "reason": "create_account", "domain": domain,
            "url": page.get("url", ""), "archive_dir": str(archive),
            "page_title": page.get("title", ""),
            "has_saved_account": False,
            "human_action": "Create or sign in to the employer account in the visible browser tab "
                            "(auto_create_accounts is disabled in .apply/preferences.yml).",
            "done_when": "The application form is visible.",
        }
    if not saved and not create:
        return {
            "status": "waiting_login", "reason": "login", "domain": domain,
            "url": page.get("url", ""), "archive_dir": str(archive),
            "page_title": page.get("title", ""),
            "has_saved_account": False,
            "human_action": "Sign in to the employer account in the visible browser tab "
                            "(no saved account exists for this domain).",
            "done_when": "The application form is visible.",
        }
    attempts = state.setdefault("auth_attempts", {})
    key = "%s:%s" % (domain, reason)
    if attempts.get(key, 0) >= 2:
        return None
    password = (saved or {}).get("password") or apply_accounts.generate_password()
    try:
        outcome = _call(helpers, "js", AUTH_JS % json.dumps({
            "email": email,
            "password": password,
            "create": bool(create and not saved),
        })) or {}
    except Exception:
        outcome = {}
    if not outcome.get("ok"):
        return None
    attempts[key] = attempts.get(key, 0) + 1
    if create and not saved and domain:
        apply_accounts.set_account(domain=domain, email=email, password=password,
                                   url=page.get("url", ""))
    _sleep(1.5)
    try:
        _call(helpers, "wait_for_load")
    except Exception:
        pass
    _adopt_new_own_tab(helpers, state, previous_id=state.get("tab_id"))
    return None


def _checkpoint(archive: Path, state: dict, filled_log: list[dict],
                status: str = "in_progress") -> None:
    state["filled"] = filled_log
    state["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    _archive_write(archive, state, {"status": status, "filled": filled_log})


def _finish_result(helpers: dict, archive: Path, state: dict, result: dict) -> dict:
    status = result.get("status")
    if "filled" not in result:
        result["filled"] = state.get("filled") or []
    if status in ("waiting_login", "needs_answers", "needs_track", "ready_for_review",
                  "submitted_unexpectedly", "needs_final_review"):
        label = _handoff_label(result, state)
        kind = "review" if status in ("ready_for_review", "needs_final_review",
                                      "submitted_unexpectedly") else "action"
        _keep_tab(helpers, state, mark="handoff", label=label, kind=kind)
    elif status in ("job_unavailable", "already_applied", "duplicate_found"):
        # Terminal preflight outcome: nothing for the human in this tab; close
        # every own tab now (only this worker's tabs, never other owners').
        try:
            tab_utils.cleanup_all(helpers)
        except Exception:
            pass
    # For fallback/error keep the tab alive for the worker; the worker protocol
    # requires tab_utils.finish(globals()) before returning a terminal status.
    _archive_write(archive, state, result)
    return result


def _archive_write(archive: Path, state: dict, result: dict) -> None:
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    (archive / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    lines = ["# Apply record", "", "- URL: %s" % state.get("url", ""),
             "- Track: %s" % state.get("track", ""), "- Status: %s" % result.get("status", ""), ""]
    if result.get("uploaded_cv"):
        lines.append("- CV uploaded: %s" % (result.get("cv_pdf") or result.get("uploaded_cv")))
        lines.append("")
    for item in result.get("filled", []):
        reason = item.get("reason")
        suffix = (" [%s]" % reason) if reason else ""
        lines.append("- **%s**: %s%s" % (item.get("label", item.get("uid")),
                                         item.get("value", ""), suffix))
    (archive / "answers.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(url: str, *, helpers: dict, track: str | None = None,
        supplied_answers: dict | None = None, supplied_answers_file: str | None = None,
        max_steps: int = 5) -> dict:
    context = _ensure_context()
    prefs = _preferences(context)
    supplied = dict(supplied_answers or {})
    if supplied_answers_file:
        path = Path(supplied_answers_file)
        if not path.is_absolute():
            path = ROOT / path
        if path.is_file():
            try:
                supplied.update(json.loads(path.read_text(encoding="utf-8")) or {})
            except ValueError:
                pass
    archive = archive_dir_for(url)
    state_path = archive / "state.json"
    state = {}
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError:
            state = {}
    if state.get("url") != url:
        state = {"url": url, "created_at": datetime.datetime.now().isoformat(timespec="seconds")}

    # Navigate / resume tab
    try:
        tab_id, resumed = _prepare_tab(helpers, url, state)
    except Exception as exc:  # noqa: BLE001
        result = {"status": "error", "url": url, "error": "navigation failed: %s" % exc,
                  "archive_dir": str(archive)}
        return _finish_result(helpers, archive, state, result)
    if tab_id:
        state["tab_id"] = tab_id
    state["track"] = track or state.get("track") or ""
    state["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    state["resumed"] = bool(resumed)
    auto_skip_dead = bool((prefs.get("applications") or {}).get("auto_skip_dead_jobs", True))

    page = _page(helpers)
    if page.get("error"):
        result = {"status": "error", "url": url, "error": page["error"],
                  "archive_dir": str(archive)}
        return _finish_result(helpers, archive, state, result)
    unavailable = _is_unavailable_page(page)
    if unavailable and auto_skip_dead:
        result = {"status": "job_unavailable", "reason": unavailable,
                  "url": page.get("url", url), "page_title": page.get("title", ""),
                  "archive_dir": str(archive)}
        return _finish_result(helpers, archive, state, result)
    if _is_already_applied_page(page):
        result = {"status": "already_applied", "url": page.get("url", url),
                  "page_title": page.get("title", ""), "archive_dir": str(archive),
                  "reason": "job page states you have already applied"}
        return _finish_result(helpers, archive, state, result)
    if page.get("challenge"):
        result = {"status": "waiting_login", "reason": "challenge", "url": page.get("url", url),
                  "archive_dir": str(archive), "page_title": page.get("title", ""),
                  "human_action": "Solve the security check in the visible browser tab",
                  "done_when": "The job page is visible again", "marker": page.get("challenge")}
        return _finish_result(helpers, archive, state, result)
    if page.get("login") or page.get("verifyEmail"):
        auth_wait = _attempt_auth(helpers, page, context, state, archive, prefs)
        if auth_wait:
            return _finish_result(helpers, archive, state, auth_wait)
        page = _page(helpers)
        if page.get("challenge"):
            result = {"status": "waiting_login", "reason": "challenge",
                      "url": page.get("url", url), "archive_dir": str(archive),
                      "page_title": page.get("title", ""),
                      "human_action": "Solve the security check in the visible browser tab",
                      "done_when": "The job page is visible again",
                      "marker": page.get("challenge")}
            return _finish_result(helpers, archive, state, result)
        if page.get("login") or page.get("verifyEmail"):
            reason = _auth_reason(page)
            result = {
                "status": "waiting_login", "reason": reason,
                "url": page.get("url", url), "archive_dir": str(archive),
                "page_title": page.get("title", ""),
                "domain": apply_accounts.normalise_domain(
                    str(page.get("host") or page.get("url") or "")),
                "has_saved_account": bool(apply_accounts.get_secret(
                    apply_accounts.normalise_domain(
                        str(page.get("host") or page.get("url") or "")))),
                "human_action": "Complete the login/account step in the visible browser tab "
                                "(or use scripts/apply_accounts.py + scripts/mailbox_verify.py)",
                "done_when": "The application form or job page is visible",
            }
            return _finish_result(helpers, archive, state, result)

    posting_title = page.get("title") or ""
    parts_now = [part.strip() for part in posting_title.split(" - ") if part.strip()]
    company_now = (parts_now[1] if len(parts_now) > 1 else "")[:80]
    role_now = (parts_now[0] if parts_now else "")[:80]
    if bool((prefs.get("applications") or {}).get("dedupe_by_company_role", True)):
        matches = []
        if company_now and role_now:
            matches = apply_tracker.find_duplicates(company=company_now, role=role_now,
                                                    exclude_url=url)
        if not matches:
            url_matches = apply_tracker.find_duplicates(url=url, exclude_url=url)
            matches = [row for row in url_matches
                       if not (resumed and row.get("status") == "prepared")]
        if matches:
            result = {"status": "duplicate_found", "url": url,
                      "page_title": posting_title, "archive_dir": str(archive),
                      "company": company_now, "role": role_now,
                      "duplicates": [{"id": row.get("id"), "url": row.get("url"),
                                      "company": row.get("company"), "role": row.get("role"),
                                      "status": row.get("status")} for row in matches]}
            return _finish_result(helpers, archive, state, result)
    # Resolve CV track against page title/body
    track_name = track or state.get("track")
    if not track_name:
        track_name, spec = choose_track(context, None, (page.get("title") or "") + " " + (page.get("text") or "") + " " + url)
        if not track_name:
            result = {"status": "needs_track", "url": page.get("url", url),
                      "page_title": page.get("title", ""), "page_text": (page.get("text") or "")[:500],
                      "tracks": list((context.get("tracks") or {}).keys()),
                      "archive_dir": str(archive),
                      "human_action": "Choose the CV track for this role",
                      "done_when": "A track name is provided"}
            return _finish_result(helpers, archive, state, result)
        state["track"] = track_name
    track_spec = _track_by_name(context, track_name)
    if not track_spec:
        result = {"status": "needs_track", "url": page.get("url", url),
                  "error": "track %r not found" % track_name,
                  "tracks": list((context.get("tracks") or {}).keys()),
                  "archive_dir": str(archive)}
        return _finish_result(helpers, archive, state, result)

    # If we are on a posting with no form fields, try clicking/following Apply entry.
    page = _page(helpers)
    fields = page.get("fields") or []
    files = page.get("files") or []
    ordinary = [f for f in fields if f.get("type") != "file"]
    if not ordinary and not files and resumed is False:
        host = (page.get("host") or "").lower()
        if "totaljobs.com" in host:
            result = {"status": "fallback_needed", "reason": "totaljobs_apply_is_one_click",
                      "url": page.get("url", url), "archive_dir": str(archive),
                      "human_action": "TotalJobs Apply can submit instantly; use the employer site or career-ops fallback"}
            return _finish_result(helpers, archive, state, result)
        # Try an Apply link/button (entry links are allowed to navigate/click;
        # final submission controls are still blocked inside _click when
        # allow_entry is false).
        entry = _click(helpers,
                       r"apply\b|apply now|apply for this|start application|easy apply|quick apply",
                       allow_entry=True)
        previous_tab = tab_utils.current_tab_id(helpers, state.get("tab_id"))
        if entry.get("href") and not entry.get("clicked"):
            try:
                if helpers.get("new_tab"):
                    cleanup_info = tab_utils.cleanup_before_new_tab(helpers)
                    if cleanup_info.get("remaining", 0) != 0:
                        raise RuntimeError("tab cleanup did not finish before opening a new tab")
                    tid = _call(helpers, "new_tab", entry["href"])
                    if tid:
                        state["tab_id"] = tid
                else:
                    _call(helpers, "goto_url", entry["href"])
                _sleep(1.0)
                _call(helpers, "wait_for_load")
            except Exception:
                pass
        elif entry.get("clicked"):
            _sleep(1.5)
            try:
                _call(helpers, "wait_for_load")
            except Exception:
                pass
            # Only adopt a newly opened tab owned by this agent; never a user's
            # or another agent's tab.
            _adopt_new_own_tab(helpers, state, previous_id=previous_tab)
        else:
            result = {"status": "fallback_needed", "reason": "no_apply_control_found",
                      "url": page.get("url", url), "page_title": page.get("title", ""),
                      "archive_dir": str(archive)}
            return _finish_result(helpers, archive, state, result)
        page = _page(helpers)
        unavailable = _is_unavailable_page(page)
        if unavailable and auto_skip_dead:
            result = {"status": "job_unavailable", "reason": unavailable,
                      "url": page.get("url", url), "page_title": page.get("title", ""),
                      "archive_dir": str(archive)}
            return _finish_result(helpers, archive, state, result)
        if _is_already_applied_page(page):
            result = {"status": "already_applied", "url": page.get("url", url),
                      "page_title": page.get("title", ""), "archive_dir": str(archive),
                      "reason": "job page states you have already applied"}
            return _finish_result(helpers, archive, state, result)
        if page.get("challenge") or page.get("login") or page.get("verifyEmail"):
            auth_wait = _attempt_auth(helpers, page, context, state, archive, prefs)
            if auth_wait:
                return _finish_result(helpers, archive, state, auth_wait)
            page = _page(helpers)
            if page.get("challenge") or page.get("login") or page.get("verifyEmail"):
                result = {"status": "waiting_login",
                          "reason": _auth_reason(page),
                          "url": page.get("url", url), "archive_dir": str(archive),
                          "page_title": page.get("title", ""),
                          "human_action": "Complete login/security check in the visible browser tab",
                          "done_when": "The application form is visible"}
                return _finish_result(helpers, archive, state, result)
        fields = page.get("fields") or []
        files = page.get("files") or []
        ordinary = [f for f in fields if f.get("type") != "file"]

    # If iframed/no fields, fall back
    if not ordinary and not files:
        reason = "iframe_form" if page.get("frames") else "no_form_fields"
        result = {"status": "fallback_needed", "reason": reason,
                  "url": page.get("url", url), "page_title": page.get("title", ""),
                  "archive_dir": str(archive)}
        return _finish_result(helpers, archive, state, result)

    filled_log = []
    uploaded = False
    step = 0
    while step < max_steps:
        step += 1
        page = _page(helpers)
        if _is_confirmation_page(page):
            result = {"status": "submitted_unexpectedly", "submitted": True,
                      "url": url, "final_url": page.get("url", url),
                      "page_title": page.get("title", ""),
                      "archive_dir": str(archive), "filled": filled_log,
                      "human_action": "An application submission was detected without explicit "
                                      "confirmation. Check the browser page and confirm with the "
                                      "human whether it was submitted.",
                      "done_when": "The human confirms the application status."}
            return _finish_result(helpers, archive, state, result)
        unavailable = _is_unavailable_page(page)
        if unavailable and auto_skip_dead:
            result = {"status": "job_unavailable", "reason": unavailable,
                      "url": page.get("url", url), "page_title": page.get("title", ""),
                      "archive_dir": str(archive), "filled": filled_log}
            return _finish_result(helpers, archive, state, result)
        if _is_already_applied_page(page):
            result = {"status": "already_applied", "url": page.get("url", url),
                      "page_title": page.get("title", ""), "archive_dir": str(archive),
                      "filled": filled_log}
            return _finish_result(helpers, archive, state, result)
        if page.get("challenge") or page.get("login") or page.get("verifyEmail"):
            auth_wait = _attempt_auth(helpers, page, context, state, archive, prefs)
            if auth_wait:
                auth_wait["filled"] = filled_log
                return _finish_result(helpers, archive, state, auth_wait)
            page = _page(helpers)
            if page.get("challenge") or page.get("login") or page.get("verifyEmail"):
                result = {"status": "waiting_login",
                          "reason": _auth_reason(page),
                          "url": page.get("url", url), "archive_dir": str(archive),
                          "filled": filled_log,
                          "human_action": "Complete login/security check in the visible browser tab",
                          "done_when": "The application form is visible"}
                return _finish_result(helpers, archive, state, result)
        fields = page.get("fields") or []
        files = page.get("files") or []
        if not fields and not files:
            buttons_now = page.get("buttons") or []
            text_now = " ".join(str(b.get("text", "")).lower() for b in buttons_now)
            if re.search(r"\b(submit|send application|submit application|confirm and submit|complete application|finish application|continue)\b", text_now) and _is_final_page(page):
                break
            if re.search(r"\b(submit|send application|submit application|confirm and submit|complete application|finish application)\b", text_now):
                break
            result = {"status": "fallback_needed", "reason": "form_fields_missing_mid_step",
                      "url": page.get("url", url), "step": step, "archive_dir": str(archive),
                      "filled": filled_log}
            return _finish_result(helpers, archive, state, result)
        actions = []
        unknown = []
        for field in fields:
            if field.get("type") == "file":
                continue
            value, entry, reason = resolve_value(field, context, supplied, track=track_name)
            if value is None:
                if reason == "rule_no_answer" and entry:
                    rule = entry.get("rule") or {}
                    unknown.append({**field, "kind": "rule",
                                    "rule_note": rule.get("rule") or ""})
                else:
                    unknown.append(field)
                continue
            if str(value).strip() == "":
                unknown.append(field)
                continue
            action = {"uid": field["uid"], "value": str(value), "kind": field.get("type")}
            if reason == "supplied":
                action["supplied_question"] = field.get("label") or field.get("name") or field.get("id")
                action["field_type"] = field.get("type") or "text"
                action["options"] = [str(o.get("text") or o.get("value") or "")
                                     for o in (field.get("options") or [])][:20]
            actions.append(action)
            filled_log.append({"uid": field["uid"], "label": field.get("label") or field.get("name") or field.get("id"),
                               "value": str(value), "reason": reason})
        if unknown:
            result = {"status": "needs_answers", "url": page.get("url", url),
                      "page_title": page.get("title", ""), "archive_dir": str(archive),
                      "track": track_name, "step": step, "unknown": unknown,
                      "fields_filled": len(actions), "filled": filled_log,
                      "human_action": "Answer the unknown form field(s)",
                      "done_when": "Answers are supplied"}
            _checkpoint(archive, state, filled_log, "needs_answers")
            return _finish_result(helpers, archive, state, result)
        if actions:
            state["started"] = True
            fill_results = _fill(helpers, actions)
            failed = [r for r in fill_results if isinstance(r, dict) and not r.get("ok")]
            if failed:
                result = {"status": "needs_answers", "reason": "fill_failed",
                          "url": page.get("url", url), "archive_dir": str(archive),
                          "failed": failed, "archive_state": state, "filled": filled_log}
                _checkpoint(archive, state, filled_log, "needs_answers")
                return _finish_result(helpers, archive, state, result)
            # Grow .apply/answers.yml automatically for reusable human answers.
            for action, outcome in zip(actions, fill_results):
                if (isinstance(outcome, dict) and outcome.get("ok")
                        and action.get("supplied_question")):
                    _record_supplied(action)
            _checkpoint(archive, state, filled_log)
        # Upload CV PDF on file fields if present
        pdf_path = track_spec.get("pdf") or ""
        if files and pdf_path and Path(pdf_path).is_file():
            try:
                # tag first sensible file input
                _call(helpers, "js", "(() => { const els = Array.from(document.querySelectorAll('input[type=file]')); const el = els.find(e => !e.disabled) || els[0]; if (el) el.setAttribute('data-apply-file','1'); return !!el; })()")
                _call(helpers, "upload_file", '[data-apply-file="1"]', pdf_path)
                uploaded = True
                state["uploaded_cv"] = pdf_path
                _checkpoint(archive, state, filled_log)
                _sleep(1.0)
            except Exception as exc:  # noqa: BLE001
                result = {"status": "fallback_needed", "reason": "cv_upload_failed: %s" % exc,
                          "url": page.get("url", url), "archive_dir": str(archive),
                          "filled": filled_log}
                _checkpoint(archive, state, filled_log, "fallback_needed")
                return _finish_result(helpers, archive, state, result)
        elif files and not pdf_path:
            result = {"status": "fallback_needed", "reason": "no_pdf_for_track",
                      "track": track_name, "archive_dir": str(archive), "filled": filled_log}
            return _finish_result(helpers, archive, state, result)

        # Decide next: intermediate continue button vs final review.
        buttons = page.get("buttons") or []
        text_lower = " ".join(str(b.get("text", "")).lower() for b in buttons)
        final_like = re.search(r"\b(submit|send application|submit application|send|apply now|complete application)\b", text_lower)
        intermediate = _first_button(buttons, ("continue", "next", "save and continue", "save & continue",
                                               "save and proceed", "review", "proceed", "start application"))
        if final_like and not intermediate:
            break
        if _is_final_page(page):
            # Hard safety guard: never click a final/submit-like Continue.
            break
        if intermediate:
            previous_tab = tab_utils.current_tab_id(helpers, state.get("tab_id"))
            clicked = _click(helpers, re.escape(intermediate), allow_entry=False)
            if clicked.get("blocked"):
                break
            if not clicked.get("clicked"):
                # anchor navigate: finish automatic cleanup, then open destination
                if clicked.get("href") and helpers.get("new_tab"):
                    try:
                        cleanup_info = tab_utils.cleanup_before_new_tab(helpers)
                        if cleanup_info.get("remaining", 0) != 0:
                            break
                        tid = _call(helpers, "new_tab", clicked["href"])
                        if tid:
                            state["tab_id"] = tid
                        _sleep(1.0)
                        _call(helpers, "wait_for_load")
                    except Exception:
                        break
                else:
                    break
            else:
                _sleep(1.2)
                try:
                    _call(helpers, "wait_for_load")
                except Exception:
                    pass
                _adopt_new_own_tab(helpers, state, previous_id=previous_tab)
            continue
        break

    final_page = _page(helpers)
    state["final_url"] = final_page.get("url") or page.get("url") or url
    state["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    if _is_confirmation_page(final_page):
        result = {"status": "submitted_unexpectedly", "submitted": True,
                  "url": url, "final_url": state["final_url"],
                  "page_title": final_page.get("title", ""),
                  "archive_dir": str(archive), "filled": filled_log,
                  "human_action": "An application submission was detected without explicit "
                                  "confirmation. Check the browser page and confirm with the human.",
                  "done_when": "The human confirms the application status."}
        return _finish_result(helpers, archive, state, result)
    screenshot = None
    try:
        archive.mkdir(parents=True, exist_ok=True)
        shot = archive / "final-review.png"
        _call(helpers, "capture_screenshot", str(shot))
        screenshot = str(shot) if shot.exists() else str(shot)
    except Exception:
        pass
    title = posting_title or final_page.get("title") or page.get("title") or ""
    parts = [part.strip() for part in title.split(" - ") if part.strip()]
    result = {
        "status": "ready_for_review",
        "url": url,
        "final_url": state["final_url"],
        "page_title": title,
        "company": (parts[1] if len(parts) > 1 else "")[:80],
        "role": (parts[0] if parts else "")[:80],
        "track": track_name,
        "cv_md": track_spec.get("cv", ""),
        "cv_pdf": track_spec.get("pdf", ""),
        "steps": step,
        "uploaded_cv": uploaded,
        "fields_filled": len(filled_log),
        "filled": filled_log,
        "archive_dir": str(archive),
        "screenshot": screenshot,
        "human_action": "Review the completed application in the visible browser and submit it yourself if happy (or tell me to stop/skip).",
        "done_when": "You have submitted the application, or decided not to.",
    }
    return _finish_result(helpers, archive, state, result)


NON_REUSABLE = (
    "why this", "why do you", "why are you", "why us", "why would you",
    "cover letter", "motivation", "about you", "additional information",
    "anything else", "personal statement", "supporting statement",
    "what attracts you", "what interests you", "tell us why",
)


def _is_reusable_question(label: str) -> bool:
    text = _norm(label)
    if not text:
        return False
    return not any(marker in text for marker in NON_REUSABLE)


def _record_supplied(action: dict) -> None:
    question = str(action.get("supplied_question") or "").strip()
    if not question or not _is_reusable_question(question):
        return
    cmd = ["python3", str(HERE / "apply_store.py"), "record",
           "--question", question, "--answer", str(action.get("value") or ""),
           "--field-type", str(action.get("field_type") or "text"),
           "--source", "human-apply"]
    for option in action.get("options") or []:
        if option:
            cmd.extend(["--option", option])
    try:
        subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    except Exception:
        pass


def _first_button(buttons: list[dict], labels: tuple[str, ...]) -> str | None:
    for label in labels:
        for button in buttons:
            text = str(button.get("text") or "").strip()
            low = text.lower()
            if label in low and not re.search(r"\b(submit|send|apply)\b", low):
                if any(x in low for x in ("continue", "next", "save", "review", "proceed", "start application")):
                    return text
    return None
