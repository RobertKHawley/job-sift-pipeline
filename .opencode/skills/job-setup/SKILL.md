---
name: job-setup
description: Check readiness and guide initial setup of this repository - browser-use persistent browser, URL Sifter extension handoff, .apply applicant profile/CV tracks/answers/tracker, optional career-ops backup, and per-user model overrides. Uses the shared human-wait protocol so every setup handoff waits for the human to say done.
---

# Job Setup

The canonical guide is **`SETUP.md`** at the repository root. Read it and
`HUMAN_WAIT.md` before acting. This file maps the tasks to commands and keeps
the non-negotiables close at hand.

## Check mode (default when invoked by job-seeker)

```bash
python3 scripts/readiness.py
```

It returns JSON with `configured`, per-stage readiness (`scrape`, `screen`,
`apply`), `checks`, `missing` and `next`. In check mode:

- change nothing, download nothing, do not start a setup conversation;
- report `configured: true` or `configured: false` plus the missing capability
  names and fixes.

## Setup mode

Work through `SETUP.md` in order, one human handoff at a time. Before each step
run `python3 scripts/readiness.py` and skip anything already `ok`.

Every human handoff is a **wait**: end the turn with `status: waiting`,
`reason: setup`, `step`, `human_action`, `steps` and `done_when`. When resumed
with `HUMAN_DONE` (or the human's answer), verify the step actually succeeded
(readiness / browser check) before moving on. If not, wait again with updated
instructions. Never assume a handoff was done without confirmation.

Key commands:

```bash
python3 scripts/readiness.py --init-config
python3 scripts/readiness.py --init-apply --migrate-sift-cv
python3 scripts/readiness.py --set-extension-dir /path/to/URL-sifter/dist/chrome
python3 scripts/readiness.py --ack jev-key
python3 scripts/readiness.py --ack sifter-configured
python3 scripts/readiness.py --use-detected-extension-id
python3 scripts/browser.py start
python3 scripts/browser.py open
python3 scripts/browser.py confirm      # only after the human says they see the tab
python3 scripts/browser.py decline      # if they cannot see it
python3 scripts/browser.py scan
python3 scripts/browser.py use <port>
```

## `.sift` vs `.apply`

- `.sift/` — scrape/sift runtime: `config.yml`, `browser-profile/`, `sites/`,
  sifter acknowledgements.
- `.apply/` — application runtime:
  - `applicant.yml` (stable known facts; filled with the human),
  - `cv-tracks.yml` + `cv/` (markdown + PDF per role track),
  - `answers.yml` (reusable answers learned from forms; starts as an empty list),
  - `tracker.tsv` (lightweight tracker: prepared/applied/discarded),
  - `archive/` (per-application records).

The apply stage is ready when browser-use/browser, CV tracks (markdown + PDF),
applicant profile (at least first/last name + email) and the answers/tracker
files are present. Career-ops is **not** required for the fast apply path; it is
an optional backup for cover letters, CV tailoring and hard applications.

## `.apply` handoff steps

1. Run `python3 scripts/readiness.py --init-apply --migrate-sift-cv` (copies
   `.sift/cv/` + `.sift/cv-tracks.yml` into `.apply/` when present).
2. Ask the human which CV tracks they use; ensure each track has both a
   markdown and PDF file under `.apply/cv/` and that `.apply/cv-tracks.yml`
   lists `cv`, `pdf` and `when`.
3. Fill `.apply/applicant.yml` with the human: personal contact fields,
   employment facts (`currently_employed`, `employment_status`,
   `current_employer`, `current_job_title`, `current_start_date`,
   `employment_type`, `previous_employers`) and work preferences/defaults. Never
   store passwords/secrets. Reuse facts already in the human's profile/CV with
   their confirmation.
4. Seed `.apply/answers.yml` with common reusable application answers the human
   confirms once (right to work, sponsorship, driving licence, notice period,
   salary policy, availability, remote/relocation, "how did you hear", privacy
   consent), using `scripts/apply_store.py record`. It also grows automatically
   as future applications ask new questions. Create `.apply/rules.yml` (copy
   `config/rules.example.yml`) if the human has standing rules.
5. Initialise the tracker: `python3 scripts/apply_tracker.py init`.
6. Verify `python3 scripts/readiness.py --stage apply` → all checks `ok`.

## Tab cleanup

Follow `HUMAN_WAIT.md` → Tab hygiene. `scripts/browser.py confirm`/`decline`
close the browser-check tab automatically. After any browser-use work you run
during setup, close own tabs you no longer need; while waiting for the human
keep only the handoff tab open. Use `scripts/tab_utils.py` inside browser-use
(`cleanup_all(globals())`) or the cleanup snippet in `HUMAN_WAIT.md`.

## Non-negotiables

- **Human configuration of URL Sifter.** There are no preset files in this
  repository. The human sets up checks, expressions, thresholds, targets and
  run behavior directly in the extension UI. Record completion only after the
  human confirms: `readiness.py --ack sifter-configured`.
- **Human browser confirmations.** Never run `browser.py confirm` unless the
  human says they can see the check tab. Never confirm on Xvfb/headless.
- **Do not modify career-ops.** Career-ops is optional fallback only. If the
  human wants it installed, ask before `npx @santifer/career-ops init`, install
  fresh under `./career-ops/`, and leave its native setup untouched (it may use
  its own Playwright MCP/browser). Do not hand-edit its modes/files.
- **Secrets stay out of output and `.apply`.** Never print API keys,
  passwords or copy account credentials into applicant.yml.
- **Per-user models.** Tracked agent files pin no model. Ask the user which
  model/thinking effort they want and write `.opencode/opencode.json`
  (gitignored) as shown in SETUP.md.

## Report contract

```
status: done | waiting | blocked
summary: one or two lines
configured: true | false
missing: [capability names]
reason / step / human_action / steps / done_when / question   (when waiting)
```
