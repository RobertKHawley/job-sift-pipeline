#!/usr/bin/env python3
"""Find, select and prove the supervised browser.

    python3 browser.py scan                 # every DevTools endpoint that answers
    python3 browser.py use 9333             # select one; nothing is assumed
    python3 browser.py open [--port 9333]   # browser-use opens a visible check tab
    python3 browser.py focus                # raise the OS window, save a screenshot
    python3 browser.py confirm              # only after the person says they see it
    python3 browser.py decline              # they could not see it; try another

`scan` never starts a browser and never assumes 9222. `use` records a choice,
`open` proves browser-use can drive it, and `confirm` is the only thing that
turns the choice into the browser the task gate accepts. `open` and `confirm`
refuse when no desktop answers or when the endpoint is known to be on Xvfb:
reachable is not visible.

State lives in <home>/browser.json (confirmed) and <home>/browser-pending.json
(opened, not yet confirmed). health.json is written by doctor.py, not here.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import datetime
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

CHECK_TITLE = "job pipeline browser check"
CHECK_URL = ("data:text/html,<title>job pipeline browser check</title>"
             "<h1>job pipeline: browser check</h1>"
             "<p>If you can see this tab, the supervised browser is working. "
             "Return to the agent and say yes.</p>")
CLEANUP_PROGRAM = (
    "closed = 0\n"
    "for t in list_tabs():\n"
    "    title = t.get('title') or ''\n"
    "    url = t.get('url') or ''\n"
    "    known_check = (title == " + repr(CHECK_TITLE) + ") or url.startswith("
    + repr("data:text/html,<title>job pipeline browser check") + ")\n"
    "    if t.get('owner') == 'you':\n"
    "        try:\n"
    "            mark_tab(t, None)\n"
    "        except Exception:\n"
    "            pass\n"
    "        try:\n"
    "            close_tab(t)\n"
    "            closed += 1\n"
    "        except Exception:\n"
    "            pass\n"
    "    elif known_check:\n"
    "        try:\n"
    "            cdp('Target.closeTarget', targetId=t.get('targetId'))\n"
    "            closed += 1\n"
    "        except Exception:\n"
    "            pass\n"
    "print('tabs-closed=%d' % closed)\n"
)
OPEN_PROGRAM = (
    "import time\n"
    "deadline = time.time() + 3.0\n"
    "while True:\n"
    "    targets = []\n"
    "    for t in list_tabs():\n"
    "        title = t.get('title') or ''\n"
    "        url = t.get('url') or ''\n"
    "        known_check = (title == " + repr(CHECK_TITLE) + ") or url.startswith("
    + repr("data:text/html,<title>job pipeline browser check") + ")\n"
    "        if t.get('owner') == 'you' or known_check:\n"
    "            targets.append(t)\n"
    "    if not targets:\n"
    "        break\n"
    "    for t in targets:\n"
    "        try:\n"
    "            if t.get('owner') == 'you':\n"
    "                mark_tab(t, None)\n"
    "                close_tab(t)\n"
    "            else:\n"
    "                cdp('Target.closeTarget', targetId=t.get('targetId'))\n"
    "        except Exception:\n"
    "            pass\n"
    "    time.sleep(0.1)\n"
    "    if time.time() >= deadline:\n"
    "        break\n"
    "left = [t for t in list_tabs() if (t.get('owner') == 'you' or (t.get('title') or '') == "
    + repr(CHECK_TITLE) + " or (t.get('url') or '').startswith("
    + repr("data:text/html,<title>job pipeline browser check") + "))]\n"
    "if left:\n"
    "    raise RuntimeError('tab cleanup did not finish before opening check tab: %d left' % len(left))\n"
    "tab = new_tab(" + repr(CHECK_URL) + ")\n"
    "activate_tab(tab)\n"
    "print(page_info())\n"
)


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


# --- display: reachable is not visible -------------------------------------

def _connectable(path: str | None, abstract: bool = False, timeout: float = 0.4) -> bool:
    if not path:
        return False
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(("\0" + path) if abstract else path)
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _wayland_path(env) -> str | None:
    name = str(env.get("WAYLAND_DISPLAY") or "").strip()
    if not name:
        return None
    if name.startswith("/"):
        return name
    runtime = str(env.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid())
    return os.path.join(runtime, name)


def _x_display_number(display) -> str | None:
    display = str(display or "").strip()
    if display.startswith(":"):
        return display[1:].split(".")[0] or None
    if display.startswith("unix:"):
        return display[5:].split(".")[0] or None
    return None


def _x_connectable(number: str | None) -> bool:
    if not number:
        return False
    path = "/tmp/.X11-unix/X%s" % number
    return _connectable(path) or _connectable(path, abstract=True)


def xvfb_displays() -> set[str]:
    """Displays served by a local Xvfb: reachable, and invisible."""
    found: set[str] = set()
    try:
        pids = os.listdir("/proc")
    except OSError:
        return found
    for pid in pids:
        if not pid.isdigit():
            continue
        try:
            raw = Path("/proc", pid, "cmdline").read_bytes()
        except OSError:
            continue
        parts = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
        if not parts or os.path.basename(parts[0]) != "Xvfb":
            continue
        for part in parts:
            if part.startswith(":") and part[1:].split(".")[0].isdigit():
                found.add(part[1:].split(".")[0])
    return found


def _is_wsl(env) -> bool:
    if env.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text(
            encoding="utf-8", errors="replace").lower()
    except OSError:
        return False


def display_status(env=None, xvfb=None) -> dict:
    """Is there a desktop a person can actually see? No is a hard stop."""
    system = platform.system()
    if system in ("Darwin", "Windows"):
        return {"status": "ok", "kind": system.lower(),
                "detail": "%s desktop session" % system, "fix": "", "xvfb": []}
    env = dict(os.environ if env is None else env)
    xvfb = xvfb_displays() if xvfb is None else set(xvfb)
    wayland = _connectable(_wayland_path(env))
    number = _x_display_number(env.get("DISPLAY"))
    x11 = _x_connectable(number)
    if wayland:
        return {"status": "ok", "kind": "wayland",
                "detail": "Wayland %s" % env.get("WAYLAND_DISPLAY"), "fix": "",
                "xvfb": sorted(xvfb)}
    if x11 and number in xvfb:
        return {
            "status": "missing",
            "kind": "xvfb",
            "detail": "DISPLAY=:%s is Xvfb (headless): windows are drawn nowhere you can see"
                      % number,
            "fix": "start the browser on the real desktop, not under Xvfb/xvfb-run",
            "xvfb": sorted(xvfb),
        }
    if x11:
        return {"status": "ok", "kind": "x11",
                "detail": "X11 DISPLAY=%s" % env.get("DISPLAY"), "fix": "",
                "xvfb": sorted(xvfb)}
    if _is_wsl(env):
        return {
            "status": "missing",
            "kind": "wslg",
            "detail": "WSL has no working display: wayland-0 and :0 are not answering",
            "fix": "from Windows run `wsl --shutdown`, reopen the terminal; if it persists "
                   "run `wsl --update`, then reboot",
            "xvfb": sorted(xvfb),
        }
    return {
        "status": "missing",
        "kind": "none",
        "detail": "no connectable DISPLAY or WAYLAND_DISPLAY",
        "fix": "start a desktop session, or point DISPLAY/WAYLAND_DISPLAY at one you can see",
        "xvfb": sorted(xvfb),
    }


def _processes():
    try:
        pids = os.listdir("/proc")
    except OSError:
        return []
    out = []
    for pid in pids:
        if not pid.isdigit():
            continue
        try:
            raw = Path("/proc", pid, "cmdline").read_bytes()
        except OSError:
            continue
        cmd = " ".join(part.decode("utf-8", "replace")
                       for part in raw.split(b"\0") if part)
        if cmd:
            out.append((pid, cmd))
    return out


def _environ(pid: str) -> dict:
    try:
        raw = Path("/proc", pid, "environ").read_bytes()
    except OSError:
        return {}
    env = {}
    for item in raw.split(b"\0"):
        if b"=" in item:
            key, _, value = item.partition(b"=")
            env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return env


def _parent_map() -> dict[str, str]:
    parents = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            stat = Path("/proc", pid, "stat").read_text(encoding="utf-8",
                                                        errors="replace")
        except OSError:
            continue
        try:
            parents[pid] = stat.rsplit(")", 1)[1].split()[1]
        except (IndexError, ValueError):
            continue
    return parents


def _related_pids(pid: str, parents: dict[str, str]) -> list[str]:
    """Descendants only: an ancestor's DISPLAY belongs to the agent, not the browser."""
    children: dict[str, list[str]] = {}
    for child, parent in parents.items():
        children.setdefault(parent, []).append(child)
    found = []
    queue = [pid]
    seen = set()
    while queue and len(seen) < 200:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        found.append(current)
        queue.extend(children.get(current, []))
    return list(dict.fromkeys(found))


