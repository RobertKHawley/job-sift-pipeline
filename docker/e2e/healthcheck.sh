#!/usr/bin/env bash
# Health probe used by the host launcher before starting the E2E driver.
set -euo pipefail

[ -S "$XDG_RUNTIME_DIR/wayland-1" ] || { echo "wayland socket missing"; exit 1; }
curl -fsS --max-time 3 http://127.0.0.1:6080/vnc.html >/dev/null || {
  echo "noVNC is not answering"; exit 1;
}
curl -fsS --max-time 3 -u "opencode:${OPENCODE_SERVER_PASSWORD}" \
  http://127.0.0.1:4096/api/info >/dev/null || {
  echo "OpenCode server is not answering"; exit 1;
}
curl -fsS --max-time 3 http://fixtures:8080/health >/dev/null || {
  echo "fixtures service is not answering"; exit 1;
}
echo "ready"
