#!/usr/bin/env python3
"""Cross-process lock for shared `.apply` state files.

Multiple job-administrator workers may run concurrently (bounded by
`applications.max_concurrent`). All read-modify-write operations on
`answers.yml`, `tracker.tsv`, `applications-queue.json`, preferences/context
exports and the credentials vault take this lock so updates are serialized.
"""

from __future__ import annotations

import contextlib
import fcntl
from pathlib import Path

_LOCK_RELATIVE = ".state.lock"


@contextlib.contextmanager
def lock(apply_home: Path, timeout: float | None = None):
    """Exclusive flock on `<apply_home>/.state.lock` (re-entrant per fd not needed)."""
    apply_home = Path(apply_home)
    apply_home.mkdir(parents=True, exist_ok=True)
    path = apply_home / _LOCK_RELATIVE
    handle = path.open("a+", encoding="utf-8")
    try:
        # fcntl.flock blocks by default; timeout is accepted for API parity and
        # currently only used by callers that pass non-blocking retries.
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield path
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
