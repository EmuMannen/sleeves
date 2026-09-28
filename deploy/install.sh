#!/usr/bin/env bash
# Installs/updates Sleeves as a systemd service.
#
# Creates a system user "sleeves", deploys backend/ + frontend/ into
# /opt/sleeves, builds a venv there, writes a default MPD config to
# /etc/sleeves/sleeves.env (left untouched on re-runs), and registers the
# systemd unit. Safe to re-run to deploy an update -- it refreshes the code
# and venv and restarts the service if it's already running.
#
# Usage: sudo ./install.sh
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR=/opt/sleeves
ENV_DIR=/etc/sleeves
SERVICE_USER=sleeves

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo)." >&2
  exit 1
fi

if ! id "$SERVICE_USER" &>/dev/null; then
  useradd --system --home-dir "$APP_DIR" --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
  echo "Created system user '$SERVICE_USER'."
fi

mkdir -p "$APP_DIR" "$ENV_DIR"

rm -rf "$APP_DIR/backend" "$APP_DIR/frontend"
cp -a "$SRC_DIR/backend" "$SRC_DIR/frontend" "$APP_DIR/"
cp "$SRC_DIR/requirements.txt" "$APP_DIR/"
find "$APP_DIR" -name '__pycache__' -exec rm -rf {} +

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --upgrade pip -q
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt" -q

if [[ ! -f "$ENV_DIR/sleeves.env" ]]; then
  cp "$SRC_DIR/deploy/sleeves.env.example" "$ENV_DIR/sleeves.env"
  echo "Wrote default $ENV_DIR/sleeves.env (MPD at 127.0.0.1:6600) -- edit it if that's not right."
fi
chown root:"$SERVICE_USER" "$ENV_DIR/sleeves.env"
chmod 640 "$ENV_DIR/sleeves.env"

chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR"

install -m 644 "$SRC_DIR/deploy/sleeves.service" /etc/systemd/system/sleeves.service
systemctl daemon-reload

if systemctl is-active --quiet sleeves; then
  echo "Restarting running service..."
  systemctl restart sleeves
  systemctl status --no-pager sleeves
else
  echo
  echo "Installed. Start it with:"
  echo "  sudo systemctl enable --now sleeves"
  echo "  sudo systemctl status sleeves"
  echo "  journalctl -u sleeves -f"
fi
