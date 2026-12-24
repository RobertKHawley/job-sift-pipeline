#!/usr/bin/env python3
"""Deterministic helpers around the human-configured URL Sifter extension.

The extension owns screening configuration and runs; this module only:

    prepare  validate + dedupe a URL dataset into runs/<id>/dataset.csv
    extract  parse the extension's exported results (TSV/CSV/JSON, v0.1.0+
             JSON v2 and legacy formats) into accepted URLs only

It never reads, writes or validates presets, checks, expressions or extension
settings.

    python3 scripts/sifter.py prepare --dataset runs/<id>/urls.csv --run-id <id>
    python3 scripts/sifter.py extract --export ~/Downloads/url-screening-2026-01-01.tsv --run-id <id>
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402

URL_NAMES = ("__url", "__visited_url", "job_url", "url", "link", "href",
             "posting_url", "job url", "apply_url")
STATUS_NAMES = ("__status", "__status_label", "status", "outcome", "result", "decision")
TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
            "gclid", "fbclid", "ref", "source"}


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


def valid_url(value: str) -> bool:
    text = str(value or "").strip()
    return text.startswith(("http://", "https://")) and bool(urlsplit(text).netloc)


def read_table(path: Path) -> tuple[list[str], list[dict]]:
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    first = lines[0] if lines else ""
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if isinstance(data, dict):
            columns = data.get("columns")
            rows = data.get("rows")
            if isinstance(columns, list) and isinstance(rows, list):
                parsed = []
                for row in rows:
                    if isinstance(row, dict):
                        parsed.append({str(k): "" if v is None else str(v)
                                       for k, v in row.items()})
                    elif isinstance(row, list):
                        parsed.append({str(columns[i]): "" if i >= len(row) or row[i] is None
                                       else str(row[i]) for i in range(len(columns))})
                header = [str(c) for c in columns]
                return header, parsed
        if isinstance(data, list) and data and isinstance(data[0], dict):
            rows = [{str(k): "" if v is None else str(v) for k, v in row.items()}
                    for row in data if isinstance(row, dict)]
            header = list(rows[0].keys()) if rows else []
            return header, rows
        raise ValueError("unsupported JSON shape in %s" % path)
    delimiter = "\t" if path.suffix.lower() == ".tsv" or "\t" in first else ","
    rows = list(csv.DictReader(lines, delimiter=delimiter))
    header = list(rows[0].keys()) if rows else []
    if not header:
        reader = csv.reader(lines, delimiter=delimiter)
        header = next(reader, [])
    return header, rows


def find_column(header: list[str], names: tuple[str, ...]) -> str | None:
    by_name = {str(h).strip().lower(): h for h in header}
    for name in names:
        if name in by_name:
            return by_name[name]
    return None


def find_url_column(header: list[str], rows: list[dict]) -> str | None:
    found = find_column(header, URL_NAMES)
    if found:
        return found
    for column in header:
        values = [str(row.get(column) or "").strip() for row in rows]
        http = sum(1 for value in values if value.startswith(("http://", "https://")))
        if values and http >= max(1, len(values) // 2):
            return column
    return None


# --- prepare ----------------------------------------------------------------

def cmd_prepare(args) -> int:
    try:
        run_dir = paths.ensure_run(args.run_id)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2

    source = Path(args.dataset).expanduser()
    if not source.is_absolute():
        source = (paths.ROOT / source).resolve()
    if not source.is_file():
        print(json.dumps({"status": "blocked", "reason": "no dataset at %s" % source}, indent=2))
        return 2

    try:
        header, rows = read_table(source)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, indent=2))
        return 2
    if not rows:
        print(json.dumps({"status": "blocked", "reason": "no rows in %s" % source}, indent=2))
        return 2

    url_column = (find_column(header, (args.url_column.strip().lower(),))
                  if args.url_column else None) or args.url_column or find_url_column(header, rows)
    if not url_column:
        print(json.dumps({
            "status": "blocked",
            "reason": "no URL column: expected one of %s, or pass --url-column"
                      % ", ".join(URL_NAMES),
        }, indent=2))
        return 2

    invalid, duplicates, seen = [], 0, set()
    urls = []
    for index, row in enumerate(rows, 2):
        url = str(row.get(url_column) or "").strip()
        if not valid_url(url):
            invalid.append({"line": index, "value": url[:120]})
            continue
        key = normalize_url(url)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        urls.append(url)
    if invalid and not args.allow_missing:
        print(json.dumps({
            "status": "blocked",
            "reason": "%d row(s) have no http(s) URL; fix them or pass --allow-missing"
                      % len(invalid),
            "invalid": invalid[:10],
        }, indent=2))
        return 2
    if not urls:
        print(json.dumps({"status": "blocked", "reason": "no valid URLs left"}, indent=2))
        return 2

    dataset = run_dir / "dataset.csv"
    with dataset.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["job_url"])
        writer.writeheader()
        for url in urls:
            writer.writerow({"job_url": url})

    manifest = {
        "run_id": args.run_id,
        "prepared_at": paths.now(),
        "source": str(source),
        "url_column": url_column,
        "rows_in": len(rows),
        "rows_out": len(urls),
        "duplicates": duplicates,
        "invalid": len(invalid),
        "dataset": str(dataset),
    }
    (run_dir / "dataset-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                                   encoding="utf-8")
    print(json.dumps({
        "status": "prepared",
        **manifest,
        "next": "import dataset.csv into URL Sifter (Data tab), choose job_url as the URL "
                "column, run screening, export results, then run sifter.py extract",
    }, indent=2))
    return 0


# --- extract ----------------------------------------------------------------

def _json_v2_export(data: dict) -> tuple[list[str], list[dict]] | None:
    """Parse URL Sifter JSON export v2 (rows with nested data/status)."""
    rows = data.get("rows")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    if not rows or not any(isinstance(row.get("data"), dict) for row in rows):
        return None
    if data.get("app") != "url-sifter" and not any("status" in row for row in rows):
        return None
    columns = [str(c) for c in (data.get("columns") or [])]
    if not columns:
        for row in rows:
            if isinstance(row.get("data"), dict):
                columns = [str(c) for c in row["data"].keys()]
                break
    plain_names = tuple(name for name in URL_NAMES if not name.startswith("__"))
    url_col = find_column(columns, plain_names)
    parsed = []
    for row in rows:
        nested = row.get("data") if isinstance(row.get("data"), dict) else {}
        flat = {str(col): "" if nested.get(col) is None else str(nested.get(col))
                for col in columns}
        status = row.get("status")
        if status is None:
            page = row.get("page") if isinstance(row.get("page"), dict) else {}
            prefilter = row.get("prefilter") if isinstance(row.get("prefilter"), dict) else {}
            status = page.get("status") or prefilter.get("status") or ""
        flat["__status"] = "" if status is None else str(status)
        url = flat.get(url_col, "") if url_col else ""
        if not url:
            page = row.get("page") if isinstance(row.get("page"), dict) else {}
            url = str(page.get("visitedUrl") or "")
        flat["__url"] = url
        parsed.append(flat)
    if not url_col:
        for col in columns:
            values = [row.get(col, "") for row in parsed]
            http = sum(1 for value in values if value.startswith(("http://", "https://")))
            if values and http >= max(1, len(values) // 2):
                url_col = col
                break
        if url_col:
            for row in parsed:
                if not row.get("__url"):
                    row["__url"] = row.get(url_col, "")
    header = columns + [name for name in ("__status", "__url")
                        if name not in columns]
    return header, parsed


def read_export(path: Path) -> tuple[list[str], list[dict]]:
    if path.suffix.lower() == ".json":
        text = path.read_text(encoding="utf-8-sig")
        data = json.loads(text)
        if isinstance(data, dict):
            parsed = _json_v2_export(data)
            if parsed is not None:
                return parsed
    return read_table(path)


def status_of(row: dict, header: list[str]) -> str:
    column = find_column(header, STATUS_NAMES)
    if not column:
        return "unknown"
    value = str(row.get(column) or "").strip().lower()
    normalized = re.sub(r"[\s-]+", "_", value)
    mapping = {
        "matched": "matched", "match": "matched",
        "skipped": "skipped", "skip": "skipped",
        "filtered_out": "skipped", "filtered": "skipped",
        "duplicate_url": "skipped", "invalid_url": "skipped", "no_url": "skipped",
        "blocked": "blocked", "site_interrupted": "blocked",
        "error": "blocked", "page_error": "blocked",
    }
    if normalized in mapping:
        return mapping[normalized]
    if value.startswith("match"):
        return "matched"
    if value.startswith("skip") or value.startswith("filter"):
        return "skipped"
    if value.startswith(("error", "block")) or value.startswith("site interrupted"):
        return "blocked"
    return "unknown"


def cmd_extract(args) -> int:
    try:
        run_dir = paths.ensure_run(args.run_id)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2

    export = Path(args.export).expanduser()
    if not export.is_absolute():
        candidate = (Path.cwd() / export)
        export = candidate.resolve() if candidate.is_file() else export.resolve()
    if not export.is_file():
        print(json.dumps({"status": "blocked",
                          "reason": "no export file at %s" % export}, indent=2))
        return 2
    try:
        header, rows = read_export(export)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, indent=2))
        return 2
    if not rows:
        print(json.dumps({"status": "blocked",
                          "reason": "export has no rows: %s" % export}, indent=2))
        return 2

    status_col = find_column(header, STATUS_NAMES)
    if not status_col:
        print(json.dumps({
            "status": "blocked",
            "reason": "export has no status column; export results from URL Sifter again",
            "columns": header[:30],
        }, indent=2))
        return 2
    url_col = (find_column(header, (args.url_column.strip().lower(),))
               if args.url_column else None) or args.url_column or find_column(header, URL_NAMES)
    if not url_col:
        print(json.dumps({
            "status": "blocked",
            "reason": "export has no URL column",
            "columns": header[:30],
        }, indent=2))
        return 2

    statuses = [status_of(row, header) for row in rows]
    counts = {name: statuses.count(name) for name in ("matched", "skipped", "blocked", "unknown")}
    accepted, seen = [], set()
    for row, status in zip(rows, statuses):
        if status != "matched":
            continue
        url = str(row.get(url_col) or "").strip()
        if not url:
            continue
        key = normalize_url(url)
        if key in seen:
            continue
        seen.add(key)
        accepted.append(url)

    screen_dir = run_dir / "screen"
    screen_dir.mkdir(parents=True, exist_ok=True)
    copied = screen_dir / ("results" + (export.suffix.lower() or ".tsv"))
    copied.write_bytes(export.read_bytes())

    accepted_txt = run_dir / "accepted-urls.txt"
    accepted_txt.write_text("".join(url + "\n" for url in accepted), encoding="utf-8")
    accepted_csv = run_dir / "accepted-urls.csv"
    with accepted_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["job_url"])
        writer.writeheader()
        for url in accepted:
            writer.writerow({"job_url": url})

    summary = {
        "run_id": args.run_id,
        "extracted_at": paths.now(),
        "export": str(export),
        "results": str(copied),
        "rows": len(rows),
        "counts": counts,
        "accepted": len(accepted),
        "accepted_urls": accepted,
        "accepted_urls_file": str(accepted_txt),
        "accepted_urls_csv": str(accepted_csv),
    }
    (screen_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n",
                                             encoding="utf-8")
    print(json.dumps({"status": "extracted", **summary}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="URL Sifter dataset and result helpers.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_prepare = sub.add_parser("prepare", help="validate/dedupe dataset for extension import")
    p_prepare.add_argument("--dataset", required=True)
    p_prepare.add_argument("--run-id", required=True)
    p_prepare.add_argument("--url-column")
    p_prepare.add_argument("--allow-missing", action="store_true")
    p_prepare.set_defaults(func=cmd_prepare)

    p_extract = sub.add_parser("extract", help="extract accepted URLs from an extension export")
    p_extract.add_argument("--export", required=True)
    p_extract.add_argument("--run-id", required=True)
    p_extract.add_argument("--url-column")
    p_extract.set_defaults(func=cmd_extract)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
