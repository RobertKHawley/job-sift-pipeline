#!/usr/bin/env bash
# Install Docker Engine + Compose plugin inside a WSL2 Ubuntu/Debian distro.
# Run this yourself; it needs sudo (it does not read or store any API keys):
#
#     bash tests/e2e/install-docker-wsl.sh
#
# Afterwards open a new shell (so the docker group applies) and verify with:
#     docker run --rm hello-world && docker compose version
set -euo pipefail

if ! command -v sudo >/dev/null 2>&1; then
  echo "sudo is required" >&2
  exit 1
fi

if ! grep -qiE 'ubuntu|debian' /etc/os-release; then
  echo "This installer supports Ubuntu/Debian only." >&2
  exit 1
fi

if command -v docker >/dev/null 2>&1; then
  echo "docker is already installed: $(docker --version)"
else
  sudo apt-get update
  sudo apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg

  . /etc/os-release
  install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL "https://download.docker.com/linux/${ID}/gpg" \
    -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc

  echo \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null

  sudo apt-get update
  sudo apt-get install -y \
    docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

# WSL2 with systemd (Ubuntu 24.04): enable the daemon. If systemd is not PID 1,
# enable it in /etc/wsl.conf and run `wsl --shutdown` from Windows, or run
# `sudo dockerd &` manually.
if [ "$(cat /proc/1/comm 2>/dev/null || true)" = "systemd" ]; then
  sudo systemctl enable --now docker
else
  echo "systemd is not PID 1; start the daemon manually with: sudo dockerd &" >&2
fi

if [ -n "${USER:-}" ] && id "$USER" >/dev/null 2>&1; then
  if ! id -nG "$USER" | tr ' ' '\n' | grep -qx docker; then
    sudo usermod -aG docker "$USER"
    echo "Added $USER to the docker group. Open a new shell (or run: newgrp docker)."
  fi
fi

echo
echo "Docker installed. Verify with:"
echo "  newgrp docker"
echo "  docker run --rm hello-world"
echo "  docker compose version"
