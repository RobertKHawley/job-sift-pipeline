#!/usr/bin/env python3
"""Small HTTP client for the OpenCode V2 server API used by the E2E driver."""

from __future__ import annotations

import base64
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class OpenCodeError(RuntimeError):
    pass


class OpenCodeTimeout(OpenCodeError):
    pass


class OpenCodeClient:
    def __init__(self, base_url: str, password: str, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.password = password
        self.timeout = timeout
        token = base64.b64encode(("opencode:" + password).encode("utf-8")).decode("ascii")
        self.auth_header = "Basic " + token

    def _request(self, method: str, path: str, body: Any = None,
                 timeout: float | None = None) -> tuple[int, Any]:
        data = None
        headers = {"Authorization": self.auth_header, "Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                parsed = raw.decode("utf-8", "replace")[:1000]
            raise OpenCodeError("%s %s -> HTTP %s: %s" % (method, path, exc.code, parsed)) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise OpenCodeTimeout("%s %s -> timed out" % (method, path)) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason).lower():
                raise OpenCodeTimeout("%s %s -> timed out" % (method, path)) from exc
            raise OpenCodeError("%s %s -> %s" % (method, path, exc)) from exc
        if not raw:
            return status, None
        try:
            return status, json.loads(raw.decode("utf-8"))
        except ValueError:
            return status, raw.decode("utf-8", "replace")

    def info(self) -> dict:
        status, body = self._request("GET", "/api/info", timeout=5)
        return body

    def create_session(self, *, agent: str, model: dict | None = None,
                       directory: str = "/workspace", title: str | None = None) -> dict:
        payload: dict[str, Any] = {"agent": agent, "location": {"directory": directory}}
        if model:
            payload["model"] = model
        if title:
            payload["title"] = title
        _status, body = self._request("POST", "/api/session", payload)
        return body.get("data", body) if isinstance(body, dict) else body

    def get_session(self, session_id: str) -> dict:
        _status, body = self._request("GET", "/api/session/" + session_id)
        return body.get("data", body) if isinstance(body, dict) else body

    def list_sessions(self, limit: int = 200) -> list[dict]:
        _status, body = self._request(
            "GET", "/api/session?limit=%d&order=asc" % limit
        )
        if isinstance(body, dict):
            return body.get("data") or []
        return []

    def active_sessions(self) -> dict:
        _status, body = self._request("GET", "/api/session/active", timeout=10)
        return (body or {}).get("data") or {}

    def recent_assistant_messages(self, session_id: str, limit: int = 100) -> list[dict]:
        _status, body = self._request(
            "GET", "/api/session/%s/message?order=desc&limit=%d&type=assistant"
            % (session_id, limit)
        )
        data = (body or {}).get("data") or [] if isinstance(body, dict) else []
        return sorted(data, key=lambda m: ((m.get("time") or {}).get("created") or 0))

    def messages(self, session_id: str, order: str = "asc") -> list[dict]:
        results: list[dict] = []
        cursor = None
        for _ in range(20):
            query = {"order": order, "limit": "200"}
            if cursor:
                query = {"cursor": cursor, "limit": "200"}
            _status, body = self._request(
                "GET", "/api/session/%s/message?%s" % (session_id, urllib.parse.urlencode(query))
            )
            if not isinstance(body, dict):
                break
            results.extend(body.get("data") or [])
            cursor = (body.get("cursor") or {}).get("next")
            if not cursor:
                break
        return results

    def prompt(self, session_id: str, text: str) -> dict:
        _status, body = self._request(
            "POST", "/api/session/%s/prompt" % session_id, {"text": text}
        )
        return body

    def wait_idle(self, session_id: str, timeout: float = 5.0) -> bool:
        """Return True if the session is idle, False if still running/timeout."""
        try:
            status, _body = self._request(
                "POST", "/api/experimental/session/%s/wait" % session_id, timeout=timeout
            )
            return status == 204 or status == 200
        except OpenCodeTimeout:
            return False
        except OpenCodeError as exc:
            if "503" in str(exc):
                return False
            raise

    def forms(self, session_id: str) -> list[dict]:
        _status, body = self._request("GET", "/api/session/%s/form" % session_id)
        return (body or {}).get("data") or []

    def form_detail(self, session_id: str, form_id: str) -> dict:
        _status, body = self._request("GET", "/api/session/%s/form/%s" % (session_id, form_id))
        return (body or {}).get("data", body)

    def reply_form(self, session_id: str, form_id: str, answer: dict) -> None:
        self._request(
            "POST", "/api/session/%s/form/%s/reply" % (session_id, form_id),
            {"answer": answer},
        )

    def permissions(self, session_id: str) -> list[dict]:
        _status, body = self._request("GET", "/api/session/%s/permission" % session_id)
        return (body or {}).get("data") or []

    def reply_permission(self, session_id: str, request_id: str, decision: str = "once") -> None:
        self._request(
            "POST", "/api/session/%s/permission/%s/reply" % (session_id, request_id),
            {"decision": decision},
        )

    def all_forms(self, session_id: str) -> list[tuple[str, dict]]:
        return [(session_id, form) for form in self.forms(session_id)]

    def all_permissions(self, session_id: str) -> list[tuple[str, dict]]:
        return [(session_id, item) for item in self.permissions(session_id)]

    def export_messages(self, session_ids: list[str]) -> dict:
        return {sid: self.messages(sid) for sid in session_ids}
