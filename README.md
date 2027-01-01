# job-sift-pipeline

An OpenCode multi-agent job search pipeline with strict context separation,
a fast deterministic apply path, and career-ops only as an optional fallback:

```
job-seeker (primary; delegates and relays only)
  ├─ job-setup          check readiness / configure .sift + .apply with the human
  ├─ job-scraper        one run: many searches/sites/URLs → URL-only dataset
  ├─ job-sifter         one run: human-configured URL Sifter → accepted URLs only
  ├─ job-administrator  one fresh session per accepted URL: fast .apply flow
  └─ job-status         on-demand mailbox check → automatic high-confidence tracker updates
```

## Agents

| Agent | Mode | Purpose |
|---|---|---|
| `job-seeker` | primary (default) | Orchestrates readiness check → scrape once → sift once → apply per accepted URL; relays subagent questions. Has no file, shell or skill access. |
| `job-setup` | all | Checks readiness and guides first-time configuration following `SETUP.md` (including application mailbox login for status sync). Automatically invoked by `job-seeker` when the repo is not configured. |
| `job-scraper` | subagent | Deterministic paginated scrapers (multiple searches/boards/direct URLs) writing a merged, deduped `runs/<id>/urls.csv`. |
| `job-sifter` | subagent | Drives the URL Sifter extension via browser-use for one dataset. Never configures it; returns only accepted URLs. |
| `job-administrator` | subagent | Initialised with one URL. Runs the fast `.apply` flow (browser-use helper with applicant facts, CV track PDF upload, learned answers, lightweight tracker). Considers/states the CV track, works with the human on gaps/mismatches, pauses for consent if an application turns high-effort/high-information, handles final review per `submission_mode` (human submits or agent submits after chat confirmation), and falls back to career-ops only for cover letters, CV tailoring or hard applications. |
| `job-status` | subagent | On demand only: visits the already-logged-in application mailbox in the shared browser, sweeps all unread inbox emails from the last 30 days by default (no search/filter bar; all unread messages regardless of relevance; all read+unread opt-in), checks active applications, updates high-confidence tracker statuses via `scripts/status_sync.py`, and reports ambiguous items unchanged. Opened-message read handling follows `status.leave_opened_read` (ask human to restore irrelevant mail unread, or leave all opened mail read). |

All browser-using subagents share the visible persistent Chromium profile in
`.sift/browser-profile` through `scripts/bu.sh`.

## Runtime directories

```text
.sift/ (gitignored)         scrape/sift state: config.yml, browser-profile/, sites/,
                            URL-sifter/ (verified latest release) + extension-release.json,
                            sifter acks
.apply/ (gitignored)        application state:
  applicant.yml             known facts (name, contact, address, work defaults)
  answers.yml               reusable answers learned from human replies
  preferences.yml           concurrency, submission workflow, effort check-ins,
                            account creation, dead/duplicate skipping, answer
                            policy, status-scan read behaviour
  accounts.json             employer-account credential vault (mode 0600; never
                            exported to context/answers/reports)
  apply-queue.json          persistent accepted-URL queue for concurrent/resumable runs
  cv-tracks.yml + cv/       role family -> CV markdown + PDF
  tracker.tsv               lightweight tracker (prepared → applied → acknowledged /
                            assessment / interview / offer; rejected / withdrawn / discarded)
  email.yml                 inferred webmail URL + login ack (no credentials)
  email-state.json          processed-message fingerprints + review dedup
  status-history.tsv        audit log of email-driven status changes
  archive/<id>/             per-application answers, result, state, screenshots
runs/ (gitignored)          per-search pipeline artifacts (urls.csv, screen/, accepted URLs)
career-ops/ (gitignored)    optional backup for cover letters/CV tailoring/hard apps (native setup)
```

## Repository layout

```text
.opencode/agents/           agent definitions (permissions, prompts; no pinned models)
.opencode/skills/           job-setup, job-scraper, url-sifter, job-apply, job-status skills
.opencode/opencode.json     gitignored per-user model/effort overrides
opencode.json               default_agent, optional career-ops skill path, no MCP forced
scripts/                    browser helper, readiness, sifter_release (verified URL Sifter
                            release installer), scrapers, sifter, apply_store, apply_flow
                            (fast browser-use helper), apply_tracker, status_sync
                            (mailbox/status sync + tracker transitions), state_lock,
                            apply_accounts (credential vault), mailbox_verify,
                            apply_queue
config/config.example.yml   template for .sift/config.yml
config/applicant.example.yml template for .apply/applicant.yml
config/cv-tracks.example.yml template for .apply/cv-tracks.yml
config/answers.example.yml  template for .apply/answers.yml
config/preferences.example.yml template for .apply/preferences.yml
SETUP.md                    setup guide followed by job-setup
HUMAN_WAIT.md               shared wait-for-human protocol (all agents/stages)
```

## Context and token efficiency

- **Need-to-know contexts:** `job-seeker` sees only compact reports, paths,
  counts, questions and the accepted URL list. Scraper and sifter never touch
  candidate data; each `job-administrator` sees only one URL.
- **Fast apply, minimal calls:** the browser-use helper reads
  `.apply/context.json` locally, fills known fields, uploads the selected PDF
  CV, advances simple steps and returns only a compact JSON summary — normal
  path is 1–2 browser-use calls with no career-ops manual loaded.