def browser_display_env(port: int | None) -> dict | None:
    """The environment of the browser process serving this port, when visible."""
    if not port:
        return None
    processes = dict(_processes())
    marker = "--remote-debugging-port=%d" % int(port)
    pids = [pid for pid, cmd in processes.items() if marker in cmd]
    if not pids:
        return None
    parents = _parent_map()
    related = []
    for pid in pids:
        related.extend(_related_pids(pid, parents))
    profiles = set()
    for pid in pids:
        profiles.update(re.findall(r"--user-data-dir=(\S+)", processes[pid]))
    for pid, cmd in processes.items():
        if any(profile in cmd for profile in profiles):
            related.append(pid)
    for pid in dict.fromkeys(related):
        env = _environ(pid)
        if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
            return env
    return None


# --- discovery --------------------------------------------------------------

def parse_ports(spec) -> list[int]:
    """'9222-9232,9333' -> [9222, ..., 9232, 9333]. Invalid tokens are ignored."""
    ports: list[int] = []
    for chunk in str(spec or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            start, _, end = chunk.partition("-")
            try:
                first, last = int(start), int(end)
            except ValueError:
                continue
            if first > last:
                first, last = last, first
            ports.extend(range(first, min(last, first + 200) + 1))
        else:
            try:
                ports.append(int(chunk))
            except ValueError:
                continue
    return list(dict.fromkeys(port for port in ports if 1 <= port <= 65535))


def _get_json(url: str, timeout: float):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read(200000).decode("utf-8", "replace"))
    except (urllib.error.URLError, ValueError, OSError):
        return None


