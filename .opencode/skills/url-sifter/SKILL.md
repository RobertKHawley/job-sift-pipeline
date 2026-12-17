---
name: url-sifter
description: Run the human-configured URL Sifter browser extension over a job URL dataset via browser-use - import data, run screening, monitor/handle pauses, export results, and return only the accepted URLs. Cannot configure the sifter.
---

# URL Sifter — run screening, return accepted URLs only

The URL Sifter extension is configured **by the human**, directly in the
extension UI. There are **no presets** in this repository. You only import the
dataset, run screening, export results and extract accepted URLs.

## Hard limits — you cannot configure the sifter

Do not create, import, edit or validate preset/config files. Do not add,
reword, enable/disable, reorder or threshold any check, expression, target,
filter or context. Do not change run settings (pause-on-match, uncertain
policy, delay, settle time, target selection mode, cache policy). Do not read
the URL Sifter source tree to work around its UI.

If the extension shows no screening configuration, or a change is needed, stop
with `needs_input` and tell the human to configure URL Sifter (the `job-setup`
agent can guide them). After any human configuration step, continue only on
their instruction.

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
`sifter-configured` acknowledgements. If not ready, return `needs_input` with
the fixes; do not configure anything yourself.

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
tab = new_tab("chrome-extension://<EXTENSION_ID>/app.html")
wait_for_load()
print(page_info())
PY
```

Use the accessibility tree to find controls; the extension is a full-tab
workspace with Data, Pre-screen, Page checks, Settings, Run/Screen and Results.
Do not touch Settings, Pre-screen, Page checks or Presets.

## 3. Import the dataset (Data tab only)

- Open the extension's **Data** step/dialog.
- Paste the CSV or choose `runs/<run-id>/dataset.csv` as the file. If pasting,
  read the file inside the browser-use Python program and insert the text
  without printing it to the conversation.
- Set the URL column to `job_url` and keep URL deduplication enabled (default).
- Confirm the row count matches `rows` from `prepare` and the preview shows the
  job URLs. If the extension offers presets or configuration prompts, say no
  and do not apply them.

## 4. Run screening

- Go to the Run/Screen step and start the run. The extension visits queued URLs
  in its own runner tab with the human's configured checks and run behavior.
- Monitor the workspace, not the runner tab.
- If the run pauses on a **match**, choose **Continue** (not "Skip match") so
  results stay accurate and the queue completes; unless the human's configured
  behavior says otherwise or a human explicitly directs you.
- If a **robot check, captcha, rate limit, login wall or access block** pauses
  the run (`paused_blocked`): bring the runner tab to the front
  (`activate_tab`), `mark_tab(tab, "handoff")`, and return `needs_input`
  describing what the human must solve and where. Do not reload/navigate around
  it. After the human answers, use the extension's **Retry page** (or Retry
  visit and evaluation) and continue.
- Do not modify the dataset or criteria mid-run. If the run is stopped, report
  what stage it reached.

## 5. Export results

- In the **Results** step, export/download the table as TSV (CSV/JSON also
  supported). The download is named like `url-screening-YYYY-MM-DD.tsv` and
  lands in the browser profile's Downloads folder (often `~/Downloads`). If you
  cannot locate it, use the browser-use downloads helpers or ask the human for
  the path via `needs_input`. Never read the export into the conversation.

## 6. Extract accepted URLs

```bash
python3 scripts/sifter.py extract --export <export-path> --run-id <run-id>
```

It copies the export to `runs/<run-id>/screen/results.*`, writes
`runs/<run-id>/accepted-urls.txt` / `.csv` and returns JSON with `counts`,
`accepted` and `accepted_urls`. If it reports no status column, re-export from
the Results step; do not guess from page text.

## Report (to job-seeker)

```
status: done | needs_input | blocked
summary: one line (processed/total, accepted count)
accepted_urls:
  - <accepted URLs only>
counts: {matched, skipped, blocked, unknown}
accepted_urls_file: runs/<run-id>/accepted-urls.txt
question: only when needs_input
```
