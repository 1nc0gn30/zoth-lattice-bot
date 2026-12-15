#!/usr/bin/env bash
# start_companion.sh — Launch ZOTH OS v3.2 Live Telepresence & AI Companion Deck
# Uses the repo virtualenv (faster-whisper + pyserial) and strictly targets the
# LAFVIN ESP32-S3 CP2102 UART bridge (never touches /dev/ttyACM* boards).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Load optional git-ignored local overrides (e.g. external drive / rclone export paths)
if [[ -f "$REPO_DIR/.env.local" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$REPO_DIR/.env.local"
  set +a
fi
PY="$REPO_DIR/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  PY="$(command -v python3)"
fi

HOST="${ZOTH_DECK_HOST:-127.0.0.1}"
PORT="${ZOTH_DECK_PORT:-8000}"
HTTPS_PORT="${ZOTH_DECK_HTTPS_PORT:-8444}"
SERIAL_PORT="${ZOTH_SERIAL_PORT:-}"

if [[ -z "$SERIAL_PORT" ]]; then
  for cand in \
    /dev/serial/by-id/usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller_0001-if00-port0 \
    /dev/ttyUSB0 \
    /dev/ttyUSB1; do
    if [[ -e "$cand" ]]; then
      SERIAL_PORT="$cand"
      break
    fi
  done
fi

ARGS=(--port "$PORT" --https-port "$HTTPS_PORT")
if [[ "${1:-}" == "--lan" || "${ZOTH_DECK_LAN:-0}" == "1" ]]; then
  ARGS+=(--lan)
  [[ "${1:-}" == "--lan" ]] && shift
else
  ARGS+=(--host "$HOST")
fi
if [[ -n "$SERIAL_PORT" ]]; then
  ARGS+=(--serial "$SERIAL_PORT")
fi

exec "$PY" "$REPO_DIR/host/zoth_os_server.py" "${ARGS[@]}" "$@"