def _pages(url: str, timeout: float) -> list[dict]:
    listing = _get_json(url.rstrip("/") + "/json/list", timeout) or []
    pages = []
    for item in listing:
        if isinstance(item, dict) and item.get("type") == "page":
            pages.append({
                "title": str(item.get("title") or ""),
                "url": str(item.get("url") or ""),
            })
    return pages


def probe(port: int, timeout: float = 0.35) -> dict | None:
    """One loopback port. Only a real DevTools endpoint counts."""
    base = "http://127.0.0.1:%d" % port
    version = _get_json(base + "/json/version", timeout)
    if not isinstance(version, dict) or not version.get("webSocketDebuggerUrl"):
        return None
    pages = _pages(base, timeout)
    return {
        "cdp_url": base,
        "port": port,
        "browser": str(version.get("Browser") or "Chromium"),
        "pages": pages[:6],
        "page_count": len(pages),
    }


def probe_url(url: str, timeout: float = 1.0) -> dict | None:
    base = str(url or "").strip().rstrip("/")
    if not base:
        return None
    if "://" not in base:
        base = "http://" + base
    version = _get_json(base + "/json/version", timeout)
    if not isinstance(version, dict) or not version.get("webSocketDebuggerUrl"):
        return None
    pages = _pages(base, timeout)
    return {
        "cdp_url": base,
        "port": urlparse(base).port,
        "browser": str(version.get("Browser") or "Chromium"),
        "pages": pages[:6],
        "page_count": len(pages),
    }


def _profile_port(config) -> int | None:
    active = profile_dir(config) / "DevToolsActivePort"
    try:
        return int(active.read_text(encoding="utf-8", errors="replace").splitlines()[0])
    except (OSError, ValueError, IndexError):
        return None


def discover(config) -> list[dict]:
    """Probe the configured endpoint, the profile's active port, then scan_ports."""
    pinned = str(config["browser"].get("cdp_url") or "").strip()
    ports = parse_ports(config["browser"].get("scan_ports") or
                        paths.DEFAULTS["browser"]["scan_ports"])
    sources = {}
    if pinned:
        parsed = urlparse(pinned if "://" in pinned else "http://" + pinned)
        if parsed.hostname in (None, "127.0.0.1", "localhost") and parsed.port:
            ports.insert(0, parsed.port)
            sources[parsed.port] = "config"
    profile_port = _profile_port(config)
    if profile_port:
        ports.insert(0, profile_port)
        sources.setdefault(profile_port, "profile")
    ports = list(dict.fromkeys(ports))
    if not ports:
        return []

    xvfb = xvfb_displays()

    def one(port):
        found = probe(port)
        if found:
            found["source"] = sources.get(port, "scan")
            env = browser_display_env(port)
            found["display"] = display_status(env, xvfb=xvfb)
            found["display_ok"] = found["display"]["status"] == "ok"
        return found

    workers = min(16, len(ports))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, ports))
    endpoints = [item for item in results if item]
    pinned_url = _endpoint_arg(pinned)
    if pinned_url and not any(item["cdp_url"].rstrip("/") == pinned_url
                              for item in endpoints):
        external = probe_url(pinned)
        if external:
            external["source"] = "config"
            endpoints.append(external)
    endpoints.sort(key=lambda item: item["port"] or 0)
    return endpoints


# --- state ------------------------------------------------------------------

