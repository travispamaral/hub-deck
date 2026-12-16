#!/bin/zsh
# Build the menu bar helper from source into build/Deck.app and install to /Applications/Deck.app.
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v swiftc >/dev/null 2>&1; then
  echo "Error: swiftc not found. Install Xcode Command Line Tools (xcode-select --install)." >&2
  exit 1
fi
APP=build/Deck.app
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
swiftc -O -swift-version 5 -parse-as-library -o "$APP/Contents/MacOS/Deck" menubar/Deck.swift
sed "s|__REPO__|$PWD|" menubar/Info.plist > "$APP/Contents/Info.plist"
codesign --force --sign - "$APP"
# Install where Spotlight and Launchpad can find it.
rm -rf /Applications/Deck.app
cp -R "$APP" /Applications/Deck.app
echo "Built and installed /Applications/Deck.app"
