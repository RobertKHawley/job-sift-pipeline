"""Site-driven URL collector for the browser-use harness.

Called by scripts/scrape.py; loads a per-site config plus search parameters,
runs a deterministic listing loop, writes URL-only JSONL/CSV (`urls.jsonl`,
`urls.csv`), and stops for a human when a challenge appears.

Environment (set by scrape.py):
    SCRAPE_SITE        absolute path to .sift/sites/<site>.json or shipped site
    SCRAPE_PARAMS      JSON object of search parameters
    SCRAPE_ROOT        run directory (output root for this search)
    SCRAPE_SCRIPTS     directory holding siteconfig.py
    SCRAPE_RESET=1     discard the checkpoint and start over
    SCRAPE_MAX_PAGES   page cap override for this run

Exit codes: 0 done/capped, 1 error, 2 waiting for a human (challenge or login).
"""

import csv
import datetime
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(os.environ.get("SCRAPE_ROOT", Path.cwd())).resolve()
# The loop is exec'd from a string, so it has no __file__: the caller names the
# directory holding siteconfig.py explicitly.
sys.path.insert(0, os.environ.get("SCRAPE_SCRIPTS", str(ROOT / "scrapers")))
import siteconfig  # noqa: E402
import human_wait  # noqa: E402
import tab_utils  # noqa: E402

CANONICAL = [
    "title", "company", "location", "salary", "job_type",
    "job_url", "job_id", "raw_text",
    "source", "search_query", "search_location", "search_radius",
    "search_sort", "scraped_at",
]

# --- page-side snippets -----------------------------------------------------

CHALLENGE_JS = r"""
(() => {
  const title = (document.title || '').toLowerCase();
  const body = document.body;
  const text = ((body && body.innerText) || '').slice(0, 6000).toLowerCase();
  const frames = Array.from(document.querySelectorAll('iframe'))
    .map(f => f.src || '').join(' ').toLowerCase();
  const markers = [
    'verify you are human', 'checking your browser', 'attention required',
    'access denied', 'unusual traffic', 'just a moment',
    'enable javascript and cookies', 'are you a robot', 'robot check',
    'human verification', 'complete the security check',
    'please complete the captcha', 'challenge-platform'
  ];
  const hit = markers.find(m => text.includes(m) || title.includes(m)) || null;
  const frameHit = /recaptcha|hcaptcha|turnstile|challenges\.cloudflare\.com|cf-challenge/
    .test(frames);
  return {
    challenge: !!hit || frameHit,
    marker: hit || (frameHit ? 'challenge-iframe' : null),
    title: document.title,
    url: location.href
  };
})()
"""

LOGIN_JS = r"""
((containerSel) => {
  const url = (location.href || '').toLowerCase();
  const title = (document.title || '').toLowerCase();
  const body = document.body;
  const text = ((body && body.innerText) || '').slice(0, 8000).toLowerCase();
  const authUrl = /(\/auth(?:\/|\?|$|[&#])|[\/.?&](?:login|signin|sign-in|sign_in)(?:[\/?&=#]|$)|secure\.indeed\.com|accounts\.google\.|login\.microsoftonline\.|login\.live\.com|auth\.)/.test(url);
  const pwField = Array.from(document.querySelectorAll('input[type="password"]')).some((el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  });
  const hasListings = !!(containerSel && document.querySelector(containerSel));
  const markers = [
    'sign in to continue', 'log in to continue', 'sign in to your account',
    'log in to your account', 'enter your password', 'session expired',
    'you need to sign in', 'please sign in', 'please log in',
    'continue with google', 'continue with apple', 'forgot password',
    'create an account to continue', 'verify your email',
    'sign in to see', 'log in to see', 'sign in to view', 'log in to view'
  ];
  const hit = markers.find((m) => text.includes(m)) || null;
  const titleLogin = /\b(sign in|log in|login|signin)\b/.test(title);
  const login = (authUrl || pwField || hit || titleLogin) && !hasListings;
  return {
    login,
    authUrl,
    passwordField: pwField,
    marker: hit || (titleLogin ? 'login-title' : null),
    hasListings,
    url: location.href,
    title: document.title
  };
})(%s)
"""

