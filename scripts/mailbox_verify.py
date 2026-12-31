#!/usr/bin/env python3
"""Extract verification links / OTP codes from mailbox text for apply signup flows.

The job-administrator uses the shared persistent browser (already logged in to
the application mailbox configured in `.apply/email.yml`) to open recent
verification messages and calls the extraction helpers here. The helpers never
write to the mailbox and never change read state.

CLI:
    python3 scripts/mailbox_verify.py extract --text-file page.txt [--domain tpp-uk.com]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from urllib.parse import urlsplit

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
CODE_PATTERNS = (
    re.compile(r"\b(?:code|otp|pin|passcode)\b[^0-9A-Z]{0,20}([A-Z0-9]{4,10})\b", re.I),
    re.compile(r"\b(\d{4,8})\b"),
)
VERIFY_WORDS = ("verify", "verification", "confirm your email", "activate your account",
                "security code", "one-time", "one time", "sign-in code", "sign in code",
                "complete your registration", "validate your email")


def extract_links(text: str, domain: str = "") -> list[str]:
    links = []
    want = str(domain or "").strip().lower()
    for match in URL_RE.findall(str(text or "")):
        url = match.rstrip(".,;:")
        host = (urlsplit(url).hostname or "").lower()
        if want and want not in host and host not in want:
            # Keep links whose target host matches the portal domain or a
            # known verification redirect host containing it.
            if want not in url.lower():
                continue
        if url not in links:
            links.append(url)
    return links


def _is_verification_text(text: str) -> bool:
    low = str(text or "").lower()
    return any(word in low for word in VERIFY_WORDS)


def extract_verification(text: str, domain: str = "") -> dict:
    """Return candidate verification links and codes from message/page text.

    Conservative: only returns codes when the text looks like a verification
    message. The caller should still confirm against sender/subject/domain.
    """
    text = str(text or "")
    verification = _is_verification_text(text)
    links = extract_links(text, domain) if verification else []
    codes = []
    if verification:
        for pattern in CODE_PATTERNS:
            for match in pattern.findall(text):
                candidate = str(match).strip()
                if candidate and candidate.lower() not in ("code", "email", "account"):
                    if candidate not in codes:
                        codes.append(candidate)
            if codes:
                break
    # Prefer likely verification paths/known code length.
    verification_links = [url for url in links
                          if any(word in url.lower() for word in
                                 ("verif", "confirm", "activat", "validat", "token", "code",
                                  "signup", "register", "invite"))]
    return {
        "status": "found" if (verification_links or codes) else "not_found",
        "verification_message": verification,
        "links": verification_links or links,
        "codes": codes,
        "domain_filter": str(domain or "").lower(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Mailbox verification extractor.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_ext = sub.add_parser("extract", help="extract verification links/codes from text")
    p_ext.add_argument("--text-file", required=True)
    p_ext.add_argument("--domain", default="")
    args = parser.parse_args()
    if args.command == "extract":
        from pathlib import Path
        text = Path(args.text_file).read_text(encoding="utf-8", errors="replace")
        print(json.dumps(extract_verification(text, args.domain), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
