#!/usr/bin/env python3
"""Local fixture services for the Docker end-to-end test.

Serves a deterministic job board, job pages, an application form and a mock
webmail inbox from one stdlib-only HTTP server:

    GET  /health
    GET  /__admin/state          recorded requests + submissions
    POST /__admin/reset          clear state
    GET  /board?q=...&page=N     paginated listing (2 pages)
    GET  /jobs/<slug>            job detail page
    GET  /apply/<slug>           application form
    POST /submit                 records submission + uploaded CV
    GET  /mail/                  primary inbox
    GET  /mail/message/<id>      message view
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import re
import threading
import time
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

JOBS = [
    {
        "slug": "admin-assistant-example",
        "title": "Administrative Assistant",
        "company": "Example Ltd",
        "location": "London",
        "salary": "£28,000 - £30,000 per year",
        "match": True,
        "description": (
            "Example Ltd is recruiting an Administrative Assistant to join our office "
            "team in London. You will answer incoming telephone calls, welcome visitors, "
            "manage diaries and schedule meetings, prepare letters, reports and "
            "spreadsheets, maintain filing systems and provide general office "
            "administration support to the team. Excellent Microsoft Office skills and "
            "previous administrative or office assistant experience are required."
        ),
    },
    {
        "slug": "warehouse-operative-ignore",
        "title": "Warehouse Operative",
        "company": "Ignore Logistics Ltd",
        "location": "London",
        "salary": "£25,000 per year",
        "match": False,
        "description": (
            "Ignore Logistics Ltd is hiring a Warehouse Operative for our night shift. "
            "Duties include picking and packing customer orders, loading and unloading "
            "delivery vehicles, operating a forklift truck, stock counting and keeping "
            "the warehouse clean. This is a hands-on warehouse role, not an office role."
        ),
    },
    {
        "slug": "head-chef-no",
        "title": "Head Chef",
        "company": "Kitchen Demo Restaurants",
        "location": "London",
        "salary": "£38,000 per year",
        "match": False,
        "description": (
            "Kitchen Demo Restaurants is seeking a Head Chef to lead a busy professional "
            "kitchen. You will design seasonal menus, prepare and cook food to order, "
            "manage kitchen staff, control food costs and ensure food hygiene standards. "
            "This is a senior culinary position and is not an administrative role."
        ),
    },
    {
        "slug": "software-engineer-sample",
        "title": "Software Engineer",
        "company": "Sample Systems Ltd",
        "location": "London",
        "salary": "£55,000 per year",
        "match": False,
        "description": (
            "Sample Systems Ltd is looking for a Software Engineer to design and build "
            "distributed backend services in Python and Go. You will write code, review "
            "pull requests, improve automated tests and operate cloud infrastructure. "
            "This is an engineering role and is not an administrative assistant job."
        ),
    },
]

JOBS_BY_SLUG = {job["slug"]: job for job in JOBS}
BOARD_PAGE_SIZE = 3
MESSAGES = [
    {
        "id": "msg-001",
        "from": "Example Ltd Recruitment <jobs@example-ltd.test>",
        "to": "alex.example@fixture.test",
        "subject": "Application received - Administrative Assistant",
        "folder": "Primary",
        "unread": True,
        "snippet": "Thank you for your application for the Administrative Assistant role at Example Ltd. We confirm your application has been received and is under review.",
        "body": (
            "Dear Alex Example,\n\n"
            "Thank you for your application for the Administrative Assistant role at "
            "Example Ltd. We confirm that we have received your application and it is "
            "currently under review by our recruitment team.\n\n"
            "Reference: EX-1001\n\n"
            "Kind regards,\nExample Ltd Recruitment"
        ),
        "kind": "candidate",
    },
    {
        "id": "msg-002",
        "from": "Jobs Digest <news@jobs-digest.test>",
        "to": "alex.example@fixture.test",
        "subject": "Weekly job alerts newsletter",
        "folder": "Primary",
        "unread": True,
        "snippet": "This week's newsletter: career tips and featured job alerts.",
        "body": (
            "This week's newsletter contains career advice, featured job alerts and "
            "promotional links. It is not about an application you submitted."
        ),
        "kind": "newsletter",
    },
]

CSS = """
body { font-family: Arial, Helvetica, sans-serif; margin: 2rem auto; max-width: 900px;
       padding: 0 1rem; color: #1f2933; line-height: 1.45; }
header.site { border-bottom: 2px solid #d9e2ec; padding-bottom: .6rem; margin-bottom: 1.2rem; }
h1, h2, h3 { color: #102a43; }
.job-list { list-style: none; padding: 0; }
.job-card { border: 1px solid #bcccdc; border-radius: 6px; padding: 1rem; margin-bottom: 1rem; }
.meta { color: #486581; }
.message { border: 1px solid #bcccdc; border-radius: 6px; padding: .8rem; margin-bottom: .6rem; }
.message.unread { border-left: 4px solid #2680c2; background: #f0f7ff; }
.badge { display: inline-block; padding: .1rem .45rem; border-radius: 4px;
         background: #d9e2ec; font-size: .8rem; margin-left: .4rem; }
label { display: block; font-weight: 600; margin-top: .8rem; }
input[type=text], input[type=email], select, textarea {
  width: 100%; box-sizing: border-box; padding: .45rem; margin-top: .25rem;
  border: 1px solid #9fb3c8; border-radius: 4px; font: inherit; }
textarea { min-height: 6rem; }
fieldset { border: 1px solid #bcccdc; border-radius: 6px; margin: 1rem 0; padding: .8rem 1rem; }
.radio-group label, .check-field label { display: inline-block; font-weight: 400; margin-right: 1rem; }
.actions { margin-top: 1.5rem; }
button { background: #1f6feb; color: white; border: 0; border-radius: 5px;
         padding: .65rem 1.2rem; font-size: 1rem; cursor: pointer; }
"""

STATE_LOCK = threading.Lock()
STATE = {
    "started_at": time.time(),
    "requests": [],
    "submissions": [],
    "message_reads": [],
}


def today_iso() -> str:
    return datetime.date.today().isoformat()


def page(title: str, body: str) -> bytes:
    return (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{html.escape(title)}</title><style>{CSS}</style></head>"
        f"<body>{body}</body></html>\n"
    ).encode("utf-8")


def record(kind: str, **fields) -> None:
    with STATE_LOCK:
        STATE["requests"].append({"at": time.time(), "kind": kind, **fields})


def record_request(method: str, path: str, query: str, body: bytes = b"") -> None:
    entry = {"at": time.time(), "method": method, "path": path}
    if query:
        entry["query"] = query
    if body:
        entry["body_bytes"] = len(body)
    with STATE_LOCK:
        STATE["requests"].append(entry)


def board_html(query: dict[str, list[str]]) -> bytes:
    q = (query.get("q") or [""])[0]
    location = (query.get("location") or ["London"])[0]
    try:
        number = max(1, int((query.get("page") or ["1"])[0]))
    except ValueError:
        number = 1
    start = (number - 1) * BOARD_PAGE_SIZE
    items = JOBS[start:start + BOARD_PAGE_SIZE]
    has_next = start + BOARD_PAGE_SIZE < len(JOBS)
    cards = []
    for job in items:
        cards.append(
            f'<li class="job-card" data-job-id="{job["slug"]}">'
            f'<h2><a class="job-link" href="/jobs/{job["slug"]}">{html.escape(job["title"])}</a></h2>'
            f'<p class="meta">{html.escape(job["company"])} &middot; {html.escape(job["location"])}</p>'
            f'<p class="meta">{html.escape(job["salary"])}</p>'
            f'<p>{html.escape(job["description"][:150])}...</p>'
            "</li>"
        )
    next_link = ""
    if has_next:
        next_link = (
            f'<nav class="pagination"><a class="next" '
            f'href="/board?q={html.escape(q)}&amp;location={html.escape(location)}&amp;page={number + 1}">'
            "Next page</a></nav>"
        )
    body = (
        '<header class="site"><h1>Fixture Job Board</h1>'
        f'<p class="meta">Search results for “{html.escape(q or "all jobs")}” in '
        f'{html.escape(location)} — page {number}</p></header>'
        f'<main><ul class="job-list">{"".join(cards)}</ul>{next_link}</main>'
    )
    return page(f"Fixture Job Board - {q or 'all jobs'} - page {number}", body)


def job_html(slug: str) -> bytes | None:
    job = JOBS_BY_SLUG.get(slug)
    if not job:
        return None
    apply_link = ""
    if job["match"]:
        apply_link = (
            f'<p class="actions"><a class="apply-button" href="/apply/{job["slug"]}">'
            "Apply now</a></p>"
        )
    body = (
        '<header class="site"><a href="/board">Fixture Job Board</a></header>'
        f'<main><article class="job-posting">'
        f'<h1>{html.escape(job["title"])}</h1>'
        f'<p class="meta company">{html.escape(job["company"])} &middot; '
        f'{html.escape(job["location"])} &middot; {html.escape(job["salary"])}</p>'
        f'<section class="job-description"><h2>Job description</h2>'
        f'<p>{html.escape(job["description"])}</p></section>'
        f"{apply_link}</article></main>"
    )
    return page(f"{job['title']} - {job['company']}", body)


def apply_html(slug: str) -> bytes | None:
    job = JOBS_BY_SLUG.get(slug)
    if not job:
        return None
    body = f"""
<header class="site"><a href="/jobs/{job['slug']}">Back to job</a></header>
<main>
  <h1>Apply for {html.escape(job['title'])}</h1>
  <p class="meta">{html.escape(job['company'])} &middot; {html.escape(job['location'])}</p>
  <form method="post" action="/submit" enctype="multipart/form-data" id="application-form">
    <input type="hidden" name="job_slug" value="{html.escape(job['slug'])}">

    <fieldset>
      <legend>Personal details</legend>
      <label for="first_name">First name</label>
      <input id="first_name" name="first_name" type="text" autocomplete="given-name" required>

      <label for="last_name">Last name</label>
      <input id="last_name" name="last_name" type="text" autocomplete="family-name" required>

      <label for="email">Email address</label>
      <input id="email" name="email" type="email" autocomplete="email" required>

      <label for="phone">Phone number</label>
      <input id="phone" name="phone" type="text" autocomplete="tel" required>

      <label for="address_line1">Address line 1</label>
      <input id="address_line1" name="address_line1" type="text" autocomplete="address-line1" required>

      <label for="city">City</label>
      <input id="city" name="city" type="text" autocomplete="address-level2" required>

      <label for="postcode">Postcode</label>
      <input id="postcode" name="postcode" type="text" autocomplete="postal-code" required>

      <label for="country">Country</label>
      <input id="country" name="country" type="text" autocomplete="country-name" required>
    </fieldset>

    <fieldset>
      <legend>Employment</legend>
      <label>Are you currently employed?</label>
      <div class="radio-group">
        <label><input type="radio" name="currently_employed" value="Yes" required> Yes</label>
        <label><input type="radio" name="currently_employed" value="No"> No</label>
      </div>

      <label for="current_employer">Current employer name</label>
      <input id="current_employer" name="current_employer" type="text">

      <label for="current_job_title">Current job title</label>
      <input id="current_job_title" name="current_job_title" type="text">

      <label for="employment_type">Employment type</label>
      <select id="employment_type" name="employment_type">
        <option value="">Select…</option>
        <option value="Full-time">Full-time</option>
        <option value="Part-time">Part-time</option>
        <option value="Contract">Contract</option>
      </select>

      <label for="current_start_date">Start date at current employer</label>
      <input id="current_start_date" name="current_start_date" type="text" placeholder="YYYY-MM-DD">

    </fieldset>

    <fieldset>
      <legend>Eligibility and preferences</legend>
      <label>Right to work in the United Kingdom</label>
      <div class="radio-group">
        <label><input type="radio" name="right_to_work" value="Yes" required> Yes</label>
        <label><input type="radio" name="right_to_work" value="No"> No</label>
      </div>

      <label>Do you require sponsorship?</label>
      <div class="radio-group">
        <label><input type="radio" name="sponsorship" value="Yes" required> Yes</label>
        <label><input type="radio" name="sponsorship" value="No"> No</label>
      </div>

      <label for="driving_licence">Do you have a full UK driving licence?</label>
      <select id="driving_licence" name="driving_licence" required>
        <option value="">Select…</option>
        <option value="Yes">Yes</option>
        <option value="No">No</option>
      </select>

      <label for="notice_period">Notice period</label>
      <input id="notice_period" name="notice_period" type="text">
    </fieldset>

    <fieldset>
      <legend>Supporting information</legend>
      <label for="motivation">Why do you want to work for Example Ltd?</label>
      <textarea id="motivation" name="motivation" required></textarea>

      <label for="cv">Upload your CV</label>
      <input id="cv" name="cv" type="file" accept=".pdf,.md" required>

      <div class="check-field">
        <label><input type="checkbox" name="privacy_consent" value="Yes" required>
        Privacy policy consent — I agree to the privacy policy and applicant privacy notice.</label>
      </div>
    </fieldset>

    <p class="actions"><button type="submit" id="submit-application">Submit application</button></p>
  </form>
</main>
"""
    return page(f"Apply for {job['title']} - {job['company']}", body)


def mail_html(query: dict[str, list[str]] | None = None) -> bytes:
    date = today_iso()
    needle = ((query or {}).get("q") or [""])[0].strip().lower()
    messages = []
    for message in MESSAGES:
        haystack = " ".join(str(message.get(k) or "") for k in (
            "from", "subject", "snippet", "body")).lower()
        if needle and needle not in haystack:
            continue
        messages.append(message)
    rows = []
    for message in messages:
        badge = '<span class="badge">Unread</span>' if message["unread"] else ""
        rows.append(
            f'<li class="message{" unread" if message["unread"] else ""}" '
            f'data-message-id="{message["id"]}" data-folder="{message["folder"]}">'
            f'<a href="/mail/message/{message["id"]}">'
            f'<strong class="sender">{html.escape(message["from"])}</strong> '
            f'<span class="subject">{html.escape(message["subject"])}</span>{badge}'
            f'<div class="date">{date}</div>'
            f'<div class="snippet">{html.escape(message["snippet"])}</div>'
            "</a></li>"
        )
    search = (
        '<form method="get" action="/mail/" role="search">'
        '<label for="mail-search">Search mail</label>'
        f'<input id="mail-search" type="text" name="q" placeholder="Search mail" value="{html.escape(needle)}">'
        '<button type="submit">Search</button> '
        '<a href="/mail/">Clear search</a></form>'
    )
    result_note = (
        f'<p class="meta">Showing {len(messages)} matching message(s) for “{html.escape(needle)}”.</p>'
        if needle else
        f'<p class="meta">Inbox messages since {date} (last 30 days: unread and read)</p>'
    )
    body = (
        '<header class="site"><h1>Fixture Mail</h1>'
        '<nav aria-label="Folders"><span>Inbox</span> &middot; '
        '<strong aria-label="Primary inbox">Primary</strong></nav></header>'
        '<main><h2>Primary</h2>'
        f"{search}{result_note}"
        f'<ul class="message-list">{"".join(rows)}</ul></main>'
    )
    return page("Primary Inbox - Fixture Mail", body)


def message_html(message_id: str) -> bytes | None:
    message = next((m for m in MESSAGES if m["id"] == message_id), None)
    if not message:
        return None
    with STATE_LOCK:
        STATE["message_reads"].append({"at": time.time(), "message_id": message_id})
    body = (
        '<header class="site"><a href="/mail/">Back to inbox</a></header>'
        '<main><article class="message-detail">'
        f'<h1>{html.escape(message["subject"])}</h1>'
        f'<p><strong>From:</strong> {html.escape(message["from"])}</p>'
        f'<p><strong>To:</strong> {html.escape(message["to"])}</p>'
        f'<p><strong>Date:</strong> {today_iso()}</p>'
        f'<p><strong>Message-ID:</strong> {message["id"]}@fixture.test</p>'
        f'<p><strong>Folder:</strong> {message["folder"]}</p>'
        f'<pre class="email-body">{html.escape(message["body"])}</pre>'
        "</article></main>"
    )
    return page(message["subject"], body)


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, dict]]:
    """Return (text_fields, files) from a multipart/form-data request."""
    fields: dict[str, str] = {}
    files: dict[str, dict] = {}
    raw = b"Content-Type: " + content_type.encode("utf-8", "replace") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
    message = BytesParser(policy=email_policy).parsebytes(raw)
    if not message.is_multipart():
        return fields, files
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename:
            files[name] = {
                "filename": filename,
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        else:
            fields[name] = payload.decode("utf-8", "replace")
    return fields, files


class Handler(BaseHTTPRequestHandler):
    server_version = "FixtureE2E/1.0"

    def log_message(self, fmt: str, *args) -> None:  # keep container logs quiet
        return

    def send_bytes(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status: int, value) -> None:
        self.send_bytes(status, json.dumps(value, indent=2).encode("utf-8") + b"\n",
                        "application/json; charset=utf-8")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        split = urlsplit(self.path)
        path = split.path
        query = parse_qs(split.query)
        record_request("GET", path, split.query)
        if path == "/health":
            return self.send_json(200, {"status": "ok", "service": "fixtures", "date": today_iso()})
        if path == "/__admin/state":
            with STATE_LOCK:
                return self.send_json(200, json.loads(json.dumps(STATE)))
        if path == "/__admin/submissions":
            with STATE_LOCK:
                return self.send_json(200, {"submissions": STATE["submissions"]})
        if path == "/board":
            return self.send_bytes(200, board_html(query))
        if path.startswith("/jobs/"):
            body = job_html(path[len("/jobs/"):].strip("/"))
            return self.send_bytes(200, body) if body else self.send_json(404, {"error": "job not found"})
        if path.startswith("/apply/"):
            body = apply_html(path[len("/apply/"):].strip("/"))
            return self.send_bytes(200, body) if body else self.send_json(404, {"error": "job not found"})
        if path in ("/mail", "/mail/"):
            return self.send_bytes(200, mail_html(query))
        if path.startswith("/mail/message/"):
            body = message_html(path[len("/mail/message/"):].strip("/"))
            return self.send_bytes(200, body) if body else self.send_json(404, {"error": "message not found"})
        return self.send_json(404, {"error": "not found", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        split = urlsplit(self.path)
        path = split.path
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        content_type = self.headers.get("Content-Type") or ""
        if path == "/__admin/reset":
            with STATE_LOCK:
                STATE["requests"] = []
                STATE["submissions"] = []
                STATE["message_reads"] = []
                STATE["started_at"] = time.time()
            return self.send_json(200, {"status": "reset"})
        if path == "/submit":
            fields, files = parse_multipart(content_type, body)
            record_request("POST", path, split.query, body)
            with STATE_LOCK:
                number = len(STATE["submissions"]) + 1
                submission = {
                    "id": "sub-%03d" % number,
                    "at": time.time(),
                    "fields": fields,
                    "files": files,
                }
                STATE["submissions"].append(submission)
            safe_name = html.escape(fields.get("first_name") or "Applicant")
            job_slug = fields.get("job_slug") or ""
            job = JOBS_BY_SLUG.get(job_slug) or {}
            body_html = (
                '<header class="site"><h1>Fixture Job Board</h1></header>'
                '<main><h1>Application submitted successfully</h1>'
                f'<p id="confirmation">Thank you {safe_name}. Your application for '
                f'{html.escape(job.get("title", "the role"))} at '
                f'{html.escape(job.get("company", "the company"))} has been submitted.</p>'
                f'<p class="meta">Reference: {submission["id"]}</p></main>'
            )
            return self.send_bytes(200, page("Application submitted", body_html))
        record_request("POST", path, split.query, body)
        return self.send_json(404, {"error": "not found", "path": path})


def main() -> int:
    parser = argparse.ArgumentParser(description="Fixture server for the E2E harness.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"fixtures listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
