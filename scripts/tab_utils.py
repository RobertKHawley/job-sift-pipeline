#!/usr/bin/env python3
"""Tab cleanup helpers used inside the browser-use Python harness.

Policy:
- only tabs owned by this agent (`owner == "you"`) are ever closed;
- keep at most the one tab a human/next step needs, marked "handoff";
- close everything else when finished, cancelled, errored or falling back.

Usage inside browser-use:
    import sys; sys.path.insert(0, "scripts")
    import tab_utils
    print(tab_utils.cleanup(globals(), keep=None, mark_kept="handoff"))
    print(tab_utils.cleanup_all(globals()))
"""

from __future__ import annotations


def _target_id(tab):
    if isinstance(tab, dict):
        return tab.get("targetId") or tab.get("target_id") or tab.get("id")
    return tab if isinstance(tab, str) else None


def own_tabs(helpers: dict) -> list[dict]:
    list_tabs = helpers.get("list_tabs")
    if not list_tabs:
        return []
    try:
        tabs = list_tabs() or []
    except Exception:
        return []
    return [tab for tab in tabs if isinstance(tab, dict) and tab.get("owner") == "you"]


def own_tab_ids(helpers: dict) -> list[str]:
    return [tid for tid in (_target_id(tab) for tab in own_tabs(helpers)) if tid]


# Backwards-compatible private alias
_own_tabs = own_tabs


def _close(helpers: dict, tab):
    target = _target_id(tab)
    close_tab = helpers.get("close_tab")
    mark_tab = helpers.get("mark_tab")
    if mark_tab:
        try:
            mark_tab(tab if isinstance(tab, dict) else {"targetId": target}, None)
        except Exception:
            pass
    if close_tab:
        try:
            close_tab(tab if isinstance(tab, dict) else target)
            return True
        except Exception:
            pass
    return False


def current_tab_id(helpers: dict, fallback=None) -> str | None:
    current = helpers.get("current_tab")
    if current:
        try:
            return _target_id(current()) or fallback
        except Exception:
            pass
    return fallback


def cleanup(helpers: dict, keep=None, mark_kept: str | None = None) -> dict:
    """Close all own tabs except `keep` (tab dict or target id).

    A `keep` id that is not one of this agent's tabs is ignored safely: we fall
    back to the current own tab (or the last own tab) instead of closing newly
    opened tabs because of a stale/non-owned id.
    """
    keep_id = _target_id(keep) if keep is not None else None
    own = own_tabs(helpers)
    own_ids = [_target_id(tab) for tab in own]
    ignored_keep = False
    if keep_id is not None and keep_id not in own_ids:
        ignored_keep = True
        current = current_tab_id(helpers)
        if current in own_ids:
            keep_id = current
        elif own_ids:
            keep_id = own_ids[-1]
        else:
            keep_id = None
    closed = 0
    kept = 0
    mark_tab = helpers.get("mark_tab")
    for tab in own:
        tid = _target_id(tab)
        if keep_id is not None and tid == keep_id:
            kept += 1
            if mark_kept is not None and mark_tab:
                try:
                    mark_tab(tab, mark_kept)
                except Exception:
                    pass
            continue
        if _close(helpers, tab):
            closed += 1
    result = {"closed": closed, "kept": kept}
    if ignored_keep:
        result["keep_ignored"] = True
    return result


def cleanup_all(helpers: dict) -> dict:
    """Close every tab owned by this agent (including marked ones)."""
    result = cleanup(helpers, keep=None)
    # release_tabs is a safe fallback for any remaining own tabs.
    release = helpers.get("release_tabs")
    if release and result.get("closed", 0) == 0:
        try:
            release()
        except Exception:
            pass
    return result


def cleanup_before_new_tab(helpers: dict, timeout: float = 3.0) -> dict:
    """Close every own tab and WAIT until the browser confirms none remain.

    Call this immediately before opening a new tab so old tabs are fully gone
    before the new one is created. Only own tabs (`owner == "you"`) are closed.
    Returns `{closed, remaining}`; `remaining == 0` means cleanup finished.
    """
    import time
    closed_ids = set()
    deadline = time.time() + max(0.0, timeout)
    while True:
        own = own_tabs(helpers)
        if not own:
            return {"closed": len(closed_ids), "remaining": 0}
        for tab in own:
            tid = _target_id(tab)
            if _close(helpers, tab) and tid:
                closed_ids.add(tid)
        own = own_tabs(helpers)
        if not own:
            return {"closed": len(closed_ids), "remaining": 0}
        # Retry stragglers via raw CDP close if available, then poll.
        cdp = helpers.get("cdp")
        if cdp:
            for tab in own:
                tid = _target_id(tab)
                try:
                    cdp("Target.closeTarget", targetId=tid)
                    if tid:
                        closed_ids.add(tid)
                except Exception:
                    pass
            own = own_tabs(helpers)
            if not own:
                return {"closed": len(closed_ids), "remaining": 0}
        if time.time() >= deadline:
            return {"closed": len(closed_ids), "remaining": len(own)}
        time.sleep(0.1)
