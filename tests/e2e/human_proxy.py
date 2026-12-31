#!/usr/bin/env python3
"""Browser / desktop automation acting as the human user in the E2E test.

Connects to the same visible persistent Chrome instance the pipeline agents
use, but through Playwright over CDP as a *user* (unowned tabs). It performs
only the human-side actions: confirming a visible check tab, loading the
unpacked extension, entering the Jev API key, importing the screening preset,
clicking a paused match through, and submitting the fixture application.
"""

from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
WORKSPACE = Path(os.environ.get("E2E_WORKSPACE") or "/workspace")
ARTIFACTS = Path(os.environ.get("E2E_ARTIFACTS") or "/artifacts")
FIXTURES_URL = os.environ.get("FIXTURES_URL") or "http://fixtures:8080"
CHECK_TITLE = "job pipeline browser check"

# JS helper that walks open shadow DOM trees and returns/click a matching node.
DEEP_JS = r"""
((spec) => {
  const all = [];
  const visitChildren = (root) => {
    for (const child of Array.from(root.children || [])) visit(child);
  };
  const visit = (node) => {
    if (!(node instanceof Element)) return;
    all.push(node);
    if (node.shadowRoot) visitChildren(node.shadowRoot);
    visitChildren(node);
  };
  visit(document.documentElement);
  const textOf = (el) => ((el.innerText || el.textContent || el.getAttribute('aria-label') || '') + '').trim();
  let hit = null;
  if (spec.id) {
    hit = all.find(el => el.id === spec.id);
  }
  if (!hit && spec.tag) {
    hit = all.find(el => el.tagName && el.tagName.toLowerCase() === spec.tag.toLowerCase() && (!spec.text || textOf(el).toLowerCase().includes(spec.text.toLowerCase())));
  }
  if (!hit && spec.text) {
    hit = all.find(el => textOf(el).toLowerCase().includes(spec.text.toLowerCase()) && ['BUTTON', 'CR-BUTTON'].includes(el.tagName));
  }
  if (!hit && spec.text) {
    hit = all.find(el => textOf(el).toLowerCase().includes(spec.text.toLowerCase()));
  }
  if (!hit) return {found: false};
  if (spec.click) {
    try { hit.scrollIntoView({block: 'center'}); } catch (e) {}
    hit.click();
  }
  const rect = hit.getBoundingClientRect();
  return {found: true, clicked: !!spec.click, tag: hit.tagName,
          text: textOf(hit).slice(0, 160),
          checked: ('checked' in hit) ? !!hit.checked : null,
          rect: [rect.x, rect.y, rect.width, rect.height]};
})(%s)
"""


def _run(cmd: list[str], timeout: float = 10, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)


# --- tiny stdlib CDP WebSocket client for targeting a specific existing tab ---

def _ws_recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("websocket closed")
        data += chunk
    return data


