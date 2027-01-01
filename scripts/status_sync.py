#!/usr/bin/env python3
"""Application status sync from the logged-in application mailbox.

The browser agent reads the configured webmail account (read-only) and writes a
JSON list of candidate status emails. This helper resolves the webmail URL from
the applicant email, validates/matches candidates against `.apply/tracker.tsv`,
applies clear updates automatically, and records an audit history.

Commands:
    python3 scripts/status_sync.py status
    python3 scripts/status_sync.py configure [--webmail-url URL]
    python3 scripts/status_sync.py ack-login
    python3 scripts/status_sync.py queue [--mode unread|all]
    python3 scripts/status_sync.py apply-candidates --file candidates.json
    python3 scripts/status_sync.py history [--row-id ID]

Default mailbox sweep: ALL unread inbox messages (all categories/tabs,
whether relevant or not) within the last 30 days, without using the mailbox
search/filter bar. An explicit `--days N` controls the timeframe (0 = no
cutoff) and `--mode all` opts into read+unread messages. The agent records
irrelevant unread messages it opened; when
`.apply/preferences.yml` `status.leave_opened_read` is false the human is asked
to mark them unread again, and when true the restore handoff is skipped and all
opened messages stay read.

Only high-confidence, unambiguous candidates update the tracker. Medium/low
confidence or ambiguous candidates are returned under "review" unchanged.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import re
import sys
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import apply_store  # noqa: E402
import apply_tracker  # noqa: E402
import paths  # noqa: E402
import state_lock  # noqa: E402

WEBMAIL_BY_DOMAIN = {
    "gmail.com": ("gmail", "https://mail.google.com/"),
    "googlemail.com": ("gmail", "https://mail.google.com/"),
    "outlook.com": ("outlook", "https://outlook.live.com/mail/"),
    "hotmail.com": ("outlook", "https://outlook.live.com/mail/"),
    "hotmail.co.uk": ("outlook", "https://outlook.live.com/mail/"),
    "live.com": ("outlook", "https://outlook.live.com/mail/"),
    "msn.com": ("outlook", "https://outlook.live.com/mail/"),
    "yahoo.com": ("yahoo", "https://mail.yahoo.com/"),
    "yahoo.co.uk": ("yahoo", "https://mail.yahoo.com/"),
    "yahoo.ie": ("yahoo", "https://mail.yahoo.com/"),
    "ymail.com": ("yahoo", "https://mail.yahoo.com/"),
    "rocketmail.com": ("yahoo", "https://mail.yahoo.com/"),
    "icloud.com": ("icloud", "https://www.icloud.com/mail/"),
    "me.com": ("icloud", "https://www.icloud.com/mail/"),
    "mac.com": ("icloud", "https://www.icloud.com/mail/"),
    "proton.me": ("proton", "https://mail.proton.me/"),
    "protonmail.com": ("proton", "https://mail.proton.me/"),
    "pm.me": ("proton", "https://mail.proton.me/"),
    "fastmail.com": ("fastmail", "https://app.fastmail.com/"),
    "fastmail.fm": ("fastmail", "https://app.fastmail.com/"),
    "gmx.com": ("gmx", "https://www.gmx.com/"),
    "gmx.co.uk": ("gmx", "https://www.gmx.co.uk/"),
    "gmx.net": ("gmx", "https://www.gmx.net/"),
    "aol.com": ("aol", "https://mail.aol.com/"),
    "zoho.com": ("zoho", "https://mail.zoho.com/"),
}

# Outcome types that the mailbox sync is allowed to derive from email.
EMAIL_OUTCOMES = ("acknowledged", "assessment", "interview", "offer",
                  "rejected", "withdrawn")
MAILBOX_SWEEP_DAYS = 30
SCAN_MODES = ("unread", "all")
ACTIVE_STATUSES = set(apply_tracker.ACTIVE_STATUSES)
STATUS_RANK = {
    "applied": 1,
    "acknowledged": 2,
    "assessment": 3,
    "interview": 4,
    "offer": 5,
}
HISTORY_FIELDS = [
    "timestamp", "row_id", "url", "company", "role", "old_status", "new_status",
    "email_date", "sender", "subject", "message_id", "message_url", "confidence",
    "reason",
]
LEGAL_SUFFIXES = {
    "ltd", "limited", "plc", "inc", "incorporated", "llc", "llp", "lp",
    "corp", "corporation", "co", "company", "gmbh", "sarl", "sa", "bv", "nv",
    "group", "holdings",
}


def _normalize_email(value: str) -> str:
    return str(value or "").strip().lower()


def _email_parts(email: str) -> tuple[str, str]:
    value = _normalize_email(email)
    if value.count("@") != 1:
        return "", ""
    local, domain = value.split("@", 1)
    if not local or not domain or re.search(r"\s", value):
        return "", ""
    return local, domain.rstrip(".")


def infer_webmail(email: str) -> dict | None:
    """Infer provider + webmail URL from an email address."""
    _local, domain = _email_parts(email)
    match = WEBMAIL_BY_DOMAIN.get(domain)
    if not match:
        return None
    provider, url = match
    return {"provider": provider, "webmail_url": url, "domain": domain}


def _valid_webmail_url(url: str) -> bool:
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    return (parts.scheme in ("http", "https") and bool(parts.netloc)
            and not parts.username and not parts.password)


def load_email_config() -> dict:
    data = apply_store.load_yaml(paths.APPLY_EMAIL_PATH, {})
    return data if isinstance(data, dict) else {}


def save_email_config(data: dict) -> None:
    paths.ensure_apply()
    apply_store.save_yaml(paths.APPLY_EMAIL_PATH, data)


def applicant_email() -> str:
    applicant = apply_store.load_applicant()
    personal = applicant.get("personal") if isinstance(applicant, dict) else {}
    if not isinstance(personal, dict):
        return ""
    return str(personal.get("email") or "").strip()


def mailbox_status() -> dict:
    """Resolved mailbox configuration/inference state (no secrets stored)."""
    email = applicant_email()
    cfg = load_email_config()
    inferred = infer_webmail(email) if email else None
    result = {
        "email": email,
        "webmail_url": None,
        "provider": None,
        "source": None,
        "configured": False,
        "login_acknowledged": False,
        "login_acknowledged_at": None,
        "config_path": str(paths.APPLY_EMAIL_PATH),
    }
    if not email:
        result.update(status="no_email", ready=False,
                      detail="applicant email is missing from .apply/applicant.yml")
        return result
    if inferred:
        result["webmail_url"] = inferred["webmail_url"]
        result["provider"] = inferred["provider"]
        result["source"] = "inferred"

    stored_email = _normalize_email(cfg.get("email"))
    if cfg:
        if stored_email != _normalize_email(email):
            result.update(
                status="email_mismatch", ready=False,
                detail="saved mailbox is for a different applicant email; reconfigure",
            )
            return result
        stored_url = str(cfg.get("webmail_url") or "").strip()
        if not _valid_webmail_url(stored_url):
            result.update(status="needs_url", ready=False,
                          detail="saved webmail_url is missing or invalid")
            return result
        result.update(
            webmail_url=stored_url,
            provider=cfg.get("provider") or result["provider"] or "custom",
            source=cfg.get("source") or "configured",
            configured=True,
            login_acknowledged_at=cfg.get("login_acknowledged_at"),
        )

    if not result["configured"]:
        if inferred:
            result.update(status="needs_setup", ready=False,
                          detail="mailbox inferred; save configuration and log in")
        else:
            result.update(status="needs_url", ready=False,
                          detail="webmail URL could not be inferred from the email domain")
        return result

    if not cfg.get("login_acknowledged_at"):
        result.update(status="needs_login", ready=False,
                      detail="mailbox configured; browser login not acknowledged yet")
        return result

    result.update(status="ready", ready=True,
                  login_acknowledged=True,
                  detail="mailbox ready (shared browser login acknowledged)")
    return result


def configure_mailbox(webmail_url: str | None = None) -> dict:
    """Save the application mailbox URL, inferring it from applicant email."""
    email = applicant_email()
    if not email:
        raise ValueError("set personal.email in .apply/applicant.yml first")
    if not _email_parts(email)[1]:
        raise ValueError("personal.email is not a valid email address")
    inferred = infer_webmail(email)
    existing = load_email_config()
    matching_existing = _normalize_email(existing.get("email")) == _normalize_email(email)
    override = str(webmail_url or "").strip()
    previous_url = str(existing.get("webmail_url") or "").strip() if matching_existing else ""
    if override:
        if not _valid_webmail_url(override):
            raise ValueError("--webmail-url must be an http(s) URL without credentials")
        url = override
        provider = inferred["provider"] if inferred and inferred["webmail_url"] == override else "custom"
        source = "override"
    elif inferred:
        url = inferred["webmail_url"]
        provider = inferred["provider"]
        source = "inferred"
    elif matching_existing and _valid_webmail_url(previous_url):
        url = previous_url
        provider = existing.get("provider") or "custom"
        source = existing.get("source") or "configured"
    else:
        raise ValueError(
            "cannot infer the webmail URL for %s; rerun with --webmail-url URL"
            % _email_parts(email)[1]
        )
    same_mailbox = matching_existing and previous_url == url
    acknowledged = existing.get("login_acknowledged_at") if same_mailbox else None
    data = {
        "email": email,
        "webmail_url": url,
        "provider": provider,
        "source": source,
        "configured_at": paths.now(),
        "login_acknowledged_at": acknowledged,
    }
    save_email_config(data)
    result = mailbox_status()
    result["status"] = "configured"
    return result


def acknowledge_login() -> dict:
    """Mark the shared-browser mailbox login as verified by the human/setup."""
    status = mailbox_status()
    if not status.get("configured"):
        raise ValueError("mailbox is not configured yet; run configure first")
    cfg = load_email_config()
    cfg["login_acknowledged_at"] = paths.now()
    save_email_config(cfg)
    return mailbox_status()


def _parse_date(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    candidate = text.replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(candidate)
        return dt.date().isoformat()
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        return dt.date().isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return datetime.date(*map(int, match.groups())).isoformat()
        except ValueError:
            return ""
    return ""


def _date_from_timestamp(value: str) -> str:
    return _parse_date(value)


def load_state() -> dict:
    try:
        data = json.loads(paths.APPLY_EMAIL_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    processed = data.get("processed")
    if not isinstance(processed, dict):
        processed = {}
    reviews = data.get("reviews")
    if not isinstance(reviews, dict):
        reviews = {}
    scanned = data.get("scanned")
    if not isinstance(scanned, dict):
        scanned = {}
    data["processed"] = processed
    data["reviews"] = reviews
    data["scanned"] = scanned
    data.setdefault("version", 1)
    data.setdefault("last_sync_at", None)
    return data


def save_state(data: dict) -> None:
    paths.ensure_apply()
    tmp = paths.APPLY_EMAIL_STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(paths.APPLY_EMAIL_STATE_PATH)


def _normalize_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _company_core(value: str) -> str:
    tokens = _normalize_text(value).split()
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _company_matches(a: str, b: str) -> bool:
    ca, cb = _company_core(a), _company_core(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    shorter, longer = sorted((ca, cb), key=len)
    return len(shorter) >= 4 and re.search(r"\b%s\b" % re.escape(shorter), longer) is not None


def _role_matches(a: str, b: str) -> bool:
    na, nb = _normalize_text(a), _normalize_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = sorted((na, nb), key=len)
    return len(shorter) >= 4 and re.search(r"\b%s\b" % re.escape(shorter), longer) is not None


def active_rows(rows: list[dict] | None = None) -> list[dict]:
    rows = apply_tracker.read_rows() if rows is None else rows
    return [row for row in rows if str(row.get("status") or "") in ACTIVE_STATUSES]


def _recent_scanned_messages(state: dict, days: int = MAILBOX_SWEEP_DAYS,
                             limit: int = 300) -> list[dict]:
    cutoff = ""
    if days and days > 0:
        cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    entries = []
    for fingerprint, record in (state.get("scanned") or {}).items():
        if not isinstance(record, dict):
            continue
        email_date = _parse_date(str(record.get("email_date") or ""))
        if not email_date or (cutoff and email_date < cutoff):
            continue
        entries.append({
            "fingerprint": fingerprint,
            "message_id": str(record.get("message_id") or ""),
            "sender": str(record.get("sender") or ""),
            "subject": str(record.get("subject") or ""),
            "email_date": email_date,
        })
    entries.sort(key=lambda item: (item["email_date"], item["message_id"]), reverse=True)
    return entries[:limit] if limit > 0 else entries


def queue(mode: str = "unread", days: int = MAILBOX_SWEEP_DAYS) -> dict:
    """Compact list of active applications plus the inbox sweep policy.

    Default: all unread inbox mail within the last 30 days, inspected directly
    in the mailbox without typing into the search/filter bar.
    """
    mode = str(mode or "unread").strip().lower()
    if mode not in SCAN_MODES:
        raise ValueError("mode must be unread or all")
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise ValueError("days must be a non-negative integer")
    if days < 0:
        raise ValueError("days must be a non-negative integer (0 = no date cutoff)")
    status = mailbox_status()
    state = load_state()
    applications = []
    for row in active_rows():
        company = str(row.get("company") or "").strip()
        role = str(row.get("role") or "").strip()
        terms = []
        if company:
            terms.append(company)
        if company and role:
            terms.append("%s %s" % (company, role))
        if role and not company:
            terms.append(role)
        applications.append({
            "tracker_id": str(row.get("id") or ""),
            "company": company,
            "role": role,
            "status": str(row.get("status") or ""),
            "applied_date": str(row.get("date") or ""),
            "status_updated": str(row.get("status_updated") or ""),
            "url": str(row.get("url") or ""),
            "search_terms": terms,
        })
    mailbox = {key: status.get(key) for key in (
        "status", "ready", "email", "webmail_url", "provider", "source",
        "login_acknowledged",
    )}
    prefs = apply_store.load_preferences()
    leave_opened_read = bool((prefs.get("status") or {}).get("leave_opened_read", False))
    return {
        "status": "ready" if status.get("ready") else "needs_setup",
        "mailbox": mailbox,
        "mailbox_scan": {
            "folder": "inbox",
            "days": days,
            "mode": mode,
            "unread_only": mode == "unread",
            "use_search_bar": False,
            "inspect_all_unread": True,
            "skip_seen_messages": False if mode == "unread" else True,
            "leave_opened_read": leave_opened_read,
            "restore_unread_handoff": not leave_opened_read,
        },
        "seen_messages": _recent_scanned_messages(state, days=days),
        "last_sync_at": state.get("last_sync_at"),
        "applications": applications,
        "count": len(applications),
    }


def _resolve_active_row(tracker_id: str, company: str, role: str,
                        rows: list[dict]) -> tuple[dict | None, str]:
    active = active_rows(rows)
    if tracker_id:
        match = next((row for row in rows if str(row.get("id") or "") == tracker_id), None)
        if match is None:
            return None, "tracker_id_not_found"
        if str(match.get("status") or "") not in ACTIVE_STATUSES:
            return None, "row_not_active"
        if company and not _company_matches(company, match.get("company", "")):
            return None, "tracker_id_company_mismatch"
        if role and not _role_matches(role, match.get("role", "")):
            return None, "tracker_id_role_mismatch"
        return match, "tracker_id"
    if not company:
        return None, "missing_tracker_id_and_company"
    company_matches = [row for row in active
                       if _company_matches(company, row.get("company", ""))]
    if role:
        matches = [row for row in company_matches
                   if _role_matches(role, row.get("role", ""))]
    else:
        matches = company_matches
    if not matches:
        return None, "no_matching_active_application"
    if len(matches) > 1:
        return None, "ambiguous_application_match"
    return matches[0], "company_role"


def _message_fingerprint(item: dict) -> str:
    message_id = str(item.get("message_id") or item.get("message_url") or "").strip()
    if message_id:
        return "message:%s" % message_id
    payload = "|".join(str(item.get(key) or "").strip() for key in (
        "sender", "subject", "email_date", "date"))
    return "fingerprint:%s" % hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _message_key(item: dict, row_id: str) -> str:
    return "%s|row:%s" % (_message_fingerprint(item), row_id)


def _review_key(item: dict, tracker_id: str) -> str:
    return "%s|outcome:%s|confidence:%s" % (
        _message_key(item, tracker_id or "unresolved"), item.get("outcome"),
        item.get("confidence"))


def _transition_allowed(row: dict, outcome: str, email_date: str) -> tuple[bool, str]:
    old = str(row.get("status") or "")
    if old not in ACTIVE_STATUSES:
        return False, "row_not_active"
    if old == outcome:
        return False, "already_status"
    current_date = (_date_from_timestamp(str(row.get("status_updated") or ""))
                    or _parse_date(str(row.get("date") or "")))
    if current_date and email_date < current_date:
        return False, "older_than_current_status"
    if outcome in ("rejected", "withdrawn"):
        return True, "terminal_outcome"
    if old == "offer":
        return False, "already_at_offer"
    if STATUS_RANK.get(outcome, 0) > STATUS_RANK.get(old, 0):
        return True, "advanced"
    return False, "not_an_advance"


def _append_history(records: list[dict]) -> None:
    if not records:
        return
    paths.ensure_apply()
    path = paths.APPLY_STATUS_HISTORY_PATH
    needs_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=HISTORY_FIELDS, delimiter="\t",
                                extrasaction="ignore")
        if needs_header:
            writer.writeheader()
        for record in records:
            writer.writerow({key: re.sub(r"[\r\n\t]+", " ", str(record.get(key) or ""))
                             for key in HISTORY_FIELDS})


def read_history(row_id: str = "", limit: int = 50) -> list[dict]:
    path = paths.APPLY_STATUS_HISTORY_PATH
    if not path.is_file():
        return []
    with path.open("r", newline="", encoding="utf-8") as handle:
        rows = [dict(row) for row in csv.DictReader(handle, delimiter="\t")]
    if row_id:
        rows = [row for row in rows if str(row.get("row_id") or "") == str(row_id)]
    if limit > 0:
        rows = rows[-limit:]
    return rows


def _candidate_summary(item: dict) -> dict:
    return {
        "tracker_id": str(item.get("tracker_id") or ""),
        "company": str(item.get("company") or ""),
        "role": str(item.get("role") or ""),
        "outcome": str(item.get("outcome") or item.get("status") or ""),
        "confidence": str(item.get("confidence") or ""),
        "email_date": normalize_candidate_date(item),
        "sender": str(item.get("sender") or ""),
        "subject": str(item.get("subject") or ""),
        "message_id": str(item.get("message_id") or ""),
    }


def normalize_candidate_date(item: dict) -> str:
    return _parse_date(str(item.get("email_date") or item.get("date") or ""))


def _review(reason: str, item: dict, **extra) -> dict:
    review = {"reason": reason}
    review.update(_candidate_summary(item))
    review.update(extra)
    return review


def apply_candidates(candidates: list, *, scanned_messages: list | None = None,
                     source_file: str = "") -> dict:
    """Apply candidate email outcomes to the tracker; return a compact report."""
    if not isinstance(candidates, list):
        raise ValueError("candidates must be a JSON list (or {'candidates': [...]})")
    if scanned_messages is None:
        scanned_messages = []
    if not isinstance(scanned_messages, list):
        raise ValueError("scanned must be a JSON list")
    rows = apply_tracker.read_rows()
    state = load_state()
    processed = state["processed"]
    reviews = state["reviews"]
    scanned = state["scanned"]
    updated: list[dict] = []
    unchanged: list[dict] = []
    ignored: list[dict] = []
    review: list[dict] = []
    duplicates: list[dict] = []
    history: list[dict] = []
    tracker_changed = False
    now = paths.now()

    for index, raw in enumerate(candidates):
        if not isinstance(raw, dict):
            review.append({"reason": "invalid_candidate", "index": index})
            continue
        item = dict(raw)
        item["outcome"] = str(item.get("outcome") or item.get("status") or "").strip().lower()
        item["confidence"] = str(item.get("confidence") or "").strip().lower()
        if item["outcome"] not in EMAIL_OUTCOMES:
            review.append(_review("unsupported_outcome", item))
            continue
        if item["confidence"] not in ("high", "medium", "low"):
            review.append(_review("invalid_confidence", item))
            continue
        email_date = normalize_candidate_date(item)
        if not email_date:
            review.append(_review("missing_or_invalid_email_date", item))
            continue
        item["email_date"] = email_date
        tracker_id = str(item.get("tracker_id") or "").strip()
        company = str(item.get("company") or "").strip()
        role = str(item.get("role") or "").strip()
        review_key = _review_key(item, tracker_id)
        if review_key in reviews:
            stored = reviews[review_key]
            review.append(_review(str(stored.get("reason") or "needs_confirmation"),
                                  item, previously_reviewed=True))
            continue
        row, match_reason = _resolve_active_row(tracker_id, company, role, rows)
        if row is None:
            if match_reason == "row_not_active" and item["confidence"] == "high":
                ignored.append({"reason": match_reason, "tracker_id": tracker_id,
                                "outcome": item["outcome"]})
            else:
                review.append(_review(match_reason, item))
                reviews[review_key] = {
                    "reason": match_reason,
                    "processed_at": now,
                    "tracker_id": tracker_id,
                    "outcome": item["outcome"],
                    "confidence": item["confidence"],
                }
            continue
        row_id = str(row.get("id") or "")
        item["tracker_id"] = row_id
        if item["confidence"] != "high":
            review.append(_review("needs_confirmation", item,
                                  current_status=str(row.get("status") or "")))
            reviews[review_key] = {
                "reason": "needs_confirmation",
                "processed_at": now,
                "tracker_id": row_id,
                "outcome": item["outcome"],
                "confidence": item["confidence"],
            }
            continue
        key = _message_key(item, row_id)
        if key in processed:
            duplicates.append({
                "tracker_id": row_id,
                "company": str(row.get("company") or ""),
                "role": str(row.get("role") or ""),
                "outcome": item["outcome"],
                "email_date": email_date,
            })
            continue
        outcome = item["outcome"]
        allowed, transition_reason = _transition_allowed(row, outcome, email_date)
        if not allowed:
            unchanged.append({
                "tracker_id": row_id,
                "company": str(row.get("company") or ""),
                "role": str(row.get("role") or ""),
                "status": str(row.get("status") or ""),
                "outcome": outcome,
                "reason": transition_reason,
            })
            processed[key] = {
                "tracker_id": row_id,
                "outcome": outcome,
                "email_date": email_date,
                "message_id": str(item.get("message_id") or ""),
                "processed_at": now,
                "action": "unchanged",
                "reason": transition_reason,
            }
            continue
        old_status = str(row.get("status") or "")
        row["status"] = outcome
        row["status_updated"] = email_date
        row["status_source"] = "email"
        tracker_changed = True
        change = {
            "tracker_id": row_id,
            "company": str(row.get("company") or ""),
            "role": str(row.get("role") or ""),
            "from": old_status,
            "to": outcome,
            "email_date": email_date,
            "sender": str(item.get("sender") or ""),
            "subject": str(item.get("subject") or ""),
            "message_id": str(item.get("message_id") or ""),
            "message_url": str(item.get("message_url") or ""),
            "reason": transition_reason,
        }
        updated.append(change)
        history.append({
            "timestamp": now,
            "row_id": row_id,
            "url": str(row.get("url") or ""),
            "company": str(row.get("company") or ""),
            "role": str(row.get("role") or ""),
            "old_status": old_status,
            "new_status": outcome,
            "email_date": email_date,
            "sender": str(item.get("sender") or ""),
            "subject": str(item.get("subject") or ""),
            "message_id": str(item.get("message_id") or ""),
            "message_url": str(item.get("message_url") or ""),
            "confidence": item["confidence"],
            "reason": transition_reason,
        })
        processed[key] = {
            "tracker_id": row_id,
            "outcome": outcome,
            "email_date": email_date,
            "message_id": str(item.get("message_id") or ""),
            "processed_at": now,
            "action": "updated",
            "reason": transition_reason,
        }

    scanned_added = 0
    scanned_duplicates = 0
    for raw in scanned_messages:
        if not isinstance(raw, dict):
            continue
        fingerprint = _message_fingerprint(raw)
        if fingerprint in scanned:
            scanned_duplicates += 1
            continue
        email_date = normalize_candidate_date(raw)
        scanned_record = {
            "message_id": str(raw.get("message_id") or raw.get("message_url") or ""),
            "sender": str(raw.get("sender") or ""),
            "subject": str(raw.get("subject") or ""),
            "email_date": email_date,
            "scanned_at": now,
        }
        if raw.get("was_unread") is not None:
            scanned_record["was_unread"] = bool(raw.get("was_unread"))
        if raw.get("irrelevant") is not None:
            scanned_record["irrelevant"] = bool(raw.get("irrelevant"))
        scanned[fingerprint] = scanned_record
        scanned_added += 1

    if tracker_changed:
        with state_lock.lock(paths.APPLY_HOME):
            apply_tracker.write_rows(rows)
        _append_history(history)
    state["processed"] = processed
    state["reviews"] = reviews
    state["scanned"] = scanned
    state["last_sync_at"] = now
    state["last_run"] = {
        "at": now,
        "source_file": source_file,
        "candidate_count": len(candidates),
        "updated": len(updated),
        "unchanged": len(unchanged),
        "ignored": len(ignored),
        "review": len(review),
        "duplicates": len(duplicates),
        "scanned_added": scanned_added,
        "scanned_duplicates": scanned_duplicates,
    }
    save_state(state)
    return {
        "status": "completed",
        "last_sync_at": now,
        "summary": {
            "candidates": len(candidates),
            "updated": len(updated),
            "unchanged": len(unchanged),
            "ignored": len(ignored),
            "review": len(review),
            "duplicates": len(duplicates),
            "scanned_added": scanned_added,
            "scanned_duplicates": scanned_duplicates,
        },
        "updated": updated,
        "unchanged": unchanged,
        "ignored": ignored,
        "review": review,
        "duplicates": duplicates,
    }


def _load_candidate_payload(file_path: str | None) -> tuple[list, list, str]:
    if file_path:
        path = Path(file_path).expanduser()
        data = json.loads(path.read_text(encoding="utf-8"))
        source = str(path)
    else:
        data = json.loads(sys.stdin.read() or "[]")
        source = "stdin"
    scanned: list = []
    if isinstance(data, dict):
        scanned = data.get("scanned") if isinstance(data.get("scanned"), list) else []
        data = data.get("candidates") if isinstance(data.get("candidates"), list) else []
    if not isinstance(data, list):
        raise ValueError("candidate JSON must be a list or {'candidates': [...]}")
    return data, scanned, source


def _history_payload(row_id: str, limit: int) -> dict:
    rows = read_history(row_id, limit)
    return {"rows": rows, "count": len(rows)}


def apply_candidates_from(file_path: str | None) -> dict:
    candidates, scanned, source = _load_candidate_payload(file_path)
    return apply_candidates(candidates, scanned_messages=scanned, source_file=source)


def main() -> int:
    parser = argparse.ArgumentParser(description="Application mailbox/status sync helper.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="show resolved mailbox status")
    p_status.set_defaults(func=lambda _a: mailbox_status())

    p_conf = sub.add_parser("configure", help="infer and save the webmail URL")
    p_conf.add_argument("--webmail-url",
                        help="override URL for custom domains (inferred when omitted)")
    p_conf.set_defaults(func=lambda a: configure_mailbox(a.webmail_url))

    p_ack = sub.add_parser("ack-login", help="record verified browser login")
    p_ack.set_defaults(func=lambda _a: acknowledge_login())

    p_queue = sub.add_parser("queue", help="active applications + inbox sweep policy")
    p_queue.add_argument("--mode", choices=list(SCAN_MODES), default="unread",
                         help="inbox sweep: all unread messages (default) or all read+unread")
    p_queue.add_argument("--days", type=int, default=MAILBOX_SWEEP_DAYS,
                         help="lookback window in days (default 30; 0 = no cutoff)")
    p_queue.set_defaults(func=lambda a: queue(a.mode, a.days))

    p_apply = sub.add_parser("apply-candidates",
                             help="validate/match candidates and update the tracker")
    p_apply.add_argument("--file", help="candidate JSON file (default: stdin)")
    p_apply.set_defaults(func=lambda a: apply_candidates_from(a.file))

    p_hist = sub.add_parser("history", help="show email status-change history")
    p_hist.add_argument("--row-id", default="")
    p_hist.add_argument("--limit", type=int, default=50)
    p_hist.set_defaults(func=lambda a: _history_payload(a.row_id, a.limit))

    args = parser.parse_args()
    try:
        result = args.func(args)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
