#!/usr/bin/env bash
# Repeatable Docker end-to-end fresh-user test for the job-sift pipeline.
#
# Runtime inputs (explicitly provided; never read from host OpenCode auth):
#   TYPESAFE_API_KEY (or JEV_API_KEY)  TypeSafe/Jev key for URL Sifter + browser-use
#   OPENCODE_MODEL                     provider/model[#variant] for pipeline agents
#   OPENCODE_SETUP_MODEL               optional model for job-setup (default: OPENCODE_MODEL)
#   OPENCODE_AUTH_FILE                 path to `opencode auth export` JSON (any provider)
#   OPENCODE_ENV_FILE                  or path to KEY=VALUE file with provider env vars
#
# Missing interactive values are prompted for. Secrets are staged under
# .e2e/secrets (chmod 700, gitignored), used only by the ephemeral container and
# removed afterwards unless --keep is passed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
COMPOSE_FILE="$ROOT/tests/e2e/docker-compose.yml"
E2E_DIR="$ROOT/.e2e"
SECRETS_DIR="$E2E_DIR/secrets"

MANUAL=0
KEEP=0
SKIP_UNIT=0
EXTRA_ARGS=()
ENV_FILE="${OPENCODE_ENV_FILE:-}"
AUTH_FILE="${OPENCODE_AUTH_FILE:-}"

