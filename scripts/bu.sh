#!/usr/bin/env bash
# Run browser-use against the shared persistent browser with a per-agent owner.
#
#   scripts/bu.sh job-sifter <<'PY'
#   print(page_info())
#   PY
set -euo pipefail

owner="${1:-}"
if [ -z "$owner" ]; then
  echo "usage: scripts/bu.sh <owner> [browser-use args...]" >&2
  exit 2
fi
shift || true

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

cdp="$(python3 - <<'PY'
import sys
sys.path.insert(0, "scripts")
import paths
cfg, _ = paths.load_config(strict=False)
print(paths.selected_cdp(cfg) or "")
PY
)"

export BU_NAME="${BU_NAME:-job-sift-pipeline-${owner}}"
export BH_OWNER="$owner"
if [ -n "$cdp" ]; then
  export BU_CDP_URL="$cdp"
fi

if ! command -v browser-use >/dev/null 2>&1; then
  echo "browser-use is not on PATH (install: uv tool install browser-use==1.0.12)" >&2
  exit 127
fi

exec browser-use "$@"