EXTRACT_JS = r"""
(() => {
  const fields = %s;
  const nodes = Array.from(document.querySelectorAll(%s));
  const out = [];
  for (const el of nodes) {
    const row = {};
    for (const key of Object.keys(fields)) {
      const spec = fields[key];
      const at = spec.lastIndexOf('@');
      const sel = at > 0 ? spec.slice(0, at) : spec;
      const attr = at > 0 ? spec.slice(at + 1) : null;
      let value;
      if (sel === ':self') {
        value = (el.innerText || '').trim();
      } else {
        const node = el.querySelector(sel);
        if (!node) { row[key] = null; continue; }
        value = attr ? node.getAttribute(attr) : (node.innerText || '').trim();
      }
      if (value && (attr === 'href' || attr === 'src')) {
        try { value = new URL(value, location.href).href; } catch (e) {}
      }
      row[key] = value;
    }
    out.push(row);
  }
  return out;
})()
"""

AUTO_NEXT_JS = r"""
(() => {
  const explicit = %s;
  for (const sel of explicit) {
    const el = document.querySelector(sel);
    const href = el && (el.getAttribute('href') || el.getAttribute('content'));
    if (href) { try { return new URL(href, location.href).href; } catch (e) {} }
  }
  const links = Array.from(document.querySelectorAll('a[href], link[rel=next]'));
  const pick = links.find((el) => {
    const rel = (el.getAttribute('rel') || '').toLowerCase();
    const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.textContent || ''))
      .trim().toLowerCase();
    return rel === 'next' || /^(next|next page|older|›|»)/.test(label);
  });
  if (!pick) return null;
  const href = pick.getAttribute('href') || pick.getAttribute('content');
  if (!href) return null;
  try { return new URL(href, location.href).href; } catch (e) { return null; }
})()
"""

NEXT_JS = r"""
(() => {
  const a = document.querySelector(%s);
  if (!a) return null;
  const href = a.getAttribute('href');
  if (!href) return null;
  try { return new URL(href, location.href).href; } catch (e) { return null; }
})()
"""


# --- output helpers ---------------------------------------------------------

def utcnow():
    return siteconfig.utcnow()


def atomic_write_json(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def ordered(row):
    out = {}
    for key in CANONICAL:
        if key in row:
            out[key] = row[key]
    for key, value in row.items():
        if key not in out:
            out[key] = value
    return out


def load_seen(path, key):
    seen = set()
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                value = row.get("_key", row.get(key))
                if value is not None:
                    seen.add(str(value))
    return seen


def export_csv(items_path, csv_path):
    urls = []
    seen = set()
    with items_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            url = row.get("job_url")
            if url and url not in seen:
                seen.add(url)
                urls.append({"job_url": url})
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["job_url"])
        writer.writeheader()
        writer.writerows(urls)
    return len(urls)


def find_our_tab(tab_id):
    try:
        for tab in list_tabs():
            if tab.get("targetId") == tab_id and tab.get("owner") == "you":
                return tab
    except Exception:
        pass
    return None


def emit(payload, code=0):
    print(json.dumps(payload, ensure_ascii=False))
    raise SystemExit(code)


def finish(ctx, payload, code):
    manifest = ctx.get("manifest")
    path = ctx.get("manifest_path")
    if payload.get("status") != "waiting":
        try:
            human_wait.clear(run_dir=ROOT, outcome=str(payload.get("status") or "done"))
        except Exception:
            pass
        try:
            tab_utils.cleanup_all(globals())
        except Exception:
            pass
    if manifest and path:
        manifest.update({
            "status": payload.get("status"),
            "finished_at": utcnow(),
            "pages_done": payload.get("pages_done", manifest.get("pages_done")),
            "urls": payload.get("urls", manifest.get("urls")),
            "excluded": payload.get("excluded", manifest.get("excluded")),
            "error": payload.get("error"),
            "reason": payload.get("reason"),
            "human_action": payload.get("human_action"),
            "done_when": payload.get("done_when"),
            "waiting_file": payload.get("waiting_file"),
        })
        atomic_write_json(path, manifest)
    emit(payload, code)


def exclusion_reason(row, rules):
    for rule in rules or []:
        value = row.get(rule.get("field"))
        if value is None:
            continue
        if "equals" in rule and value in rule["equals"]:
            return rule.get("reason", "excluded")
        if "matches" in rule and re.search(rule["matches"], str(value)):
            return rule.get("reason", "excluded")
    return None


def bring_tab_forward():
    cur = current_tab()
    try:
        activate_tab(cur)
        mark_tab(cur, "handoff")
    except Exception:
        pass
    return cur


def keep_only_handoff_tab(state):
    """Keep the current handoff tab and close any other own tabs."""
    helpers = globals()
    keep_id = tab_utils.current_tab_id(helpers, (state or {}).get("tab_id"))
    try:
        tab_utils.cleanup(helpers, keep=keep_id, mark_kept="handoff")
    except Exception:
        pass
    if keep_id and state is not None:
        state["tab_id"] = keep_id


