#!/usr/bin/env python3
"""Secure employer-account credential vault for the apply stage.

Stored at `.apply/accounts.json` with mode 0600 (directory 0700). Credentials
are never exported into `.apply/context.json`, archive answers, tracker rows or
reports. Helpers running inside browser-use can import `get_secret()` to fill a
sign-in / create-account form without printing the password.

Commands:
    python3 scripts/apply_accounts.py list
    python3 scripts/apply_accounts.py get --domain example.com
    python3 scripts/apply_accounts.py set --domain example.com --email a@b.c \
        [--password ... | --generate] [--url ...]
    python3 scripts/apply_accounts.py generate
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import string
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402
import state_lock  # noqa: E402

ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*-_=+"


def normalise_domain(value: str) -> str:
    text = str(value or "").strip().lower()
    if "://" in text:
        from urllib.parse import urlsplit
        text = (urlsplit(text).hostname or "").lower()
    else:
        text = text.split("/")[0].split(":")[0]
    return text[4:] if text.startswith("www.") else text


def generate_password(length: int = 20) -> str:
    # Guarantee character classes while avoiding ambiguous whitespace.
    length = max(12, int(length))
    required = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%^&*-_=+"),
    ]
    rest = [secrets.choice(ALPHABET) for _ in range(length - len(required))]
    chars = required + rest
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _load_unlocked() -> dict:
    try:
        data = json.loads(paths.APPLY_ACCOUNTS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"accounts": {}}
    if not isinstance(data, dict):
        return {"accounts": {}}
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        accounts = {}
    data["accounts"] = accounts
    return data


def _save_unlocked(data: dict) -> None:
    paths.ensure_apply()
    try:
        os.chmod(paths.APPLY_HOME, 0o700)
    except OSError:
        pass
    tmp = paths.APPLY_ACCOUNTS_PATH.with_suffix(".json.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.chmod(tmp, 0o600)
        tmp.replace(paths.APPLY_ACCOUNTS_PATH)
        os.chmod(paths.APPLY_ACCOUNTS_PATH, 0o600)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _public_entry(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k != "password"}


def list_accounts() -> dict:
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
    return {"status": "ok", "count": len(data["accounts"]),
            "accounts": {domain: _public_entry(entry)
                         for domain, entry in data["accounts"].items()}}


def get_account(domain: str) -> dict:
    key = normalise_domain(domain)
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
    entry = data["accounts"].get(key)
    if not entry:
        return {"status": "missing", "domain": key}
    return {"status": "ok", "domain": key, "account": _public_entry(entry)}


def get_secret(domain: str) -> dict | None:
    """Return the full account record including password (for browser helpers only)."""
    key = normalise_domain(domain)
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
    entry = data["accounts"].get(key)
    if not entry:
        return None
    return dict(entry)


def set_account(*, domain: str, email: str, password: str | None = None,
                url: str = "", verified: bool | None = None,
                notes: str = "") -> dict:
    key = normalise_domain(domain)
    if not key:
        raise ValueError("domain is required")
    if not password:
        password = generate_password()
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
        existing = data["accounts"].get(key) or {}
        entry = {
            "domain": key,
            "url": url or existing.get("url") or "",
            "email": email or existing.get("email") or "",
            "password": password,
            "created_at": existing.get("created_at") or paths.now(),
            "updated_at": paths.now(),
            "verified_at": existing.get("verified_at"),
            "notes": notes or existing.get("notes") or "",
        }
        if verified is True:
            entry["verified_at"] = existing.get("verified_at") or paths.now()
        data["accounts"][key] = entry
        _save_unlocked(data)
    return {"status": "stored", "domain": key, "account": _public_entry(entry)}


def mark_verified(domain: str) -> dict:
    key = normalise_domain(domain)
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
        entry = data["accounts"].get(key)
        if not entry:
            return {"status": "missing", "domain": key}
        entry["verified_at"] = paths.now()
        entry["updated_at"] = paths.now()
        data["accounts"][key] = entry
        _save_unlocked(data)
    return {"status": "verified", "domain": key}


def migrate_legacy(path: str | None = None) -> dict:
    """Import a legacy per-archive credentials JSON into the vault."""
    if not path:
        return {"status": "error", "detail": "--path is required"}
    source = Path(path).expanduser()
    try:
        old = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"status": "error", "detail": str(exc)}
    if not isinstance(old, dict):
        return {"status": "error", "detail": "legacy file is not an object"}
    domain = old.get("domain") or old.get("host") or old.get("site") or ""
    if isinstance(old.get("url"), str) and not domain:
        domain = normalise_domain(old["url"])
    if domain:
        domain = normalise_domain(domain)
    if not domain:
        return {"status": "error", "detail": "legacy file has no domain/url"}
    result = set_account(
        domain=str(domain), email=str(old.get("email") or ""),
        password=str(old.get("password") or "") or None,
        url=str(old.get("url") or ""), verified=bool(old.get("verified_at")),
        notes="migrated from archive",
    )
    try:
        source.unlink()
    except OSError:
        pass
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Employer account credential vault.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list accounts without passwords").set_defaults(
        func=lambda a: print(json.dumps(list_accounts(), indent=2)))

    p_get = sub.add_parser("get", help="show account metadata (no password)")
    p_get.add_argument("--domain", required=True)
    p_get.set_defaults(func=lambda a: print(json.dumps(get_account(a.domain), indent=2)))

    p_set = sub.add_parser("set", help="store credentials for an employer domain")
    p_set.add_argument("--domain", required=True)
    p_set.add_argument("--email", default="")
    p_set.add_argument("--password", default="")
    p_set.add_argument("--generate", action="store_true")
    p_set.add_argument("--url", default="")
    p_set.add_argument("--verified", action="store_true")
    p_set.add_argument("--notes", default="")
    p_set.set_defaults(func=lambda a: print(json.dumps(set_account(
        domain=a.domain, email=a.email,
        password=a.password or (generate_password() if a.generate else None),
        url=a.url, verified=a.verified if a.verified else None, notes=a.notes,
    ), indent=2)))

    sub.add_parser("generate", help="print a generated strong password").set_defaults(
        func=lambda a: print(json.dumps({"password": generate_password()}, indent=2)))

    p_migrate = sub.add_parser("migrate-legacy", help="move a legacy credentials json into the vault")
    p_migrate.add_argument("--path", required=True)
    p_migrate.set_defaults(func=lambda a: print(json.dumps(migrate_legacy(a.path), indent=2)))

    args = parser.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
