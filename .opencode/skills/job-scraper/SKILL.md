---
name: job-scraper
description: Scrape any paginated job board for job-detail URLs. Handles multiple searches, sites and direct URLs in one run, writes reusable per-site configs ("sitemaps"), waits for the human on login/challenges/new-site approval, merges and dedupes into a URL-only CSV.
---

# Job Scraper — collect job-detail URLs

One invocation covers **multiple searches, websites and direct URLs**. You own
collection only: output is a URL-only dataset under `runs/<run-id>/urls.csv`
with a `job_url` column. You never read candidate data, career-ops files or
screening results.

## Context discipline

- Do not open `urls.jsonl`, `urls.csv` or full row files. Use script JSON
  output (counts and paths) and manifests.
- Read a listing page only when authoring or repairing a site config.
- Hand the orchestrator paths and counts, never scraped rows.

## Gate

```bash
python3 scripts/readiness.py --stage scrape
```

If not ready, return `status: waiting` with the `next` commands (browser-use
and a confirmed persistent browser are required). Do not launch a different
browser.

## 1. Start one run

```bash
python3 scripts/scrape.py init --label <short-label>
```

Returns `run_id` and `run_dir`. Use this same `run_id` for every search and for
the final merge.

## 2. Run searches

List available site configs:

```bash
python3 scripts/scrape.py list
```

Shipped configs live in `scripts/sites/`; user-created configs live in
`.sift/sites/` and take precedence. Run one command per search:

```bash
python3 scripts/scrape.py run <site> --run-id <run-id> \
  --query "admin assistant" --location "London" [--radius 25] [--sort date] \
  [--param KEY=VALUE ...] [--max-pages N] [--reset]
```

- First time with a config: `--dry-run` to check the resolved URL and output
  directory, then `--max-pages 2` to prove selectors, then the full run.
- Output goes under `runs/<run-id>/scrapes/<site>/.../urls.csv` and
  `urls.jsonl`, with `state.json` and `manifest.json` for resumability.
- Re-running the same command resumes from the checkpoint. `--reset` starts
  that search over.
- Exit codes: `0` done/capped, `1` error (e.g. zero rows on page 1 = selector
  problem, not "no jobs"), `2` **waiting for a human** (login wall or security
  challenge), `4` needs setup or confirmation.

### Exit 2 — wait for the human (login or challenge)

The runner detects both security challenges and login/auth walls (including
mid-pagination redirects such as Indeed page 2). It saves the checkpoint,
brings the tab forward and prints a JSON payload with `status: waiting`,
`reason` (`login` or `challenge`), `human_action`, `steps`, `done_when` and the
path to `runs/<run-id>/waiting.json`.

- Return that as your `status: waiting` report to the orchestrator. Do not
  reload, retry, navigate around it, switch tabs or use another browser.
- The human logs in / solves the check in the visible tab and tells the
  orchestrator **done**.
- When resumed with `HUMAN_DONE`, re-run the **exact same command**. That
  continues from the pending page with the logged-in profile. If it returns
  exit 2 again, the condition was not met: report `waiting` again with updated
  instructions.
- Old checkpoints from before the login fix that were marked `done` while a
  next page was still pending resume from that pending page automatically.
- `status: capped` is resumable; rerun the same command with a higher
  `--max-pages` if more URLs are wanted.

## 3. Direct job URLs

For targets that are already job-detail URLs, pass them at merge time via
`--extra-url` (repeatable) or write one per line (comments with `#` allowed) to
`runs/<run-id>/extra-urls.txt` and pass `--extra-urls-file`.

## 4. New site configs ("sitemaps")

A site config is this pipeline's reusable sitemap: URL shape, parameters,
pagination and selectors to extract `job_url`. Author one only when no config
matches the target site:

1. Inspect the listing/search page using `scripts/bu.sh job-scraper` (read-only;
   do not touch candidate pages). Prefer one page and inspect the DOM for the
   listing container, detail-link selector and next-page/pagination shape.
2. Write `.sift/sites/<name>.json` using the schema below.
3. Show the proposed config to the human via `status: waiting`
   (`reason: approval`, `question`: approve this new site config? Include the
   config path/contents summary, `done_when`: human replies approved). Only
   after an explicit approval, run with `--accept-new-site`. The script refuses
   a non-shipped config without that flag (exit 4).

Schema (see `scripts/sites/indeed-uk.json` and `scripts/sites/books-toscrape.json`):

```json
{
  "name": "<name>",
  "description": "<board + search page>",
  "start_url": "https://board.example/jobs?q={query}&l={location}&page={page}",
  "params": {
    "query": {"required": true},
    "location": {"required": true},
    "radius": {"default": 25}
  },
  "pagination": {
    "type": "url | next | auto",
    "offset_start": 1,
    "offset_step": 1,
    "max_pages": 20,
    "delay_ms": 1500,
    "selector": "a.next",
    "stop_on_empty": true
  },
  "listing": {
    "container": "css selector for each listing card",
    "settle_ms": 1000,
    "fields": {
      "job_url": "a.detail@href",
      "job_id": "optional@data-id",
      "title": "optional"
    }
  },
  "derive": {
    "job_url": "https://board.example/job/{job_id}"
  },
  "dedupe_key": "job_url",
  "exclude": [{"field": "job_id", "equals": ["placeholder"], "reason": "..."}],
  "output": "scrapes/{site}/{query_slug}-{location_slug}-r{radius}"
}
```

Field syntax: `selector` (text), `selector@attribute` (attribute; `@href` /
`@src` resolve absolute), `:self`. Placeholders available in `start_url` and
`output`: all params plus `{offset}`, `{page}`, `{site}`, `{query_slug}`,
`{location_slug}`. Pagination `url` increments `offset`/`page`; `next` follows
`selector`; `auto` uses `selectors` or heuristics. `job_url` is required after
`derive`; rows without it are skipped (first page with none is an error).
Respect each board's terms and keep `delay_ms` polite.

## 5. Merge into the URL dataset

```bash
python3 scripts/scrape.py merge --run-id <run-id> \
  [--extra-url https://...]... [--extra-urls-file runs/<run-id>/extra-urls.txt]
```

It collects `job_url` from every `urls.jsonl` in the run, adds direct URLs,
normalizes and dedupes (stripping tracking parameters), writes
`runs/<run-id>/urls.csv` (`job_url` header) and prints counts only.

## Tabs

- Before opening a fresh scrape tab, the runner automatically runs
  `tab_utils.cleanup_before_new_tab` and waits until old own tabs are confirmed
  gone. It never closes the current scrape tab while processing, when a search
  finishes/errors/is capped, or while waiting for login/challenge — that tab
  stays open until the next new-tab cleanup or explicit cleanup.
- Explicit cleanup (only if the human asks):

```bash
scripts/bu.sh job-scraper <<'PY'
import sys
sys.path.insert(0, "scripts")
import tab_utils
print(tab_utils.cleanup_all(globals()))
PY
```

Never close tabs owned by the user or another agent.

## Report

```
status: done | waiting | blocked
summary: searches run and unique URL count
run_id: <id>
urls_csv: <path to runs/<id>/urls.csv>
count: <number>
reason / step / human_action / steps / done_when / question   (when waiting)
```
