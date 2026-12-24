# syntax=docker/dockerfile:1
#
# E2E workbench: a bare fresh-user desktop environment for the job-sift pipeline.
# Contains only the base OS, OpenCode V2 runtime (with auth supplied at runtime),
# a headless-but-visible Sway/Wayland desktop served through noVNC, and
# isolated test-harness tooling under /opt/e2e. Project dependencies (PyYAML,
# uv, browser-use/browser-harness, browser-use skill, Chrome) are installed by
# the setup agent inside the running container. No project secrets are baked in.
FROM ubuntu:24.04

ARG UID=1000
ARG GID=1000
ARG OPENCODE_VERSION=2.5.1
ARG PLAYWRIGHT_VERSION=1.55.0

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=UTC \
    DISPLAY=:0 \
    WAYLAND_DISPLAY=wayland-1 \
    XDG_RUNTIME_DIR=/tmp/runtime-tester \
    XDG_SESSION_TYPE=wayland \
    PATH=/usr/local/bin:/home/tester/.local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONUNBUFFERED=1 \
    BROWSER_USE_NO_UPDATE_CHECK=1 \
    OPENCODE_SERVER_PASSWORD=e2e-local-password

# --- bare OS base + virtual desktop + agent runtime only --------------------
# Project dependencies (PyYAML, uv, browser-use/browser-harness, browser-use
# skill, Chrome/Chromium) are deliberately NOT installed here: job-setup must
# detect and install them during the simulated fresh-user setup.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl gnupg git jq tar \
      ripgrep sudo \
      python3 python3-venv \
      sway wayvnc websockify xwayland \
      xdotool wmctrl x11-utils grim \
      supervisor tini dbus-x11 \
      fonts-liberation xdg-utils \
    && cd /tmp \
    && apt-get download novnc \
    && dpkg-deb -x novnc_*.deb /tmp/novnc-extract \
    && mkdir -p /usr/share/novnc \
    && cp -a /tmp/novnc-extract/usr/share/novnc/. /usr/share/novnc/ \
    && rm -rf /tmp/novnc-extract /tmp/novnc_*.deb \
    && rm -rf /var/lib/apt/lists/*

# Test-harness tooling only (not exposed on the user PATH). Playwright attaches
# to Chrome over CDP; no browser is bundled or preinstalled.
RUN python3 -m venv /opt/e2e/venv \
    && /opt/e2e/venv/bin/pip install --no-cache-dir \
         "playwright==${PLAYWRIGHT_VERSION}" pyyaml

# Container-safe Chrome launcher: present on PATH, but does nothing useful
# until job-setup installs Google Chrome/Chromium into /opt/google/chrome or
# /usr/bin. It adds flags Chrome needs inside the test container.
COPY docker/e2e/chrome-wrapper /usr/local/bin/google-chrome
RUN chmod 0755 /usr/local/bin/google-chrome

# --- OpenCode V2 (platform: needed to run the setup agent itself) ------------
RUN curl -fsSL https://opencode.ai/install \
      | bash -s -- --version "${OPENCODE_VERSION}" \
    && install -m0755 /root/.opencode/bin/opencode /usr/local/bin/opencode \
    && opencode --version

# --- non-root tester user ----------------------------------------------------
# Ubuntu 24.04 base images ship an `ubuntu` user at UID/GID 1000; replace it
# with `tester` using the requested host UID/GID so bind mounts line up.
RUN (getent passwd ubuntu >/dev/null && (userdel -r ubuntu || userdel ubuntu) || true) \
    && (getent group ubuntu >/dev/null && groupdel ubuntu || true) \
    && groupadd -g "${GID}" tester \
    && useradd -m -u "${UID}" -g "${GID}" -s /bin/bash tester \
    && mkdir -p /home/tester/Downloads /home/tester/.config /home/tester/.local/share \
    && chown -R "${UID}:${GID}" /home/tester \
    && echo 'tester ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/tester \
    && chmod 0440 /etc/sudoers.d/tester \
    && visudo -cf /etc/sudoers.d/tester

ENV HOME=/home/tester USER=tester

COPY docker/e2e/sway.conf /opt/e2e/sway.conf
COPY docker/e2e/supervisord.conf /opt/e2e/supervisord.conf
COPY docker/e2e/entrypoint.sh /opt/e2e/entrypoint.sh
COPY docker/e2e/healthcheck.sh /opt/e2e/healthcheck.sh
RUN chmod 0755 /opt/e2e/entrypoint.sh /opt/e2e/healthcheck.sh \
    && chmod 0644 /opt/e2e/sway.conf /opt/e2e/supervisord.conf

USER ${UID}:${GID}
WORKDIR /workspace
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/opt/e2e/entrypoint.sh"]
CMD ["supervisord", "-n", "-c", "/opt/e2e/supervisord.conf"]
