#!/bin/zsh
set -eu

ROOT="${0:A:h}"
RUNTIME="$HOME/.local/lib/read-sensor"
LABEL="io.github.oliwertwister.read-sensor"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/Library/Logs/read-sensor"
DOMAIN="gui/$(id -u)"
PYTHON="${READ_SENSOR_PYTHON:-python3.13}"

mkdir -p "$RUNTIME" "${PLIST:h}" "$LOG_DIR"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Python 3.13 is required to install the collector CLI environment." >&2
  exit 1
fi

cp "$ROOT/collector.py" "$ROOT/publish.sh" "$ROOT/requirements-cli.txt" "$RUNTIME/"
mkdir -p "$RUNTIME/read_sensor/cli"
cp "$ROOT/read_sensor/__init__.py" "$RUNTIME/read_sensor/"
cp "$ROOT/read_sensor/cli/__init__.py" "$RUNTIME/read_sensor/cli/"
cp "$ROOT/read_sensor/cli/collector.py" "$RUNTIME/read_sensor/cli/"
chmod 700 "$RUNTIME/collector.py" "$RUNTIME/publish.sh"
"$PYTHON" -m venv "$RUNTIME/.venv"
"$RUNTIME/.venv/bin/python" -m pip install \
  --disable-pip-version-check \
  --require-hashes \
  -r "$RUNTIME/requirements-cli.txt"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string>
    <string>$RUNTIME/publish.sh</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>StartInterval</key>
  <integer>300</integer>
  <key>ProcessType</key>
  <string>Background</string>
  <key>LowPriorityIO</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$LOG_DIR/collector.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/collector-error.log</string>
</dict>
</plist>
PLIST

chmod 600 "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "$DOMAIN" "$PLIST" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
launchctl kickstart -k "$DOMAIN/$LABEL"

echo "Installed $LABEL (outbound HTTPS every 300 seconds)."
echo "Runtime copy: $RUNTIME"
