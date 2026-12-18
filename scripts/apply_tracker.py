#!/usr/bin/env python3
"""Lightweight application tracker in `.apply/tracker.tsv`.

    python3 scripts/apply_tracker.py init
    python3 scripts/apply_tracker.py upsert --url URL --company X --role Y \
        --cv-track admin --status prepared --answers-path ...
    python3 scripts/apply_tracker.py set-status --url URL --status applied
    python3 scripts/apply_tracker.py list [--status applied]

Statuses:
    prepared -> applied -> acknowledged -> assessment -> interview -> offer
    discarded / rejected / withdrawn are terminal outcomes.

Only `job-status` (email sync) moves statuses beyond `applied`; manual helpers can
set any valid status.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402

STATUSES = ("prepared", "applied", "acknowledged", "assessment", "interview",
            "offer", "rejected", "withdrawn", "discarded")
ACTIVE_STATUSES = ("applied", "acknowledged", "assessment", "interview", "offer")
TERMINAL_STATUSES = ("rejected", "withdrawn", "discarded")
FIELDS = ["id", "date", "company", "role", "url", "cv_track", "status",
          "answers_path", "notes", "status_updated", "status_source"]
TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
            "gclid", "fbclid", "ref", "source"}


def normalize_url(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in TRACKING]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def read_rows() -> list[dict]:
    if not paths.APPLY_TRACKER_PATH.is_file():
        return []
    with paths.APPLY_TRACKER_PATH.open("r", newline="", encoding="utf-8") as handle:
        return [dict(row) for row in csv.DictReader(handle, delimiter="\t")]


def write_rows(rows: list[dict]) -> None:
    paths.ensure_apply()
    tmp = paths.APPLY_TRACKER_PATH.with_suffix(".tsv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, delimiter="\t",
                                extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in FIELDS})
    tmp.replace(paths.APPLY_TRACKER_PATH)


def init_tracker() -> dict:
    paths.ensure_apply()
    if paths.APPLY_TRACKER_PATH.is_file():
        return {"status": "exists", "tracker": str(paths.APPLY_TRACKER_PATH)}
    write_rows([])
    return {"status": "created", "tracker": str(paths.APPLY_TRACKER_PATH)}


def upsert(*, url: str = "", company: str = "", role: str = "", cv_track: str = "",
           status: str = "", answers_path: str = "", notes: str = "",
           date: str | None = None, force_new: bool = False) -> dict:
    paths.ensure_apply()
    rows = read_rows()
    key = normalize_url(url)
    target = None
    if not force_new:
        for row in rows:
            if key and normalize_url(row.get("url")) == key:
                target = row
                break
            if (not key and company and role
                    and row.get("company", "").strip().lower() == company.strip().lower()
                    and row.get("role", "").strip().lower() == role.strip().lower()):
                target = row
                break
    today = date or datetime.date.today().isoformat()
    if target is None:
        next_id = 1
        for row in rows:
            try:
                next_id = max(next_id, int(row.get("id", "0")) + 1)
            except ValueError:
                continue
        target = {field: "" for field in FIELDS}
        target["id"] = str(next_id)
        target["date"] = today
        rows.append(target)
        created = True
    else:
        created = False
    for field, value in (("company", company), ("role", role),
                         ("url", url), ("cv_track", cv_track),
                         ("status", status), ("answers_path", answers_path),
                         ("notes", notes), ("date", date or "")):
        if value:
            target[field] = value
    if status:
        target["status_updated"] = paths.now()
        target["status_source"] = "manual"
    write_rows(rows)
    return {"status": "created" if created else "updated", "row": target}


def set_status(url: str = "", company: str = "", role: str = "", status: str = "",
               notes: str = "", answers_path: str = "") -> dict:
    if status not in STATUSES:
        raise ValueError("status must be one of: %s" % ", ".join(STATUSES))
    if not url and not (company and role):
        raise ValueError("provide --url or --company and --role")
    result = upsert(url=url, company=company, role=role, status=status,
                    notes=notes, answers_path=answers_path)
    result["status"] = "updated" if result["status"] in ("created", "updated") else result["status"]
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Lightweight .apply/tracker.tsv manager.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create .apply/tracker.tsv").set_defaults(
        func=lambda a: print(json.dumps(init_tracker(), indent=2)))

    p_up = sub.add_parser("upsert", help="add or update an application row")
    p_up.add_argument("--url", default="")
    p_up.add_argument("--company", default="")
    p_up.add_argument("--role", default="")
    p_up.add_argument("--cv-track", default="")
    p_up.add_argument("--status", default="", choices=["", *STATUSES])
    p_up.add_argument("--answers-path", default="")
    p_up.add_argument("--notes", default="")
    p_up.add_argument("--date")
    p_up.add_argument("--force-new", action="store_true")
    p_up.set_defaults(func=lambda a: print(json.dumps(upsert(
        url=a.url, company=a.company, role=a.role, cv_track=a.cv_track,
        status=a.status, answers_path=a.answers_path, notes=a.notes,
        date=a.date, force_new=a.force_new,
    ), indent=2)))

    p_set = sub.add_parser("set-status", help="update status for an existing URL/company+role")
    p_set.add_argument("--url", default="")
    p_set.add_argument("--company", default="")
    p_set.add_argument("--role", default="")
    p_set.add_argument("--status", required=True, choices=list(STATUSES))
    p_set.add_argument("--notes", default="")
    p_set.add_argument("--answers-path", default="")
    p_set.set_defaults(func=lambda a: print(json.dumps(set_status(
        url=a.url, company=a.company, role=a.role, status=a.status,
        notes=a.notes, answers_path=a.answers_path,
    ), indent=2)))

    p_list = sub.add_parser("list", help="list tracker rows")
    p_list.add_argument("--status", choices=list(STATUSES))
    p_list.set_defaults(func=lambda a: print(json.dumps(
        {"rows": [row for row in read_rows()
                  if not a.status or row.get("status") == a.status]}, indent=2)))

    args = parser.parse_args()
    try:
        return args.func(args) or 0
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
