# Docker end-to-end test

A repeatable, fresh-user end-to-end test of the whole pipeline inside Docker:

- **Real OpenCode `job-seeker` session** (no mocked agents) drives
  `job-setup` → `job-scraper` → `job-sifter` → `job-administrator` →
  `job-status`.
- **Real URL Sifter extension** with the **real TypeSafe Jev API** (no mock
  Jev) running over a deterministic local fixture job board.
- **Fresh user setup from scratch**: the Docker image is only a bare platform
  (base OS, virtual desktop, OpenCode with runtime provider auth and test
  harness tooling). `job-setup` installs everything the repository needs
  itself: PyYAML, `uv`, pinned `browser-use`/browser-harness, the browser-use
  skill, and Google Chrome/Chromium — after asking the human for consent. Then
  persistent browser confirmation, extension install/load, Jev key connection
  test, screening configuration, `.apply` profile/CV/answers, optional mailbox
  setup, model overrides and readiness gates.
- **Visible virtual desktop**: Sway/Wayland + wayvnc + noVNC, so
  `scripts/browser.py`'s visibility checks run for real (it rejects Xvfb).
- **External human bridge + browser proxy**: there is NO AI human inside the
  container/image. On every waiting request the test driver writes a JSON
  request under `.e2e/artifacts/human-bridge/` and waits for an external human
  — the host-side AI/operator or a person — to inspect it and write a
  response with allowed tools / form answers / reply:
  ```bash
  python3 tests/e2e/human_bridge.py wait        # print next pending request
  python3 tests/e2e/human_bridge.py respond req-0001 --json '{"tools":["approve_install"],"form_answers":{"q0":"Done — continue"},"reply":"Approved"}'
  ```
  The request includes the fixture facts, form fields/options, recent human
  actions and whitelisted human tools. The container executes only those
  whitelisted actions through the Playwright/CDP + xdotool proxy (approve
  installs, check browser tab, load extension, enter Jev key, configure URL
  Sifter via Presets UI, provide CV files, approve site config, continue
  paused match, verify mailbox, submit application) and never exposes API keys
  to the external human. `job-setup` installs dependencies itself; the AI
  human never runs terminal commands. The test container gives `tester`
  passwordless sudo as a test-environment simplification so the agent can
  install system packages after consent. `--deterministic-human` restores the
  legacy keyword policy for offline debugging; `--manual-steps` lets an
  operator handle UI steps in noVNC instead.
- **Fixture services**: local job board (2 pages, 4 jobs), application form
  with CV upload, mock inbox for status sync, and request recording.
  No real job boards, accounts or personal data are used.

No host secrets or runtime state are copied into the container: a clean staging
tree is created under `.e2e/workspace`, and credentials are supplied explicitly
at runtime only.

## 1. Install Docker (one-time, needs sudo)

Install Docker Engine and the Compose plugin with your platform's normal
instructions. On WSL2 Ubuntu/Debian, the helper installer can do it (run it
yourself; it needs sudo and does not touch API keys):

```bash
bash tests/e2e/install-docker-wsl.sh
newgrp docker        # or open a new shell
docker run --rm hello-world
docker compose version
```

## 2. Run the test

Required runtime inputs:

| Input | Meaning |
|---|---|
| `TYPESAFE_API_KEY` (or `JEV_API_KEY`) | Real TypeSafe Jev key. Used by URL Sifter and passed to browser-use (`JEV_API_KEY`). |
| `OPENCODE_MODEL` | Any OpenCode provider/model, e.g. `deepseek/deepseek-flash#low` or `openrouter/anthropic/claude-sonnet#medium`. |
| `OPENCODE_SETUP_MODEL` | Optional model/effort for `job-setup` (defaults to `OPENCODE_MODEL`). |
| provider auth | Any OpenCode provider: use `OPENCODE_AUTH_FILE` (JSON from `opencode auth export`) **or** `OPENCODE_ENV_FILE` / `--env-file` with provider env lines (e.g. `DEEPSEEK_API_KEY=...`) **or** run interactively and enter an env var name + hidden key. |