def _write(path: Path, data: dict) -> None:
    paths.ensure_home()
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _pending() -> dict | None:
    path = paths.BROWSER_PENDING_PATH
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _endpoint_arg(value: str) -> str | None:
    value = str(value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return "http://127.0.0.1:%s" % value
    if "://" not in value:
        value = "http://" + value
    return value.rstrip("/")


def _target(config, args) -> tuple[str | None, list[dict]]:
    """An explicit endpoint, or the selected one. Never guesses among several."""
    if getattr(args, "url", None):
        return _endpoint_arg(args.url), []
    if getattr(args, "port", None):
        return _endpoint_arg(str(args.port)), []

    pinned = str(config["browser"].get("cdp_url") or "").strip()
    if pinned:
        return _endpoint_arg(pinned), []
    state = paths.load_browser_state() or {}
    if state.get("mode") == "cdp" and state.get("cdp_url"):
        return _endpoint_arg(state["cdp_url"]), []

    found = discover(config)
    if len(found) == 1:
        return found[0]["cdp_url"], found
    return None, found


# --- persistent browser -----------------------------------------------------

CANDIDATE_BROWSERS = (
    "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
    "brave-browser", "microsoft-edge", "microsoft-edge-stable",
)


def profile_dir(config) -> Path:
    raw = str(config["browser"].get("user_data_dir") or "").strip() or "browser-profile"
    return paths.resolve_home(raw)


def find_executable(config) -> str | None:
    explicit = str(config["browser"].get("executable") or "").strip()
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return str(candidate)
        return shutil.which(explicit)
    for name in CANDIDATE_BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return None


def _pinned_port(config) -> int | None:
    pinned = str(config["browser"].get("cdp_url") or "").strip()
    if not pinned:
        return None
    parsed = urlparse(pinned if "://" in pinned else "http://" + pinned)
    if parsed.hostname not in (None, "127.0.0.1", "localhost"):
        return None
    return parsed.port


def _port_free(port: int) -> bool:
    probe_socket = socket.socket()
    probe_socket.settimeout(0.3)
    try:
        probe_socket.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        probe_socket.close()


def choose_port(config, requested: int | None = None) -> int:
    pinned = _pinned_port(config)
    if requested and pinned and requested != pinned:
        raise ValueError("config.yml pins browser.cdp_url to port %s; use it or clear the "
                         "pin" % pinned)
    if requested:
        return requested
    if pinned:
        return pinned
    # Reuse the last port before scanning. A stable endpoint keeps the person's
    # confirmation and any copied workspace URLs valid across restarts.
    state = paths.load_browser_state() or {}
    saved = state.get("port")
    if isinstance(saved, int) and saved > 0 and _port_free(saved):
        return saved
    for port in parse_ports(config["browser"].get("scan_ports") or
                            paths.DEFAULTS["browser"]["scan_ports"]):
        if _port_free(port):
            return port
    raise ValueError("no free port in browser.scan_ports; add a range or pass --port")


def port_pid(port: int | None) -> int | None:
    """The browser process serving this DevTools port, when /proc can tell us."""
    if not port:
        return None
    marker = "--remote-debugging-port=%d" % int(port)
    for pid, cmd in _processes():
        if marker in cmd:
            try:
                return int(pid)
            except ValueError:
                continue
    return None


def _select(info: dict, profile: Path) -> None:
    _write(paths.BROWSER_STATE_PATH, {
        "mode": "cdp",
        "cdp_url": info["cdp_url"],
        "port": info["port"],
        "browser": info["browser"],
        "profile": str(profile),
        "pid": port_pid(info["port"]),
        "selected_at": now(),
        "confirmed_at": None,
    })


def cmd_start(args):
    config, _ = paths.load_config(strict=False)
    display = display_status()
    if display["status"] != "ok":
        print(json.dumps({
            "status": "headless",
            "kind": display["kind"],
            "reason": display["detail"],
            "fix": display["fix"],
            "next": "fix the display, then browser.py start; nothing was launched",
        }, indent=2))
        return 3

    profile = profile_dir(config)
    existing = _profile_port(config)
    live = probe(existing) if existing else None
    if live:
        if args.dry_run:
            print(json.dumps({
                "status": "dry-run",
                "already_running": True,
                "cdp_url": live["cdp_url"],
                "port": live["port"],
                "profile": str(profile),
                "persistent": True,
            }, indent=2))
            return 0
        _select(live, profile)
        print(json.dumps({
            "status": "already-running",
            "cdp_url": live["cdp_url"],
            "port": live["port"],
            "profile": str(profile),
            "persistent": True,
            "next": "python3 %s/browser.py open --port %s"
                    % (paths.SKILL_ROOT, live["port"]),
        }, indent=2))
        return 0

    executable = find_executable(config)
    if not executable:
        print(json.dumps({
            "status": "no-browser",
            "reason": "no chromium/chrome/edge/brave on PATH",
            "fix": "install Chromium (for example `sudo apt install chromium`), or set "
                   "browser.executable in %s" % paths.CONFIG_PATH,
            "tell_user": "I cannot find a Chromium browser to drive. Install one (for "
                         "example `sudo apt install chromium`), then tell me it is done.",
        }, indent=2))
        return 3

    try:
        port = choose_port(config, args.port)
    except ValueError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, indent=2))
        return 2

    command = [
        executable,
        "--remote-debugging-port=%d" % port,
        "--user-data-dir=%s" % profile,
        "--no-first-run",
        "--no-default-browser-check",
        *list(getattr(args, "arg", None) or []),
        "about:blank",
    ]
    if args.dry_run:
        print(json.dumps({
            "status": "dry-run",
            "executable": executable,
            "profile": str(profile),
            "port": port,
            "args": command,
            "persistent": True,
        }, indent=2))
        return 0

    paths.ensure_home()
    profile.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except OSError as exc:
        print(json.dumps({
            "status": "failed",
            "reason": "could not launch %s: %s" % (executable, exc),
            "next": "check browser.executable in %s" % paths.CONFIG_PATH,
        }, indent=2))
        return 4

    info = None
    for _ in range(60):
        info = probe(port)
        if info:
            break
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    if not info:
        print(json.dumps({
            "status": "failed",
            "reason": "the browser started but DevTools did not answer on port %d" % port,
            "profile": str(profile),
            "next": "run the same command in a terminal and look at its output",
        }, indent=2))
        return 4

    _select(info, profile)
    print(json.dumps({
        "status": "started",
        "cdp_url": info["cdp_url"],
        "port": info["port"],
        "browser": info["browser"],
        "profile": str(profile),
        "persistent": True,
        "question": "Log into the sites you need once in this window. Cookies and "
                    "logins stay in the profile. Then run browser.py open.",
        "next": "python3 %s/browser.py open --port %s"
                % (paths.SKILL_ROOT, info["port"]),
    }, indent=2))
    return 0


