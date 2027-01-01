# Setup guide

This repository is a multi-agent job-search pipeline for OpenCode. The
`job-setup` agent follows this guide one step at a time and asks you at every
human handoff. You can run it directly (select `job-setup`) or let `job-seeker`
invoke it automatically when the repository is not configured.

All commands are run from the repository root unless stated otherwise.

```bash
python3 scripts/readiness.py        # JSON status: configured, stages, missing
```

Every manual step uses the shared wait protocol in `HUMAN_WAIT.md`:
`job-setup` pauses with `status: waiting`, explains what only you can do, and
continues only after you say **done** and it verifies the step.

## Directory split

- `.sift/` — scrape/sift runtime state: `config.yml`, persistent Chromium
  profile, URL Sifter extension/settings acknowledgements, site configs.
- `.apply/` — application runtime state: `applicant.yml`, `cv-tracks.yml`,
  `cv/` (markdown + PDF), `answers.yml`, `tracker.tsv`, `email.yml`,
  `email-state.json`, `status-history.tsv`, `archive/`.
- `career-ops/` — optional backup checkout for cover letters, CV tailoring and
  difficult applications. Not needed for normal fast apply.

Both `.sift/` and `.apply/` are gitignored.

## Prerequisites and dependency setup

`job-setup` owns both the repository configuration and the missing tool
dependencies it needs. Start from a machine that can run OpenCode on a real
visible desktop; in setup mode the agent checks `python3 scripts/readiness.py`,
asks for approval before downloading/installing software, then installs missing
dependencies itself (a brand-new user should not have to know terminal
commands). In a test environment with passwordless `sudo`, the agent can run
the system installs directly; on a normal machine, ask the human to authorize
`sudo` or provide the password when required.

Platform requirements (needed to run the agent itself before setup can start):

- OpenCode V2 (`opencode --version`), with this repository as the working
  directory (its `opencode.json` selects `job-seeker` by default).
- Python 3.10+.
- A real visible desktop session (not Xvfb / headless), e.g. local X11/Wayland,
  VM console/VNC/RDP, or a noVNC desktop in a container.
- `git` and `curl`; Node.js 22.13+ is only needed for the optional career-ops
  backup or building URL Sifter from source.

Dependencies `job-setup` installs and verifies (in order, only when missing):

