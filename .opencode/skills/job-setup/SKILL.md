---
name: job-setup
description: Check readiness and guide initial setup of this repository - install missing dependencies (PyYAML, uv, pinned browser-use/browser-harness, browser-use skill, Chrome/Chromium) with consent, confirm the persistent browser, URL Sifter extension handoff, .apply applicant profile/CV tracks/answers/tracker, application mailbox login for on-demand status sync, optional career-ops backup, and per-user model overrides. Uses the shared human-wait protocol so every setup handoff waits for the human to say done.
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
`apply`; optional `status`), `checks`, `missing` and `next`. In check mode:

- change nothing, download nothing, do not start a setup conversation;
- report `configured: true` or `configured: false` plus the missing capability
  names and fixes;
- include the `workflow_preferences` block from the readiness JSON
  (`max_concurrent`, `submission_mode`, `effort_checkin`,
  `leave_opened_read`) so `job-seeker` can honour the user's workflow choices;
- report the optional `status` stage separately: `configured` ignores it so it
  never blocks normal scrape/apply; configure it during full setup or when the
  human asks for status sync.

## Setup mode

Work through `SETUP.md` in full order, one human handoff at a time. Before each
step run `python3 scripts/readiness.py` and skip anything already `ok`.
`readiness.py` only gates the required stages: do not end full setup as soon as
it says `configured: true` — still complete the common reusable answers and
rules (`.apply/answers.yml`, step 4 under `.apply` below), the optional
application-mailbox setup/login step, and the per-user model/thinking-effort
question that writes `.opencode/opencode.json`.

