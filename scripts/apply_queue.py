#!/usr/bin/env python3
"""Persistent queue of accepted URLs for the apply stage.

Lets the orchestrator resume after restarts and supports bounded concurrent
workers. Stored at `.apply/apply-queue.json` and protected by the shared
`.apply/.state.lock`.

Commands:
    python3 scripts/apply_queue.py init --run-id <id> --urls-file <path>
    python3 scripts/apply_queue.py list [--status pending]
    python3 scripts/apply_queue.py claim --slot 1
    python3 scripts/apply_queue.py update --url <url> --status applied \
        [--slot 1] [--reason ...] [--tracker-row 46]
    python3 scripts/apply_queue.py status
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import apply_tracker  # noqa: E402
import paths  # noqa: E402
import state_lock  # noqa: E402

STATUSES = ("pending", "in_progress", "waiting_human", "done", "skipped", "blocked", "duplicate")


def _load_unlocked() -> dict:
    try:
        data = json.loads(paths.APPLY_QUEUE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("items", [])
    return data


def _save_unlocked(data: dict) -> None:
    paths.ensure_apply()
    tmp = paths.APPLY_QUEUE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(paths.APPLY_QUEUE_PATH)


def _key(url: str) -> str:
    return apply_tracker.normalize_url(url)


def init_queue(run_id: str, urls_file: str) -> dict:
    source = Path(urls_file).expanduser()
    if not source.is_absolute():
        source = paths.ROOT / source
    lines = []
    if source.is_file():
        for raw in source.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and line.lower() not in ("url", "job_url") and not line.startswith("#"):
                lines.append(line)
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
        if data.get("run_id") != run_id or not data.get("items"):
            data = {"run_id": run_id, "created_at": paths.now(), "items": []}
            for url in lines:
                data["items"].append({
                    "url": url,
                    "key": _key(url),
                    "status": "pending",
                    "slot": "",
                    "reason": "",
                    "tracker_row": "",
                    "updated_at": paths.now(),
                })
        _save_unlocked(data)
    return {"status": "initialised", "run_id": data.get("run_id"),
            "count": len(data["items"]),
            "pending": sum(1 for item in data["items"] if item.get("status") == "pending")}


def list_items(status: str | None = None) -> dict:
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
    items = data.get("items") or []
    if status:
        items = [item for item in items if item.get("status") == status]
    return {"run_id": data.get("run_id"), "count": len(items),
            "pending": sum(1 for item in data.get("items") or [] if item.get("status") == "pending"),
            "items": items}


def claim_next(slot: str = "1") -> dict:
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
        items = data.get("items") or []
        target = next((item for item in items if item.get("status") == "pending"), None)
        if target is None:
            return {"status": "empty", "item": None}
        # Duplicate preflight against tracker before claiming.
        if any(row.get("status") in ("prepared", "applied") for row in
               apply_tracker.find_duplicates(url=target.get("url", ""))):
            target["status"] = "duplicate"
            target["reason"] = "url already in tracker"
            target["updated_at"] = paths.now()
            _save_unlocked(data)
            return {"status": "duplicate", "item": target}
        target["status"] = "in_progress"
        target["slot"] = str(slot)
        target["updated_at"] = paths.now()
        _save_unlocked(data)
    return {"status": "claimed", "item": target}


def update_item(url: str, status: str, *, slot: str | None = None,
                reason: str = "", tracker_row: str = "") -> dict:
    if status not in STATUSES:
        raise ValueError("status must be one of: %s" % ", ".join(STATUSES))
    key = _key(url)
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
        target = next((item for item in data.get("items") or []
                       if item.get("key") == key or _key(item.get("url", "")) == key), None)
        if target is None:
            return {"status": "not_found", "url": url}
        target["status"] = status
        if slot:
            target["slot"] = str(slot)
        if reason:
            target["reason"] = reason
        if tracker_row:
            target["tracker_row"] = str(tracker_row)
        target["updated_at"] = paths.now()
        _save_unlocked(data)
    return {"status": "updated", "item": target}


def queue_status() -> dict:
    with state_lock.lock(paths.APPLY_HOME):
        data = _load_unlocked()
    items = data.get("items") or []
    counts = {}
    for item in items:
        status = str(item.get("status") or "pending")
        counts[status] = counts.get(status, 0) + 1
    return {"run_id": data.get("run_id"), "total": len(items), "counts": counts}


def main() -> int:
    parser = argparse.ArgumentParser(description="Persistent apply queue.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--run-id", required=True)
    p_init.add_argument("--urls-file", required=True)
    p_init.set_defaults(func=lambda a: print(json.dumps(init_queue(a.run_id, a.urls_file), indent=2)))

    p_list = sub.add_parser("list")
    p_list.add_argument("--status")
    p_list.set_defaults(func=lambda a: print(json.dumps(list_items(a.status), indent=2)))

    p_claim = sub.add_parser("claim")
    p_claim.add_argument("--slot", default="1")
    p_claim.set_defaults(func=lambda a: print(json.dumps(claim_next(a.slot), indent=2)))

    p_upd = sub.add_parser("update")
    p_upd.add_argument("--url", required=True)
    p_upd.add_argument("--status", required=True, choices=list(STATUSES))
    p_upd.add_argument("--slot")
    p_upd.add_argument("--reason", default="")
    p_upd.add_argument("--tracker-row", default="")
    p_upd.set_defaults(func=lambda a: print(json.dumps(update_item(
        a.url, a.status, slot=a.slot, reason=a.reason, tracker_row=a.tracker_row
    ), indent=2)))

    sub.add_parser("status", help="counts by status").set_defaults(
        func=lambda a: print(json.dumps(queue_status(), indent=2)))

    args = parser.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
