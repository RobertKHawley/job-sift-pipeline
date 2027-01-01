---
name: job-apply
description: Fast deterministic job application flow using browser-use, .apply applicant facts/CV tracks/answers and a lightweight tracker. Fills known fields, uploads the selected PDF CV, stops for human answers or final Submit, grows the answer bank, and falls back to career-ops only for cover letters, CV tailoring or hard applications.
---

# Fast application flow (`.apply`)

You apply to one job URL at a time with minimal model overhead and few
browser-use calls. Normal path: 1–2 browser-use invocations. Career-ops is only
a fallback for cover letters, CV tailoring, or applications the fast flow
cannot handle.

Read `HUMAN_WAIT.md` before acting.

## 1. Files and helper commands

- `.apply/applicant.yml` — stable facts (name, contact, address, work fields,
  structured employment history/education/referees, driving licence, DOB/title,
  etc.).
- `.apply/answers.yml` — reusable answers learned from humans.
- `.apply/preferences.yml` — behaviour switches (worker concurrency,
  submission workflow, effort check-ins, account creation, dead-job/duplicate
  skipping, answer policy, status-scan read behaviour). Created from
  `config/preferences.example.yml`.
- `.apply/accounts.json` — employer account credential vault, mode 0600
  (never exported to context/answers/reports).
- `.apply/apply-queue.json` — persistent accepted-URL queue (see
  `scripts/apply_queue.py`).
- `.apply/cv-tracks.yml` — role track → CV markdown + PDF paths.
- `.apply/cv/` — CV files (PDF is uploaded).
- `.apply/tracker.tsv` — lightweight tracker (`prepared` → `applied`; later
  email sync can advance it to `acknowledged`/`assessment`/`interview`/`offer`
  or `rejected`/`withdrawn`; manual skip is `discarded`).
- `.apply/archive/<id>/` — per-application record (`answers.md`, `result.json`,
  `state.json`, screenshots).

Helpers (run from repository root):

```bash
python3 scripts/readiness.py --stage apply
python3 scripts/apply_store.py export-context      # writes .apply/context.json
python3 scripts/apply_store.py import-profile      # proposes/imports career-ops profile facts
python3 scripts/apply_store.py record --question "..." --answer "..." \
    --field-type yesno [--alias "..."] [--option "..."] \
    [--no-reuse] [--confirm-each-time] [--sensitive]
python3 scripts/apply_tracker.py upsert --url "<url>" --company "..." --role "..." \
    --cv-track "<track>" --status prepared --answers-path "<archive>/answers.md"
python3 scripts/apply_tracker.py set-status --url "<url>" --status applied|discarded
python3 scripts/apply_tracker.py find-duplicates --url "<url>" --company "..." --role "..."
python3 scripts/apply_accounts.py list|get|set|generate|migrate-legacy
python3 scripts/mailbox_verify.py extract --text-file <page.txt> --domain <site>
python3 scripts/apply_queue.py status|list|claim|update
```

## 2. Run the fast apply flow

`scripts/bu.sh job-administrator` sets the shared persistent browser endpoint
and tab owner. The helper reads `.apply/context.json` locally inside the
browser-use process (no profile data in model context):

```bash
python3 scripts/apply_store.py export-context
scripts/bu.sh job-administrator <<'PY'
import json, sys
sys.path.insert(0, "scripts")
import apply_flow
print(json.dumps(apply_flow.run(
    url="<JOB_URL>",
    track=None,                 # or explicit track name from .apply/cv-tracks.yml
    helpers=globals(),
), indent=2))
PY
```

For concurrent workers use a unique slot owner, e.g.
`scripts/bu.sh job-administrator-1`, `scripts/bu.sh job-administrator-2`; see
section 7.

The JSON result has a `status`:

- `needs_track` — show `page_title`, `page_text` and `tracks`; briefly consider
  each track's `when` description against the role and choose the best match
  (or ask the human via `waiting` if genuinely unclear), then re-run the same
  call with `track="<name>"` (the tab/state is resumed). Record the chosen
  track and a one-line reason in the final report (`cv:` line) so the human
  can see the track was considered.
