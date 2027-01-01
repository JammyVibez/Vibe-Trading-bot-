#!/usr/bin/env bash
# Portable supervisor for hosts without systemd (containers, sandboxes, PaaS).
# Restarts the engine on crash with a capped backoff. Ctrl-C stops it cleanly.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
mkdir -p cache out/charts out/signals logs

export PORT="${PORT:-12000}"
export MPLBACKEND="${MPLBACKEND:-Agg}"
export PYTHONUNBUFFERED=1

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

PIDFILE="logs/signal-desk.pid"
echo $$ > "$PIDFILE"
trap 'rm -f "$PIDFILE"; exit 0' INT TERM

backoff=2
while true; do
  echo "[$(date -u +%FT%TZ)] starting signal-desk on port $PORT"
  python3 server.py
  code=$?
  if [ $code -eq 0 ]; then
    echo "[$(date -u +%FT%TZ)] exited cleanly, not restarting"
    break
  fi
  echo "[$(date -u +%FT%TZ)] crashed (exit $code), retrying in ${backoff}s"
  sleep "$backoff"
  backoff=$(( backoff < 60 ? backoff * 2 : 60 ))
done
