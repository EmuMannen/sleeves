#!/usr/bin/env bash
# Installs/updates Sleeves as a systemd service.
#
# Deploys frontend/ and serve.py into /opt/sleeves and registers the
# systemd unit. No Python packages, no venv, no pip -- Sleeves is a
# static bundle served by serve.py, a thin stdlib-only wrapper around
# http.server (see systemd/sleeves.service). Safe to re-run to deploy
# an update -- it refreshes the files and restarts the service if it's
# already running.
#
# Usage: sudo ./install.sh
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR=/opt/sleeves

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo)." >&2
  exit 1
fi

mkdir -p "$APP_DIR"
rm -rf "$APP_DIR/frontend"
cp -a "$SRC_DIR/frontend" "$APP_DIR/"
install -m 644 "$SRC_DIR/packaging/serve.py" "$APP_DIR/serve.py"

install -m 644 "$SRC_DIR/packaging/systemd/sleeves.service" /etc/systemd/system/sleeves.service
systemctl daemon-reload

if systemctl is-active --quiet sleeves; then
  echo "Restarting running service..."
  systemctl restart sleeves
  systemctl status --no-pager sleeves
else
  echo
  echo "Installed to $APP_DIR."
  echo "Before starting: edit $APP_DIR/frontend/config.js and set"
  echo "SPINDLE_API_BASE to your spindle instance's URL."
  echo
  echo "Then:"
  echo "  sudo systemctl enable --now sleeves"
  echo "  sudo systemctl status sleeves"
  echo "  journalctl -u sleeves -f"
fi