1. **PyYAML** (read by Python scripts for `.sift`/`.apply` YAML files):
   - Debian/Ubuntu (preferred): `sudo apt-get update && sudo apt-get install -y python3-yaml`
   - other systems: `pip install pyyaml` (or your package manager's PyYAML package)
2. **`uv`** (used to install browser-use):
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   export PATH="$HOME/.local/bin:$PATH"
   ```
3. **`browser-use`** pinned to `1.0.12` (this installs `browser-harness` inside
   the tool environment and provides the `browser-use` CLI):
   ```bash
   uv tool install browser-use==1.0.12
   browser-use --version          # should report browser-use 1.0.12 (browser-harness ...)
   ```
4. **browser-use skill** for OpenCode:
   ```bash
   browser-use skill install --target opencode     # or: --path .agents/skills
   ```
5. **A visible browser binary** (Chrome/Chromium/Edge/Brave on `PATH`, or set
   `browser.executable` in `.sift/config.yml`). If none is installed, ask the
   human for approval and install Google Chrome stable. On Debian/Ubuntu:
   ```bash
   curl -fsSL -o /tmp/google-chrome.deb \
     https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
   sudo apt-get update
   sudo apt-get install -y /tmp/google-chrome.deb
   rm -f /tmp/google-chrome.deb
   google-chrome --version
   ```
   (Ubuntu's `chromium` package is a snap transition and is usually unavailable
   in headless/container sessions; prefer the Google Chrome `.deb` there. On
   other platforms use the normal browser installer or ask the human.)
6. **Display**: `python3 scripts/readiness.py` must report `display` ok. If not,
   fix the desktop/VNC session before starting the browser.

After installs, re-run `python3 scripts/readiness.py` and continue only when the
dependency checks (`python yaml`, `uv`, `browser-use`, `browser-harness`,
`browser-use skill`, `browser executable`, `display`) are `ok`.

## 1. Persistent browser with browser-use

All subagents share one visible Chromium profile:

- profile directory: `.sift/browser-profile`
- CLI: `browser-use` (pinned `1.0.12`)
- selected/confirmed through `scripts/browser.py`

```bash
python3 scripts/readiness.py --init-config
```

Start the persistent browser and prove it is the one the human can see:

```bash
python3 scripts/browser.py start
python3 scripts/browser.py open
```

Ask the human: **"Can you see a tab titled 'job pipeline browser check'?"**

- Yes → `python3 scripts/browser.py confirm`
- No → `python3 scripts/browser.py decline`, then fix display or
  `scripts/browser.py scan` / `use <port>` and open again.

Never run `confirm` without the human's yes, and never on Xvfb/headless.
Before opening a new tab, agents automatically close old own tabs and wait for
the browser to confirm cleanup finished; only then is the new tab opened. The
active/new tab stays open while processing, waiting, or after opening/fallback.
Run `python3 scripts/browser.py cleanup` if you want explicit check-tab cleanup.
Browser-use is driven through `scripts/bu.sh <owner>` (injects
`BU_NAME=job-sift-pipeline`, per-agent `BH_OWNER` and the confirmed `BU_CDP_URL`).
Agents only adopt/switch to tabs they own (`owner == "you"`); user tabs and
other agents' tabs are never taken or closed (`scripts/tab_utils.py`,
`HUMAN_WAIT.md`).

## 2. URL Sifter extension (`.sift`, human configures the sifter)

URL Sifter is open source under the MIT License at
<https://github.com/RobertKHawley/URL-sifter>; releases are published at
<https://github.com/RobertKHawley/URL-sifter/releases>. It is not yet in an
extension store, so the pipeline downloads the latest Chrome/Edge release zip,
verifies it against the release `SHA256SUMS`, and installs it unpacked into
`.sift/URL-sifter`. If URL Sifter is later installed from a browser store (or
already loaded in the persistent profile), readiness detects the loaded
extension without requiring the unpacked directory.

There are **no preset files** in this repository. The human configures checks,
expressions, thresholds, targets and run behavior directly in the extension.
The agent only helps download/verify/load the extension and diagnoses readiness.

1. Download, verify and install the latest public release:

   ```bash
   python3 scripts/readiness.py --install-extension
   ```

   This queries GitHub `releases/latest`, verifies the Chrome/Edge asset
   checksum, rejects unsafe archives, validates `manifest.json`, extracts to the
   stable `.sift/URL-sifter` path (preserving the extension id/config on
   updates), and records `screen.extension_dir`. It is idempotent when the
   latest version is already installed. If GitHub rate-limits the request, set
   `GITHUB_TOKEN`. For an offline install, download the zip and `SHA256SUMS`
   (put them beside each other) and run:

   ```bash
   python3 scripts/readiness.py --install-extension \
     --extension-archive /path/to/url-sifter-<version>-chrome.zip
   ```

   Skip this step if `python3 scripts/readiness.py` already reports the
   extension as `ok` (for example a store install or an existing local build).
   Developers can still build from source and record it with
   `--set-extension-dir <URL-sifter>/dist/chrome`.

2. **Human, in the persistent browser:** open `chrome://extensions`, enable
   **Developer mode**, **Load unpacked**, choose `.sift/URL-sifter` (the
   absolute path printed by the installer). When updating an existing
   `.sift/URL-sifter` install, click **Reload** instead.

   ```bash
   python3 scripts/readiness.py --use-detected-extension-id
   ```

3. **Human:** open URL Sifter → Settings → TypeSafe / Jev → **API key** → paste
   your TypeSafe API key (create one at <https://console.typesafe.ai>) →
   **Test connection** until connected. Then:

   ```bash
   python3 scripts/readiness.py --ack jev-key
   ```

4. **Human:** configure the screening checks/expressions/targets/run behavior
   in the extension UI. The extension's Presets → **Configure with an AI
   assistant** prompt export is available if the human wants help drafting a
   configuration, but the agent must not create, import or apply presets
   itself. After the human confirms:

   ```bash
   python3 scripts/readiness.py --ack sifter-configured
   ```

## 3. Application setup (`.apply`)

The fast apply flow uses only `.apply/` and the shared browser — no career-ops
dependency. Initialise the layout (this also migrates CV files/tracks from
`.sift/cv-tracks.yml` + `.sift/cv/` if present):

```bash
python3 scripts/readiness.py --init-apply --migrate-sift-cv
```

This creates:

- `.apply/applicant.yml` from `config/applicant.example.yml`
- `.apply/answers.yml` from `config/answers.example.yml` (grows as new
  application questions are answered)
- `.apply/preferences.yml` from `config/preferences.example.yml` (concurrency,
  account creation, dead/duplicate skipping, answer policy)
- `.apply/rules.yml` from `config/rules.example.yml` (optional standing rules)
- `.apply/cv-tracks.yml` from `config/cv-tracks.example.yml` or `.sift`
- `.apply/cv/`, `.apply/archive/`, `.apply/tracker.tsv`

Then with the human:

1. **Applicant profile:** run
   `python3 scripts/apply_store.py import-profile` to propose facts from an
   existing career-ops `config/profile.yml` (referee pool, education,
   employment history, application details), then confirm with the human and
   fill the remaining gaps in `.apply/applicant.yml`: known personal facts
   (first/last name, title, email, phone, address/city/postcode/country,
   LinkedIn, website, date of birth, gender assigned at birth, driving licence,
   car ownership/endorsements, languages, voluntary work, over-18),
   **employment facts** (`currently_employed`, `employment_status`,
   `current_employer`, `current_job_title`, `current_start_date`,
   `employment_type`, structured `employment_history` with addresses/phones/
   hours/salary/duties/leaving reason/notice, `education` with subjects and
   grades, `referees`) and work defaults. Never store passwords or API keys in
   applicant.yml. Collect these once so applications do not ask routine
   questions repeatedly.
2. **Common answers:** ask the human once for reusable application answers and
   record them with `python3 scripts/apply_store.py record` (right to work,
   sponsorship, driving licence, notice period, salary policy, availability,
   remote/relocation, how did you hear, privacy consent, DBS/update service,
   employment gaps/dismissal/disciplinary, over 18, languages, voluntary work).
   Stored answers are filled automatically on future forms — the admin never
   asks them again. Also review `.apply/preferences.yml` with the human (store
   only their chosen values there; the public defaults stay neutral):
   - `applications.max_concurrent` — ask for a free number, any positive
     integer (default 5); only actively working workers count, parked/waiting
     apps don't use capacity;
   - `applications.submission_mode` — multiple choice: `human_only` (human
     reviews and submits; default) or `confirm_in_chat` (show filled answers in
     chat, wait for confirmation, then the agent submits; CAPTCHA/Cloudflare
     always handed to the human);
   - `applications.effort_checkin` — multiple choice `on`/`off` (default on):
     start applying and keep going while effort is unclear, but pause and ask
     for consent when the application clearly becomes high-effort or
     high-information (long multi-step form, long/multiple statements, many
     sensitive/personal-history fields, account plus long form, offline form,
     tests/assessments);
   - `status.leave_opened_read` — multiple choice after unread-mail status
     scans: `false` (default) ask the human to mark irrelevant opened mail
     unread again, or `true` leave all opened mail read and skip the handoff.
   Also set `auto_create_accounts`, `verify_email_from_mailbox`,
   `auto_skip_dead_jobs`, `dedupe_by_company_role` and `essay_source`. If
   `auto_create_accounts` is enabled, agents create employer accounts with the
   profile email and a generated password stored only in `.apply/accounts.json`
   (mode 0600, never in context/answers/reports); email verification uses the
   application mailbox login from step 5.
3. **CV tracks:** ensure each track in `.apply/cv-tracks.yml` lists both `cv`
   (markdown source) and `pdf` (uploaded by fast apply), with both files under
   `.apply/cv/`, plus a `when:` description of matching role families.
4. **Tracker:** `python3 scripts/apply_tracker.py init` (created by
   `--init-apply` already).
5. **Application mailbox for status sync (optional, on demand):** the webmail
   URL is inferred from `personal.email` in `.apply/applicant.yml` (Gmail,
   Outlook/Hotmail/Live, Yahoo, iCloud, Proton, Fastmail, GMX, AOL, Zoho).
   Check the resolution first; if it reports `needs_setup` (known provider),
   save it:

   ```bash
   python3 scripts/status_sync.py status
   python3 scripts/status_sync.py configure
   ```

   For a custom/unknown domain, `status` reports `needs_url`; ask the human for
   the webmail URL once and run
   `python3 scripts/status_sync.py configure --webmail-url <URL>`.
   Then open that URL in the shared persistent browser (via `scripts/bu.sh
   job-setup`; clean up old own tabs first) and ask the human to sign in. This
   is a human wait (`step: mailbox-login`). After they confirm and the inbox is
   visible, verify it in the browser and run:

   ```bash
   python3 scripts/status_sync.py ack-login
   python3 scripts/readiness.py --stage status
   ```

   `.apply/email.yml` stores only the email, inferred/confirmed URL, provider
   and timestamps — never passwords, cookies or tokens. The mailbox login
   lives in the shared persistent browser profile. This stage is optional for
   `configured` (it never blocks scrape/screen/apply) and is used only when the
   human asks `job-seeker` to check application emails. Status sync sweeps all
   unread inbox emails from the last 30 days by default — regardless of
   relevance, without typing into the search/filter bar; the human can specify
   a timeframe, or ask for an initial/full scan to include read messages. It
   stays read-only (no explicit mark-read/unread actions; provider auto-marking
   on opened messages is allowed). With `status.leave_opened_read: false`
   (default) it asks the human at the end to mark irrelevant opened messages
   unread again; with `true` all opened messages stay read and that handoff is
   skipped.

6. Confirm readiness:

   ```bash
   python3 scripts/readiness.py --stage apply
   ```

   Required `ok`: python yaml, uv, browser-use, browser-harness,
   browser-use skill, browser executable, display/browser, `cv tracks`,
   `applicant profile`, `answers bank`, `apply tracker`.

   Full setup is not finished just because readiness reports `configured: true`:
   you must also have completed the common reusable answers (and rules if the
   human wants them) above, the optional application mailbox setup/login step,
   and section 4 (per-user model overrides).

### Optional career-ops backup

Only needed for cover letters, CV tailoring, or applications the fast flow
cannot handle. If the human wants it:

```bash
npx @santifer/career-ops init          # ask first: downloads software
cd career-ops && npm install && npx playwright install chromium
node doctor.mjs --json --cli opencode
cd -
```

Leave career-ops untouched otherwise: do not edit its files, do not force
browser-use on it, and let it use its native browser/Playwright MCP setup when
invoked as fallback. It does not hold your CV store or tracker.

## 4. Per-user model and thinking effort (optional but recommended)

Tracked agent files pin no model so anyone can use any provider. The
`job-setup` agent should ask which model/thinking effort you want and write the
local, gitignored `.opencode/opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "agents": {
    "job-seeker": { "model": "<provider>/<model>#low" },
    "job-setup": { "model": "<provider>/<model>#high" },
    "job-scraper": { "model": "<provider>/<model>#low" },
    "job-sifter": { "model": "<provider>/<model>#low" },
    "job-administrator": { "model": "<provider>/<model>#low" },
    "job-status": { "model": "<provider>/<model>#low" }
  }
}
```

Variant names (`#low`, `#high`, etc.) depend on the chosen model. Recommended:
low effort for routing/scraping/sifting/fast apply; high for setup diagnosis.
For example, all agents can use `deepseek/deepseek-flash` (`#low` for
seeker/scraper/sifter/administrator/status, `#high` for setup).

## 5. Final verification

```bash
python3 scripts/readiness.py
python3 scripts/readiness.py --stage status   # optional mailbox setup if desired
```

Expected: `"configured": true` and all three stages (`scrape`, `screen`,
`apply`) ready. If not, the JSON `next` list names the exact command or human
step still missing. Only then start `job-seeker`.