- `waiting_login` — challenge/login/account wall. `reason` distinguishes
  `challenge`, `login`, `create_account` and `verify_email`. First follow
  section 3 (auto sign-in / create account / mailbox verification); only hand
  off to the human when those cannot complete (e.g. CAPTCHA/MFA). After
  `HUMAN_DONE`, re-run the same call.
- `needs_answers` — unknown/confirmation fields are listed compactly (`label`,
  `type`, `options`, `required`, `step`, maybe `stored_answer`). Group all
  unknowns into **one** question unless the field is genuinely sensitive/legal
  or missing. When the human answers:
  1. Write a small JSON map of `label -> answer` to
     `<archive_dir>/supplied.json` (prefer field `label`/`uid`).
  2. Record reusable answers in `.apply` if not already captured:
     `python3 scripts/apply_store.py record --question "<label>" --answer "<answer>" ...`
     (`apply_flow` also auto-records reusable supplied answers; never record
     company-specific motivation/cover-letter answers — pass `--no-reuse` or
     skip them). Sensitive questions get `confirm_each_time: true`.
  3. Re-run `apply_flow.run(..., supplied_answers_file="<archive_dir>/supplied.json")`.
     If more unknowns remain, repeat the waiting loop.
- `ready_for_review` — fields filled, CV uploaded, stopped before Submit.
  Record `prepared` in the tracker with company/role/CV track/answers path
  (`apply_tracker.py upsert ... --status prepared`), show `archive_dir` and
  `screenshot`, and return `status: waiting` with the final-review prompt
  matching `applications.submission_mode` (see section 6):
  - `human_only` (default): `human_action` asks the human to review in the
    visible browser and submit themselves (or stop/skip).
  - `confirm_in_chat`: report the filled answers/cover note/assumptions and
    `human_action` asks the human to confirm here whether to submit, so the
    worker can click the final Submit/Send/Apply control on their behalf.
  **Stay alive until the human confirms** (see section 6).
- `submitted_unexpectedly` — the page reached a confirmation/“Application
  sent” state without the human confirming. Never mark the tracker `applied`
  automatically: show the state to the human and ask whether it was
  submitted or should be discarded.
- `already_applied` / `job_unavailable` — preflight found “already applied” or
  a removed/closed posting. Mark the tracker `discarded` with the reason and
  return `skipped` without asking the human.
- `duplicate_found` — duplicate URL or company+role already in the tracker.
  Mark the duplicate as `discarded` (reason duplicate) and return `skipped`.
- `fallback_needed` — the fast flow cannot handle this page (iframes, unusual
  widgets, multi-step/account complexity, one-click-only board such as
  TotalJobs Apply, missing PDF, no apply control, upload failure). Use the
  career-ops fallback (section 5).

The helper already fills applicant facts (name, email, phone, address,
postcode, links, employment facts, structured history/education/referees, work
fields), **all** stored answers from `.apply/answers.yml` (including entries
flagged sensitive/`confirm_each_time`, which are metadata only), checks
radio/select/checkbox options, uploads the track PDF via `upload_file`,
advances simple Continue/Next pages, and stops at the final review/Submit
control. It never clicks Submit/Send/Apply in the final review step. In
particular, on `jobs.service.gov.uk` Work Hub flows it stops before the final
“Continue” on `/cover-message`; final/inferred-submit controls are blocked in
the click helper itself and the result is `submitted_unexpectedly` if a
confirmation page is ever reached. Fill history is checkpointed after every
step so `answers.md` is never empty on fallback/error.

**Fill everything known before asking.** Never ask the human to re-enter a fact
already in `.apply/applicant.yml` or `.apply/answers.yml`; only return
`needs_answers` for genuinely missing, ambiguous or option-incompatible fields.
Use `import-profile` once to bring in career-ops profile facts (referee pool,
education, employment history) before asking. `.apply/rules.yml` user rules are
read automatically (auto-accept privacy consents; do-not-state salary rules
leave that field as a rule exception). New non-company-specific answers you
obtain from the human are auto-recorded in `.apply/answers.yml` for future
applications.