# --- browser-use ------------------------------------------------------------

def run_browser_use(program: str = OPEN_PROGRAM, cdp_url: str | None = None,
                    timeout: int = 90):
    binary = shutil.which("browser-use")
    if not binary:
        return None, "browser-use is not on PATH"
    env = os.environ.copy()
    env.pop("BU_CDP_URL", None)
    env.pop("BU_CDP_WS", None)
    # A named daemon, so a session already attached to the person's own browser
    # is never disconnected by a pipeline run. The default daemon binds to whatever
    # it started on; sharing it caused a browser-mismatch on 9222 vs 9223.
    env["BU_NAME"] = "job-sift-pipeline"
    env["BH_OWNER"] = "browser-check"
    if cdp_url:
        env["BU_CDP_URL"] = cdp_url
    try:
        proc = subprocess.run([binary], input=program, text=True,
                              capture_output=True, env=env, timeout=timeout)
        # A named daemon can survive a browser restart still bound to the old
        # endpoint. Stop it once and retry, rather than making the person run
        # --reload by hand (which is what the first real run had to do).
        if proc.returncode != 0 and "browser-mismatch" in (proc.stderr or "").lower():
            subprocess.run([binary, "--reload"], capture_output=True, text=True,
                           env=env, timeout=30)
            proc = subprocess.run([binary], input=program, text=True,
                                  capture_output=True, env=env, timeout=timeout)
    except subprocess.SubprocessError as exc:
        return None, str(exc)
    return proc, None


def cleanup_check_tabs(cdp_url: str | None = None) -> bool:
    """Close the browser-check tab(s) owned by browser.py after confirm/decline."""
    proc, problem = run_browser_use(CLEANUP_PROGRAM, cdp_url, timeout=25)
    return bool(proc is not None and getattr(proc, "returncode", 1) == 0)


def read_page(cdp_url: str | None = None, timeout: int = 25):
    """Prove browser-use can still read a page. Starts no tab and no browser."""
    proc, problem = run_browser_use("print(page_info())\n", cdp_url, timeout)
    if problem or proc is None:
        return None, problem or "browser-use did not run"
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        return None, lines[-1] if lines else "browser-use returned %d" % proc.returncode
    page = _page_from(proc.stdout or "")
    if page is None:
        return None, "browser-use answered without a page"
    return page, None