- **Fill known facts first, growing answer bank:** the helper fills everything
  in `.apply/applicant.yml` (including employment status/employer/title,
  structured history/education/referees and driving/DOB/title facts) and
  `.apply/answers.yml` automatically — stored answers are never re-asked.
  `sensitive`/`confirm_each_time` are reporting metadata only. Routine fields
  use profile/CV defaults with assumptions logged; only genuinely
  missing/ambiguous/sensitive/legal/salary fields are batched into one question.
  New factual answers are auto-saved for future forms, while company-specific
  essays are not reused. `.apply/rules.yml` supplies standing user rules (e.g.
  auto-accept privacy policies); `.apply/preferences.yml` controls worker
  concurrency (any positive integer), submission workflow, in-flight effort
  check-ins, auto account creation, dead/duplicate skipping, essay drafting and
  status-scan read handling. High-effort/high-information applications (long
  forms, long statements, many sensitive/personal fields, account+long form,
  offline forms, tests) trigger a mid-flow consent pause instead of a fixed
  upfront gate — keep going while effort is unclear.
- **Submit safety and account handling:** `apply_flow` hard-blocks final
  Submit/Send/final-Continue controls (including gov.uk Work Hub) and reports
  `submitted_unexpectedly` if a confirmation page is ever reached; fill history
  is checkpointed every step. Final review follows
  `applications.submission_mode`: `human_only` (default) leaves submission to
  the human; `confirm_in_chat` shows the filled answers in chat and lets the
  agent click Submit only after explicit confirmation (CAPTCHA/Cloudflare
  always handed to the human). Employer accounts can be created/signed in via
  the secure `.apply/accounts.json` vault and verified through the logged-in
  application mailbox. Removed, closed, already-applied and duplicate postings
  are auto-skipped during preflight. Shared `.apply` state is file-locked and
  supports bounded concurrent workers (`applications.max_concurrent`, unique
  `scripts/bu.sh job-administrator-<slot>` owners and `scripts/apply_queue.py`);
  only actively working workers count toward the limit.
- **Human waits:** every human-dependent step (login, captcha, approval,
  review, setup handoff, gap/mismatch, final Submit) uses `HUMAN_WAIT.md`:
  subagents return `status: waiting`; `job-seeker` pauses and resumes the same
  child only after the human confirms **done**. The scraper detects login/auth
  walls and waits instead of stopping early.
- **Tracking and CVs stay local:** `.apply/tracker.tsv` and `.apply/cv/` replace
  career-ops for tracking and CV storage; career-ops is not invoked for normal
  apply, tracking or setup. Ask `job-seeker` to check application emails for an
  on-demand, read-only mailbox sync: `job-status` uses the shared-browser login
  (webmail URL inferred from `personal.email` during setup), sweeps all unread
  inbox emails from the last 30 days by default (all unread messages regardless
  of relevance, no search/filter bar; specify a timeframe or say "initial
  scan"/"check all emails" for read+unread), auto-applies only high-confidence
  unambiguous status changes, logs history and reports ambiguous messages for
  review. Opening a message may let the provider mark it read; the agent never
  explicitly changes read state. With `status.leave_opened_read: false`
  (default) the human is asked at the end to mark irrelevant opened emails
  unread again; with `true` all opened messages stay read and that handoff is
  skipped.
- **Tab hygiene:** before opening a new tab, agents automatically close old
  own tabs via `tab_utils.cleanup_before_new_tab` and wait until the browser
  confirms they are gone; only then is the new tab opened. The active/new tab
  is never closed while processing, waiting, on fallback/error, or right after
  opening. User and other-agent tabs are never touched.
- **Models:** tracked agent files pin no model. Each user chooses provider/models
  in gitignored `.opencode/opencode.json`. For example, all agents can use
  `deepseek/deepseek-flash` with low effort except `job-setup` high
  (`job-status` uses low effort).

## Docker end-to-end test

A repeatable fresh-user end-to-end test runs the whole pipeline (setup,
scraper, real URL Sifter + real Jev, apply, status sync) against local fixture
sites in Docker with a noVNC virtual desktop and an external human bridge
(the host-side AI/operator responds to setup/apply prompts outside the image). The
container image is only a bare platform (base OS, virtual desktop, OpenCode
with runtime auth, test tooling); `job-setup` installs PyYAML, `uv`,
`browser-use`/browser-harness, the browser-use skill and Chrome itself during
setup. See [`tests/e2e/README.md`](tests/e2e/README.md). It requires Docker
(installer provided) and explicitly supplied runtime keys for Jev and any
OpenCode text model provider.

## Quick start

1. Open OpenCode in this directory. `job-seeker` is selected by default and
   first invokes `job-setup` to check configuration.
2. If not configured, answer `job-setup`'s prompts; it follows `SETUP.md`
   (installs missing dependencies PyYAML, `uv`, pinned `browser-use`/
   browser-harness, browser-use skill and Chrome with consent; persistent
   browser, verified latest public URL Sifter release downloaded into
   `.sift/URL-sifter` and configured by the human, `.apply` profile/CV
   tracks/tracker, optional career-ops backup, model overrides).
3. Once ready, give `job-seeker` one or more job-board search URLs, site
   searches or direct job URLs. It runs the three stages; you click the final
   Submit in each application and confirm it, then the admin records it in
   `.apply/tracker.tsv`. Later, ask `job-seeker` to check application emails to
   update statuses from mailbox responses (all unread inbox messages from the
   last 30 days by default, regardless of relevance, or tell it a timeframe /
   ask for an initial scan to include read messages).

## Responsible use

Use this project at your own risk and comply with the terms of service of any
site you access, including job boards and application portals. You are
responsible for the accuracy of the applicant facts, CVs and answers you
provide, for reviewing every application before you submit it, and for the
costs of any third-party APIs or models you configure. The software is provided
without warranty of any kind; see [`LICENSE`](LICENSE).

## License

Released under the [MIT License](LICENSE). External tools this project
integrates with or optionally installs (OpenCode, browser-use, URL Sifter,
career-ops and job-board sites) are separate projects with their own terms and
licenses.