def _ws_send_frame(sock: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
    length = len(payload)
    header = bytearray([0x80 | opcode])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    mask = os.urandom(4)
    header.extend(mask)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _ws_recv_message(sock: socket.socket) -> str:
    fragments = []
    while True:
        first, second = _ws_recv_exact(sock, 2)
        opcode = first & 0x0F
        length = second & 0x7F
        masked = bool(second & 0x80)
        if length == 126:
            length = struct.unpack("!H", _ws_recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _ws_recv_exact(sock, 8))[0]
        mask = _ws_recv_exact(sock, 4) if masked else None
        payload = _ws_recv_exact(sock, length) if length else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x9:  # ping
            _ws_send_frame(sock, payload, opcode=0xA)
            continue
        if opcode == 0x8:  # close
            raise ConnectionError("websocket closed by browser")
        fragments.append(payload)
        if first & 0x80:
            return b"".join(fragments).decode("utf-8", "replace")


def _cdp_eval_ws(ws_url: str, expression: str, timeout: float = 20) -> object:
    parts = urlsplit(ws_url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or 80
    path = parts.path + (("?" + parts.query) if parts.query else "")
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            "GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
            % (path, host, port, key)
        )
        sock.sendall(handshake.encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("handshake failed")
            response += chunk
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise RuntimeError("CDP websocket handshake rejected: %s"
                               % response.split(b"\r\n", 1)[0][:120])
        _ws_send_frame(sock, json.dumps({
            "id": 1, "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True,
                       "awaitPromise": True},
        }).encode("utf-8"))
        while True:
            message = json.loads(_ws_recv_message(sock))
            if message.get("id") != 1:
                continue
            if "error" in message:
                raise RuntimeError("CDP evaluate error: %s" % message["error"])
            result = message.get("result") or {}
            if result.get("exceptionDetails"):
                raise RuntimeError("JS exception: %s"
                                   % str(result.get("exceptionDetails"))[:400])
            value = result.get("result") or {}
            if "value" in value:
                return value["value"]
            return value.get("description") or value.get("unserializableValue")
    finally:
        try:
            sock.close()
        except OSError:
            pass


class HumanProxy:
    def __init__(self, *, model_config: dict | None = None, manual: bool = False,
                 artifacts: Path | None = None, workspace: Path | None = None):
        self.workspace = Path(workspace or WORKSPACE)
        self.artifacts = Path(artifacts or ARTIFACTS)
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.manual = manual
        self.model_config = model_config or {}
        self._pw = None
        self._browser = None
        self._context = None
        self._extension_tab = None
        self._extension_id: str | None = None
        self._shot_counter = 0
        # Review-tab handoff indicator / cleanup assertions (set in submit_application).
        self.review_tab_snapshot: dict | None = None
        self.review_banner_text = ""
        self.review_target_id: str | None = None
        self.review_other_target_ids: list[str] = []

    # --- environment helpers -------------------------------------------------

    def log(self, message: str) -> None:
        print("[human-proxy] " + message, flush=True)

    def _cdp_url(self) -> str | None:
        try:
            proc = _run([sys.executable, str(self.workspace / "scripts" / "paths.py"), "--json"],
                        timeout=15)
            if proc.returncode == 0:
                data = json.loads(proc.stdout)
                return data.get("selected_cdp") or None
        except Exception:
            pass
        try:
            state = json.loads((self.workspace / ".sift" / "browser.json").read_text())
            if state.get("confirmed_at") and state.get("mode") == "cdp":
                return state.get("cdp_url")
        except Exception:
            pass
        return None

    def _x11_display(self) -> str:
        current = os.environ.get("DISPLAY", "")
        if current.startswith(":") and Path("/tmp/.X11-unix/X%s" % current[1:].split(".")[0]).exists():
            return current
        for sock in sorted(Path("/tmp/.X11-unix").glob("X*")):
            suffix = sock.name[1:]
            if suffix.isdigit():
                return ":" + suffix
        return current or ":0"

    def _x11_env(self) -> dict:
        return dict(os.environ, DISPLAY=self._x11_display())

    def readiness(self) -> dict:
        proc = _run([sys.executable, str(self.workspace / "scripts" / "readiness.py")],
                    timeout=60)
        try:
            return json.loads(proc.stdout)
        except Exception:
            return {"configured": False, "raw": proc.stdout[:2000], "stderr": proc.stderr[:1000]}

    def _manual(self, message: str, verify=None) -> bool:
        if not self.manual:
            return False
        print("\n[manual step] " + message, flush=True)
        try:
            input("Press Enter here after completing it in noVNC... ")
        except EOFError:
            pass
        return True if verify is None else bool(verify())

    # --- Playwright over CDP -------------------------------------------------

    def connect(self):
        if self._context is not None:
            return self._context
        from playwright.sync_api import sync_playwright
        cdp = self._cdp_url()
        if not cdp:
            raise RuntimeError("no confirmed CDP browser endpoint yet")
        if self._pw is None:
            self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(cdp, timeout=15000)
        if not self._browser.contexts:
            raise RuntimeError("CDP browser has no contexts")
        self._context = self._browser.contexts[0]
        return self._context

    def reconnect(self):
        self.disconnect()
        return self.connect()

    def disconnect(self):
        # Do not close Chrome; only drop the Playwright CDP connection.
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._pw = None
        self._browser = None
        self._context = None
        self._extension_tab = None

    def pages(self):
        try:
            return list(self.connect().pages)
        except Exception:
            return []

    def screenshot(self, name: str) -> str | None:
        self._shot_counter += 1
        target = self.artifacts / ("%02d-%s.png" % (self._shot_counter, name))
        for cmd in (["grim", str(target)], ["grim", "-o", "HEADLESS-1", str(target)]):
            try:
                proc = _run(cmd, timeout=10, env=dict(os.environ, XDG_RUNTIME_DIR="/tmp/runtime-tester",
                                                     WAYLAND_DISPLAY="wayland-1"))
                if proc.returncode == 0 and target.is_file() and target.stat().st_size > 0:
                    return str(target)
            except Exception:
                continue
        return None

    # --- visible-desktop verification ---------------------------------------

    def _sway_windows(self) -> list[str]:
        sock = os.environ.get("SWAYSOCK")
        if not sock:
            base = os.environ.get("XDG_RUNTIME_DIR", "/tmp/runtime-tester")
            socks = sorted(glob.glob(base + "/sway-ipc.*.sock"))
            sock = socks[0] if socks else None
        if not sock:
            return []
        try:
            proc = _run(["swaymsg", "-s", sock, "-t", "get_tree"], timeout=5)
            if proc.returncode != 0:
                return []
            tree = json.loads(proc.stdout)
        except Exception:
            return []
        names = []

        def walk(node):
            if not isinstance(node, dict):
                return
            name = node.get("name")
            if name and (node.get("type") in ("con", "floating_con") or node.get("app_id")):
                names.append(str(name))
            for child in node.get("nodes") or []:
                walk(child)
            for child in node.get("floating_nodes") or []:
                walk(child)

        walk(tree)
        return names

    def visible_window_titles(self) -> list[str]:
        titles = self._sway_windows()
        env = self._x11_env()
        try:
            proc = _run(["xdotool", "search", "--onlyvisible", "--name", ".*"],
                        timeout=5, env=env)
            if proc.returncode == 0:
                for wid in proc.stdout.split():
                    name = _run(["xdotool", "getwindowname", wid], timeout=5, env=env)
                    if name.returncode == 0 and name.stdout.strip():
                        titles.append(name.stdout.strip())
        except Exception:
            pass
        return titles

    def wait_for_check_tab(self, timeout: float = 25) -> dict:
        deadline = time.time() + timeout
        last = []
        while time.time() < deadline:
            titles = self.visible_window_titles()
            last = titles
            if any(CHECK_TITLE in title for title in titles):
                shot = self.screenshot("browser-check-tab")
                return {"visible": True, "titles": titles, "screenshot": shot}
            time.sleep(0.5)
        return {"visible": False, "titles": last, "screenshot": self.screenshot("browser-check-missing")}

    # --- extension detection / loading --------------------------------------

    def _prefs_extensions(self) -> list[dict]:
        prefs = self.workspace / ".sift" / "browser-profile" / "Default" / "Preferences"
        try:
            data = json.loads(prefs.read_text(encoding="utf-8"))
        except Exception:
            return []
        settings = (data.get("extensions") or {}).get("settings") or {}
        found = []
        ext_dir = str((self.workspace / ".sift" / "URL-sifter").resolve())
        for ext_id, entry in settings.items():
            if not isinstance(entry, dict):
                continue
            manifest = entry.get("manifest") or {}
            name = str(manifest.get("name") or "")
            path = str(entry.get("path") or "")
            if name == "URL Sifter" or (path and Path(path).resolve() == Path(ext_dir)):
                found.append({"id": ext_id, "name": name or "URL Sifter",
                              "version": manifest.get("version"), "path": path})
        return found

    def extension_id(self) -> str | None:
        if self._extension_id:
            return self._extension_id
        found = self._prefs_extensions()
        if found:
            self._extension_id = found[0]["id"]
            return self._extension_id
        return None

    def _cdp_load_unpacked(self, extension_dir: str) -> str | None:
        """Prefer Chrome's Extensions.loadUnpacked CDP command when available."""
        try:
            session = self._browser.new_browser_cdp_session()
            result = session.send("Extensions.loadUnpacked", {"path": extension_dir})
            try:
                session.detach()
            except Exception:
                pass
            if isinstance(result, dict) and result.get("id"):
                return str(result["id"])
        except Exception as exc:
            self.log("CDP Extensions.loadUnpacked unavailable (%s); using chrome://extensions UI" % exc)
        return None

    def _xdotool_dialog(self, path: str) -> None:
        env = self._x11_env()
        time.sleep(1.0)
        candidate = None
        try:
            proc = _run(["xdotool", "search", "--onlyvisible", "--name", ".*"], timeout=5, env=env)
            for wid in proc.stdout.split():
                name = _run(["xdotool", "getwindowname", wid], timeout=5, env=env).stdout.strip()
                low = name.lower()
                if any(word in low for word in ("select", "choose", "open", "folder", "directory")) and \
                   "google chrome" not in low and "extensions" not in low:
                    candidate = wid
                    break
                if candidate is None and "google chrome" not in low and "extensions" not in low and name:
                    candidate = wid
        except Exception:
            pass
        keys = [["ctrl+l"], ["type", "--delay", "15", "--clearmodifiers", path],
                ["key", "Return"]]
        if candidate:
            _run(["xdotool", "windowfocus", "--sync", candidate], timeout=5, env=env)
            time.sleep(0.3)
        for key_cmd in keys:
            _run(["xdotool", *key_cmd], timeout=10, env=env)
        time.sleep(0.7)
        _run(["xdotool", "key", "Return"], timeout=10, env=env)

    def _ui_load_extension(self) -> None:
        context = self.connect()
        page = context.new_page()
        try:
            page.goto("chrome://extensions/", wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(1200)
            state = page.evaluate(DEEP_JS % json.dumps({"id": "devMode"}))
            if not state.get("found"):
                state = page.evaluate(DEEP_JS % json.dumps({"tag": "cr-toggle"}))
            if state.get("found") and not state.get("checked"):
                rect = state.get("rect") or [0, 0, 0, 0]
                if rect[2] > 0 and rect[3] > 0:
                    page.mouse.click(rect[0] + rect[2] / 2, rect[1] + rect[3] / 2)
                else:
                    page.evaluate(DEEP_JS % json.dumps({"id": "devMode", "click": True}))
                page.wait_for_timeout(500)
            clicked = page.evaluate(DEEP_JS % json.dumps({"tag": "cr-button", "text": "Load unpacked", "click": True}))
            if not clicked.get("found"):
                clicked = page.evaluate(DEEP_JS % json.dumps({"text": "Load unpacked", "click": True}))
            if not clicked.get("found"):
                raise RuntimeError("could not find Load unpacked button in chrome://extensions")
            page.wait_for_timeout(800)
            self._xdotool_dialog(str((self.workspace / ".sift" / "URL-sifter").resolve()))
        finally:
            try:
                page.close()
            except Exception:
                pass

    def load_extension(self, timeout: float = 25) -> str:
        ext_dir = (self.workspace / ".sift" / "URL-sifter").resolve()
        if not ext_dir.is_dir():
            raise RuntimeError("extension directory not installed yet: %s" % ext_dir)
        existing = self.extension_id()
        if existing:
            self.log("URL Sifter already loaded in profile: %s" % existing)
            return existing
        if self._manual("In the persistent browser open chrome://extensions, enable Developer mode, "
                        "Load unpacked -> %s (or click Reload for an update)." % ext_dir,
                        verify=self.extension_id):
            result = self.extension_id()
            if result:
                return result
        self.connect()
        loaded = self._cdp_load_unpacked(str(ext_dir))
        if loaded:
            self._extension_id = loaded
            # Give Chrome a moment to persist preferences.
            time.sleep(0.8)
            if self.extension_id():
                self.log("loaded URL Sifter via CDP: %s" % loaded)
                return loaded
            self._extension_id = None
        self._ui_load_extension()
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = self._prefs_extensions()
            if found:
                self._extension_id = found[0]["id"]
                self.log("loaded URL Sifter via chrome://extensions: %s" % self._extension_id)
                return self._extension_id
            time.sleep(0.5)
        self.screenshot("extension-load-failed")
        raise RuntimeError("URL Sifter was not detected in the browser profile after loading")

    # --- URL Sifter settings + preset ---------------------------------------

    def _get_extension_page(self):
        ext_id = self.extension_id()
        if not ext_id:
            raise RuntimeError("URL Sifter extension id is not known/loaded")
        context = self.connect()
        url = "chrome-extension://%s/app.html" % ext_id
        for page in context.pages:
            try:
                if page.url.startswith("chrome-extension://%s/" % ext_id):
                    page.bring_to_front()
                    return page
            except Exception:
                continue
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(800)
        self._extension_tab = page
        return page

    def configure_extension_settings(self, api_key: str, base_url: str = "https://api.typesafe.ai",
                                     model: str = "jev-latest") -> dict:
        if not api_key:
            raise RuntimeError("TYPESAFE_API_KEY is empty")
        if self._manual("In the persistent browser open URL Sifter -> Settings -> TypeSafe / Jev, "
                        "enter the API key, Save encrypted key, Test connection until connected.",
                        verify=lambda: True):
            return {"configured": True, "manual": True}
        page = self._get_extension_page()
        try:
            page.get_by_role("button", name="Settings").first.click(timeout=18000)
            dialog = page.get_by_role("dialog", name="Settings")
            dialog.wait_for(state="visible", timeout=10000)
            dialog.get_by_label("Base URL").fill(base_url)
            dialog.get_by_label("Model").fill(model)
            key_input = dialog.get_by_placeholder("Paste your TypeSafe API key")
            if key_input.count() == 0:
                key_input = dialog.get_by_label("API key")
            key_input.fill(api_key)
            dialog.get_by_role("button", name="Save encrypted key").click()
            # The extension resets its transient save message when the saved
            # key state updates; wait for the persistent saved-key badge instead.
            try:
                dialog.get_by_text("API key saved").wait_for(state="visible", timeout=10000)
            except Exception:
                dialog.get_by_role("button", name="Replace key").wait_for(state="visible", timeout=10000)
            dialog.get_by_role("button", name="Test connection").click()
            # Wait for either a success or a problem callout (never log the key).
            deadline = time.time() + 45
            outcome = None
            while time.time() < deadline:
                text = dialog.inner_text()
                if "Connected." in text:
                    outcome = "connected"
                    break
                if "Problem" in text or "rejected" in text.lower() or "Could not reach" in text:
                    outcome = "failed: " + text[-500:]
                    break
                page.wait_for_timeout(300)
            if outcome != "connected":
                self.screenshot("typesafe-connection-failed")
                raise RuntimeError("TypeSafe connection test did not succeed: %s" % (outcome or "timeout"))
            self.screenshot("typesafe-connected")
            try:
                dialog.get_by_role("button", name="Close").click()
            except Exception:
                page.keyboard.press("Escape")
            self.log("configured URL Sifter TypeSafe connection (key hidden)")
            return {"configured": True, "model": model, "base_url": base_url}
        except Exception:
            self.screenshot("extension-settings-failed")
            raise

    def import_sifter_preset(self, preset_text: str) -> dict:
        if self._manual("In URL Sifter -> Presets -> paste the fixture configuration JSON and click "
                        "Apply pasted configuration.", verify=lambda: True):
            return {"imported": True, "manual": True}
        page = self._get_extension_page()
        try:
            page.get_by_role("button", name="Presets").first.click(timeout=18000)
            dialog = page.get_by_role("dialog", name="Screening presets")
            dialog.wait_for(state="visible", timeout=10000)
            box = dialog.get_by_label("Or paste configuration JSON")
            if box.count() == 0:
                box = dialog.locator("textarea").first
            box.fill(preset_text)
            page.once("dialog", lambda d: d.accept())
            dialog.get_by_role("button", name="Apply pasted configuration").click()
            deadline = time.time() + 15
            message = ""
            while time.time() < deadline:
                message = dialog.inner_text()
                if "Imported" in message:
                    break
                if "Problem" in message:
                    raise RuntimeError("preset import rejected: " + message[-500:])
                page.wait_for_timeout(250)
            else:
                raise RuntimeError("preset import timed out: " + message[-500:])
            self.screenshot("sifter-preset-imported")
            try:
                dialog.get_by_role("button", name="Close").click()
            except Exception:
                page.keyboard.press("Escape")
            self.log("imported URL Sifter screening preset through the Presets UI")
            return {"imported": True}
        except Exception:
            self.screenshot("sifter-preset-failed")
            raise

    def continue_sifter_paused_match(self, timeout: float = 40) -> dict:
        if self._manual("In URL Sifter -> Screen, click Continue when ready for the paused match.",
                        verify=lambda: True):
            return {"continued": True, "manual": True}
        deadline = time.time() + timeout
        clicked = False
        while time.time() < deadline and not clicked:
            for page in self.pages():
                try:
                    if not page.url.startswith("chrome-extension://"):
                        continue
                    for label in ("Continue when ready", "Continue screening"):
                        button = page.get_by_role("button", name=label)
                        if button.count() and button.first.is_visible():
                            button.first.click(timeout=5000)
                            clicked = True
                            break
                    if clicked:
                        break
                except Exception:
                    continue
            if not clicked:
                time.sleep(0.5)
        if not clicked:
            self.screenshot("sifter-continue-failed")
            raise RuntimeError("no paused URL Sifter match/Continue control was found")
        self.screenshot("sifter-continue-clicked")
        self.log("clicked URL Sifter Continue for paused match")
        time.sleep(1.0)
        return {"continued": True}

    # --- fixtures / application ---------------------------------------------

    def fixture_state(self) -> dict:
        with urllib.request.urlopen(FIXTURES_URL.rstrip("/") + "/__admin/state", timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def verify_mailbox(self) -> dict:
        page = None
        for candidate in self.pages():
            try:
                if "/mail" in candidate.url:
                    page = candidate
                    break
            except Exception:
                continue
        if page is None:
            page = self.connect().new_page()
            page.goto(FIXTURES_URL.rstrip("/") + "/mail/", wait_until="domcontentloaded", timeout=15000)
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(500)
        text = page.inner_text("body")
        if "Primary" not in text or "Inbox" not in text:
            self.screenshot("mailbox-not-visible")
            raise RuntimeError("fixture mailbox inbox is not visible in the browser")
        self.screenshot("mailbox-inbox")
        return {"visible": True}

    def _targets(self) -> list[dict]:
        cdp = self._cdp_url()
        if not cdp:
            return []
        base = cdp.rstrip("/")
        if base.startswith("ws"):
            parts = urlsplit(base)
            base = "http://%s:%s" % (parts.hostname, parts.port)
        try:
            with urllib.request.urlopen(base + "/json/list", timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _find_target(self, url_part: str, timeout: float = 20) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for target in self._targets():
                if target.get("type") != "page" or not target.get("webSocketDebuggerUrl"):
                    continue
                url = str(target.get("url") or "")
                if url_part in url:
                    return target
            time.sleep(0.5)
        return None

    def _page_targets(self) -> list[dict]:
        return [t for t in self._targets()
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]

    def inspect_review_tab(self, timeout: float = 20) -> dict:
        """Read-only inspection of the job-administrator handoff tab indicator."""
        target = self._find_target("/apply/", timeout=timeout)
        if target is None:
            return {"found": False,
                    "targets": [str(t.get("url") or "") for t in self._targets()]}
        ws_url = str(target["webSocketDebuggerUrl"])
        try:
            raw = _cdp_eval_ws(ws_url, """(() => {
              const banner = document.getElementById('apply-handoff-indicator');
              const icon = document.querySelector('link[rel~="icon"]');
              const cs = banner ? getComputedStyle(banner) : null;
              const rd = banner ? banner.getBoundingClientRect() : null;
              const rootStyle = getComputedStyle(document.documentElement);
              return JSON.stringify({
                url: location.href,
                marker: document.title,
                banner: banner ? banner.textContent : null,
                banner_visible: !!(banner && rd && rd.width > 0 && rd.height > 0 &&
                                   cs && cs.display !== 'none' && cs.visibility !== 'hidden'),
                banner_pointer_events: cs ? cs.pointerEvents : null,
                banner_z_index: cs ? cs.zIndex : null,
                icon_type: icon ? (icon.type || null) : null,
                icon_href: icon ? String(icon.href || '') : null,
                outline_style: rootStyle.outlineStyle,
                outline_width: rootStyle.outlineWidth,
                outline_color: rootStyle.outlineColor
              });
            })()""")
            data = json.loads(str(raw))
        except Exception as exc:  # noqa: BLE001
            return {"found": True, "error": str(exc),
                    "target_id": target.get("id"),
                    "target_title": target.get("title"),
                    "target_url": target.get("url")}
        data["found"] = True
        data["target_id"] = target.get("id")
        data["target_title"] = target.get("title")
        data["target_url"] = target.get("url")
        return data

    def _validate_review_indicator(self, snapshot: dict) -> list[str]:
        problems: list[str] = []
        if not snapshot.get("found"):
            problems.append("review tab not found")
            return problems
        if snapshot.get("error"):
            problems.append("indicator inspection failed: %s" % snapshot["error"])
            return problems
        marker = str(snapshot.get("marker") or "")
        banner = str(snapshot.get("banner") or "")
        if not marker.startswith("\U0001F434"):
            problems.append("tab title lacks browser-use marker")
        if "\u270B" not in marker:
            problems.append("tab title lacks handoff mark")
        if not snapshot.get("banner_visible"):
            problems.append("review banner is not visible")
        if "REVIEW NEEDED" not in banner:
            problems.append("banner lacks REVIEW NEEDED text")
        if "Example Ltd" not in banner or "Administrative Assistant" not in banner:
            problems.append("banner lacks fixture company/role")
        if snapshot.get("banner_pointer_events") != "none":
            problems.append("banner is not pointer-events:none")
        icon_type = str(snapshot.get("icon_type") or "")
        icon_href = str(snapshot.get("icon_href") or "")
        if icon_type != "image/svg+xml" or not icon_href.startswith("data:image/svg+xml"):
            problems.append("coloured favicon not installed")
        if snapshot.get("outline_style") != "solid":
            problems.append("page outline not applied")
        return problems

    def _target_admin_banner(self, target: dict) -> str:
        ws_url = str(target.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            return ""
        try:
            value = _cdp_eval_ws(
                ws_url,
                "(() => { const el = document.getElementById('apply-handoff-indicator');"
                " return el ? String(el.textContent || '') : ''; })()",
                timeout=5)
            return str(value or "")
        except Exception:
            return ""

    def wait_for_review_cleanup(self, timeout: float = 60) -> dict:
        """Wait until the admin worker closes its review tab; verify other tabs survive."""
        review_id = self.review_target_id
        other_ids = set(self.review_other_target_ids)
        review_banner = self.review_banner_text
        deadline = time.time() + timeout
        last: dict = {}
        while True:
            targets = self._page_targets()
            ids = {str(t.get("id") or "") for t in targets}
            target_gone = bool(review_id) and review_id not in ids
            leftover_indicator_tabs = []
            if target_gone:
                # Other workers (e.g. sifter) also use handoff banners on their own
                # tabs; only a tab with this application's admin banner counts.
                for t in targets:
                    if str(t.get("id") or "") == review_id:
                        continue
                    banner = self._target_admin_banner(t)
                    if banner and banner == review_banner:
                        leftover_indicator_tabs.append({
                            "id": t.get("id"), "title": t.get("title"),
                            "url": t.get("url"), "banner": banner[:160]})
            missing_other = sorted(other_ids - ids)
            preserved_other = sorted(other_ids & ids)
            last = {
                "review_target_id": review_id,
                "target_gone": target_gone,
                "leftover_indicator_tabs": leftover_indicator_tabs,
                "other_tabs_preserved": not missing_other,
                "preserved_other_ids": preserved_other,
                "missing_other_ids": missing_other,
                "closed": target_gone and not leftover_indicator_tabs,
            }
            if last["closed"] or time.time() >= deadline:
                return last
            time.sleep(0.5)

    def submit_application(self) -> dict:
        if self._manual("In the visible application tab review the filled form and click "
                        "'Submit application'.", verify=lambda: True):
            state = self.fixture_state()
            return {"submitted": bool(state.get("submissions")), "manual": True}
        before = self.fixture_state()
        if before.get("submissions"):
            raise RuntimeError("application was already submitted before the human final review")
        # browser-use creates the application tab through CDP; enumerate
        # browser targets directly (HTTP /json/list) so that tab is included.
        target = self._find_target("/apply/", timeout=20)
        if target is None:
            self.screenshot("apply-tab-missing")
            raise RuntimeError("no visible fixture application tab found for final submission: %s"
                               % [t.get("url") for t in self._targets()])
        # Handoff indicator assertion: the admin worker must mark this review tab
        # clearly before the human clicks Submit.
        snapshot = self.inspect_review_tab(timeout=20)
        self.review_tab_snapshot = snapshot
        self.review_banner_text = str(snapshot.get("banner") or "")
        self.review_target_id = str(snapshot.get("target_id") or target.get("id") or "")
        self.review_other_target_ids = [
            str(t.get("id")) for t in self._page_targets()
            if t.get("id") and str(t.get("id")) != self.review_target_id
            and not str(t.get("url") or "").startswith("about:blank")
        ]
        try:
            (self.artifacts / "review-tab-indicator.json").write_text(
                json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass
        problems = self._validate_review_indicator(snapshot)
        if problems:
            self.screenshot("apply-review-indicator-missing")
            raise RuntimeError("review-tab handoff indicator assertion failed: %s"
                               % "; ".join(problems))
        ws_url = str(target["webSocketDebuggerUrl"])
        try:
            raw_state = _cdp_eval_ws(ws_url, """(() => {
              const form = document.querySelector('#application-form');
              if (!form) return JSON.stringify({ok: false, reason: 'form missing'});
              const data = {};
              for (const el of form.querySelectorAll('input, select, textarea')) {
                if (el.type === 'file') { data[el.name] = el.files.length; continue; }
                if (el.type === 'checkbox') { data[el.name] = el.checked; continue; }
                if (el.type === 'radio') { if (el.checked) data[el.name] = el.value; continue; }
                data[el.name] = el.value;
              }
              return JSON.stringify({ok: form.checkValidity(), data});
            })()""")
            state = json.loads(str(raw_state))
            if not state.get("ok"):
                raise RuntimeError("application form is not valid before submit: %s" % state)
            files = (state.get("data") or {}).get("cv")
            if not files:
                raise RuntimeError("CV file was not uploaded before final review")
            self.screenshot("apply-ready-for-review")
            _cdp_eval_ws(ws_url, "document.querySelector('#submit-application').click(); true")
            deadline = time.time() + 20
            confirmed = False
            while time.time() < deadline:
                try:
                    text = _cdp_eval_ws(ws_url,
                                        "document.body ? document.body.innerText : ''")
                    if "Application submitted successfully" in str(text or ""):
                        confirmed = True
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            if not confirmed:
                raise RuntimeError("fixture application submission confirmation not visible")
            time.sleep(0.5)
            self.screenshot("apply-submitted")
        except Exception:
            self.screenshot("apply-submit-failed")
            raise
        after = self.fixture_state()
        if len(after.get("submissions") or []) != 1:
            raise RuntimeError("expected exactly one fixture submission, got %d"
                               % len(after.get("submissions") or []))
        return {"submitted": True, "submission": after["submissions"][0],
                "review_indicator": self.review_tab_snapshot}

    # --- workspace-side human file actions ----------------------------------

    def copy_cv_fixtures(self) -> dict:
        src = Path("/fixtures/cv")
        if not src.is_dir():
            src = self.workspace / "tests" / "e2e" / "fixtures" / "cv"
        dest = self.workspace / ".apply" / "cv"
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("admin-cv.md", "admin-cv.pdf"):
            shutil.copy2(src / name, dest / name)
        return {"copied": [str(dest / "admin-cv.md"), str(dest / "admin-cv.pdf")]}
