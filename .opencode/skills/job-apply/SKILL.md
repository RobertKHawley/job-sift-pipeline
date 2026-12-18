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

- `.apply/applicant.yml` — stable facts (name, contact, address, work fields).
- `.apply/answers.yml` — reusable answers learned from humans.
- `.apply/cv-tracks.yml` — role track → CV markdown + PDF paths.
- `.apply/cv/` — CV files (PDF is uploaded).
- `.apply/tracker.tsv` — lightweight tracker (`prepared` → `applied`/`discarded`).
- `.apply/archive/<id>/` — per-application record (`answers.md`, `result.json`,
  `state.json`, screenshots).

Helpers (run from repository root):

```bash
python3 scripts/readiness.py --stage apply
python3 scripts/apply_store.py export-context      # writes .apply/context.json
python3 scripts/apply_store.py record --question "..." --answer "..." \
    --field-type yesno [--alias "..."] [--option "..."] \
    [--no-reuse] [--confirm-each-time] [--sensitive]
python3 scripts/apply_tracker.py upsert --url "<url>" --company "..." --role "..." \
    --cv-track "<track>" --status prepared --answers-path "<archive>/answers.md"
python3 scripts/apply_tracker.py set-status --url "<url>" --status applied|discarded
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

The JSON result has a `status`:

- `needs_track` — show `page_title`, `page_text` and `tracks`; choose the
  matching track (or ask the human via `waiting`), then re-run the same call
  with `track="<name>"` (the tab/state is resumed).
- `waiting_login` — challenge/login/account wall. Leave the tab in front and
  return `status: waiting` with `human_action` and `done_when`. After
  `HUMAN_DONE`, re-run the same call.
- `needs_answers` — unknown/confirmation fields are listed compactly (`label`,
  `type`, `options`, `required`, `step`, maybe `stored_answer`). Relay them to
  the orchestrator as `status: waiting` (one grouped question) with the field
  labels/options. When the human answers:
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
  `screenshot`, and return `status: waiting` with the final-review prompt:
  `human_action`: review in the visible browser and submit yourself (or tell
  me to stop/skip), `done_when`: you have submitted the application or decided
  not to. **Stay alive until the human confirms** (see section 4).
- `fallback_needed` — the fast flow cannot handle this page (iframes, unusual
  widgets, multi-step/account complexity, one-click-only board such as
  TotalJobs Apply, missing PDF, no apply control, upload failure). Use the
  career-ops fallback (section 3).

The helper already fills applicant facts (name, email, phone, address,
postcode, links, employment facts, work fields), **all** stored answers from
`.apply/answers.yml` (including entries flagged sensitive/`confirm_each_time`,
which are metadata only), checks radio/select/checkbox options, uploads the
track PDF via `upload_file`, advances simple Continue/Next pages, and stops at
the final review/Submit control. It never clicks Submit/Send/Apply in the final
review step.

**Fill everything known before asking.** Never ask the human to re-enter a fact
already in `.apply/applicant.yml` or `.apply/answers.yml`; only return
`needs_answers` for genuinely missing, ambiguous or option-incompatible fields.
`.apply/rules.yml` user rules are read automatically (auto-accept privacy
consents; do-not-state salary rules leave that field as a rule exception).
New non-company-specific answers you obtain from the human are auto-recorded
in `.apply/answers.yml` for future applications.

## 3. Career-ops fallback (only when needed)

Load the `career-ops` skill from `./career-ops/.agents/skills/career-ops/SKILL.md`
only for:

- writing a cover letter (career-ops `cover` mode),
- tailoring a CV / generating a tailored PDF (`pdf`/`text`/`latex` modes),
- a `fallback_needed` application that cannot be handled by the fast flow.

Career-ops can use its own native setup (including Playwright MCP if configured
by the human); do not modify its files or force browser-use on it. Use the
selected track's CV from `.apply/cv/` as input (copy/reference it for that run
only if needed). For fallback application work still:
- never click Submit/Send/Apply; wait for the human;
- record any new human answers back into `.apply/answers.yml` when reusable;
- use `.apply/tracker.tsv` (never career-ops tracker evaluation rows).

## 4. Final review, submission and tracker

After `ready_for_review`:

1. Ensure the tracker has the row with `--status prepared` (company/role from
   the result or page; URL; cv track; answers path).
2. Return `status: waiting` (`step: final-review`, `human_action`: review and
   submit yourself; `done_when`: submitted or decided not to).
3. Do not terminate while waiting. If the human says "not yet"/asks a question,
   stay `waiting`. Only after explicit confirmation they submitted:
   `python3 scripts/apply_tracker.py set-status --url "<url>" --status applied`
   and return `status: done` with the tracker row. If they cancelled/skipped:
   set `--status discarded` and return `status: skipped`.

## 5. Tab cleanup

Follow `HUMAN_WAIT.md` → Tab hygiene. `apply_flow` closes stale own tabs
**before** opening a new tab, waits briefly for page-opened own tabs before
adopting them, and keeps only the needed handoff/resume tab open for waiting
states (`waiting_login`, `needs_answers`, `needs_track`, `ready_for_review`),
and closes all own tabs on `fallback_needed`/`error`. Never run tab cleanup
immediately after `new_tab()`.

After the human confirms submission or cancels/skips, close the remaining tab:

```bash
scripts/bu.sh job-administrator <<'PY'
import sys
sys.path.insert(0, "scripts")
import tab_utils
print(tab_utils.cleanup_all(globals()))
PY
```

Only close tabs owned by `job-administrator` (`owner == "you"`); never close
user tabs, other agents' tabs, or the final-review tab while waiting for the
human. The helper only adopts/switches to newly opened own tabs (`owner ==
"you"`) — it never takes over a user's or another agent's tab.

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
