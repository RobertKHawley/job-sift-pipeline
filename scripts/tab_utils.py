#!/usr/bin/env python3
"""Tab cleanup helpers used inside the browser-use Python harness.

Policy:
- only tabs owned by this agent (`owner == "you"`) are ever closed;
- keep at most the one tab a human/next step needs, marked "handoff";
- close everything else when finished, cancelled, errored or falling back.

Usage inside browser-use:
    import sys; sys.path.insert(0, "scripts")
    import tab_utils
    print(tab_utils.mark_handoff(globals(), label="Example Retail Ltd — Store Manager"))
    print(tab_utils.cleanup_all(globals()))
    print(tab_utils.finish(globals()))
"""

from __future__ import annotations

import json
import re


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


def finish(helpers: dict) -> dict:
    """Terminal cleanup: close every tab owned by this worker (done/skipped/blocked)."""
    return cleanup_all(helpers)


def short_session_label(label: str, prefix: str = "R-", limit: int = 16) -> str:
    """Compact human-friendly label for the browser-use tab title marker (max 16 chars)."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", str(label or ""))
             if w.lower() not in {"the", "and", "ltd", "limited", "group", "llc", "inc",
                                  "for", "of", "to", "in", "at", "with", "a", "an",
                                  "apply", "application", "role", "job", "position"}]
    compact = "".join(words) or "Review"
    head = (prefix or "") + compact
    return head[:limit].rstrip("-") or "Review"


def _indicator_js(label: str, kind: str = "review") -> str:
    """JS that adds a high-contrast fixed banner, page outline and coloured favicon."""
    return r"""
(() => {
  try {
    const LABEL = __LABEL__;
    const KIND = __KIND__;
    const BANNER_ID = 'apply-handoff-indicator';
    const title = KIND === 'review' ? '✋ REVIEW NEEDED' : '❓ ACTION NEEDED';
    let el = document.getElementById(BANNER_ID);
    if (!el) {
      el = document.createElement('div');
      el.id = BANNER_ID;
      (document.documentElement || document.body).appendChild(el);
    }
    el.setAttribute('role', 'status');
    el.textContent = title + ' · ' + LABEL + ' · Check this tab, then reply done';
    el.style.cssText = [
      'position:fixed', 'top:10px', 'left:50%', 'transform:translateX(-50%)',
      'z-index:2147483647', 'background:#b45309', 'color:#ffffff',
      'padding:8px 14px', 'border-radius:8px',
      'font:600 13px/1.3 system-ui,-apple-system,sans-serif',
      'box-shadow:0 2px 12px rgba(0,0,0,0.45)', 'pointer-events:none',
      'max-width:90vw', 'white-space:normal', 'text-align:center'
    ].map(p => p + '!important').join(';');
    try { document.documentElement.style.setProperty('outline', '3px solid #b45309', 'important'); } catch (e) {}
    try {
      const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">' +
        '<circle cx="32" cy="32" r="30" fill="#b45309"/>' +
        '<text x="32" y="44" font-size="40" text-anchor="middle" fill="#ffffff" font-family="sans-serif">!</text></svg>';
      let link = document.querySelector('link[rel~="icon"]');
      if (!link) {
        link = document.createElement('link');
        link.rel = 'icon';
        (document.head || document.documentElement).appendChild(link);
      }
      link.type = 'image/svg+xml';
      link.href = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    } catch (e) {}
  } catch (e) {}
})()
""".replace("__LABEL__", json.dumps(str(label or "Application"))).replace(
        "__KIND__", json.dumps(str(kind or "review")))


def inject_indicator(helpers: dict, tab_id: str | None, label: str, kind: str = "review") -> bool:
    """Inject the on-page handoff banner/favicon into `tab_id`; best effort."""
    js = helpers.get("js")
    if not js or not tab_id:
        return False
    expression = _indicator_js(label, kind)
    try:
        try:
            js(expression, target_id=tab_id)
        except TypeError:
            js(expression)
        return True
    except Exception:
        return False


def mark_handoff(helpers: dict, keep=None, label: str = "",
                 mark: str = "handoff", kind: str = "review") -> dict:
    """Keep one own tab for the human, close other own tabs, and make it obvious.

    - closes every other own tab (never user/other-agent tabs);
    - marks the kept tab `handoff`;
    - sets a short session name for the tab title marker;
    - injects an in-page banner + coloured favicon indicating review is needed.
    """
    own = own_tabs(helpers)
    if not own:
        return {"closed": 0, "kept": 0, "tab_id": None, "indicator": False}
    own_ids = [_target_id(tab) for tab in own]
    keep_id = _target_id(keep) if keep is not None else None
    if keep_id not in own_ids:
        current = current_tab_id(helpers)
        keep_id = current if current in own_ids else own_ids[-1]
    result = cleanup(helpers, keep=keep_id, mark_kept=mark)
    named = None
    name_session = helpers.get("name_session")
    if name_session and label:
        try:
            named = name_session(short_session_label(label))
        except Exception:
            named = None
    indicated = inject_indicator(helpers, keep_id, label, kind=kind)
    result.update({"tab_id": keep_id, "indicator": indicated})
    if named:
        result["session_name"] = named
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
