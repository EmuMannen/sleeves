#!/usr/bin/env bash
# Installs/updates Sleeves as a systemd service.
#
# Deploys frontend/ and serve.py into /opt/sleeves and registers the
# systemd unit. By default Sleeves is served by serve.py, a thin
# stdlib-only wrapper around Python's http.server -- no packages, no
# venv, no pip. Safe to re-run to deploy an update -- it refreshes the
# files and restarts the service if it's already running.
#
# Pass --with-static-web-server to serve it with static-web-server
# instead (see static-web-server.toml for why it needs that config
# file, not just CLI flags, to match serve.py's caching behavior).
# Falls back to serve.py automatically -- same as not passing the flag
# at all -- if no prebuilt binary is staged at
# target/<arch>/static-web-server for this machine's architecture
# (<arch> = `uname -m`); this script only deploys a prebuilt binary, it
# doesn't build one.
#
# Usage: sudo ./install.sh [--with-static-web-server]
set -euo pipefail

WITH_STATIC_WEB_SERVER=0
for arg in "$@"; do
  case "$arg" in
    --with-static-web-server) WITH_STATIC_WEB_SERVER=1 ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 1
      ;;
  esac
done

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR=/opt/sleeves

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo)." >&2
  exit 1
fi

arch="$(uname -m)"
SWS_SRC="$SRC_DIR/packaging/target/$arch/static-web-server"
USE_SWS=0
if [[ "$WITH_STATIC_WEB_SERVER" -eq 1 ]]; then
  if [[ -f "$SWS_SRC" ]]; then
    USE_SWS=1
  else
    echo "--with-static-web-server given but no prebuilt binary for" >&2
    echo "architecture '$arch' (looked in $SRC_DIR/packaging/target/$arch/)." >&2
    echo "Falling back to serve.py." >&2
  fi
fi

mkdir -p "$APP_DIR"
rm -rf "$APP_DIR/frontend"
cp -a "$SRC_DIR/frontend" "$APP_DIR/"
install -m 644 "$SRC_DIR/packaging/serve.py" "$APP_DIR/serve.py"

if [[ "$USE_SWS" -eq 1 ]]; then
  install -m 755 "$SWS_SRC" /usr/local/bin/static-web-server
  install -m 644 "$SRC_DIR/packaging/static-web-server.toml" "$APP_DIR/static-web-server.toml"
  exec_start="/usr/local/bin/static-web-server --config-file $APP_DIR/static-web-server.toml"
  echo "Installed /usr/local/bin/static-web-server ($arch); serving via static-web-server."
else
  exec_start="/usr/bin/python3 $APP_DIR/serve.py 8080 --directory $APP_DIR/frontend --bind 0.0.0.0"
  echo "Serving via serve.py."
fi

sed "s#@EXEC_START@#$exec_start#" "$SRC_DIR/packaging/systemd/sleeves.service" \
  | install -m 644 /dev/stdin /etc/systemd/system/sleeves.service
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
