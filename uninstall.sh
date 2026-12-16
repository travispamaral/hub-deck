#!/bin/zsh
# Stop Deck and remove its login item. Leaves this folder and your config/layout in place.
LABEL=com.travispamaral.deck
launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
rm -f ~/Library/LaunchAgents/$LABEL.plist
pkill -f "Deck.app/Contents/MacOS/Deck" 2>/dev/null || true
echo "Deck removed from login. Config and layout remain in ~/Library/Application Support/Deck."
