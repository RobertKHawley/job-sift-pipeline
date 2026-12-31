---
name: url-sifter
description: Run the human-configured URL Sifter browser extension over a job URL dataset via browser-use - import data, run screening, wait for the human on blocks or match reviews, export results, and return only the accepted URLs. Cannot configure the sifter.
---

# URL Sifter — run screening, return accepted URLs only

The URL Sifter extension is configured **by the human**, directly in the
extension UI. There are **no presets** in this repository. You only import the
dataset, run screening, wait for the human when needed, export results and
extract accepted URLs.

Read `HUMAN_WAIT.md` at the repository root for the shared wait protocol.

## Hard limits — you cannot configure the sifter

Do not create, import, edit or validate preset/config files or configuration
JSON. Do not use **Presets**, **Import configuration**, **Apply pasted
configuration** or **Configure with an AI assistant** to change anything. Do
not add, reword, enable/disable, reorder or threshold any check, expression,
target, filter, context or link-cache entry. Do not change run settings
(pause-on-match, uncertain policy, delay, settle time, target selection mode,
cache policy). Do not read the URL Sifter source tree to work around its UI.

If the extension shows no screening configuration, or a change is needed, stop
with `status: waiting` and tell the human to configure URL Sifter (the
`job-setup` agent can guide them). After any human configuration step, continue
only on their instruction.

## Context discipline

Never open or print the full results export (it contains page text and scores
for every row). `scripts/sifter.py extract` parses it; you report only the
accepted URLs and counts. Never touch candidate data or career-ops files.

## Gate

```bash
python3 scripts/readiness.py --stage screen
```

This requires the browser-use CLI, a confirmed persistent browser, the URL
Sifter extension loaded in that profile, its id, `jev-key` and
`sifter-configured` acknowledgements. If not ready, return `status: waiting`
with the fixes; do not configure anything yourself.

## 1. Prepare the dataset

Inputs from the orchestrator: `dataset` path (usually `runs/<id>/urls.csv`) and
`run_id`.

```bash
python3 scripts/sifter.py prepare --dataset <dataset> --run-id <run-id>
```

It validates URLs, dedupes and writes `runs/<run-id>/dataset.csv` (`job_url`
column). Use `--url-column` only if the URL column is not auto-detected.

## 2. Open the URL Sifter workspace

Get the extension id from `.sift/config.yml` (`screen.extension_id`) or
`python3 scripts/readiness.py` → `extension.configured_id`. Then use the
browser-use skill through the wrapper (sets the shared endpoint and tab owner):

```bash
scripts/bu.sh job-sifter <<'PY'
import sys
sys.path.insert(0, "scripts")
import tab_utils
print(tab_utils.cleanup_before_new_tab(globals()))  # finish cleanup first
tab = new_tab("chrome-extension://<EXTENSION_ID>/app.html")
wait_for_load()
print(page_info())
PY
```

Use the accessibility tree to find controls; the extension is a full-tab
workspace with Data, Pre-screen, Page checks, Screen and Results steps, plus
Settings and Presets in the header/sidebar. Do not touch Settings, Pre-screen,
Page checks or Presets.

## 3. Import the dataset (Data tab only)

- Open the extension's **Data** step/dialog.
- Paste the CSV or choose `runs/<run-id>/dataset.csv` as the file. If pasting,
  read the file inside the browser-use Python program and insert the text
  without printing it to the conversation.
- Set the URL column to `job_url` and keep URL deduplication enabled (default).
- Confirm the row count matches `rows` from `prepare` and the preview shows the
  job URLs. If the extension offers presets or configuration prompts, say no
  and do not apply them.

## 4. Run screening and wait for the human

- Go to the Screen step and start the run. The extension visits queued URLs in
  its own runner tab with the human's configured checks and run behavior.
- Monitor the workspace, not the runner tab.
- **Paused on a match** (when the human configured pause-on-match): bring the
  runner tab forward, mark it handoff, and return `status: waiting` with
  `reason: review`, `human_action` "Review the matched page in URL Sifter and
  click Continue when ready (or Skip match and continue)", `done_when` "the run
  is running again or finished". Wait for `HUMAN_DONE`, verify the run state,
  then continue. Never silently click Continue/Skip for them unless the
  extension is configured to continue automatically and no human pause
  occurred.
- **Rate limit / temporary security challenge** (`paused_blocked`): first try
  bounded automatic recovery — keep the checkpoint, wait with exponential
  backoff (e.g. 30 s, 60 s, 120 s), reload the runner, and resume from the
  current row (up to 3 attempts). Log retry count; do not lose already-screened
  rows. Only if the challenge persists or is an interactive CAPTCHA should you
  bring the runner tab to the front, mark it handoff, and
  return `status: waiting` with `reason: challenge`, `human_action` telling the
  human to solve the check/login in the visible tab, `steps` and `done_when`
  "the posting page is visible again". Do not reload or navigate around it. On
  `HUMAN_DONE`, verify the page, use **Retry page** (or Retry visit and
  evaluation) and continue. If it blocks again, wait again.
- Do not modify the dataset or criteria mid-run. If the run stops, report what
  stage it reached.

## 5. Export results

- In the **Results** step, download or copy the table. Prefer TSV; CSV and
  JSON (export format v2) are also accepted by `sifter.py extract`. The
  download is named like `url-screening-YYYY-MM-DD.tsv` and lands in the
  browser profile's Downloads folder (often `~/Downloads`). If you cannot
  locate it, use the browser-use downloads helpers or return `status: waiting`
  (`reason: approval`/`question`) asking the human for the export path. Never
  read the export into the conversation.

## 6. Extract accepted URLs

```bash
python3 scripts/sifter.py extract --export <export-path> --run-id <run-id>
```

It copies the export to `runs/<run-id>/screen/results.*`, writes
`runs/<run-id>/accepted-urls.txt` / `.csv` and returns JSON with `counts`,
`accepted` and `accepted_urls`. URL Sifter v0.1.0 exports carry `__status` and
`__url` columns; `filtered_out` counts as skipped and `error`/`blocked` as
blocked, while incomplete states stay unknown. If it reports no status column,
re-export from the Results step; do not guess from page text.

## Tabs

Follow `HUMAN_WAIT.md` → Tab hygiene. Before opening a new own tab, run
`tab_utils.cleanup_before_new_tab(globals())` and wait for `remaining == 0`.
Never close the active tab while screening, after export, or on error; explicit
cleanup only when the human asks:

```bash
scripts/bu.sh job-sifter <<'PY'
import sys
sys.path.insert(0, "scripts")
import tab_utils
print(tab_utils.cleanup_all(globals()))
PY
```

Only close tabs owned by `job-sifter` (`owner == "you"`); never close user tabs
or another agent's tabs.

## Report (to job-seeker)

```
status: done | waiting | blocked
summary: one line (processed/total, accepted count)
accepted_urls:
  - <accepted URLs only>
counts: {matched, skipped, blocked, unknown}
accepted_urls_file: runs/<run-id>/accepted-urls.txt
reason / step / human_action / steps / done_when / question   (when waiting)
```