def challenge_handoff(ctx, state_path, target_url, challenge):
    state = ctx["state"]
    bring_tab_forward()
    keep_only_handoff_tab(state)
    payload = human_wait.request(
        run_dir=ROOT,
        agent="job-scraper",
        step="challenge:%s" % ctx["site_name"],
        reason="challenge",
        human_action="Solve the security check shown in the visible browser tab for %s"
                     % ctx["site_name"],
        steps=["Switch to the visible browser window",
               "Complete the captcha / security check in the open tab",
               "Tell the orchestrator done"],
        done_when="The job listing page is visible (not a verification page)",
        extra={"site": ctx["site_name"], "url": challenge.get("url") or target_url,
               "title": challenge.get("title"), "marker": challenge.get("marker")},
    )
    state["updated_at"] = utcnow()
    state["waiting"] = {"reason": "challenge", "url": challenge.get("url") or target_url,
                        "requested_at": utcnow()}
    atomic_write_json(state_path, state)
    finish(ctx, {
        **payload,
        "site": ctx["site_name"],
        "url": challenge.get("url") or target_url,
        "title": challenge.get("title"),
        "marker": challenge.get("marker"),
        "pages_done": state["pages_done"],
        "urls": state["items"],
        "excluded": state["excluded"],
        "output": str(ctx["out_dir"]),
        "message": "Solve the challenge in the visible browser tab, then tell the "
                   "orchestrator done; re-run the same command to resume. State is saved.",
    }, 2)


def login_signal(container):
    try:
        result = js(LOGIN_JS % json.dumps(container))
    except Exception:
        return None
    if isinstance(result, dict) and result.get("login"):
        return result
    return None


def login_handoff(ctx, state_path, target_url, signal):
    state = ctx["state"]
    bring_tab_forward()
    keep_only_handoff_tab(state)
    site_name = ctx["site_name"]
    current_url = (signal or {}).get("url") or target_url
    payload = human_wait.request(
        run_dir=ROOT,
        agent="job-scraper",
        step="login:%s" % site_name,
        reason="login",
        human_action="Log in to %s in the visible browser tab" % site_name,
        steps=["Switch to the visible browser window",
               "Sign in to the job board in the open tab",
               "Wait until the job results page is showing",
               "Tell the orchestrator done"],
        done_when="You can see the job results page for the search, not a login page",
        extra={"site": site_name, "url": current_url,
               "title": (signal or {}).get("title"),
               "marker": (signal or {}).get("marker")},
    )
    state["updated_at"] = utcnow()
    state["waiting"] = {"reason": "login", "url": current_url, "requested_at": utcnow()}
    atomic_write_json(state_path, state)
    finish(ctx, {
        **payload,
        "site": site_name,
        "url": current_url,
        "title": (signal or {}).get("title"),
        "marker": (signal or {}).get("marker"),
        "pages_done": state["pages_done"],
        "urls": state["items"],
        "excluded": state["excluded"],
        "output": str(ctx["out_dir"]),
        "message": "Log in in the visible browser tab, then tell the orchestrator done; "
                   "re-run the same command to resume from this page. State is saved and "
                   "the page will not be reloaded.",
    }, 2)


# --- main -------------------------------------------------------------------

