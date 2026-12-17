"""Shared config helpers: parameter defaults, template rendering, output paths."""

import datetime
import json
import re
import urllib.parse
from pathlib import Path


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def slugify(value, default="all"):
    text = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return text or default


def load_site(path):
    path = Path(path)
    site = json.loads(path.read_text(encoding="utf-8"))
    if not site.get("name"):
        site["name"] = path.stem
    return site


def merge_params(site, supplied):
    params = {}
    specs = site.get("params") or {}
    for key, spec in specs.items():
        if "default" in spec:
            params[key] = spec["default"]
    for key, value in (supplied or {}).items():
        if value is not None:
            params[key] = value
    missing = [
        key for key, spec in specs.items()
        if spec.get("required") and params.get(key) in (None, "")
    ]
    if missing:
        raise ValueError("missing required parameter(s): " + ", ".join(missing))
    return params


def derived_values(site, params):
    values = dict(params)
    values.update({
        "site": site.get("name", ""),
        "query_slug": slugify(params.get("query"), "query"),
        "location_slug": slugify(params.get("location"), "location"),
    })
    return values


def render(template, values, encode=False):
    """Replace {name} placeholders. encode=True URL-encodes the values."""
    def replace(match):
        key = match.group(1)
        if key not in values or values[key] is None:
            return ""
        value = str(values[key])
        return urllib.parse.quote_plus(value) if encode else value
    return re.sub(r"\{([A-Za-z0-9_]+)\}", replace, template)


def start_url(site, params):
    values = derived_values(site, params)
    pagination = site.get("pagination") or {}
    values.setdefault("offset", pagination.get("offset_start", 0))
    values.setdefault("page", 1)
    return render(site["start_url"], values, encode=True)


def output_dir(site, params, root):
    template = site.get(
        "output",
        "scrapes/{site}/{query_slug}-{location_slug}",
    )
    relative = render(template, derived_values(site, params))
    path = Path(relative)
    return path if path.is_absolute() else Path(root) / path
