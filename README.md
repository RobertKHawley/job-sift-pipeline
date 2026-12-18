# career-ops-inc

An OpenCode multi-agent job search pipeline with strict context separation:

```
job-seeker (primary; delegates and relays only)
  ├─ job-setup          check readiness / configure the repo with the human
  ├─ job-scraper        one run: many searches/sites/URLs → URL-only dataset
  ├─ job-sifter         one run: human-configured URL Sifter → accepted URLs only
  └─ job-administrator  one fresh session per accepted URL: apply-only with the right CV
```

## Agents

| Agent | Mode | Purpose |
|---|---|---|
| `job-seeker` | primary (default) | Orchestrates readiness check → scrape once → sift once → apply per accepted URL; relays subagent questions. Has no file, shell or skill access. |
| `job-setup` | all | Checks readiness and guides first-time configuration following `SETUP.md`. Automatically invoked by `job-seeker` when the repo is not configured. |
| `job-scraper` | subagent | Deterministic paginated scrapers (multiple searches/boards/direct URLs) writing a merged, deduped `runs/<id>/urls.csv`. |
| `job-sifter` | subagent | Drives the URL Sifter extension via browser-use for one dataset. Never configures it; returns only accepted URLs. |
| `job-administrator` | subagent | Initialised with one URL. Runs career-ops `apply` mode only (draft without saving), selects the matching CV from `.sift/cv-tracks.yml`, works with the human on gaps/mismatches, stays alive waiting for the human's submission, then records the application in the career-ops tracker (`Applied`, or `Discarded` if cancelled) before finishing. |

All browser-using subagents load the `browser-use` skill and share the visible
persistent Chromium profile in `.sift/browser-profile`, each with its own tab
owner through `scripts/bu.sh`.

## Repository layout

```
.opencode/agents/           agent definitions (permissions, prompts; no pinned models)
.opencode/skills/           job-setup, job-scraper, url-sifter skills
.opencode/opencode.json     gitignored per-user model/effort overrides
opencode.json               default_agent, career-ops skill path, no Playwright MCP
scripts/                    browser helper, readiness check, scrapers, sifter helpers
config/config.example.yml   template for .sift/config.yml
config/cv-tracks.example.yml template for .sift/cv-tracks.yml (role family -> CV)
templates/career-ops-custom.md  career-ops user-layer override applied by job-setup
SETUP.md                    setup guide followed by job-setup
HUMAN_WAIT.md               shared wait-for-human protocol (all agents/stages)
runs/ (gitignored)          per-run artifacts (including waiting.json markers)
career-ops/ (gitignored)    fresh career-ops checkout, initialised by job-setup
.sift/ (gitignored)         config, browser profile, site configs, cv/ and cv-tracks.yml
```

## Context and token efficiency

- **Need-to-know contexts:** `job-seeker` sees only compact reports, paths,
  counts, questions and the accepted URL list. Scraper and sifter never touch
  candidate data; each `job-administrator` sees only one URL and its own
  career-ops state.
- **Files, not contents:** datasets, exports and reports stay on disk under
  `runs/`; deterministic scripts merge URLs and extract accepted URLs so raw
  page text and full exports never enter the model context.
- **Human waits:** every human-dependent step (login, captcha, approval,
  review, setup handoff, missing fact, final Submit) uses the shared protocol
  in `HUMAN_WAIT.md`: the subagent ends with `status: waiting` plus
  `human_action`/`steps`/`done_when`; `job-seeker` pauses with the human and
  resumes the same child session only after the human says **done**. The
  scraper detects login/auth walls (including mid-pagination redirects) and
  waits for login instead of stopping early.
- **Apply-only administration:** `job-administrator` runs career-ops `apply`
  mode directly (draft without saving) with the CV track matching the role;
  there is no evaluation, scoring, report generation or PDF. It asks the human
  about CV gaps/mismatches, never submits, waits for the human to confirm
  submission, then records the application in the career-ops tracker via the
  canonical tracker-addition/merge flow (`Applied`, or `Discarded` if
  cancelled) before terminating.
- **Models:** tracked agent files pin no model. Each user chooses their own
  provider/models in gitignored `.opencode/opencode.json` (job-setup writes it).
  For example, all agents can use `deepseek/deepseek-flash` with low
  thinking effort for routing/scraping/sifting/apply and high effort for setup.

## Quick start

1. Open OpenCode in this directory. `job-seeker` is selected by default and
   first invokes `job-setup` to check configuration.
2. If not configured, answer `job-setup`'s prompts; it follows `SETUP.md`
   (browser-use persistent browser, human-configured URL Sifter extension,
   fresh career-ops install and onboarding, CV tracks under `.sift/cv/`,
   per-user model overrides).
3. Once ready, give `job-seeker` one or more job-board search URLs, site
   searches or direct job URLs. It runs the three stages and stops at
   application Submit for your review.

See `SETUP.md` for detailed setup and troubleshooting commands.