usage() {
  cat <<'EOF'
Usage: tests/e2e/run.sh [options]

Options:
  --manual-steps       Pause for operator actions via noVNC where automation exists
  --keep               Leave containers/workspace/secrets for debugging
  --skip-unit-tests    Skip the offline unit-test preflight
  --env-file PATH      KEY=VALUE file with provider env vars (e.g. DEEPSEEK_API_KEY=...)
  --auth-file PATH     JSON file exported by `opencode auth export`
  --timeout-main N     Main phase timeout seconds (default 2400)
  --timeout-status N   Status-sync timeout seconds (default 600)
  -h, --help           Show this help

Environment equivalents: TYPESAFE_API_KEY/JEV_API_KEY, OPENCODE_MODEL,
OPENCODE_SETUP_MODEL, OPENCODE_ENV_FILE, OPENCODE_AUTH_FILE.
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --manual-steps) MANUAL=1; shift ;;
    --keep) KEEP=1; shift ;;
    --skip-unit-tests) SKIP_UNIT=1; shift ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --auth-file) AUTH_FILE="$2"; shift 2 ;;
    --timeout-main) EXTRA_ARGS+=("--timeout-main" "$2"); shift 2 ;;
    --timeout-status) EXTRA_ARGS+=("--timeout-status" "$2"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  cat >&2 <<'EOF'
Docker is not installed. Run the installer yourself first (it needs sudo):

    bash tests/e2e/install-docker-wsl.sh

Then open a new shell (or run `newgrp docker`) and re-run this script.
EOF
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "docker compose plugin is missing. Run: bash tests/e2e/install-docker-wsl.sh" >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker daemon is not reachable. Is docker running and is $USER in the docker group?" >&2
  exit 1
fi

prompt_secret() {
  local var="$1" label="$2"
  if [ -n "${!var:-}" ]; then return 0; fi
  read -r -s -p "$label: " value
  echo >&2
  printf -v "$var" '%s' "$value"
  export "$var"
}

model_set() {
  [ -n "${OPENCODE_MODEL:-}" ]
}

# Provider env lines are parsed later, after the secrets directory is ready.

env_quote() {
  local v="$1"
  # Compose env_file: plain values are safest; single-quote anything else
  # (e.g. '#' in model#variant). Reject quotes/newlines.
  if [[ "$v" =~ ^[A-Za-z0-9_./:@%+,=-]+$ ]]; then
    printf '%s' "$v"
  elif [[ "$v" != *"'"* && "$v" != *$'\n'* ]]; then
    printf "'%s'" "$v"
  else
    echo "Runtime value contains unsupported characters (single quote/newline)" >&2
    exit 1
  fi
}

strip_quotes() {
  local v="$1"
  if [[ "$v" == \"*\" && "$v" == *\" ]]; then
    v="${v#\"}"; v="${v%\"}"
  elif [[ "$v" == \'*\' && "$v" == *\' ]]; then
    v="${v#\'}"; v="${v%\'}"
  fi
  printf '%s' "$v"
}

if [ -z "${TYPESAFE_API_KEY:-}" ] && [ -z "${JEV_API_KEY:-}" ]; then
  prompt_secret TYPESAFE_API_KEY "Jev API key (TypeSafe, hidden)"
fi
JEV_KEY="${TYPESAFE_API_KEY:-${JEV_API_KEY:-}}"
if [ -z "$JEV_KEY" ]; then echo "A Jev API key is required." >&2; exit 1; fi
export JEV_API_KEY="$JEV_KEY"
export TYPESAFE_API_KEY="$JEV_KEY"

if ! model_set; then
  read -r -p "OpenCode model (provider/model[#variant], e.g. deepseek/deepseek-flash#low): " OPENCODE_MODEL
  export OPENCODE_MODEL
fi
if [[ "${OPENCODE_MODEL:-}" != *"/"* ]]; then
  echo "OPENCODE_MODEL must be provider/model[#variant]" >&2; exit 1
fi
OPENCODE_SETUP_MODEL="${OPENCODE_SETUP_MODEL:-$OPENCODE_MODEL}"
export OPENCODE_SETUP_MODEL

# Provider credentials: explicit file/export, or prompt for one provider env pair.
PROVIDER_KV=""
if [ -z "$AUTH_FILE" ] && [ -z "$ENV_FILE" ]; then
  echo "OpenCode provider credentials are not configured."
  echo "You can provide any OpenCode-supported provider, e.g.:"
  echo "  - path to 'opencode auth export' JSON, or"
  echo "  - path to a KEY=VALUE env file with your provider API key(s), or"
  echo "  - enter a provider API key env var name below (e.g. DEEPSEEK_API_KEY)."
  read -r -p "Path to OpenCode auth export JSON file (leave blank to skip): " AUTH_FILE
  if [ -z "$AUTH_FILE" ]; then
    read -r -p "Path to provider env file (leave blank to enter an API key now): " ENV_FILE
    if [ -z "$ENV_FILE" ]; then
      read -r -p "Provider API key env var name (e.g. DEEPSEEK_API_KEY): " provider_var
      if [[ ! "$provider_var" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
        echo "A valid provider credential source is required." >&2; exit 1
      fi
      prompt_secret "$provider_var" "Value for $provider_var (hidden)"
      PROVIDER_KV="$provider_var=${!provider_var}"
    fi
  fi
fi
if [ -z "$AUTH_FILE" ] && [ -z "$ENV_FILE" ] && [ -z "$PROVIDER_KV" ]; then
  echo "Provide OPENCODE_AUTH_FILE or OPENCODE_ENV_FILE/--env-file." >&2; exit 1
fi
if [ -n "$AUTH_FILE" ] && [ ! -f "$AUTH_FILE" ]; then
  echo "OpenCode auth file not found: $AUTH_FILE" >&2; exit 1
fi
if [ -n "$ENV_FILE" ] && [ ! -f "$ENV_FILE" ]; then
  echo "Provider env file not found: $ENV_FILE" >&2; exit 1
fi

rm -rf "$E2E_DIR/workspace" "$E2E_DIR/home" "$E2E_DIR/artifacts" "$SECRETS_DIR"
mkdir -p "$E2E_DIR/home" "$E2E_DIR/artifacts" "$SECRETS_DIR"
chmod 700 "$SECRETS_DIR"
RUNTIME_ENV="$SECRETS_DIR/runtime.env"
{
  printf 'TYPESAFE_API_KEY=%s\n' "$(env_quote "$TYPESAFE_API_KEY")"
  printf 'JEV_API_KEY=%s\n' "$(env_quote "$JEV_API_KEY")"
  printf 'OPENCODE_MODEL=%s\n' "$(env_quote "$OPENCODE_MODEL")"
  printf 'OPENCODE_SETUP_MODEL=%s\n' "$(env_quote "$OPENCODE_SETUP_MODEL")"
} > "$RUNTIME_ENV"
if [ -n "$ENV_FILE" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [ -z "$line" ] && continue
    case "$line" in \#*) continue ;; esac
    if [[ "$line" =~ ^export[[:space:]]+ ]]; then line="${line#export }"; fi
    if [[ ! "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; then
      echo "Invalid provider env line (expected KEY=VALUE): ${line%%=*}" >&2; exit 1
    fi
    key="${line%%=*}"; value="$(strip_quotes "${line#*=}")"
    printf '%s=%s\n' "$key" "$(env_quote "$value")" >> "$RUNTIME_ENV"
  done < "$ENV_FILE"
elif [ -n "$PROVIDER_KV" ]; then
  printf '%s=%s\n' "${PROVIDER_KV%%=*}" "$(env_quote "${PROVIDER_KV#*=}")" >> "$RUNTIME_ENV"
fi
if [ -n "$AUTH_FILE" ]; then
  cp "$AUTH_FILE" "$SECRETS_DIR/opencode-auth.json"
  chmod 600 "$SECRETS_DIR/opencode-auth.json"
fi
chmod 600 "$RUNTIME_ENV"

export E2E_UID="$(id -u)"
export E2E_GID="$(id -g)"

cleanup() {
  local rc=$?
  if [ "$KEEP" -eq 1 ]; then
    echo "[e2e] --keep set: containers left running."
    echo "[e2e] noVNC: http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale"
    echo "[e2e] artifacts: $E2E_DIR/artifacts"
    return
  fi
  (cd "$ROOT" && docker compose -f "$COMPOSE_FILE" logs --no-color > "$E2E_DIR/artifacts/docker-logs.txt" 2>&1) || true
  (cd "$ROOT" && docker compose -f "$COMPOSE_FILE" down --remove-orphans >/dev/null 2>&1) || true
  rm -rf "$SECRETS_DIR" "$E2E_DIR/workspace" "$E2E_DIR/home"
  echo "[e2e] artifacts: $E2E_DIR/artifacts"
  exit $rc
}
trap cleanup EXIT

echo "[e2e] staging clean workspace copy (excluding private/runtime state)..."
python3 tests/e2e/prepare_workspace.py --repo "$ROOT" --out "$E2E_DIR/workspace"

echo "[e2e] building workbench image (first build can take several minutes)..."
docker compose -f "$COMPOSE_FILE" build

echo "[e2e] starting fixtures + virtual desktop..."
docker compose -f "$COMPOSE_FILE" up -d

echo "[e2e] waiting for desktop/OpenCode/fixtures health..."
ready=0
for _ in $(seq 1 90); do
  if docker compose -f "$COMPOSE_FILE" exec -T workbench /opt/e2e/healthcheck.sh >/dev/null 2>&1; then
    ready=1; break
  fi
  sleep 1
done
if [ "$ready" -ne 1 ]; then
  echo "[e2e] workbench did not become healthy; recent logs:" >&2
  docker compose -f "$COMPOSE_FILE" logs --tail=80 workbench >&2 || true
  exit 1
fi
echo "[e2e] visible desktop (noVNC): http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale"
echo "[e2e] external human bridge: $E2E_DIR/artifacts/human-bridge"
echo "[e2e]   inspect/respond with: python3 tests/e2e/human_bridge.py wait  |  respond <id> --json '<json>'"
if [ "$MANUAL" -eq 1 ]; then
  echo "[e2e] --manual-steps: leave this terminal attached and watch noVNC for prompts."
fi

DRIVER_ARGS=()
if [ "$MANUAL" -eq 1 ]; then DRIVER_ARGS+=(--manual-steps); fi
if [ "$SKIP_UNIT" -eq 1 ]; then DRIVER_ARGS+=(--skip-unit-tests); fi
DRIVER_ARGS+=("${EXTRA_ARGS[@]}")

set +e
if [ "$MANUAL" -eq 1 ] && [ -t 0 ]; then
  docker compose -f "$COMPOSE_FILE" exec workbench \
    /opt/e2e/venv/bin/python tests/e2e/run_e2e.py "${DRIVER_ARGS[@]}"
  rc=$?
else
  docker compose -f "$COMPOSE_FILE" exec -T workbench \
    /opt/e2e/venv/bin/python tests/e2e/run_e2e.py "${DRIVER_ARGS[@]}"
  rc=$?
fi
set -e
exit "$rc"