Every human handoff is a **wait**: end the turn with `status: waiting`,
`reason: setup`, `step`, `human_action`, `steps` and `done_when`. When resumed
with `HUMAN_DONE` (or the human's answer), verify the step actually succeeded
(readiness / browser check) before moving on. If not, wait again with updated
instructions. Never assume a handoff was done without confirmation.

### Missing dependencies (setup mode only)

Never assume PyYAML, `uv`, `browser-use`/`browser-harness`, the browser-use
skill or Chrome/Chromium are already installed. `readiness.py` reports them as
missing (`python yaml`, `uv`, `browser-use`, `browser-harness`,
`browser-use skill`, `browser executable`). In setup mode:

1. Tell the human what is missing in plain language and ask permission to
   download/install it (a brand-new user may be unfamiliar with terminals; do
   the work for them rather than handing them commands). Ask once for the group
   if that is simpler, then proceed only on approval.
2. Install missing dependencies in this order, verify each with
   `python3 scripts/readiness.py`:
   - PyYAML: `sudo apt-get update && sudo apt-get install -y python3-yaml`
     (Debian/Ubuntu preferred; on other systems `pip install pyyaml`)
   - uv: `curl -LsSf https://astral.sh/uv/install.sh | sh` then use
     `export PATH="$HOME/.local/bin:$PATH"` for your shell commands
   - browser-use + browser-harness:
     `uv tool install browser-use==1.0.12` then `browser-use --version`
   - browser-use skill: `browser-use skill install --target opencode`
   - browser: detect an existing Chrome/Chromium/Edge/Brave first; if missing
     (after approval) on Debian/Ubuntu install Google Chrome stable:
     `curl -fsSL -o /tmp/google-chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb && sudo apt-get update && sudo apt-get install -y /tmp/google-chrome.deb && rm -f /tmp/google-chrome.deb`
     then verify `google-chrome --version`. (Ubuntu `chromium` is a snap stub;
     avoid it in containers/headless sessions. On other platforms use the
     normal installer or ask the human.)
3. If `sudo` needs a password and cannot run non-interactively, return
   `status: waiting` asking the human to authorize/run that specific install
   command, then verify output. In a test/CI container passwordless sudo may
   already be available — do not mention internal test setup to the user.
4. Do not print secrets or modify unrelated system packages. Only install what
   readiness reports missing. In check mode, change nothing.

Key commands:

```bash
python3 scripts/readiness.py --init-config
python3 scripts/readiness.py --init-apply --migrate-sift-cv
python3 scripts/readiness.py --install-extension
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
python3 scripts/status_sync.py status
python3 scripts/status_sync.py configure
python3 scripts/status_sync.py ack-login
```

## URL Sifter release step

URL Sifter is public at <https://github.com/RobertKHawley/URL-sifter>. In setup
mode, if `readiness.py` reports the extension missing, run
`python3 scripts/readiness.py --install-extension`. It downloads the latest
GitHub Chrome/Edge release, verifies `SHA256SUMS`, installs atomically into
`.sift/URL-sifter`, records `screen.extension_dir`, and is safe to re-run
(idempotent when up to date). A store-installed or already-loaded extension is
detected from the persistent profile without this step; skip it when readiness
is already `ok`. Then wait for the human to load/reload `.sift/URL-sifter`
unpacked in `chrome://extensions` in the persistent browser, record the id with
`--use-detected-extension-id`, and continue the human setup handoffs (API key,
screening configuration). Never run the installer in check mode.

## `.sift` vs `.apply`

- `.sift/` — scrape/sift runtime: `config.yml`, `browser-profile/`, `sites/`,
  sifter acknowledgements.
- `.apply/` — application runtime:
  - `applicant.yml` (stable known facts including structured history/education/
    referees, driving licence, DOB/title; filled with the human/import-profile),
  - `cv-tracks.yml` + `cv/` (markdown + PDF per role track),
  - `answers.yml` (reusable answers learned from forms; starts as an empty list),
  - `preferences.yml` (concurrency, account creation, dead-job/duplicate skipping,
    answer policy),
  - `accounts.json` (employer account credential vault, mode 0600),
  - `apply-queue.json` (persistent accepted-URL queue for concurrent/resumable runs),
  - `tracker.tsv` (lightweight tracker: prepared → applied → acknowledged /
    assessment / interview / offer, plus rejected/withdrawn/discarded),
  - `email.yml` (application mailbox URL inferred from `personal.email` plus
    login acknowledgement; no credentials),
  - `email-state.json` + `status-history.tsv` (status sync dedup/audit),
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
3. Run `python3 scripts/apply_store.py import-profile` (or `--dry-run` first) to
   import referee pool, education, employment history and application details
   from career-ops `config/profile.yml` when available, then review proposals
   with the human. Fill `.apply/applicant.yml` with the human: personal contact
   fields (including title, date_of_birth, gender_assigned_at_birth,
   driving_licence, owns_car, languages, voluntary_experience, over_18),
   employment facts (`currently_employed`, `employment_status`,
   `current_employer`, `current_job_title`, `current_start_date`,
   `employment_type`, structured `employment_history`, `education`,
   `referees`) and work preferences/defaults. Never store passwords/secrets
   directly in applicant.yml. Reuse facts already in the human's profile/CV
   with their confirmation; collect these once so applications do not ask
   again.
4. Seed `.apply/answers.yml` with common reusable application answers the human
   confirms once (right to work, sponsorship, driving licence, notice period,
   salary policy, availability, remote/relocation, "how did you hear", privacy
   consent, DBS/update service, employment gaps/dismissal/disciplinary, over 18,
   languages, voluntary work), using `scripts/apply_store.py record`. It also
   grows automatically as future applications ask new questions. Create
   `.apply/rules.yml` (copy `config/rules.example.yml`) if the human has
   standing rules. Also create `.apply/preferences.yml` (copy
   `config/preferences.example.yml`) and ask the human these workflow
   preferences (store only their choices in the gitignored
   `.apply/preferences.yml`; public defaults stay neutral):
   - `applications.max_concurrent` — ask for a free number (any positive
     integer; default 5; do not limit to presets). Only actively working
     workers count; parked/waiting apps don't use capacity.
   - `applications.submission_mode` — multiple choice:
     `human_only` (stop before Submit; human reviews and submits) or
     `confirm_in_chat` (show filled answers in chat, wait for confirmation,
     agent submits for them; CAPTCHA/Cloudflare always handed to the human).
     Default `human_only`.
   - `applications.effort_checkin` — multiple choice `on` / `off` (default on):
     start applying and keep going while effort is unclear, but pause and ask
     for consent when an application clearly turns high-effort/high-information
     (long multi-step form, long/multiple statements, many sensitive/personal
     fields, account+long form, offline form, tests).
   - `status.leave_opened_read` — multiple choice: after an unread-mail status
     scan, ask the human to mark irrelevant opened mail unread again (`false`,
     default) or leave all opened mail read and skip that handoff (`true`).
   Also confirm `auto_create_accounts`, `verify_email_from_mailbox`,
   `auto_skip_dead_jobs`, `dedupe_by_company_role`, and `essay_source`. For
   account creation/email verification the application mailbox login from step
   6 must be completed; credentials created by agents live only in
   `.apply/accounts.json` (0600).
5. Initialise the tracker: `python3 scripts/apply_tracker.py init`.
6. **Application mailbox (optional status stage):** with the human's applicant
   email filled in, run `python3 scripts/status_sync.py status`. It infers the
   webmail URL from the email domain. If `status` reports `needs_setup`, run
   `python3 scripts/status_sync.py configure` to save it. If it reports
   `needs_url` (unknown/custom domain), ask the human for the webmail URL once
   and run `status_sync.py configure --webmail-url <URL>`.
   Open that URL in the shared browser:

   ```bash
   scripts/bu.sh job-setup <<'PY'
   import json, sys
   sys.path.insert(0, "scripts")
   import tab_utils, status_sync
   info = status_sync.mailbox_status()
   print(json.dumps(tab_utils.cleanup_before_new_tab(globals())))
   tab = new_tab(info["webmail_url"])
   wait_for_load()
   print(page_info())
   PY
   ```

   If signed out, leave the tab marked `handoff` and return `status: waiting`
   (`reason: setup`, `step: mailbox-login`) asking the human to sign in to the
   application mailbox. After `HUMAN_DONE`, verify the inbox is visible in the
   browser (AX tree / `page_info()`), run `python3 scripts/status_sync.py
   ack-login`, and check `python3 scripts/readiness.py --stage status`. Never
   ask for or store passwords, cookies or tokens. Leave the webmail tab open.
7. When the human asks specifically to enable status sync later, run
   `python3 scripts/readiness.py --stage status`; if missing, do only step 6.
8. Verify `python3 scripts/readiness.py --stage apply` → all checks `ok`. For
   full setup also verify `--stage status` when the human wants email status
   sync.

## Tabs

Follow `HUMAN_WAIT.md` → Tab hygiene. Before opening a new browser-use tab,
run `tab_utils.cleanup_before_new_tab(globals())` and wait until `remaining ==
0`; `browser.py open` does the same for browser-check tabs. Never close the
active/new tab during setup or after opening it. `python3 scripts/browser.py
cleanup` is available for explicit cleanup.

## Non-negotiables

- **Dependency setup belongs to you in setup mode.** Detect missing PyYAML,
  uv, browser-use (pinned `1.0.12`, includes browser-harness), browser-use
  skill and browser/Chrome; ask permission for downloads/system installs, then
  install and verify them yourself. Never claim a dependency is present without
  checking `readiness.py`. Never install anything in check mode.
- **Human configuration of URL Sifter.** There are no preset files in this
  repository. The human sets up checks, expressions, thresholds, targets and
  run behavior directly in the extension UI. Do not create, import or apply
  presets/configuration JSON, including from the extension's “Configure with
  an AI assistant” prompt. Record completion only after the human confirms:
  `readiness.py --ack sifter-configured`.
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
workflow_preferences: {max_concurrent, submission_mode, effort_checkin, leave_opened_read}
reason / step / human_action / steps / done_when / question   (when waiting)
```