The script prompts for missing values with hidden input. It never reads the
host's `~/.config/opencode` or `~/.local/share/opencode` automatically.

Example with env vars + a provider env file:

```bash
export TYPESAFE_API_KEY='sk-...'
export OPENCODE_MODEL='deepseek/deepseek-flash#low'
export OPENCODE_SETUP_MODEL='deepseek/deepseek-flash#high'
# /tmp/opencode-provider.env contains e.g.: DEEPSEEK_API_KEY=sk-...

tests/e2e/run.sh --env-file /tmp/opencode-provider.env
```

Example with an exported OpenCode auth JSON (works for any provider):

```bash
opencode auth export > /tmp/opencode-auth.json
tests/e2e/run.sh --auth-file /tmp/opencode-auth.json
```

While running, watch (or debug) the visible desktop at:

```text
http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale
```

The port is bound to localhost only.

### Options

```text
--manual-steps       Operator performs manual browser steps via noVNC; the
                     script pauses at each handoff (requires a TTY)
--keep               Leave containers, workspace and secrets for debugging
--skip-unit-tests    Skip the offline unit-test preflight
--env-file PATH      Provider KEY=VALUE env file
--auth-file PATH     `opencode auth export` JSON
--timeout-main N     Main phase timeout seconds (default 2400)
--timeout-status N   Status-sync timeout seconds (default 600)
```

## 3. What is asserted

- Offline unit tests pass inside the container (now also covers harness
  helpers in `tests/test_e2e_harness.py`).
- Workspace starts unconfigured with no `.sift`/`.apply`; readiness starts
  `configured: false`.
- The fresh image has no preinstalled PyYAML, `uv`, `browser-use`,
  browser-harness, browser-use skill or runnable Chrome; readiness reports all
  of those checks `missing`.
- The setup agent requested human approval, then installed and verified all of
  those dependencies itself during the run (pinned `browser-use==1.0.12` with
  browser-harness, skill installed into the fresh home, Chrome/Chromium
  runnable, PyYAML importable by user `python3`).
- Setup human actions all occurred (visible check tab + screenshot, extension
  loaded, Jev connection test passed, screening preset configured, CV files
  provided).
- `.opencode/opencode.json` was written by `job-setup` using the
  runtime-provided provider/model (proves no pinned model in the repo).
- `.sift`: confirmed persistent browser, installed/loaded URL Sifter,
  `jev-key` + `sifter-configured` acks.
- `.apply`: fixture applicant + employment facts, CV track markdown+PDF,
  reusable answers bank, tracker, mailbox config with no credentials.
- Readiness: `configured: true` and stages `scrape`, `screen`, `apply`,
  `status` ready.
- Scrape: new site config authored + approved; the matching fixture admin job
  URL is collected (site configs may filter out the other non-matching fixture
  listings, so either all 4 or a matching subset is accepted).
- Sift: real Jev screening accepts exactly the Administrative Assistant job;
  `dataset.csv`, export results, `accepted-urls.txt` present.