**Effort check-in (in-flight, when `applications.effort_checkin` is true):**
Do not try to predict total effort up front; start applying as normal and keep
going while the scope is unclear. As you progress, watch for the application
clearly turning into a high-effort or high-information task, e.g. a long
multi-step form with many fields, multiple or long free-text statements, lots
of sensitive/legal/personal-history questions (NI number, referees, health,
criminal/equality declarations), account creation plus a long application,
offline Word/PDF/email application, tests/assessments, or many inputs the human
still has to provide. When that becomes clear, pause mid-flow with the
tab/state preserved and return `status: waiting`, `step: effort-checkin`,
summarising what is done, what remains (sections/fields/statements), what info
is still needed and a rough effort estimate; ask whether to continue or skip.
Do not discard the draft and do not silently burn through the whole form. If
the human consents, resume from the saved state. If effort stays unclear,
continue.

**Answer policy (see `.apply/preferences.yml`):**

- Tier 1 — stored profile/answer facts: auto-fill, never re-ask.
- Tier 2 — routine defaults/derivable (title, availability, preferred hours,
  optional blank fields): auto-fill from profile/defaults, log assumptions in
  `answers.md` for final review.
- Tier 3 — source-findable: search `.apply`, CV, career-ops profile/referee
  pool before asking.
- Tier 4 — sensitive/legal/salary or genuinely unknown: ask once, batched.
- Essays/statements: draft via career-ops from the selected CV (never pull
  short option answers into free-text fields); flag AI-content warnings at
  review.

## 3. Accounts, verification and login

On `waiting_login`:

1. If `reason=verify_email`, use the already-logged-in application mailbox in
   the shared browser (or open the configured webmail URL from
   `status_sync.mailbox_status()`), find the latest verification message, and
   extract the link/code with `scripts/mailbox_verify.py` helpers. Never mark
   mail read or print the full message.
2. If `reason=create_account` and `applications.auto_create_accounts` is true
   (or the human asked you to handle signup), let `apply_flow` create the
   account with the profile email and a generated strong password. Credentials
   go only into `.apply/accounts.json` via `scripts/apply_accounts.py` (mode
   0600); never print them, never put them in `answers.yml`/archive/report.
   Existing archive credentials can be migrated with
   `scripts/apply_accounts.py migrate-legacy --path ...`.
3. If `reason=login`, try saved credentials from the vault first (the helper
   already attempts this in-process).
4. Hand off to the human only for CAPTCHA/MFA/bot checks or policy-blocked
   accounts. After `HUMAN_DONE`, re-run the same `apply_flow.run` call.

## 4. Preflight: dead, closed and duplicate postings

`apply_flow.run` checks before filling:

- removed/closed/404/not-available pages → `job_unavailable`;
- “You have already applied” → `already_applied`;
- duplicate tracker URL or company+role match → `duplicate_found`.

For all three, update `.apply/tracker.tsv` to `discarded` (with reason in
notes), update the apply queue item to `skipped`/`duplicate`, and return
`status: skipped` — do not ask the human about dead links. `apply_flow` closes
this worker's own tab automatically for these terminal outcomes; run
`tab_utils.finish(globals())` as a safety step before returning.

## 5. Career-ops fallback (only when needed)

If `apply_flow` returns `fallback_needed` on a gov.uk Work Hub interstitial
(e.g. `/before-you-apply`), do not run it end-to-end after clicking through:
fill multi-step Work Hub forms step-by-step manually and stop before the final
“Continue” that sends the application.

Load the `career-ops` skill from `./career-ops/.agents/skills/career-ops/SKILL.md`
only for:

- writing a cover letter (career-ops `cover` mode),
- tailoring a CV / generating a tailored PDF (`pdf`/`text`/`latex` modes),
- a `fallback_needed` application that cannot be handled by the fast flow.

Career-ops can use its own native setup (including Playwright MCP if configured
by the human); do not modify its files or force browser-use on it. Use the
selected track's CV from `.apply/cv/` as input (copy/reference it for that run
only if needed). For fallback application work still:
- never click Submit/Send/Apply on your own initiative; follow the
  `submission_mode` workflow in section 6 (human submits, or agent submits only
  after explicit chat confirmation);
- record any new human answers back into `.apply/answers.yml` when reusable;
- use `.apply/tracker.tsv` (never career-ops tracker evaluation rows).

## 6. Final review, submission and tracker

After `ready_for_review`:

1. Ensure the tracker has the row with `--status prepared` (company/role from
   the result or page; URL; cv track; answers path).
