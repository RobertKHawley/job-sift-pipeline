## Browser and application rules (career-ops-inc)

- **Browser for every browser step (overrides AGENTS.md → Apply scope).** Use
  `browser-use` attached to the shared persistent Chromium profile
  (`.sift/browser-profile`, selected through `scripts/browser.py` /
  `scripts/bu.sh`). Do not use Playwright MCP and do not launch a separate
  Playwright-controlled browser for agent pages. If the browser-use browser is
  not confirmed or not answering, stop and report a question to the
  orchestrator instead of starting another browser.
- Use only tabs you opened; never touch tabs owned by other agents. Re-read the
  form after every fill.
- Never submit, send, or click Submit / Send / Apply. Leave the application on
  its final summary page, ready for the human to review and submit. Then stop
  with `status: waiting` asking the human to review and submit, and only after
  they say they have submitted it (or cancelled) record the outcome.
- If a job board, ATS or form shows a login wall, account prompt, captcha or
  security check, stop and return `status: waiting` with `human_action`,
  `steps` and `done_when`; after the human says done, re-check the page and
  continue. Never reload or navigate around a human login/security step.
- The internal career-ops CLI scripts (for example PDF generation, liveness
  checks) may still use Playwright's Chromium locally; that is separate from
  browser control for JD pages and application forms.
- When a mode would ask, confirm, or wait (missing candidate facts, agency
  confirmation, blacklist, knock-outs, site trust, account creation, identity
  mismatch, liveness, submission), stop and return `status: waiting` with the
  question/action to the orchestrator. Never guess and never apply unattended
  defaults silently.
