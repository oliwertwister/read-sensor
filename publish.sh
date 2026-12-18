#!/bin/zsh
set -eu

ROOT="${0:A:h}"
CONFIG="${READ_SENSOR_CONFIG:-$HOME/.config/read-sensor/collector.env}"
PYTHON="$HOME/.local/lib/read-sensor/.venv/bin/python"

if [[ ! -x "$PYTHON" ]]; then
  echo "Collector CLI environment is missing; run install-schedule.sh first." >&2
  exit 1
fi

exec "$PYTHON" "$ROOT/collector.py" --config "$CONFIG"
