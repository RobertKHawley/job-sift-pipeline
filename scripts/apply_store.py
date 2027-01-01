#!/usr/bin/env python3
"""Applicant facts, reusable answers and CV tracks in `.apply/`.

Normal Python (has PyYAML) owns these YAML files; browser-use reads the JSON
context exported here. Commands:

    python3 scripts/apply_store.py init [--migrate-sift]
    python3 scripts/apply_store.py export-context
    python3 scripts/apply_store.py record --question ... --answer ...
    python3 scripts/apply_store.py lookup --label "..."
    python3 scripts/apply_store.py list
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402
import state_lock  # noqa: E402

CONFIG_DIR = paths.ROOT / "config"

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
SENSITIVE_WORDS = (
    "salary", "compensation", "pay expectation", "desired pay", "visa", "sponsor",
    "right to work", "authorized to work", "authorised to work", "work authorization",
    "work authorisation", "disability", "disabled", "ethnicity", "ethnic", "gender",
    "race", "religion", "sexual orientation", "veteran", "date of birth", "dob",
    "national insurance", "criminal", "conviction", "background check", "dbs",
    "immigration", "citizen", "permanent resident", "health condition",
    "self-identification", "demographic",
)


def load_yaml(path: Path, default):
    if not path.is_file():
        return default
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text)
    except ImportError:
        data = json.loads(text)
    return default if data is None else data


def save_yaml(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import yaml  # type: ignore
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    except ImportError:
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def normalize_label(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def slugify(value: str, default: str = "item") -> str:
    text = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return text or default


def is_sensitive_question(question: str) -> bool:
    text = normalize_label(question)
    return any(word in text for word in SENSITIVE_WORDS)


def _norm_track_paths(spec: dict, base: Path) -> dict:
    out = dict(spec)
    for key in ("cv", "pdf"):
        raw = str(out.get(key) or "").strip()
        if raw:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = (paths.ROOT / candidate).resolve()
            out[key] = str(candidate)
    return out


def load_applicant() -> dict:
    return load_yaml(paths.APPLICANT_PATH, {"personal": {}, "work": {}, "defaults": {}}) or {}


def load_answers() -> list[dict]:
    data = load_yaml(paths.ANSWERS_PATH, {"answers": []})
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("answers"), list):
        return data["answers"]
    return []


def load_cv_tracks() -> dict:
    data = load_yaml(paths.CV_TRACKS_PATH, {"tracks": {}})
    tracks = data.get("tracks") if isinstance(data, dict) else None
    return tracks if isinstance(tracks, dict) else {}


def load_rules() -> list[dict]:
    data = load_yaml(paths.APPLY_RULES_PATH, {"rules": []})
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        return [rule for rule in data["rules"] if isinstance(rule, dict)]
    if isinstance(data, list):
        return [rule for rule in data if isinstance(rule, dict)]
    return []


def _deep_merge(base: dict, override: dict | None) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_preferences() -> dict:
    data = load_yaml(paths.APPLY_PREFERENCES_PATH, {})
    if not isinstance(data, dict):
        data = {}
    return _deep_merge(DEFAULT_PREFERENCES, data)


def build_context() -> dict:
    tracks = {}
    for name, spec in load_cv_tracks().items():
        if isinstance(spec, str):
            spec = {"cv": spec}
        if isinstance(spec, dict):
            item = _norm_track_paths(spec, paths.ROOT)
            item["name"] = name
            tracks[name] = item
    return {
        "exported_at": paths.now(),
        "applicant": load_applicant(),
        "answers": load_answers(),
        "tracks": tracks,
        "rules": load_rules(),
        "preferences": load_preferences(),
    }


def _export_context_unlocked(context_path: Path | None = None) -> dict:
    paths.ensure_apply()
    context = build_context()
    path = Path(context_path) if context_path else paths.APPLY_CONTEXT_PATH
    if not path.is_absolute():
        path = paths.APPLY_HOME / path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(context, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return {
        "status": "exported",
        "context": str(path),
        "tracks": list(context["tracks"].keys()),
        "answers": len(context["answers"]),
    }


def export_context(context_path: Path | str | None = None) -> dict:
    paths.ensure_apply()
    with state_lock.lock(paths.APPLY_HOME):
        return _export_context_unlocked(Path(context_path) if context_path else None)


def record_answer(*, question: str, answer: str, aliases: list[str] | None = None,
                  field_type: str = "text", options: list[str] | None = None,
                  reusable: bool = True, confirm_each_time: bool | None = None,
                  sensitive: bool | None = None, source: str = "human",
                  notes: str | None = None) -> dict:
    paths.ensure_apply()
    question = str(question or "").strip()
    answer = str(answer or "").strip()
    if not question or not answer:
        raise ValueError("question and answer are required")
    if confirm_each_time is None:
        confirm_each_time = bool(sensitive if sensitive is not None else is_sensitive_question(question))
    if sensitive is None:
        sensitive = is_sensitive_question(question)
    with state_lock.lock(paths.APPLY_HOME):
        return _record_answer_unlocked(
            question=question, answer=answer, aliases=aliases, field_type=field_type,
            options=options, reusable=reusable, confirm_each_time=confirm_each_time,
            sensitive=sensitive, source=source, notes=notes,
        )


def _record_answer_unlocked(*, question: str, answer: str, aliases, field_type,
                            options, reusable, confirm_each_time, sensitive,
                            source, notes) -> dict:
    answers = load_answers()
    norm_q = normalize_label(question)
    target = None
    for entry in answers:
        if not isinstance(entry, dict):
            continue
        names = [entry.get("question")] + list(entry.get("aliases") or [])
        if any(normalize_label(name) == norm_q for name in names if name):
            target = entry
            break
    if target is None:
        target = {
            "id": slugify(question)[:48],
            "question": question,
            "aliases": [],
            "field_type": field_type or "text",
            "options": [],
            "answer": answer,
            "reusable": bool(reusable),
            "confirm_each_time": bool(confirm_each_time),
            "sensitive": bool(sensitive),
            "source": source,
            "updated_at": paths.now(),
        }
        used = {str(item.get("id")) for item in answers if isinstance(item, dict)}
        base_id = target["id"]
        counter = 2
        while target["id"] in used:
            target["id"] = "%s-%d" % (base_id, counter)
            counter += 1
        answers.append(target)
        created = True
    else:
        created = False
        target["answer"] = answer
        if field_type:
            target["field_type"] = field_type
        if options:
            target["options"] = list(options)
        target["reusable"] = bool(reusable)
        target["confirm_each_time"] = bool(confirm_each_time)
        target["sensitive"] = bool(sensitive)
        target["source"] = source
        target["updated_at"] = paths.now()
        created = False
    if aliases:
        existing = [normalize_label(a) for a in (target.get("aliases") or [])]
        for alias in aliases:
            if alias and normalize_label(alias) not in existing and normalize_label(alias) != norm_q:
                target.setdefault("aliases", []).append(alias)
                existing.append(normalize_label(alias))
    if notes:
        target["notes"] = notes
    save_yaml(paths.ANSWERS_PATH, {"answers": answers})
    _export_context_unlocked()
    return {"status": "recorded", "created": created, "entry": target}


def lookup_answer(label: str) -> list[dict]:
    """Return candidate answers for a label, best matches first (offline helper)."""
    norm = normalize_label(label)
    tokens = set(norm.split())
    results = []
    for entry in load_answers():
        if not isinstance(entry, dict):
            continue
        names = [entry.get("question")] + list(entry.get("aliases") or [])
        score = 0
        for name in names:
            if not name:
                continue
            n = normalize_label(name)
            if n == norm:
                score = max(score, 100)
            elif n and (n in norm or norm in n):
                score = max(score, 80)
            else:
                other = set(n.split())
                if tokens and other:
                    overlap = len(tokens & other) / max(1, len(tokens | other))
                    score = max(score, int(overlap * 70))
        if score >= 50:
            results.append({"score": score, "entry": entry})
    results.sort(key=lambda item: item["score"], reverse=True)
    return results


def _migrate_from_sift(actions: list[str]) -> None:
    sift_cv = paths.HOME / "cv"
    if sift_cv.is_dir():
        for item in sift_cv.iterdir():
            if item.is_file():
                dest = paths.APPLY_CV_DIR / item.name
                if not dest.exists():
                    shutil.copy2(item, dest)
                    actions.append("copied %s -> %s" % (item, dest))
    sift_tracks = paths.HOME / "cv-tracks.yml"
    if not paths.CV_TRACKS_PATH.exists() and sift_tracks.is_file():
        text = sift_tracks.read_text(encoding="utf-8")
        text = text.replace(".sift/cv/", ".apply/cv/")
        data = load_yaml(sift_tracks, {"tracks": {}})
        tracks = data.get("tracks") if isinstance(data, dict) else None
        if isinstance(tracks, dict):
            for spec in tracks.values():
                if isinstance(spec, dict):
                    cv_ref = str(spec.get("cv") or "").replace(".sift/cv/", ".apply/cv/")
                    spec["cv"] = cv_ref
                    if not spec.get("pdf") and cv_ref:
                        pdf_ref = str(Path(cv_ref).with_suffix(".pdf"))
                        if (paths.APPLY_CV_DIR / Path(cv_ref).with_suffix(".pdf").name).is_file():
                            spec["pdf"] = pdf_ref
        save_yaml(paths.CV_TRACKS_PATH, data)
        actions.append("migrated cv-tracks from .sift to .apply")


def init_apply(*, migrate_sift: bool = False) -> dict:
    paths.ensure_apply()
    actions = []
    if migrate_sift:
        _migrate_from_sift(actions)
    if not paths.APPLICANT_PATH.exists():
        shutil.copy2(CONFIG_DIR / "applicant.example.yml", paths.APPLICANT_PATH)
        actions.append("created .apply/applicant.yml from example")
    if not paths.ANSWERS_PATH.exists():
        shutil.copy2(CONFIG_DIR / "answers.example.yml", paths.ANSWERS_PATH)
        actions.append("created .apply/answers.yml from example")
    if not paths.CV_TRACKS_PATH.exists():
        shutil.copy2(CONFIG_DIR / "cv-tracks.example.yml", paths.CV_TRACKS_PATH)
        actions.append("created .apply/cv-tracks.yml from example")
    if not paths.APPLY_RULES_PATH.exists() and (CONFIG_DIR / "rules.example.yml").is_file():
        shutil.copy2(CONFIG_DIR / "rules.example.yml", paths.APPLY_RULES_PATH)
        actions.append("created .apply/rules.yml from example")
    if not paths.APPLY_PREFERENCES_PATH.exists() and (
            CONFIG_DIR / "preferences.example.yml").is_file():
        shutil.copy2(CONFIG_DIR / "preferences.example.yml", paths.APPLY_PREFERENCES_PATH)
        actions.append("created .apply/preferences.yml from example")
    import apply_tracker
    tracker_status = apply_tracker.init_tracker()
    actions.append("tracker: %s" % tracker_status["status"])
    export_context()
    return {"status": "initialised", "apply_home": str(paths.APPLY_HOME), "actions": actions}


def _normalise_career_ops_referee(item: dict) -> dict:
    return {
        "company": str(item.get("company") or "").strip(),
        "name": str(item.get("name") or "").strip(),
        "position": str(item.get("job_title") or item.get("position") or item.get("title") or "").strip(),
        "address": str(item.get("address") or "").strip(),
        "postcode": str(item.get("postcode") or "").strip(),
        "email": str(item.get("email") or "").strip(),
        "phone": str(item.get("telephone") or item.get("phone") or "").strip(),
        "relationship": str(item.get("relationship") or "").strip(),
        "can_contact": bool(item.get("contact_at_shortlisting", True)),
        "notes": str(item.get("note") or "").strip(),
    }


def _meaningful(value) -> bool:
    if value in (None, ""):
        return False
    if isinstance(value, dict):
        return any(_meaningful(item) for key, item in value.items()
                   if key not in ("can_contact",))
    if isinstance(value, (list, tuple)):
        return any(_meaningful(item) for item in value)
    return True


def import_profile(*, source: str | None = None, write: bool = True) -> dict:
    """Import facts from career-ops profile.yml (referee pool, application details).

    Returns a proposal plus `applied` fields; does not overwrite non-empty values.
    """
    paths.ensure_apply()
    candidates = []
    if source:
        candidates.append(Path(source).expanduser())
    candidates.append(paths.CAREER_OPS_DIR / "config" / "profile.yml")
    profile_path = next((path for path in candidates if path.is_file()), None)
    if profile_path is None:
        return {"status": "not_found", "sources": [str(p) for p in candidates],
                "detail": "career-ops profile.yml not found"}
    data = load_yaml(profile_path, {}) or {}
    applicant = load_applicant()
    if not isinstance(applicant, dict):
        applicant = {}
    personal = applicant.setdefault("personal", {})
    work = applicant.setdefault("work", {})
    defaults = applicant.setdefault("defaults", {})
    details = data.get("application_details") if isinstance(data, dict) else {}
    details = details if isinstance(details, dict) else {}
    candidate = data.get("candidate") if isinstance(data, dict) else {}
    candidate = candidate if isinstance(candidate, dict) else {}
    location = data.get("location") if isinstance(data, dict) else {}
    location = location if isinstance(location, dict) else {}

    proposals = []

    def propose_section(section: dict, key: str, value, note: str = "") -> None:
        if value in (None, "", [], {}):
            return
        current = section.get(key)
        if current in (None, "", [], {}):
            proposals.append({"target": note or key, "value": value})
            if write:
                section[key] = value

    full_name = str(candidate.get("full_name") or "").strip()
    if full_name and not str(personal.get("full_name") or "").strip():
        parts = full_name.split()
        if parts:
            propose_section(personal, "first_name", parts[0], "personal.first_name")
        if len(parts) > 1:
            propose_section(personal, "last_name", parts[-1], "personal.last_name")
        if len(parts) > 2:
            propose_section(personal, "middle_name", " ".join(parts[1:-1]), "personal.middle_name")
    propose_section(personal, "email", candidate.get("email"), "personal.email")
    propose_section(personal, "phone", candidate.get("phone"), "personal.phone")
    propose_section(personal, "linkedin", candidate.get("linkedin"), "personal.linkedin")
    propose_section(personal, "website", candidate.get("portfolio_url") or candidate.get("website"),
                    "personal.website")
    propose_section(personal, "title", details.get("title"), "personal.title")
    address = details.get("address") if isinstance(details.get("address"), dict) else {}
    if address:
        propose_section(personal, "address_line1", address.get("line1"), "personal.address_line1")
        propose_section(personal, "city", address.get("city"), "personal.city")
        propose_section(personal, "county", address.get("county"), "personal.county")
        propose_section(personal, "postcode", address.get("postcode"), "personal.postcode")
        propose_section(personal, "country", address.get("country"), "personal.country")
    licence = details.get("driving_licence") if isinstance(details.get("driving_licence"), dict) else {}
    if licence:
        propose_section(personal, "driving_licence",
                        {"full_uk": bool(licence.get("full_clean")),
                         "endorsements": bool(licence.get("endorsements")),
                         "notes": str(licence.get("notes") or "")},
                        "personal.driving_licence")
    declarations = details.get("declarations") if isinstance(details.get("declarations"), dict) else {}
    if declarations:
        propose_section(personal, "over_18", declarations.get("aged_18_or_over"),
                        "personal.over_18")
        propose_section(work, "right_to_work_uk", declarations.get("right_to_work_uk"),
                        "work.right_to_work_uk")
        propose_section(work, "willing_to_undergo_dbs_check",
                        declarations.get("willing_to_undergo_dbs_check"),
                        "work.willing_to_undergo_dbs_check")
    propose_section(work, "authorized_in", location.get("authorized_in"),
                    "work.authorized_in")
    propose_section(work, "needs_sponsorship", location.get("needs_sponsorship"),
                    "work.needs_sponsorship")
    propose_section(work, "visa_status", location.get("visa_status"), "work.visa_status")
    propose_section(work, "available_from", details.get("available_from"),
                    "work.available_from")
    propose_section(defaults, "hear_about_us", details.get("typical_application_source"),
                    "defaults.hear_about_us")

    referees = details.get("referee_pool")
    if isinstance(referees, list) and referees:
        normalised = [_normalise_career_ops_referee(item)
                      for item in referees if isinstance(item, dict)]
        normalised = [row for row in normalised if row.get("company") or row.get("name")]
        if normalised and not _meaningful(work.get("referees")):
            proposals.append({"target": "work.referees", "count": len(normalised)})
            if write:
                work["referees"] = normalised

    qualifications = details.get("qualifications")
    if isinstance(qualifications, list) and qualifications and not _meaningful(work.get("education")):
        education = []
        for item in qualifications:
            if not isinstance(item, dict):
                continue
            education.append({
                "qualification": str(item.get("name") or "").strip(),
                "grade": str(item.get("grade") or "").strip(),
                "institution": str(item.get("institution") or "").strip(),
                "year": str(item.get("year") or "").strip(),
            })
        if education:
            proposals.append({"target": "work.education", "count": len(education)})
            if write:
                work["education"] = education

    financials = details.get("employment_financials")
    if isinstance(financials, list) and financials and not _meaningful(work.get("employment_history")):
        history = []
        for item in financials:
            if not isinstance(item, dict):
                continue
            history.append({
                "company": str(item.get("company") or "").strip(),
                "job_title": str(item.get("role") or "").strip(),
                "date_from": str(item.get("start") or "").strip(),
                "date_to": str(item.get("end") or "").strip(),
                "employment_status": str(item.get("contract_type") or "").strip(),
                "salary": str(item.get("salary") or "").strip(),
                "leaving_reason": str(item.get("reason_for_leaving") or "").strip(),
            })
        if history:
            proposals.append({"target": "work.employment_history", "count": len(history)})
            if write:
                work["employment_history"] = history

    if write and proposals:
        with state_lock.lock(paths.APPLY_HOME):
            save_yaml(paths.APPLICANT_PATH, applicant)
            _export_context_unlocked()
    return {"status": "imported" if write and proposals else "no_changes",
            "source": str(profile_path), "applied": proposals,
            "referees_found": len(work.get("referees") or []),
            "education_found": len(work.get("education") or []),
            "employment_history_found": len(work.get("employment_history") or [])}


def main() -> int:
    parser = argparse.ArgumentParser(description="Applicant profile, answers and CV-track store.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="create .apply layout and config files")
    p_init.add_argument("--migrate-sift", action="store_true",
                        help="copy CV tracks/files from .sift/ into .apply/")

    sub.add_parser("export-context", help="write .apply/context.json for browser-use")

    p_rec = sub.add_parser("record", help="record/update a reusable answer")
    p_rec.add_argument("--question", required=True)
    p_rec.add_argument("--answer", required=True)
    p_rec.add_argument("--field-type", default="text")
    p_rec.add_argument("--alias", action="append", default=[])
    p_rec.add_argument("--option", action="append", default=[])
    p_rec.add_argument("--no-reuse", action="store_true")
    p_rec.add_argument("--confirm-each-time", action="store_true")
    p_rec.add_argument("--no-confirm-each-time", action="store_true")
    p_rec.add_argument("--sensitive", action="store_true")
    p_rec.add_argument("--no-sensitive", action="store_true")
    p_rec.add_argument("--source", default="human")
    p_rec.add_argument("--notes")
    p_rec.set_defaults(func=lambda a: print(json.dumps(record_answer(
        question=a.question, answer=a.answer, aliases=a.alias, field_type=a.field_type,
        options=a.option, reusable=not a.no_reuse,
        confirm_each_time=(False if a.no_confirm_each_time else True if a.confirm_each_time else None),
        sensitive=(False if a.no_sensitive else True if a.sensitive else None),
        source=a.source, notes=a.notes,
    ), indent=2)))

    p_look = sub.add_parser("lookup", help="find candidate stored answers for a label")
    p_look.add_argument("--label", required=True)
    p_look.set_defaults(func=lambda a: print(json.dumps(
        {"label": a.label, "matches": lookup_answer(a.label)}, indent=2)))

    p_import = sub.add_parser("import-profile", help="import facts from career-ops profile.yml")
    p_import.add_argument("--source", help="path to career-ops profile.yml (default: config/profile.yml)")
    p_import.add_argument("--dry-run", action="store_true", help="show proposals without writing")
    p_import.set_defaults(func=lambda a: print(json.dumps(
        import_profile(source=a.source, write=not a.dry_run), indent=2)))

    p_list = sub.add_parser("list", help="show stored answers and tracks")
    p_list.set_defaults(func=lambda a: print(json.dumps({
        "applicant": load_applicant(),
        "tracks": load_cv_tracks(),
        "answers": load_answers(),
        "preferences": load_preferences(),
    }, indent=2)))

    p_prefs = sub.add_parser("preferences", help="show effective application preferences")
    p_prefs.set_defaults(func=lambda a: print(json.dumps(load_preferences(), indent=2)))

    args = parser.parse_args()
    if args.command == "init":
        print(json.dumps(init_apply(migrate_sift=args.migrate_sift), indent=2))
        return 0
    if args.command == "export-context":
        print(json.dumps(export_context(), indent=2))
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