def _page_from(stdout: str) -> dict | None:
    for line in reversed((stdout or "").strip().splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = ast.literal_eval(line)
        except (ValueError, SyntaxError):
            continue
        if isinstance(value, dict) and value.get("url"):
            return value
    return None


# --- commands ---------------------------------------------------------------

FOCUS_PROGRAM = (
    "page = page_info()\n"
    "capture_screenshot(%r)\n"
    "print(page)\n"
)


def focus_window(title: str) -> str | None:
    """Best-effort: raise the OS window whose title contains this tab title."""
    title = str(title or "").strip()
    for tool, command in (
        ("wmctrl", ["wmctrl", "-a", title] if title else None),
        ("xdotool", ["xdotool", "search", "--onlyvisible", "--name", title,
                     "windowactivate"] if title else None),
    ):
        if not command or not shutil.which(tool):
            continue
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode == 0:
            return tool
    return None


def cmd_focus(args):
    config, _ = paths.load_config(strict=False)
    target, found = _target(config, args)
    if target is None and len(found) > 1:
        print(json.dumps({
            "status": "choose",
            "endpoints": found,
            "question": "More than one browser answers; which one can you see?",
            "next": "python3 %s/browser.py focus --port <port>" % paths.SKILL_ROOT,
        }, indent=2))
        return 2
    if target is None:
        print(json.dumps({
            "status": "none",
            "reason": "no selected browser; run browser.py start or browser.py use",
            "next": "python3 %s/browser.py scan" % paths.SKILL_ROOT,
        }, indent=2))
        return 3
    if not probe_url(target):
        print(json.dumps({
            "status": "not-live",
            "reason": "%s does not answer as DevTools" % target,
            "next": "python3 %s/browser.py scan" % paths.SKILL_ROOT,
        }, indent=2))
        return 4

    paths.ensure_home()
    shot = paths.HOME / "focus.png"
    program = FOCUS_PROGRAM % str(shot)
    proc, problem = run_browser_use(program, target, timeout=45)
    if problem or proc is None or proc.returncode != 0:
        reason = problem or ((proc.stderr or proc.stdout or "").strip().splitlines()
                             or ["browser-use failed"])[-1]
        print(json.dumps({
            "status": "failed",
            "reason": reason,
            "next": "browser.py open --port %s" % (urlparse(target).port or ""),
        }, indent=2))
        return 4
    page = _page_from(proc.stdout) or {}
    method = focus_window(page.get("title") or "")
    print(json.dumps({
        "status": "focused",
        "method": method or "tab-activation-only",
        "page": page,
        "screenshot": str(shot) if shot.is_file() else None,
        "note": (None if method else
                 "No window manager helper (wmctrl/xdotool) is installed; the tab was "
                 "activated but the OS window may still be behind another."),
    }, indent=2))
    return 0


def cmd_scan(args):
    config, _ = paths.load_config(strict=False)
    found = discover(config)
    pinned = str(config["browser"].get("cdp_url") or "").strip()
    state = paths.load_browser_state() or {}
    selected = (_endpoint_arg(pinned) if pinned else
                _endpoint_arg(state.get("cdp_url")) if state.get("mode") == "cdp" else None)
    for endpoint in found:
        endpoint["selected"] = bool(selected) and endpoint["cdp_url"].rstrip("/") == selected
        endpoint["confirmed"] = endpoint["selected"] and bool(state.get("confirmed_at"))
    selected_live = selected is not None and any(item["selected"] for item in found)
    display = display_status()

    if args.json:
        print(json.dumps({
            "status": "found" if found else "none",
            "scan_ports": config["browser"].get("scan_ports"),
            "display": display,
            "selected": selected,
            "selected_live": selected_live,
            "endpoints": found,
            "question": ("Which of these can you see? Ask the person before choosing."
                         if len(found) > 1 else None),
            "next": ("python3 %s/browser.py use <port>" % paths.SKILL_ROOT
                     if found else
                     "python3 %s/browser.py open  # browser-use attaches or starts one"
                     % paths.SKILL_ROOT),
        }, indent=2))
        return 0

    if display["status"] != "ok":
        print("display: %s — %s" % (display["detail"], display["fix"]))
        print()
    elif display.get("xvfb"):
        print("display: %s · Xvfb also running on %s — windows there are invisible"
              % (display["detail"], ", ".join(":%s" % number for number in display["xvfb"])))
        print()
    if selected and not selected_live:
        print("saved selection %s is not answering; choose again" % selected)
        print()
    if not found:
        print("no DevTools endpoint on %s" % (config["browser"].get("scan_ports") or ""))
        print("start Chromium with --remote-debugging-port=<port>, or run:")
        print("  python3 %s/browser.py open" % paths.SKILL_ROOT)
        return 0
    print("DevTools endpoints (never assumed):")
    for endpoint in found:
        mark = "*" if endpoint["selected"] else " "
        visibility = "" if endpoint.get("display_ok") else "  [INVISIBLE: %s]" % (
            endpoint.get("display", {}).get("kind") or "no display")
        print("  %s %-5s %-16s %s%s" % (mark, endpoint["port"], endpoint["browser"],
                                        endpoint["cdp_url"], visibility))
        for page in endpoint["pages"][:3]:
            print("        - %s | %s" % (page["title"][:60] or "(untitled)",
                                         page["url"][:70]))
        if endpoint["page_count"] > 3:
            print("        … %d more page(s)" % (endpoint["page_count"] - 3))
    if not selected:
        print("\nask which one is visible, then: python3 %s/browser.py use <port>"
              % paths.SKILL_ROOT)
    return 0


def cmd_use(args):
    config, _ = paths.load_config(strict=False)
    pinned = str(config["browser"].get("cdp_url") or "").strip()
    if pinned:
        print(json.dumps({
            "status": "blocked",
            "reason": "config.yml pins browser.cdp_url to %s; clear it to select from scan"
                      % pinned,
            "next": "edit %s" % paths.CONFIG_PATH,
        }, indent=2))
        return 2
    target = _endpoint_arg(args.target)
    info = probe_url(target)
    if not info:
        print(json.dumps({
            "status": "no-devtools",
            "cdp_url": target,
            "reason": "that endpoint does not answer /json/version as DevTools",
            "next": "python3 %s/browser.py scan" % paths.SKILL_ROOT,
        }, indent=2))
        return 3
    _write(paths.BROWSER_STATE_PATH, {
        "mode": "cdp",
        "cdp_url": info["cdp_url"],
        "port": info["port"],
        "browser": info["browser"],
        "pid": port_pid(info["port"]),
        "selected_at": now(),
        "confirmed_at": None,
    })
    arg = ("--port %s" % info["port"]) if info["port"] else ("--url %s" % info["cdp_url"])
    print(json.dumps({
        "status": "selected",
        "cdp_url": info["cdp_url"],
        "browser": info["browser"],
        "confirmed": False,
        "question": "Selection recorded, not yet proven. Open a check tab and ask "
                    "whether the person can see it.",
        "next": "python3 %s/browser.py open %s" % (paths.SKILL_ROOT, arg),
    }, indent=2))
    return 0


def cmd_open(args):
    config, _ = paths.load_config(strict=False)
    pinned = _endpoint_arg(config["browser"].get("cdp_url"))
    requested = (_endpoint_arg(args.url) if args.url else
                 _endpoint_arg(str(args.port)) if args.port else None)
    if pinned and requested and requested != pinned:
        print(json.dumps({
            "status": "blocked",
            "reason": "config.yml pins browser.cdp_url to %s; open that one, or clear "
                      "the pin to choose another" % pinned,
            "next": "edit %s" % paths.CONFIG_PATH,
        }, indent=2))
        return 2
    target, found = _target(config, args)

    if target is None and len(found) > 1:
        print(json.dumps({
            "status": "choose",
            "endpoints": found,
            "question": "I found %d DevTools browsers. Which one can you see? "
                        "Ask before choosing." % len(found),
            "next": "python3 %s/browser.py open --port <port>" % paths.SKILL_ROOT,
        }, indent=2))
        return 2
    if target is None and len(found) == 1:
        target = found[0]["cdp_url"]

    xvfb = xvfb_displays()
    if target:
        port = urlparse(target).port
        env = browser_display_env(port)
        display = display_status(env, xvfb=xvfb) if env else display_status(xvfb=xvfb)
    else:
        display = display_status(xvfb=xvfb)
    if display["status"] != "ok":
        print(json.dumps({
            "status": "headless",
            "kind": display["kind"],
            "reason": display["detail"],
            "fix": display["fix"],
            "next": "fix the display, then rerun browser.py open; nothing was opened",
        }, indent=2))
        return 3

    if target and not probe_url(target):
        print(json.dumps({
            "status": "not-live",
            "reason": "%s does not answer as DevTools; nothing was opened" % target,
            "next": "python3 %s/browser.py scan" % paths.SKILL_ROOT,
        }, indent=2))
        return 4

    proc, problem = run_browser_use(OPEN_PROGRAM, target)
    if problem or proc is None:
        print(json.dumps({
            "status": "failed",
            "reason": problem or "browser-use did not run",
            "next": "uv tool install browser-use==%s" % "1.0.12",
        }, indent=2))
        return 4

    page = _page_from(proc.stdout or "")
    if proc.returncode != 0 or page is None:
        error = (proc.stderr or proc.stdout or "").strip().splitlines()
        print(json.dumps({
            "status": "failed",
            "reason": error[-1] if error else "browser-use returned %d" % proc.returncode,
            "next": ("start Chromium with --remote-debugging-port=<port>, then "
                     "browser.py scan" if target is None else
                     "browser.py scan to see which endpoints answer"),
        }, indent=2))
        return 4

    mode = "cdp" if target else "browser-use"
    pending = {
        "mode": mode,
        "cdp_url": target,
        "page": page,
        "opened_at": now(),
    }
    _write(paths.BROWSER_PENDING_PATH, pending)
    where = ("the browser at %s" % target) if target else "the browser-use browser"
    print(json.dumps({
        "status": "opened",
        "mode": mode,
        "cdp_url": target,
        "page": page,
        "visible": "unconfirmed",
        "question": "Can you see a tab titled %r in %s? Ask the person and wait for "
                    "their answer." % (CHECK_TITLE, where),
        "next": ("python3 %s/browser.py confirm   # only after they say yes\n"
                 "python3 %s/browser.py decline   # if they cannot see it"
                 % (paths.SKILL_ROOT, paths.SKILL_ROOT)),
    }, indent=2))
    return 0


def cmd_confirm(_args):
    pending = _pending()
    if not pending:
        print(json.dumps({
            "status": "nothing-to-confirm",
            "reason": "no opened check tab is waiting; the person has not seen one yet",
            "next": "python3 %s/browser.py open" % paths.SKILL_ROOT,
        }, indent=2))
        return 2
    xvfb = xvfb_displays()
    if pending.get("mode") == "cdp":
        url = str(pending.get("cdp_url") or "")
        env = browser_display_env(urlparse(url).port)
        display = display_status(env, xvfb=xvfb) if env else display_status(xvfb=xvfb)
        if display["status"] != "ok":
            print(json.dumps({
                "status": "not-visible",
                "kind": display["kind"],
                "reason": "not confirming a browser the person cannot see: %s"
                          % display["detail"],
                "fix": display["fix"],
                "next": "fix the display, then browser.py open again",
            }, indent=2))
            return 3
        info = probe_url(url)
        if not info:
            print(json.dumps({
                "status": "not-live",
                "reason": "%s no longer answers as DevTools; nothing was confirmed"
                          % pending.get("cdp_url"),
                "next": "python3 %s/browser.py scan" % paths.SKILL_ROOT,
            }, indent=2))
            return 3
    else:
        display = display_status(xvfb=xvfb)
        if display["status"] != "ok":
            print(json.dumps({
                "status": "not-visible",
                "kind": display["kind"],
                "reason": "not confirming a browser the person cannot see: %s"
                          % display["detail"],
                "fix": display["fix"],
                "next": "fix the display, then browser.py open again",
            }, indent=2))
            return 3
    state = {**pending, "confirmed_at": now()}
    if state.get("mode") == "cdp":
        state["pid"] = port_pid(urlparse(str(state.get("cdp_url") or "")).port)
    _write(paths.BROWSER_STATE_PATH, state)
    try:
        paths.BROWSER_PENDING_PATH.unlink()
    except OSError:
        pass
    print(json.dumps({
        "status": "confirmed",
        "mode": state["mode"],
        "cdp_url": state.get("cdp_url"),
        "page": state.get("page"),
        "next": "python3 %s/readiness.py" % paths.SKILL_ROOT,
    }, indent=2))
    return 0


def cmd_decline(_args):
    try:
        paths.BROWSER_PENDING_PATH.unlink()
    except OSError:
        pass
    print(json.dumps({
        "status": "declined",
        "reason": "the person could not see the check tab; nothing was confirmed",
        "next": "python3 %s/browser.py scan   # try another endpoint, or start one you can "
                "watch" % paths.SKILL_ROOT,
    }, indent=2))
    return 0


def cmd_cleanup(_args):
    config, _ = paths.load_config(strict=False)
    cdp = paths.selected_cdp(config)
    proc, problem = run_browser_use(CLEANUP_PROGRAM, cdp, timeout=25)
    if problem or proc is None:
        print(json.dumps({"status": "error", "reason": problem or "browser-use did not run"},
                         indent=2))
        return 4
    output = (proc.stdout or proc.stderr or "").strip().splitlines()
    print(json.dumps({
        "status": "cleaned" if proc.returncode == 0 else "error",
        "cdp_url": cdp,
        "output": output[-1] if output else "",
    }, indent=2))
    return 0 if proc.returncode == 0 else 4


def main():
    parser = argparse.ArgumentParser(description="Find, select and prove the supervised browser.")
    sub = parser.add_subparsers(dest="command")
    scan = sub.add_parser("scan", help="probe for DevTools endpoints; starts nothing")
    scan.add_argument("--json", action="store_true", help="one JSON object")
    scan.set_defaults(func=cmd_scan)

    use = sub.add_parser("use", help="select an endpoint (port or URL)")
    use.add_argument("target")
    use.set_defaults(func=cmd_use)

    start = sub.add_parser("start", help="launch the persistent visible Chromium")
    start.add_argument("--port", type=int)
    start.add_argument("--arg", action="append", metavar="FLAG",
                       help="extra Chromium flag; repeatable "
                            "(e.g. --enable-unsafe-extension-debugging)")
    start.add_argument("--dry-run", action="store_true",
                       help="print the launch plan, create and run nothing")
    start.set_defaults(func=cmd_start)

    open_ = sub.add_parser("open", help="open a visible check tab through browser-use")
    open_.add_argument("--port", type=int)
    open_.add_argument("--url")
    open_.set_defaults(func=cmd_open)

    focus = sub.add_parser("focus", help="raise the browser window and save a screenshot")
    focus.add_argument("--port", type=int)
    focus.add_argument("--url")
    focus.set_defaults(func=cmd_focus)

    confirm = sub.add_parser("confirm", help="record that the person saw the check tab")
    confirm.set_defaults(func=cmd_confirm)

    decline = sub.add_parser("decline", help="discard a check tab the person could not see")
    decline.set_defaults(func=cmd_decline)

    cleanup = sub.add_parser("cleanup", help="close browser-check tabs (including legacy check tabs)")
    cleanup.set_defaults(func=cmd_cleanup)

    args = parser.parse_args()
    if not getattr(args, "func", None):
        args.func = cmd_scan
        args.json = False
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
