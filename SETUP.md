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
  `cv/` (markdown + PDF), `answers.yml`, `tracker.tsv`, `archive/`.
- `career-ops/` — optional backup checkout for cover letters, CV tailoring and
  difficult applications. Not needed for normal fast apply.

Both `.sift/` and `.apply/` are gitignored.

## Prerequisites

- OpenCode V2 (`opencode --version`), with this repository as the working
  directory (its `opencode.json` selects `job-seeker` by default).
- Python 3.10+ (and PyYAML for editing `.sift/config.yml`/`.apply/*.yml`).
- Node.js 22.13+ and `git` (only needed if installing the optional career-ops
  backup).
- `uv` (to install browser-use) and a Chromium/Chrome/Edge/Brave binary on
  `PATH`, on a real visible desktop session (not Xvfb / headless).

## 1. Persistent browser with browser-use

All subagents share one visible Chromium profile:

- profile directory: `.sift/browser-profile`
- CLI: `browser-use` (pinned `1.0.12`)
- selected/confirmed through `scripts/browser.py`

```bash
uv tool install browser-use==1.0.12
browser-use skill install --target opencode     # or: --path .agents/skills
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
`confirm`/`decline` close the browser-check tab afterwards. To clean up a
legacy browser-check tab at any time, run `python3 scripts/browser.py cleanup`.
Browser-use is driven later through `scripts/bu.sh <owner>` (injects
`BU_NAME=career-ops-inc`, per-agent `BH_OWNER` and the confirmed `BU_CDP_URL`).
All agents close tabs they own when no longer needed; only handoff/resume tabs
stay open while waiting for the human (`scripts/tab_utils.py`, `HUMAN_WAIT.md`).
Stale own tabs are closed *before* opening a new tab (never clean up
immediately after `new_tab()`). Agents only ever adopt/switch to tabs they own
(`owner == "you"`); user tabs and other agents' tabs are never taken or closed.

## 2. URL Sifter extension (`.sift`, human configures the sifter)

There are **no preset files** in this repository. The human configures checks,
expressions, thresholds, targets and run behavior directly in the extension.
The agent only helps locate/build/load the extension and diagnoses readiness.

1. Obtain the URL Sifter checkout (built directory `<URL-sifter>/dist/chrome`).
   Build if needed:

   ```bash
   cd /path/to/URL-sifter && npm install && npm run build && cd -
   ```

2. Record the built directory:

   ```bash
   python3 scripts/readiness.py --set-extension-dir /path/to/URL-sifter/dist/chrome
   ```

3. **Human, in the persistent browser:** open `chrome://extensions`, enable
   **Developer mode**, **Load unpacked**, choose
   `/path/to/URL-sifter/dist/chrome`.

   ```bash
   python3 scripts/readiness.py --use-detected-extension-id
   ```

4. **Human:** URL Sifter → Settings → TypeSafe key → paste your Jev API key
   (create one at <https://console.typesafe.ai>) → **Test connection** until
   connected. Then:

   ```bash
   python3 scripts/readiness.py --ack jev-key
   ```

5. **Human:** configure the screening checks/expressions/targets/run behavior
   in the extension UI. After the human confirms:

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
- `.apply/rules.yml` from `config/rules.example.yml` (optional standing rules)
- `.apply/cv-tracks.yml` from `config/cv-tracks.example.yml` or `.sift`
- `.apply/cv/`, `.apply/archive/`, `.apply/tracker.tsv`

Then with the human:

1. **Applicant profile:** fill `.apply/applicant.yml` with known personal facts
   (first/last name, email, phone, address/city/postcode/country, LinkedIn,
   website), **employment facts** (`currently_employed`, `employment_status`,
   `current_employer`, `current_job_title`, `current_start_date`,
   `employment_type`, `previous_employers`) and work defaults. Never store
   passwords or API keys. For an existing career-ops user the setup agent may
   read their profile/CV with permission to pre-fill and ask them to confirm.
2. **Common answers:** ask the human once for reusable application answers and
   record them with `python3 scripts/apply_store.py record` (right to work,
   sponsorship, driving licence, notice period, salary policy, availability,
   remote/relocation, how did you hear, privacy consent). Stored answers are
   filled automatically on future forms — the admin never asks them again.
3. **CV tracks:** ensure each track in `.apply/cv-tracks.yml` lists both `cv`
   (markdown source) and `pdf` (uploaded by fast apply), with both files under
   `.apply/cv/`, plus a `when:` description of matching role families.
4. **Tracker:** `python3 scripts/apply_tracker.py init` (created by
   `--init-apply` already).
4. Confirm readiness:

   ```bash
   python3 scripts/readiness.py --stage apply
   ```

   Required `ok`: browser/display/browser-use, `cv tracks`, `applicant profile`,
   `answers bank`, `apply tracker`.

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
    "job-administrator": { "model": "<provider>/<model>#low" }
  }
}
```

Variant names (`#low`, `#high`, etc.) depend on the chosen model. Recommended:
low effort for routing/scraping/sifting/fast apply; high for setup diagnosis.
For example, all agents can use `deepseek/deepseek-flash` (`#low` for
seeker/scraper/sifter/administrator, `#high` for setup).

## 5. Final verification

```bash
python3 scripts/readiness.py
```

Expected: `"configured": true` and all three stages (`scrape`, `screen`,
`apply`) ready. If not, the JSON `next` list names the exact command or human
step still missing. Only then start `job-seeker`.
