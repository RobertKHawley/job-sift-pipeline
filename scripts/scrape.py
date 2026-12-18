#!/usr/bin/env python3
"""Collect job-detail URLs from paginated job boards.

One run directory holds one or many searches/sites/URLs:

    python3 scripts/scrape.py init --label admin-london
    python3 scripts/scrape.py list
    python3 scripts/scrape.py run indeed-uk --run-id <id> --query admin --location London
    python3 scripts/scrape.py run totaljobs --run-id <id> --query admin --location london
    python3 scripts/scrape.py merge --run-id <id> --extra-url https://example.com/job/1

`run` drives the deterministic browser-use loop in runner.py and writes
URL-only `urls.jsonl`/`urls.csv` under the run directory. Re-running the same
command resumes from the checkpoint. Exit codes: 0 done/capped, 1 error,
2 waiting for a human (log in / solve a challenge in the visible browser, then
re-run the same command), 4 needs setup/confirmation.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402
import siteconfig  # noqa: E402

RUNNER = HERE / "runner.py"
TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
            "gclid", "fbclid", "ref", "source"}


def slugify(value: str, default: str = "run") -> str:
    text = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return text or default


def cdp_reachable(url: str) -> bool:
    from urllib.parse import urlparse
    parsed = urlparse(url if "://" in url else "http://" + url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except OSError:
        return False


def normalize_url(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in TRACKING]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path,
                       urlencode(query), ""))


def resolve_site(name_or_path: str, config: dict) -> tuple[Path | None, bool]:
    """Return (site config path, shipped). Searches .sift/sites then shipped."""
    candidate = name_or_path.strip()
    if "/" in candidate or candidate.endswith(".json"):
        path = Path(candidate).expanduser()
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        return (path if path.is_file() else None), False
    for directory in paths.sites_dirs(config):
        path = directory / (candidate + ".json")
        if path.is_file():
            shipped = False
            try:
                path.resolve().relative_to(paths.SITES_SHIPPED_DIR.resolve())
                shipped = True
            except ValueError:
                shipped = False
            return path, shipped
    return None, False


def list_sites(config: dict) -> int:
    seen = set()
    rows = []
    for directory in paths.sites_dirs(config):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            if path.stem in seen:
                continue
            seen.add(path.stem)
            source = "shipped" if directory == paths.SITES_SHIPPED_DIR else "local"
            try:
                site = siteconfig.load_site(path)
            except Exception as exc:  # noqa: BLE001
                rows.append({"name": path.stem, "source": source,
                             "description": "INVALID: %s" % exc})
                continue
            specs = site.get("params") or {}
            rows.append({
                "name": site.get("name", path.stem),
                "path": str(path),
                "source": source,
                "description": site.get("description", ""),
                "required_params": [k for k, v in specs.items() if v.get("required")],
                "defaults": {k: v["default"] for k, v in specs.items() if "default" in v},
            })
    print(json.dumps({"status": "ok", "sites": rows}, indent=2))
    return 0


def cmd_init(args) -> int:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_id = args.run_id or ("%s-%s" % (stamp, slugify(args.label)))
    try:
        run_dir = paths.ensure_run(run_id)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": run_id,
        "label": args.label or "",
        "created_at": paths.now(),
    }, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": "initialised",
        "run_id": run_id,
        "run_dir": str(run_dir),
    }, indent=2))
    return 0


def parse_params(args) -> dict:
    params = {}
    for name in ("query", "location", "radius", "sort"):
        value = getattr(args, name)
        if value is not None:
            params[name] = value
    for item in args.param or []:
        if "=" not in item:
            raise SystemExit("--param expects KEY=VALUE, got %r" % item)
        key, value = item.split("=", 1)
        params[key.strip()] = value
    return params


def cmd_run(args) -> int:
    config, _ = paths.load_config(strict=False)
    try:
        run_dir = paths.ensure_run(args.run_id)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2

    site_path, shipped = resolve_site(args.site, config)
    if site_path is None:
        print(json.dumps({
            "status": "error",
            "error": "no site config named %r; run `python3 scripts/scrape.py list` "
                     "or create .sift/sites/%s.json" % (args.site, slugify(args.site)),
        }, indent=2))
        return 1

    if not shipped and not args.accept_new_site and not args.dry_run:
        try:
            shown = str(site_path.resolve().relative_to(paths.ROOT.resolve()))
        except ValueError:
            shown = str(site_path)
        print(json.dumps({
            "status": "needs_confirmation",
            "site": str(site_path),
            "reason": "site config does not ship with the repo",
            "hint": "show the config to the user; after approval rerun the same command "
                    "with --accept-new-site",
            "display_path": shown,
        }, indent=2))
        return 4

    site = siteconfig.load_site(site_path)
    try:
        params = siteconfig.merge_params(site, parse_params(args))
    except ValueError as exc:
        raise SystemExit(str(exc))

    url = siteconfig.start_url(site, params)
    out_dir = siteconfig.output_dir(site, params, run_dir)
    if args.dry_run:
        print(json.dumps({
            "status": "dry-run",
            "site": site["name"],
            "params": params,
            "start_url": url,
            "output": str(out_dir),
            "run_dir": str(run_dir),
            "pagination": site.get("pagination", {}).get("type", "url"),
        }, indent=2))
        return 0

    # Hard gate: a confirmed, live browser selected through scripts/browser.py.
    cdp = paths.selected_cdp(config)
    state = paths.load_browser_state() or {}
    if not cdp or not state.get("confirmed_at"):
        print(json.dumps({
            "status": "needs_setup",
            "missing": ["browser"],
            "reason": "no confirmed browser; run the job-setup flow first",
            "next": "python3 scripts/browser.py start && python3 scripts/browser.py open "
                    "&& python3 scripts/browser.py confirm",
        }, indent=2))
        return 4
    if not cdp_reachable(cdp):
        print(json.dumps({
            "status": "needs_setup",
            "missing": ["browser"],
            "cdp_url": cdp,
            "reason": "the confirmed browser is not answering",
            "next": "python3 scripts/browser.py start (or scan/use/open/confirm)",
        }, indent=2))
        return 4

    browser_use = shutil.which("browser-use")
    if not browser_use:
        print(json.dumps({
            "status": "needs_setup",
            "missing": ["browser-use"],
            "next": "uv tool install browser-use==1.0.12",
        }, indent=2))
        return 4

    paths.ensure_home()
    env = dict(os.environ)
    env["SCRAPE_ROOT"] = str(run_dir)
    env["SCRAPE_SCRIPTS"] = str(HERE)
    env["SCRAPE_SITE"] = str(site_path.resolve())
    env["SCRAPE_PARAMS"] = json.dumps(params, ensure_ascii=False)
    env["BU_NAME"] = "job-sift-pipeline"
    env["BH_OWNER"] = "job-scraper"
    env["BU_CDP_URL"] = cdp
    if args.reset:
        env["SCRAPE_RESET"] = "1"
    if args.max_pages is not None:
        env["SCRAPE_MAX_PAGES"] = str(args.max_pages)

    code = 'exec(compile(open(%r).read(), %r, "exec"), globals())' % (
        str(RUNNER), str(RUNNER),
    )
    proc = subprocess.run(
        [browser_use],
        input=code,
        text=True,
        cwd=str(paths.ROOT),
        env=env,
    )
    return proc.returncode


def cmd_merge(args) -> int:
    try:
        run_dir = paths.ensure_run(args.run_id)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2

    sources = []
    raw_urls = []
    for path in sorted(run_dir.rglob("urls.jsonl")):
        count = 0
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    url = str(row.get("job_url") or "").strip()
                    if url:
                        raw_urls.append(url)
                        count += 1
        except OSError:
            continue
        sources.append({"file": str(path.relative_to(run_dir)), "urls": count})

    extra = list(args.extra_url or [])
    if args.extra_urls_file:
        extra_path = Path(args.extra_urls_file).expanduser()
        if not extra_path.is_absolute():
            extra_path = paths.ROOT / extra_path
        if not extra_path.is_file():
            print(json.dumps({"status": "error",
                              "error": "no extra urls file at %s" % extra_path}, indent=2))
            return 2
        for line in extra_path.read_text(encoding="utf-8").splitlines():
            value = line.strip()
            if value and not value.startswith("#"):
                extra.append(value)
    raw_urls.extend(extra)

    unique = []
    seen = set()
    duplicates = 0
    invalid = 0
    for url in raw_urls:
        key = normalize_url(url)
        if not key.startswith(("http://", "https://")):
            invalid += 1
            continue
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        unique.append(url)

    csv_path = run_dir / "urls.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["job_url"])
        writer.writeheader()
        for url in unique:
            writer.writerow({"job_url": url})

    manifest = {
        "run_id": args.run_id,
        "merged_at": paths.now(),
        "urls_csv": str(csv_path),
        "count": len(unique),
        "duplicates": duplicates,
        "invalid": invalid,
        "extra_urls_added": len(extra),
        "sources": sources,
    }
    (run_dir / "urls-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                               encoding="utf-8")
    print(json.dumps({"status": "merged", **manifest}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect job-detail URLs from job boards.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="list available per-site configs")
    p_list.set_defaults(func=lambda args: list_sites(paths.load_config(strict=False)[0]))

    p_init = sub.add_parser("init", help="create a run directory")
    p_init.add_argument("--label", help="short label for the run")
    p_init.add_argument("--run-id", help="explicit run id (default: timestamp + label)")
    p_init.set_defaults(func=cmd_init)

    p_run = sub.add_parser("run", help="run one site search into a run directory")
    p_run.add_argument("site", help="site config name (from list) or path to a JSON config")
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--query")
    p_run.add_argument("--location")
    p_run.add_argument("--radius")
    p_run.add_argument("--sort")
    p_run.add_argument("--param", action="append", metavar="KEY=VALUE",
                       help="additional site parameter (repeatable)")
    p_run.add_argument("--max-pages", type=int)
    p_run.add_argument("--accept-new-site", action="store_true",
                       help="approve a local site config that is not shipped")
    p_run.add_argument("--reset", action="store_true",
                       help="discard the search checkpoint and start over")
    p_run.add_argument("--dry-run", action="store_true",
                       help="print the resolved URL and output directory only")
    p_run.set_defaults(func=cmd_run)

    p_merge = sub.add_parser("merge", help="merge search URLs + direct URLs into urls.csv")
    p_merge.add_argument("--run-id", required=True)
    p_merge.add_argument("--extra-url", action="append", help="direct job URL (repeatable)")
    p_merge.add_argument("--extra-urls-file",
                         help="text file with one direct job URL per line")
    p_merge.set_defaults(func=cmd_merge)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
