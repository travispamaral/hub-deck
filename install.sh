#!/bin/zsh
# One-time setup: Python environment, menu bar helper, and a login item that starts the helper.
set -euo pipefail
cd "$(dirname "$0")"
LABEL=com.travispamaral.deck
PLIST=~/Library/LaunchAgents/$LABEL.plist

if [[ ! -x .venv/bin/python ]]; then
  if command -v uv >/dev/null 2>&1; then
    U=(env -u UV_INDEX_URL -u PIP_INDEX_URL -u UV_PROJECT_ENVIRONMENT -u VIRTUAL_ENV UV_NO_CONFIG=1 uv)
    $U venv --quiet .venv
    $U pip install --quiet --python .venv/bin/python --index-url https://pypi.org/simple -r requirements.lock
  elif command -v python3 >/dev/null 2>&1; then
    python3 -m venv .venv
    .venv/bin/pip install --quiet --index-url https://pypi.org/simple -r requirements.lock
  else
    echo "Error: python3 (or uv) is required. Install Python 3.10+ and re-run ./install.sh." >&2
    exit 1
  fi
fi

./build.sh

mkdir -p ~/Library/LaunchAgents
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/usr/bin/open</string><string>-g</string><string>/Applications/Deck.app</string></array>
  <key>RunAtLoad</key><true/>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
</dict>
</plist>
PL
launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$UID" "$PLIST"
echo "Deck installed and set to start at login. Remove it with ./uninstall.sh"

CONFIG_FILE="$HOME/Library/Application Support/Deck/config.json"
if [[ ! -f "$CONFIG_FILE" && ! -f config.json ]]; then
  echo ""
  echo "No config.json found yet. Run ./setup.sh to discover your Nest Hub and configure your Cast App ID."
fi
