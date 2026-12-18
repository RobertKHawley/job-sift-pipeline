---
name: job-setup
description: Check readiness and guide initial setup of this repository - browser-use persistent browser, URL Sifter extension handoff, fresh career-ops install and onboarding, and per-user model overrides. Uses the shared human-wait protocol so every setup handoff waits for the human to say done.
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

## CV tracks (apply stage)

The apply stage is not ready until `.sift/cv-tracks.yml` exists and every
listed CV file exists. Guide the human through this handoff:

1. Ask which CVs/role-family tracks they want (for example data and admin).
2. Copy each CV into `.sift/cv/` in this repository (keep personal files
   gitignored; never modify or copy into the career-ops checkout).
3. Copy `config/cv-tracks.example.yml` to `.sift/cv-tracks.yml` and fill in the
   actual track names, repository-relative CV paths and `when` descriptions.
4. Verify with `python3 scripts/readiness.py --stage apply` → `cv tracks` must
   be `ok`.

## Non-negotiables

- **Human configuration of URL Sifter.** There are no preset files in this
  repository. The human sets up checks, expressions, thresholds, targets and
  run behavior directly in the extension UI. You may explain where to click
  and diagnose readiness, but never author, import or edit screening rules or
  preset/config JSON. Record completion only after the human confirms:
  `readiness.py --ack sifter-configured`.
- **Human browser confirmations.** Never run `browser.py confirm` unless the
  human says they can see the check tab. Never confirm on Xvfb/headless.
- **Fresh career-ops only.** Ask before running `npx @santifer/career-ops init`
  (it downloads software). Everything career-ops is installed under
  `./career-ops/` (gitignored) and initialised from scratch. Never rely on
  another checkout on the machine.
- **Apply the pipeline override to the career-ops user layer.** As the setup
  agent, copy/append `templates/career-ops-custom.md` into
  `career-ops/modes/_custom.md` (create it from `modes/_custom.template.md` if
  absent; never edit `modes/_shared.md` or other system files). Verify the
  section "Browser and application rules (career-ops-inc)" appears exactly
  once. Other agents do not hand-patch career-ops; the setup agent owns this
  user-layer file. Never add a Playwright MCP server to `opencode.json`.
- **Secrets stay out of output.** Never print API keys or passwords; the
  TypeSafe key is entered by the human in the extension UI.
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
