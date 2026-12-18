#!/usr/bin/env python3
"""Shared human-wait protocol for deterministic scripts and agents.

Subagents never block on a human themselves. They end their turn with a
`status: waiting` report; the orchestrator (`job-seeker`) asks the human, waits
for an explicit "done"/answer, and resumes the same child session.

Scripts use this helper to write a durable `runs/<id>/waiting.json` marker and
emit the same payload shape:

    python3 scripts/human_wait.py request --run-id <id> --agent job-scraper \
        --step login --reason login \
        --human-action "Log in to Indeed in the visible browser tab" \
        --steps "Switch to the browser window" --steps "Sign in to Indeed" \
        --done-when "You can see the job results page"
    python3 scripts/human_wait.py status --run-id <id>
    python3 scripts/human_wait.py clear --run-id <id>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import paths  # noqa: E402


def _wait_dir(run_id: str | None = None, run_dir: Path | None = None) -> Path:
    if run_dir is not None:
        return Path(run_dir)
    if not run_id:
        raise ValueError("run_id or run_dir is required")
    return paths.ensure_run(run_id)


def request(*, agent: str, step: str, reason: str, human_action: str,
            steps: list[str] | None = None, done_when: str = "",
            question: str | None = None, run_id: str | None = None,
            run_dir: Path | None = None, extra: dict | None = None) -> dict:
    """Record a waiting marker and return the standard report payload."""
    directory = _wait_dir(run_id, run_dir)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": "waiting",
        "reason": reason,
        "agent": agent,
        "step": step,
        "human_action": human_action,
        "steps": list(steps or []),
        "done_when": done_when,
    }
    if question:
        payload["question"] = question
    if extra:
        for key, value in extra.items():
            if key not in payload and value is not None:
                payload[key] = value
    payload["requested_at"] = paths.now()
    waiting_path = directory / "waiting.json"
    waiting_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    payload["waiting_file"] = str(waiting_path)
    return payload


def clear(*, run_id: str | None = None, run_dir: Path | None = None,
          outcome: str = "done", note: str = "") -> dict:
    """Archive and remove the waiting marker after the human finished."""
    directory = _wait_dir(run_id, run_dir)
    waiting_path = directory / "waiting.json"
    if not waiting_path.is_file():
        return {"status": "none", "waiting_file": str(waiting_path)}
    try:
        original = json.loads(waiting_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        original = {}
    record = {
        "resolved_at": paths.now(),
        "outcome": outcome,
        "note": note,
        "waiting": original,
    }
    log_path = directory / "waiting-log.jsonl"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    waiting_path.unlink()
    return {"status": "cleared", "waiting_file": str(waiting_path),
            "log": str(log_path)}


def status(*, run_id: str | None = None, run_dir: Path | None = None) -> dict:
    directory = _wait_dir(run_id, run_dir)
    waiting_path = directory / "waiting.json"
    if not waiting_path.is_file():
        return {"status": "none", "waiting_file": str(waiting_path)}
    try:
        data = json.loads(waiting_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"status": "unreadable", "waiting_file": str(waiting_path),
                "reason": str(exc)}
    data["waiting_file"] = str(waiting_path)
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="Shared human-wait protocol helper.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_req = sub.add_parser("request", help="write a waiting marker and print payload")
    p_req.add_argument("--run-id")
    p_req.add_argument("--run-dir")
    p_req.add_argument("--agent", required=True)
    p_req.add_argument("--step", required=True)
    p_req.add_argument("--reason", default="login")
    p_req.add_argument("--human-action", required=True)
    p_req.add_argument("--steps", action="append", default=[])
    p_req.add_argument("--done-when", default="")
    p_req.add_argument("--question")

    p_status = sub.add_parser("status", help="show the waiting marker for a run")
    p_status.add_argument("--run-id", required=True)

    p_clear = sub.add_parser("clear", help="archive and remove the waiting marker")
    p_clear.add_argument("--run-id", required=True)
    p_clear.add_argument("--outcome", default="done")
    p_clear.add_argument("--note", default="")

    args = parser.parse_args()
    if args.command == "request":
        payload = request(
            run_id=args.run_id,
            run_dir=Path(args.run_dir) if args.run_dir else None,
            agent=args.agent, step=args.step, reason=args.reason,
            human_action=args.human_action, steps=args.steps,
            done_when=args.done_when, question=args.question,
        )
        print(json.dumps(payload, indent=2))
        return 0
    if args.command == "status":
        print(json.dumps(status(run_id=args.run_id), indent=2))
        return 0
    result = clear(run_id=args.run_id, outcome=args.outcome, note=args.note)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