- Apply: `apply_flow` fills known facts, auto-fills stored answers, asks for
  the company-specific motivation answer, uploads the fixture CV PDF and stops
  before Submit. Before the human proxy clicks Submit it asserts the admin
  handoff tab is visibly marked: title marker `🐴…✋`, visible amber
  `REVIEW NEEDED` banner with fixture company/role, `pointer-events:none`
  (doesn't block the click), coloured SVG favicon and page outline. After the
  human submits and the admin worker returns `done`, the review tab is closed
  and unrelated browser tabs remain open. The fixture submission has all
  expected values and the uploaded PDF matches the configured admin CV track
  (fixture bytes or a valid PDF regenerated from the track markdown during
  setup). Tracker row is `applied` with company/role/track and archive
  artifacts exist.
- Status sync: `job-status` reads the fixture unread inbox, advances
  tracker to `acknowledged`, records exactly one history entry; replay adds no
  duplicates; mailbox requests are read-only.

## 4. Artifacts and debugging

Everything is written to `.e2e/artifacts/`:

- `summary.md` / `report.json` — result table, failed checks, human actions,
  events.
- `readiness-01-initial.json`, `readiness-10-final.json`.
- `unit-tests.log`.
- `human-actions.json`, `forms/*.json`.
- `human-bridge/` — pending/handled external human requests and responses
  (use `python3 tests/e2e/human_bridge.py wait` / `respond`).
- `opencode-transcripts.json` — sanitized session transcripts (runtime secrets
  redacted).
- `fixture-state.json`, `tracker.tsv`, `status-history.tsv`.
- PNG screenshots from the visible desktop (check tab, TypeSafe connection,
  preset import, mailbox, application review/submission).
- `docker-logs.txt` (written on cleanup unless `--keep`).

If Chrome's `chrome://extensions` automation fails on a future Chrome build,
a screenshot is saved, the failure is reported clearly, and you can re-run
with `--manual-steps` to load the extension yourself over noVNC. The harness
first tries the CDP `Extensions.loadUnpacked` command (the wrapper enables
`--enable-unsafe-extension-debugging`) and falls back to driving
`chrome://extensions` with Playwright + xdotool.

If URL Sifter changes its UI labels or preset schema in a future release, the
human proxy or `tests/e2e/fixtures/preset.json` may need updating.

## 5. Security / limitations

- Runtime secrets live under `.e2e/secrets` (mode 700, gitignored) only while
  the test runs; they are removed after `docker compose down`. `--keep` leaves
  them on disk for debugging — delete `.e2e/secrets` when finished.
- `.e2e/workspace` is a clean copy of tracked + current untracked non-ignored
  files. Host `.sift/`, `.apply/`, `runs/`, `career-ops/`,
  `.opencode/opencode.json` and `.env*` are never copied or mounted.
- The test makes real paid API calls: Jev for URL Sifter screening,
  OpenCode's configured text model for the agents, and any Jev/browser-use
  calls if the browser-use Jev mode is configured by the runtime key.
- The human role is external to the image via the file bridge (default); no
  human-model call is made by the container. For unattended CI, a host-side AI
  or script can service the bridge files; `--deterministic-human` is available
  only as a legacy debugging aid.
- The image still contains the OpenCode runtime, a virtual desktop, base OS
  utilities and test-harness tooling (isolated under `/opt/e2e`); the setup
  agent owns all repository/tool dependencies (PyYAML, uv, browser-use/
  browser-harness, skill, Chrome). OpenCode itself must exist to run the setup
  agent; OpenCode provider auth is supplied at runtime.
- The disposable workbench container gives `tester` passwordless sudo so the
  setup agent can perform approved system installs for a brand-new user; on a
  real machine the agent may need the human to authorize sudo.
- Chrome is installed by the setup agent at runtime, so its version is
  whatever the current Google Chrome stable `.deb` provides in that run.
- Not covered automatically: OpenCode OAuth browser login (use exported auth
  or provider env keys), real job-board anti-bot/login variance, real webmail
  provider DOM, and the optional career-ops fallback (skipped during setup).

## Files

```text
docker/e2e/Dockerfile, entrypoint.sh, supervisord.conf, sway.conf,
           chrome-wrapper, healthcheck.sh
tests/e2e/run.sh                 host launcher (secrets, compose, driver)
tests/e2e/docker-compose.yml     workbench + fixtures services
tests/e2e/prepare_workspace.py   clean staging copy (no private state)
tests/e2e/run_e2e.py             scenario driver + assertions + report
tests/e2e/opencode_client.py     OpenCode V2 session/form/permission client
tests/e2e/human_proxy.py         Playwright CDP + xdotool human-side browser actions
tests/e2e/human_bridge.py        external human file bridge (container policy + host CLI)
tests/e2e/human_policy.py        legacy deterministic fixture answers (debugging only)
tests/e2e/fixture_server.py      job board, forms, inbox, request recorder
tests/e2e/fixtures/              fake applicant facts, URL Sifter preset, CV md+pdf
tests/e2e/install-docker-wsl.sh  Docker Engine installer for WSL Ubuntu/Debian
```
