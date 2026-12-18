# Setup guide

This repository is a multi-agent job-search pipeline for OpenCode. The
`job-setup` agent follows this guide one step at a time and asks you at every
human handoff. You can run it directly (select `job-setup`) or let `job-seeker`
invoke it automatically when the repository is not configured.

All commands are run from the repository root unless stated otherwise.

```bash
python3 scripts/readiness.py        # JSON status: configured, stages, missing
```

The readiness script is the source of truth. Skip any step whose capability is
already `ok`. It must report `"configured": true` before the pipeline runs.

Every manual step below uses the shared wait protocol in `HUMAN_WAIT.md`:
`job-setup` pauses with `status: waiting`, explains what only you can do, and
continues only after you say **done** and it verifies the step.

## Prerequisites

- OpenCode V2 (`opencode --version`), with this repository as the working
  directory (its `opencode.json` selects `job-seeker` by default).
- Python 3.10+ (and PyYAML if you want to edit `.sift/config.yml` as YAML;
  otherwise keep it JSON).
- Node.js 22.13+ and `git` (needed by career-ops).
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
python3 scripts/browser.py start        # launches visible Chromium with .sift/browser-profile
python3 scripts/browser.py open         # opens a check tab through browser-use
```

Ask the human: **"Can you see a tab titled 'job pipeline browser check'?"**

- Yes → `python3 scripts/browser.py confirm`
- No → `python3 scripts/browser.py decline`, then fix display or
  `scripts/browser.py scan` / `use <port>` and open again.

Never run `confirm` without the human's yes, and never on Xvfb/headless.
Browser-use is driven later through `scripts/bu.sh <owner>` (it injects
`BU_NAME=career-ops-inc`, the per-agent `BH_OWNER` and the confirmed
`BU_CDP_URL`).

## 2. URL Sifter extension (human configures the sifter)

There are **no preset files** in this repository. The human configures checks,
expressions, thresholds, targets and run behavior directly in the extension.
The agent only helps locate/build/load the extension and diagnoses readiness.

1. Obtain the URL Sifter checkout (only the built directory is needed by
   OpenCode: normally `<URL-sifter>/dist/chrome` containing `manifest.json`).
   Build it if needed:

   ```bash
   cd /path/to/URL-sifter && npm install && npm run build && cd -
   ```

2. Record the built directory in `.sift/config.yml`:

   ```bash
   python3 scripts/readiness.py --set-extension-dir /path/to/URL-sifter/dist/chrome
   ```

3. **Human, in the persistent browser** (the Chromium window started above):
   open `chrome://extensions`, enable **Developer mode**, click
   **Load unpacked**, choose `/path/to/URL-sifter/dist/chrome`.

   Record the detected extension id:

   ```bash
   python3 scripts/readiness.py --use-detected-extension-id
   ```

4. **Human:** open URL Sifter → Settings → TypeSafe key → paste your Jev API key
   (create one at <https://console.typesafe.ai> if needed) → **Test connection**
   until it reports connected. Only after the human confirms it passed:

   ```bash
   python3 scripts/readiness.py --ack jev-key
   ```

5. **Human:** configure the screening itself in the URL Sifter UI: page checks
   and/or pre-screen filters, expressions, thresholds, targets, context and run
   behavior. Keep checks atomic and few; anything that gates a row must expect
   "Yes" on good rows. This step is intentionally manual and is not stored in
   this repository. After the human confirms the sifter is configured:

   ```bash
   python3 scripts/readiness.py --ack sifter-configured
   ```

The sifter agent is forbidden from changing any of these settings; it only
imports each run's dataset, runs screening and exports results.

## 3. Fresh career-ops install

Ask the human before downloading software. Everything career-ops lives in
`./career-ops/` (gitignored) and must be a fresh install, not a reused checkout.

```bash
npx @santifer/career-ops init
# If init does not install dependencies:
cd career-ops && npm install
npx playwright install chromium     # needed by career-ops PDF/liveness scripts
node doctor.mjs --json --cli opencode
cd -
```

- If `./career-ops/` already exists but is empty, that is fine; if the installer
  refuses an existing directory, ask the human before removing anything.
- **Do not add a Playwright MCP server** to `opencode.json`. The pipeline's
  agents all control the browser through browser-use and the persistent profile.
- The career-ops doctor will warn that Playwright MCP tools were not detected.
  That is expected for this repository. Playwright remains installed only as
  career-ops's internal dependency for PDF rendering and its CLI liveness
  script; it is not the agent browser.
- **Apply the pipeline override through the setup agent.** The setup agent
  copies/appends `templates/career-ops-custom.md` to
  `career-ops/modes/_custom.md` (create the file from
  `modes/_custom.template.md` if absent; never edit `modes/_shared.md`).
  Verify the section "Browser and application rules (career-ops-inc)" appears
  exactly once. Do not patch career-ops checkout files from tracked repo
  changes; only the setup agent writes this user-layer override at setup time.

Then run career-ops's own first-run onboarding with the human: load the
`career-ops` skill from `career-ops/.agents/skills/career-ops/SKILL.md` and
follow `modes/_onboarding.md` (a baseline CV, profile, portals). The skill
becomes available through the `"skills": ["./career-ops/.agents/skills"]` entry
in `opencode.json`; reload OpenCode or `/reload` if it was started before init.

### 3b. CV tracks (apply-only)

The job-administrator is apply-only and picks the appropriate CV per job. Ask
the human which CVs/tracks they want (e.g. data, admin), then store the files
**inside this repository** under `.sift/cv/` (gitignored) — never inside
`career-ops/`:

```bash
mkdir -p .sift/cv
# copy the human's CV markdown files into .sift/cv/ (and PDFs if useful)
cp config/cv-tracks.example.yml .sift/cv-tracks.yml
# edit .sift/cv-tracks.yml with the actual track names, paths and `when` text
```

The job-administrator also records each outcome in the career-ops tracker
(`Applied` after you confirm submission, `Discarded` if you cancel/skip)
through the canonical tracker-addition TSV and `merge-tracker.mjs`, with score
`N/A` and no evaluation report. It waits for your explicit submission
confirmation before writing the tracker row or exiting.

Example `.sift/cv-tracks.yml`:

```yaml
tracks:
  data:
    cv: .sift/cv/data-cv.md
    when: "data, analytics, data science, ML, BI and engineering roles"
  admin:
    cv: .sift/cv/admin-and-office-cv.md
    when: "administrative, office, reception, customer service and sales admin roles"
```

Confirm with:

```bash
python3 scripts/readiness.py --stage apply
```

`career-ops` must be `ok` (onboarding complete, no `onboardingNeeded`) and
`cv tracks` must be `ok` (every listed CV file exists).

## 4. Per-user model and thinking effort (optional but recommended)

Tracked agent files pin no model so anyone can use any provider. The `job-setup`
agent should ask which model/thinking effort you want and write the local,
gitignored `.opencode/opencode.json` (agent-level overrides merge over the
Markdown agent definitions):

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

Variant names (`#low`, `#high`, etc.) depend on the chosen model. Typical
allocation for token efficiency and speed: low effort for routing/scraping/UI
driving and apply-only form filling; high effort for setup diagnosis. For
example, all agents can use `deepseek/deepseek-flash`
(`#low` for seeker/scraper/sifter/administrator, `#high` for setup). This file
is gitignored and must not be committed.

## 5. Final verification

```bash
python3 scripts/readiness.py
```

Expected: `"configured": true` and all three stages (`scrape`, `screen`,
`apply`) ready. If not, the JSON `next` list names the exact command or human
step still missing. Only then start `job-seeker`.