def main(ctx):
    site_path = Path(os.environ["SCRAPE_SITE"])
    site = siteconfig.load_site(site_path)
    supplied = json.loads(os.environ.get("SCRAPE_PARAMS", "{}"))
    params = siteconfig.merge_params(site, supplied)

    site_name = site["name"]
    listing = site.get("listing") or {}
    container = listing.get("container")
    fields = listing.get("fields") or {}
    settle_ms = int(listing.get("settle_ms", 400))
    derive = site.get("derive") or {}
    exclude_rules = site.get("exclude") or []
    key_field = site.get("dedupe_key", "job_url")

    pagination = site.get("pagination") or {}
    ptype = pagination.get("type", "url")
    if ptype not in ("url", "next", "auto"):
        emit({"status": "error", "error": "pagination.type must be url, next or auto"}, 1)
    auto_selectors = pagination.get("selectors") or []
    if ptype == "auto":
        # Offset/page templates are arithmetic; anything else needs the link probe.
        ptype = "url" if ("{offset}" in site["start_url"] or "{page}" in site["start_url"]) else "auto"
    offset_start = int(pagination.get("offset_start", 0))
    offset_step = int(pagination.get("offset_step", 10))
    max_pages = int(os.environ.get("SCRAPE_MAX_PAGES") or pagination.get("max_pages", 10))
    delay_s = max(0.0, float(pagination.get("delay_ms", 800)) / 1000.0)
    stop_on_empty = bool(pagination.get("stop_on_empty", True))

    if not container or not fields:
        emit({"status": "error", "error": "site needs listing.container and listing.fields"}, 1)
    if ptype == "next" and not pagination.get("selector"):
        emit({"status": "error", "error": "pagination.selector is required for type=next"}, 1)

    out_dir = siteconfig.output_dir(site, params, ROOT)
    out_dir.mkdir(parents=True, exist_ok=True)
    items_path = out_dir / "urls.jsonl"
    state_path = out_dir / "state.json"
    manifest_path = out_dir / "manifest.json"
    excluded_path = out_dir / "excluded.jsonl"
    csv_path = out_dir / "urls.csv"

    ctx.update({
        "site_name": site_name,
        "out_dir": out_dir,
        "manifest_path": manifest_path,
    })

    run_ts = utcnow()
    manifest = {
        "runner": 2,
        "site": site_name,
        "params": params,
        "start_url": siteconfig.start_url(site, params),
        "output_dir": str(out_dir),
        "started_at": run_ts,
        "status": "running",
    }
    ctx["manifest"] = manifest
    atomic_write_json(manifest_path, manifest)

    if os.environ.get("SCRAPE_RESET") == "1":
        if state_path.exists():
            state_path.unlink()
        if items_path.exists():
            os.replace(items_path, items_path.with_suffix(".jsonl.bak"))
        if excluded_path.exists():
            os.replace(excluded_path, excluded_path.with_suffix(".jsonl.bak"))
        if csv_path.exists():
            csv_path.unlink()

    state = None
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError:
            state = None

    resumed = state is not None
    if state is None:
        first_url = siteconfig.start_url(site, params)
        state = {
            "site": site_name,
            "params": params,
            "pending_url": first_url,
            "pages_done": 0,
            "items": 0,
            "excluded": 0,
            "done": False,
            "capped": False,
            "offset": offset_start,
            "page": 1,
            "tab_id": None,
            "updated_at": utcnow(),
        }
        atomic_write_json(state_path, state)
    else:
        if state.get("site") != site_name or state.get("params") != params:
            emit({
                "status": "error",
                "error": "state belongs to a different site/params; use --reset to start over",
            }, 1)

    if state.get("done") and state.get("pending_url"):
        # Legacy checkpoint: an earlier runner marked an auth/empty page as done
        # while a next page was still pending. Resume from that pending page.
        state["done"] = False
        state["updated_at"] = utcnow()
        atomic_write_json(state_path, state)

    if state.get("done"):
        finish(ctx, {
            "status": "done",
            "site": site_name,
            "params": params,
            "pages_done": state.get("pages_done", 0),
            "urls": state.get("items", 0),
            "excluded": state.get("excluded", 0),
            "urls_jsonl": str(items_path),
            "urls_csv": str(csv_path) if csv_path.exists() else None,
            "message": "already complete; use --reset to run again",
        }, 0)

    seen = load_seen(items_path, key_field)
    state["capped"] = False
    state["waiting"] = None
    if state.get("pending_url") is None and state.get("pages_done", 0) == 0:
        state["pending_url"] = siteconfig.start_url(site, params)
    ctx["state"] = state

    tab_id = state.get("tab_id")
    tab = find_our_tab(tab_id) if tab_id else None
    if tab:
        switch_tab(tab_id)
    else:
        # Close stale own tabs before opening a fresh one.
        try:
            tab_utils.cleanup_all(globals())
        except Exception:
            pass
        tab_id = new_tab()
        state["tab_id"] = tab_id
        atomic_write_json(state_path, state)

    meta = {
        "source": site_name,
        "search_query": params.get("query"),
        "search_location": params.get("location"),
        "search_radius": params.get("radius"),
        "search_sort": params.get("sort"),
        "scraped_at": run_ts,
    }

    pages_this_run = 0
    added_this_run = 0
    excluded_this_run = 0

    while True:
        if state["pages_done"] >= max_pages:
            state["capped"] = True
            atomic_write_json(state_path, state)
            break

        target_url = state["pending_url"]
        current = current_tab()
        if current.get("url") != target_url:
            goto_url(target_url)
        wait_for_load(timeout=20.0)
        time.sleep(0.3)

        challenge = js(CHALLENGE_JS)
        if challenge.get("challenge"):
            challenge_handoff(ctx, state_path, target_url, challenge)
        signal = login_signal(container)
        if signal:
            login_handoff(ctx, state_path, target_url, signal)

        found = wait_for_element(container, timeout=10.0)
        time.sleep(max(0.0, settle_ms / 1000.0))
        challenge = js(CHALLENGE_JS)
        if challenge.get("challenge"):
            challenge_handoff(ctx, state_path, target_url, challenge)
        signal = login_signal(container)
        if signal:
            login_handoff(ctx, state_path, target_url, signal)

        rows = js(EXTRACT_JS % (json.dumps(fields), json.dumps(container))) if found else []

        if rows and derive:
            for row in rows:
                for key, template in derive.items():
                    row[key] = re.sub(
                        r"\{([A-Za-z0-9_]+)\}",
                        lambda m: "" if row.get(m.group(1)) is None else str(row.get(m.group(1))),
                        template,
                    )

        if not rows:
            if state["pages_done"] == 0:
                finish(ctx, {
                    "status": "error",
                    "site": site_name,
                    "url": target_url,
                    "error": "no items matched on the first page; check listing.container/fields",
                    "output": str(out_dir),
                }, 1)
            if stop_on_empty:
                state["done"] = True
                state["pending_url"] = None
                state["waiting"] = None
                state["updated_at"] = utcnow()
                atomic_write_json(state_path, state)
                break

        new_rows = []
        excluded_rows = []
        missing_url = 0
        for row in rows:
            row.update({k: v for k, v in meta.items() if v is not None})
            reason = exclusion_reason(row, exclude_rules)
            if reason:
                excluded_rows.append(dict(ordered(row), exclude_reason=reason))
                continue
            key = row.get(key_field)
            if key is None:
                key = json.dumps(row, sort_keys=True)
            if str(key) in seen:
                continue
            url = str(row.get("job_url") or "").strip()
            if not url:
                missing_url += 1
                continue
            seen.add(str(key))
            new_rows.append({"job_url": url, "_key": str(key)})

        if rows and not new_rows and not excluded_rows and missing_url:
            if state["pages_done"] == 0:
                finish(ctx, {
                    "status": "error",
                    "site": site_name,
                    "url": target_url,
                    "error": "rows matched but none has a job_url; check listing.fields / derive",
                    "output": str(out_dir),
                }, 1)

        if excluded_rows:
            with excluded_path.open("a", encoding="utf-8") as fh:
                for row in excluded_rows:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            state["excluded"] += len(excluded_rows)
            excluded_this_run += len(excluded_rows)

        if new_rows:
            with items_path.open("a", encoding="utf-8") as fh:
                for row in new_rows:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            state["items"] += len(new_rows)
            added_this_run += len(new_rows)

        state["pages_done"] += 1
        pages_this_run += 1

        # Resolve the next page even at the cap, so a later run can resume.
        next_url = None
        if ptype == "next":
            next_url = js(NEXT_JS % json.dumps(pagination["selector"]))
        elif ptype == "auto":
            next_url = js(AUTO_NEXT_JS % json.dumps(auto_selectors))
        else:
            state["offset"] += offset_step
            state["page"] += 1
            values = dict(params)
            values.update({"offset": state["offset"], "page": state["page"]})
            next_url = siteconfig.render(site["start_url"], values, encode=True)

        state["pending_url"] = next_url
        state["done"] = next_url is None
        state["capped"] = bool(next_url) and state["pages_done"] >= max_pages
        state["updated_at"] = utcnow()
        atomic_write_json(state_path, state)

        if next_url is None or state["capped"] or not new_rows:
            break
        time.sleep(delay_s)

    exported = export_csv(items_path, csv_path) if items_path.exists() else 0
    status = "capped" if state.get("capped") else "done"

    finish(ctx, {
        "status": status,
        "site": site_name,
        "params": params,
        "pages_done": state["pages_done"],
        "pages_this_run": pages_this_run,
        "urls": state["items"],
        "urls_this_run": added_this_run,
        "excluded": state["excluded"],
        "excluded_this_run": excluded_this_run,
        "rows_in_csv": exported,
        "urls_jsonl": str(items_path),
        "urls_csv": str(csv_path),
        "resumed": resumed,
        "message": ("page cap reached; re-run to continue" if status == "capped"
                    else None),
    }, 0)


def run():
    ctx = {}
    try:
        main(ctx)
    except SystemExit:
        raise
    except BaseException:
        if ctx.get("manifest_path"):
            manifest = ctx.get("manifest") or {}
            manifest.update({
                "status": "error",
                "finished_at": utcnow(),
                "error": traceback.format_exc(limit=8),
            })
            try:
                atomic_write_json(ctx["manifest_path"], manifest)
            except Exception:
                pass
        try:
            tab_utils.cleanup_all(globals())
        except Exception:
            pass
        emit({"status": "error", "error": traceback.format_exc(limit=8)}, 1)


run()
