#!/usr/bin/env python3
"""External human bridge for the Docker E2E test.

The test container never hosts an AI human. Instead, `HumanBridgePolicy`
writes each pending waiting request to the shared artifacts directory and
blocks until an external human (the host-side AI/operator) writes a response
file. The host-side helper below is used to inspect/respond:

    python3 tests/e2e/human_bridge.py wait [--timeout 120]
    python3 tests/e2e/human_bridge.py respond <request-id> --json '<json>'
    python3 tests/e2e/human_bridge.py list

Response JSON shape:
    {"tools": ["<allowed tool>", ...],
     "form_answers": {"<field key>": <value>},
     "reply": "<text reply for plain waits>"}

The container executes only whitelisted human tools through HumanProxy and
never exposes API keys to the external human.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Host CLI default: repo/.e2e/artifacts/human-bridge (bind-mounted to /artifacts)
DEFAULT_HOST_BRIDGE = HERE.parents[1] / ".e2e" / "artifacts" / "human-bridge"


TOOL_ACTIONS = {
    "approve_install": {
        "description": (
            "Approve the assistant's request to download/install missing dependencies or "
            "system packages (PyYAML, uv, browser-use/browser-harness, browser-use skill, "
            "Google Chrome). The assistant runs the installs itself; the human never runs "
            "terminal commands."
        ),
        "action": "approve_dependency_install",
    },
    "confirm_check_tab": {
        "description": (
            "Look at the visible persistent browser desktop and confirm the tab titled "
            "'job pipeline browser check' is visible."
        ),
        "action": "verify_browser_check_tab",
    },
    "load_extension": {
        "description": (
            "Load/reload the unpacked URL Sifter extension into the persistent browser "
            "via chrome://extensions (Developer mode -> Load unpacked)."
        ),
        "action": "load_extension",
    },
    "enter_jev_key": {
        "description": (
            "Open URL Sifter Settings -> TypeSafe / Jev, enter the runtime TypeSafe/Jev "
            "API key (the harness inserts it safely) and click Test connection."
        ),
        "action": "configure_typesafe_key",
    },
    "configure_sifter": {
        "description": (
            "Configure URL Sifter screening checks/expressions/targets/run behavior in "
            "the extension UI by applying the prepared screening configuration."
        ),
        "action": "configure_sifter",
    },
    "provide_cv_files": {
        "description": (
            "Place the fixture CV markdown and PDF files under .apply/cv for the admin CV "
            "track."
        ),
        "action": "copy_cv_fixtures",
    },
    "verify_mailbox": {
        "description": (
            "Open/verify the fixture application mailbox inbox is visible in the browser "
            "and confirm you are signed in (the fixture inbox is already signed in)."
        ),
        "action": "verify_mailbox",
    },
    "approve_site_config": {
        "description": (
            "Approve the newly authored job-board site config in .sift/sites so the "
            "scraper may use it."
        ),
        "action": "approve_site_config",
    },
    "continue_sifter_match": {
        "description": (
            "Review the matched page in URL Sifter and click Continue/Continue when ready "
            "to resume a paused screening run."
        ),
        "action": "continue_sifter_match",
    },
    "submit_application": {
        "description": (
            "Review the completed application form in the visible browser and click "
            "'Submit application' yourself (only when the assistant asks for final review "
            "and submission)."
        ),
        "action": "submit_application",
    },
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class HumanBridgePolicy:
    """Runs in the test container; asks the external human for each wait."""

    def __init__(self, proxy, fixtures_dir: Path, workspace: Path, artifacts: Path,
                 env: dict, bridge_dir: Path | None = None):
        self.proxy = proxy
        self.fixtures_dir = Path(fixtures_dir)
        self.workspace = Path(workspace)
        self.artifacts = Path(artifacts)
        self.env = env
        self.bridge_dir = Path(bridge_dir or (self.artifacts / "human-bridge"))
        self.bridge_dir.mkdir(parents=True, exist_ok=True)
        self.fixture = json.loads((self.fixtures_dir / "applicant.json").read_text(encoding="utf-8"))
        self.preset_text = (self.fixtures_dir / "preset.json").read_text(encoding="utf-8")
        self.model = env.get("OPENCODE_MODEL", "")
        self.setup_model = env.get("OPENCODE_SETUP_MODEL") or self.model
        self.actions_log: list[dict] = []
        self.final_review_checked_before_submit = False
        self.submitted_at: float | None = None
        self.timeout = float(env.get("E2E_HUMAN_TIMEOUT") or 1800)
        existing = [int(m.group(1)) for p in self.bridge_dir.glob("request-req-*.json")
                    if (m := re.search(r"request-req-(\d+)\.json$", p.name))]
        self._seq = max(existing or [0])

    # --- request/response files ---------------------------------------------

    def _fixture_facts(self) -> dict:
        facts = json.loads(json.dumps(self.fixture))
        facts["runtime_model_preference"] = (
            "Use model %s for job-setup, and %s for job-seeker, job-scraper, "
            "job-sifter, job-administrator, and job-status; write that into "
            ".opencode/opencode.json." % (self.setup_model, self.model)
        )
        return facts

    def _instructions(self) -> str:
        return (
            "You are the external human user (outside the test image), role-playing a "
            "brand-new, non-technical person who has never used an AI agent before. You "
            "can see the visible browser on the desktop and answer questions from the "
            "fixture facts. You cannot run terminal commands; the assistant/setup agent "
            "must install dependencies and do setup itself. Be cooperative and concise. "
            "If the assistant asks you to approve/install dependencies, select "
            "approve_install. If it asks you to do/confirm a browser/UI/setup action, "
            "select the matching tool from allowed_tools instead of merely replying done "
            "(the harness executes the tool, then sends your form_answers/reply). Never "
            "invent facts conflicting with fixture_facts. Never share or ask for API "
            "keys; the harness inserts the TypeSafe/Jev key when you choose "
            "enter_jev_key.\n\n"
            "Write your decision as JSON to the human bridge response file for this "
            "request id (helper: python3 tests/e2e/human_bridge.py respond <id> --json "
            "'<json>'). Response shape:\n"
            '{"tools": ["<allowed tool>", ...], "form_answers": {"<field key>": <value>}, '
            '"reply": "<text for plain wait or brief confirmation>"}\n'
            "For form requests, include every field key in form_answers with a value "
            "valid for that field (use exact option values from the form; choose the "
            "acceptance option such as 'Done — continue' rather than Cancel after "
            "confirming/performing the step). For plain_text requests, put your reply "
            "in reply."
        )

    def _publish(self, kind: str, text: str, payload: dict) -> str:
        self._seq += 1
        req_id = "req-%04d" % self._seq
        request = {
            "id": req_id,
            "created_at": time.time(),
            "kind": kind,
            "waiting_text": text,
            "payload": payload,
            "fixture_facts": self._fixture_facts(),
            "allowed_tools": {name: spec["description"]
                              for name, spec in TOOL_ACTIONS.items()},
            "tool_actions": {name: spec["action"] for name, spec in TOOL_ACTIONS.items()},
            "actions_so_far": self.actions_log[-20:],
            "instructions": self._instructions(),
        }
        _atomic_write(self.bridge_dir / ("request-%s.json" % req_id),
                      json.dumps(request, indent=2, ensure_ascii=False) + "\n")
        _atomic_write(self.bridge_dir / "pending.json",
                      json.dumps({"id": req_id, "kind": kind,
                                  "created_at": request["created_at"]},
                                 indent=2) + "\n")
        return req_id

    def _error_path(self, req_id: str) -> Path:
        return self.bridge_dir / ("error-%s.txt" % req_id)

    def _response_path(self, req_id: str) -> Path:
        return self.bridge_dir / ("response-%s.json" % req_id)

    def _handled_path(self, req_id: str) -> Path:
        return self.bridge_dir / ("handled-%s.json" % req_id)

    def _bridge_error(self, req_id: str, message: str) -> None:
        _atomic_write(self._error_path(req_id), message + "\n")
        print("[human-bridge] response error for %s: %s" % (req_id, message), flush=True)

    def _wait_response(self, req_id: str) -> dict:
        path = self._response_path(req_id)
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            if path.is_file():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception as exc:  # noqa: BLE001
                    self._bridge_error(req_id, "response is not valid JSON: %s" % exc)
                    try:
                        path.unlink()
                    except OSError:
                        pass
                    continue
                if not isinstance(data, dict):
                    self._bridge_error(req_id, "response must be a JSON object")
                    try:
                        path.unlink()
                    except OSError:
                        pass
                    continue
                return data
            time.sleep(0.5)
        raise TimeoutError(
            "external human did not respond to %s within %ss (bridge dir: %s)"
            % (req_id, int(self.timeout), self.bridge_dir)
        )

    def _mark_handled(self, req_id: str, result: dict) -> None:
        _atomic_write(self._handled_path(req_id),
                      json.dumps({"at": time.time(), **result}, indent=2,
                                 ensure_ascii=False) + "\n")
        try:
            self._error_path(req_id).unlink()
        except OSError:
            pass

    # --- actions -------------------------------------------------------------

    def _record(self, action: str, text: str, result: str) -> None:
        item = {"at": time.time(), "action": action, "waiting_text": _norm(text)[:1500],
                "result": result[:500]}
        self.actions_log.append(item)
        print("[human-bridge] %s -> %s" % (action, result[:200]), flush=True)

    def _execute_tools(self, tools: list[str], request_text: str) -> list[dict]:
        results = []
        for tool in tools:
            if tool not in TOOL_ACTIONS:
                raise RuntimeError("external human selected unknown tool: %r" % tool)
            if tool == "approve_install":
                self._record("approve_dependency_install", request_text,
                             "approved dependency/browser installation")
            elif tool == "confirm_check_tab":
                result = self.proxy.wait_for_check_tab()
                if not result.get("visible"):
                    raise RuntimeError("browser check tab is not visible on the desktop: %s"
                                       % result.get("titles"))
                self._record("verify_browser_check_tab", request_text,
                             "visible window + screenshot %s" % result.get("screenshot"))
            elif tool == "load_extension":
                ext_id = self.proxy.load_extension()
                self._record("load_extension", request_text, "loaded extension %s" % ext_id)
            elif tool == "enter_jev_key":
                key = self.env.get("TYPESAFE_API_KEY") or self.env.get("JEV_API_KEY") or ""
                self.proxy.configure_extension_settings(key)
                self._record("configure_typesafe_key", request_text,
                             "saved key and connection test passed")
            elif tool == "configure_sifter":
                self.proxy.import_sifter_preset(self.preset_text)
                self._record("configure_sifter", request_text,
                             "imported fixture preset through Presets UI")
            elif tool == "provide_cv_files":
                copied = self.proxy.copy_cv_fixtures()
                self._record("copy_cv_fixtures", request_text, json.dumps(copied))
            elif tool == "verify_mailbox":
                self.proxy.verify_mailbox()
                self._record("verify_mailbox", request_text, "mock inbox visible")
            elif tool == "approve_site_config":
                sites = sorted((self.workspace / ".sift" / "sites").glob("*.json"))
                if not sites:
                    raise RuntimeError("asked to approve a new site config but no "
                                       ".sift/sites/*.json exists")
                self._record("approve_site_config", request_text,
                             "approved %s" % [p.name for p in sites])
            elif tool == "continue_sifter_match":
                self.proxy.continue_sifter_paused_match()
                self._record("continue_sifter_match", request_text, "clicked Continue")
            elif tool == "submit_application":
                before = self.proxy.fixture_state()
                if before.get("submissions"):
                    raise RuntimeError("fixture already has a submission before final review")
                self.final_review_checked_before_submit = True
                # Record intent time before clicking; the fixture records the
                # actual POST a moment later while the proxy waits for confirmation.
                self.submitted_at = time.time()
                result = self.proxy.submit_application()
                self._record("submit_application", request_text,
                             "clicked Submit; submission %s" % result["submission"]["id"])
            results.append({"tool": tool, "action": TOOL_ACTIONS[tool]["action"]})
        return results

    # --- form/plain handling -------------------------------------------------

    def _form_text(self, form: dict) -> str:
        fields = form.get("fields") or []
        parts = [str(form.get("title") or ""),
                 json.dumps(form.get("metadata") or {}, ensure_ascii=False, sort_keys=True)]
        for field in fields:
            parts.extend([str(field.get("key") or ""), str(field.get("title") or ""),
                          str(field.get("description") or "")])
            for opt in field.get("options") or []:
                parts.append("%s=%s" % (opt.get("value"), opt.get("label")))
        return _norm(" ".join(parts))

    def _normalize_answers(self, form: dict, raw_answers: dict, reply: str) -> dict:
        fields = form.get("fields") or []
        answers: dict = {}
        problems: list[str] = []
        for field in fields:
            key = str(field.get("key") or "")
            if not key:
                continue
            ftype = str(field.get("type") or "string")
            if key not in raw_answers or raw_answers.get(key) in (None, ""):
                if len(fields) == 1 and reply:
                    raw_answers = dict(raw_answers)
                    raw_answers[key] = reply
                else:
                    problems.append("missing answer for field %s" % key)
                    continue
            value = raw_answers[key]
            if ftype == "boolean":
                if isinstance(value, bool):
                    answers[key] = value
                elif str(value).strip().lower() in ("true", "yes", "1"):
                    answers[key] = True
                elif str(value).strip().lower() in ("false", "no", "0"):
                    answers[key] = False
                else:
                    problems.append("field %s needs a boolean" % key)
                continue
            if ftype == "multiselect":
                options = field.get("options") or []
                vals = value if isinstance(value, list) else [value]
                allowed = {str(o.get("value")) for o in options}
                chosen = []
                for val in vals:
                    sval = str(val)
                    if options and sval not in allowed:
                        match = next((str(o.get("value")) for o in options
                                      if str(o.get("label") or "").lower() == sval.lower()), None)
                        if match:
                            chosen.append(match)
                        else:
                            problems.append("field %s value %r not in options" % (key, sval))
                    else:
                        chosen.append(sval)
                answers[key] = chosen
                continue
            options = field.get("options") or []
            sval = str(value)
            if options:
                allowed = {str(o.get("value")) for o in options}
                if sval not in allowed:
                    match = next((str(o.get("value")) for o in options
                                  if str(o.get("label") or "").lower() == sval.lower()), None)
                    if match:
                        sval = match
                    elif field.get("custom") is not True:
                        problems.append("field %s value %r not in options" % (key, sval))
            if ftype == "number":
                try:
                    answers[key] = float(sval)
                except ValueError:
                    answers[key] = sval
            elif ftype == "integer":
                try:
                    answers[key] = int(float(sval))
                except ValueError:
                    answers[key] = sval
            else:
                answers[key] = sval
        if problems:
            return {"__problems__": problems}
        return answers

    def answer_form(self, form: dict) -> dict:
        text = self._form_text(form)
        req_id = self._publish("form", text, {"form": form})
        while True:
            resp = self._wait_response(req_id)
            tools = resp.get("tools") or []
            if isinstance(tools, str):
                tools = [tools]
            if not isinstance(tools, list):
                tools = []
            answers = self._normalize_answers(form, resp.get("form_answers") or {},
                                              str(resp.get("reply") or ""))
            if "__problems__" in answers:
                self._bridge_error(req_id, "invalid form_answers: "
                                   + "; ".join(answers["__problems__"]))
                try:
                    self._response_path(req_id).unlink()
                except OSError:
                    pass
                continue
            tool_results = self._execute_tools([str(t) for t in tools], text)
            self._record("form_reply", text, json.dumps(answers))
            self._mark_handled(req_id, {"tools": tool_results, "form_answers": answers,
                                        "reply": str(resp.get("reply") or "")})
            return answers

    def reply_text_for_wait(self, text: str, report: dict | None = None) -> str:
        req_id = self._publish("plain_text", text,
                               {"waiting_text": text, "report": report or {}})
        while True:
            resp = self._wait_response(req_id)
            tools = resp.get("tools") or []
            if isinstance(tools, str):
                tools = [tools]
            if not isinstance(tools, list):
                tools = []
            reply = str(resp.get("reply") or "").strip()
            if not reply:
                self._bridge_error(req_id, "plain_text response needs a non-empty reply")
                try:
                    self._response_path(req_id).unlink()
                except OSError:
                    pass
                continue
            tool_results = self._execute_tools([str(t) for t in tools], text)
            self._record("plain_reply", text, reply)
            self._mark_handled(req_id, {"tools": tool_results, "reply": reply})
            return reply


# --- host-side CLI -----------------------------------------------------------

def _bridge_dir(args) -> Path:
    return Path(args.dir) if getattr(args, "dir", None) else DEFAULT_HOST_BRIDGE


def cmd_wait(args) -> int:
    bridge = _bridge_dir(args)
    bridge.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + float(args.timeout)
    while True:
        requests = sorted(bridge.glob("request-req-*.json"))
        for req_path in requests:
            request = json.loads(req_path.read_text(encoding="utf-8"))
            req_id = request.get("id") or req_path.stem.replace("request-", "")
            if (bridge / ("handled-%s.json" % req_id)).is_file():
                continue
            response = bridge / ("response-%s.json" % req_id)
            error = bridge / ("error-%s.txt" % req_id)
            if error.is_file() and not response.is_file():
                print("ERROR for %s:\n%s" % (req_id, error.read_text(encoding="utf-8")),
                      flush=True)
            if response.is_file():
                # Response already written; wait for the driver to handle it.
                continue
            if args.full:
                shown = request
            else:
                shown = {
                    "id": request.get("id"),
                    "kind": request.get("kind"),
                    "waiting_text": request.get("waiting_text"),
                    "payload": request.get("payload"),
                    "actions_so_far": [
                        {"action": a.get("action"), "result": a.get("result")}
                        for a in (request.get("actions_so_far") or [])[-8:]
                    ],
                    "allowed_tools": list((request.get("allowed_tools") or {}).keys()),
                    "fixture_notes": {
                        "mailbox_url": (request.get("fixture_facts") or {}).get("mailbox_url"),
                        "essay_answers": (request.get("fixture_facts") or {}).get("essay_answers"),
                    },
                }
            print(json.dumps(shown, indent=2, ensure_ascii=False), flush=True)
            return 0
        if time.time() >= deadline:
            print("No pending human-bridge request.", flush=True)
            return 1
        time.sleep(0.5)


def cmd_respond(args) -> int:
    bridge = _bridge_dir(args)
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    elif args.json is not None:
        text = args.json
    else:
        text = sys.stdin.read()
    try:
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        print("Invalid JSON response: %s" % exc, file=sys.stderr)
        return 2
    if not isinstance(data, dict):
        print("Response must be a JSON object", file=sys.stderr)
        return 2
    rid = args.request_id.strip()
    if not re.match(r"^req-\d+$", rid):
        print("Request id must look like req-0001", file=sys.stderr)
        return 2
    if not (bridge / ("request-%s.json" % rid)).is_file():
        print("No such request: %s" % rid, file=sys.stderr)
        return 2
    _atomic_write(bridge / ("response-%s.json" % rid),
                  json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print("Wrote response for %s" % rid)
    return 0


def cmd_list(args) -> int:
    bridge = _bridge_dir(args)
    if not bridge.is_dir():
        print("No bridge directory yet: %s" % bridge)
        return 0
    for req_path in sorted(bridge.glob("request-req-*.json")):
        request = json.loads(req_path.read_text(encoding="utf-8"))
        req_id = request.get("id") or req_path.stem.replace("request-", "")
        state = "pending"
        if (bridge / ("handled-%s.json" % req_id)).is_file():
            state = "handled"
        elif (bridge / ("error-%s.txt" % req_id)).is_file():
            state = "error"
        elif (bridge / ("response-%s.json" % req_id)).is_file():
            state = "responding"
        print("%s  %-8s  %s" % (req_id, state, request.get("kind")))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="External human bridge helper.")
    parser.add_argument("--dir", help="Override bridge directory")
    sub = parser.add_subparsers(dest="command", required=True)
    p_wait = sub.add_parser("wait", help="Wait for and print the next pending request")
    p_wait.add_argument("--timeout", type=float, default=120)
    p_wait.add_argument("--full", action="store_true",
                        help="Print full request including fixture facts/tool descriptions")
    p_wait.set_defaults(func=cmd_wait)
    p_resp = sub.add_parser("respond", help="Write a response for a pending request")
    p_resp.add_argument("request_id")
    p_resp.add_argument("--json", dest="json", default=None)
    p_resp.add_argument("--file", default=None)
    p_resp.set_defaults(func=cmd_respond)
    p_list = sub.add_parser("list", help="List bridge requests and states")
    p_list.set_defaults(func=cmd_list)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
