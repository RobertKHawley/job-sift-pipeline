#!/usr/bin/env bash
set -euo pipefail

# Runtime environment/secrets are provided by the launcher. If a plain env file
# was mounted instead of Compose env_file, load it for supervised processes.
if [ -f /run/secrets/runtime.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /run/secrets/runtime.env
  set +a
fi

mkdir -p "$HOME" "$HOME/Downloads" "$HOME/.config" "$HOME/.local/share/opencode" \
         /tmp/runtime-tester /tmp/e2e-artifacts
chmod 700 /tmp/runtime-tester

# Seed OpenCode provider auth from the runtime secret file (any provider).
if [ -f /run/secrets/opencode-auth.json ]; then
  cp /run/secrets/opencode-auth.json "$HOME/.local/share/opencode/auth.json"
  chmod 600 "$HOME/.local/share/opencode/auth.json"
fi

# Project dependencies (PyYAML, uv, browser-use/browser-harness, browser-use
# skill, Chrome) are intentionally not provisioned here; job-setup installs
# them during the simulated fresh-user setup.
exec "$@"
