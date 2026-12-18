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

CONFIG_DIR = paths.ROOT / "config"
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
    }


def export_context() -> dict:
    paths.ensure_apply()
    context = build_context()
    tmp = paths.APPLY_CONTEXT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(context, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(paths.APPLY_CONTEXT_PATH)
    return {
        "status": "exported",
        "context": str(paths.APPLY_CONTEXT_PATH),
        "tracks": list(context["tracks"].keys()),
        "answers": len(context["answers"]),
    }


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
    export_context()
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
    import apply_tracker
    tracker_status = apply_tracker.init_tracker()
    actions.append("tracker: %s" % tracker_status["status"])
    export_context()
    return {"status": "initialised", "apply_home": str(paths.APPLY_HOME), "actions": actions}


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

    p_list = sub.add_parser("list", help="show stored answers and tracks")
    p_list.set_defaults(func=lambda a: print(json.dumps({
        "applicant": load_applicant(),
        "tracks": load_cv_tracks(),
        "answers": load_answers(),
    }, indent=2)))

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