2. Return `status: waiting` (`step: final-review`) according to
   `applications.submission_mode`:

   **`human_only` (default):** `human_action`: review in the visible browser
   and submit yourself (or tell me to stop/skip); `done_when`: you have
   submitted the application or decided not to.

   **`confirm_in_chat`:** include the compact filled-answers summary (personal
   details used, CV track, free-text answers/cover note, sensitive/legal
   answers and assumptions) and ask the human to confirm here whether to
   submit. `done_when`: you have confirmed submit (or told me to stop/skip).
   The deterministic helper still never clicks final submit; on explicit human
   confirmation the worker may click the final Submit/Send/Apply control
   through the browser tooling. **Never attempt to bypass a CAPTCHA/Cloudflare
   check** — if one blocks submission, hand off to the human or leave prepared.
3. Do not terminate while waiting. If the human says "not yet"/asks a question,
   keep returning `waiting`; do not close the handoff tab or touch the tracker.
   - If the human confirms **they submitted it themselves**, or (in
     `confirm_in_chat` mode) confirms **you should submit** and your click
     reaches the confirmation state:
     `python3 scripts/apply_tracker.py set-status --url "<url>" --status applied`,
     update the queue, **close this worker's own tabs** (see section 7), and
     only then return `status: done` with the tracker row. For a worker-clicked
     submission, verify the confirmation page/email state before marking
     applied.
   - If they cancelled/skipped: set `--status discarded`, update the queue,
     close own tabs, and return `status: skipped`.

## 7. Tabs and concurrency

Follow `HUMAN_WAIT.md` → Tab hygiene. Each worker's browser-use owner is
`job-administrator-<slot>`; `tab_utils` only ever closes tabs with
`owner == "you"`, so it knows exactly which tabs belong to this worker and
never touches the user's tabs or another worker's tabs.

Tab lifecycle protocol:

- **Before opening a job tab:** `apply_flow` runs
  `cleanup_before_new_tab()` — closes every old own tab and waits until
  `list_tabs()` confirms none remain.
- **While working:** keep only the current own job tab.
- **Waiting for the human** (`waiting_login`, `needs_answers`, `needs_track`,
  `ready_for_review`, `submitted_unexpectedly`, `needs_final_review`):
  `apply_flow` calls `tab_utils.mark_handoff(...)`, which closes any extra own
  tabs, keeps exactly one handoff tab, marks it `handoff` (title prefix `🐴…✋`),
  names the session after the company/role, and injects a visible amber
  “✋ REVIEW NEEDED” banner + page outline + coloured favicon so the human can
  see at a glance which tab needs action. Never close the handoff tab while
  waiting.
- **Terminal outcome** (`done`, `skipped`, `discarded`, duplicate,
  dead/unavailable, cancelled, or blocked before handoff): **always close every
  own tab before returning/deactivating** by running `tab_utils.finish(...)`
  with the same worker owner:

```bash
scripts/bu.sh job-administrator-<slot> <<'PY'
import sys
sys.path.insert(0, "scripts")
import tab_utils
print(tab_utils.finish(globals()))
PY
```

`apply_flow` already closes own tabs automatically for
`job_unavailable`/`already_applied`/`duplicate_found`; run `finish` as the
final safety step for every terminal return path (submitted, skipped, blocked,
error, fallback completed/cancelled). Never close another slot's tabs.
`tab_utils.cleanup_all(globals())` remains available for an explicit cleanup
request and is equivalent.

When `applications.max_concurrent > 1`, the orchestrator assigns each
`job-administrator` a slot (`1..N`); run browser-use with
`scripts/bu.sh job-administrator-<slot>`, so each worker owns only its own tabs
and never cleans up another worker’s tabs. Shared state writes are locked by
`scripts/state_lock.py`; use `scripts/apply_queue.py` to claim/update queue
items. Human handoffs are serialized by the orchestrator.

## Report contract

Keep reports compact; never paste the applicant profile, full page HTML or
answers:

```
status: done | waiting | blocked | skipped
summary: one line (company, role, track, outcome)
cv: <track + CV/PDF path>
tracker: <row id/status or "none yet">
artifacts: <archive_dir>, <screenshot>
reason / step / human_action / steps / done_when / question   (when waiting)
```
