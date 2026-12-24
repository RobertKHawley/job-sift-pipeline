#!/usr/bin/env python3
"""Create a clean staging copy of the current working tree for the E2E test.

Copies tracked files (using their current working-tree contents, including
uncommitted edits) plus untracked non-ignored files, while excluding all
gitignored/private runtime state. The host repository is never mounted into
the test container.

Usage:
    python3 tests/e2e/prepare_workspace.py [--repo ROOT] [--out .e2e/workspace]
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

EXCLUDED_TOP = {
    ".git", ".sift", ".apply", "runs", "career-ops", ".e2e",
    ".pytest_cache", "node_modules", "__pycache__",
}
EXCLUDED_FILES = {
    ".opencode/opencode.json",
}
EXCLUDED_PREFIXES = (
    ".agents/skills/browser-use/",
    "tests/e2e/artifacts/",
)
EXCLUDED_NAMES = (".env",)


def is_excluded(rel: str) -> bool:
    parts = Path(rel).parts
    if not parts:
        return True
    if parts[0] in EXCLUDED_TOP:
        return True
    if rel in EXCLUDED_FILES:
        return True
    if any(rel == prefix.rstrip("/") or rel.startswith(prefix) for prefix in EXCLUDED_PREFIXES):
        return True
    name = parts[-1]
    if name == ".env" or name.startswith(".env."):
        if not name.endswith(".example"):
            return True
    if name in ("__pycache__", ".pytest_cache") or name.endswith((".pyc", ".pyo")):
        return True
    return False


def list_files(repo: Path) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "-co", "--exclude-standard"],
            cwd=str(repo), capture_output=True, check=True,
        )
        names = [part.decode("utf-8", "surrogateescape")
                 for part in proc.stdout.split(b"\0") if part]
    except (OSError, subprocess.CalledProcessError):
        names = []
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in EXCLUDED_TOP and d != ".git"]
            for name in files:
                names.append(str(Path(root, name).relative_to(repo)))
    return sorted(set(names))


def prepare(repo: Path, out: Path) -> dict:
    repo = repo.resolve()
    out = out.resolve()
    if out == repo or repo not in out.parents:
        # .e2e/workspace lives inside the repo by default; allow it, but never
        # a parent or the repo itself.
        raise ValueError("staging output must be inside the repository")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    copied = 0
    skipped = 0
    for rel in list_files(repo):
        if is_excluded(rel):
            skipped += 1
            continue
        source = repo / rel
        if not source.is_file() or source.is_symlink():
            skipped += 1
            continue
        target = out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied += 1
    # Local gitignored runtime state must never appear in the staging copy.
    for forbidden in (".sift", ".apply", "runs", "career-ops"):
        if (out / forbidden).exists():
            raise RuntimeError("private runtime path leaked into staging workspace: " + forbidden)
    if (out / ".opencode" / "opencode.json").exists():
        raise RuntimeError("per-user OpenCode config leaked into staging workspace")
    return {"workspace": str(out), "copied": copied, "skipped": skipped}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    out = Path(args.out).resolve() if args.out else repo / ".e2e" / "workspace"
    result = prepare(repo, out)
    print(f"staged {result['copied']} files into {result['workspace']} "
          f"(skipped {result['skipped']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
