#!/usr/bin/env bash
set -euo pipefail

AGENTS_DIR="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"
for label in com.wrang.pilot com.wrang.backup; do
  plist="$AGENTS_DIR/$label.plist"
  launchctl bootout "$DOMAIN/$label" 2>/dev/null || true
  rm -f "$plist"
done
echo "booted out and removed com.wrang.pilot and com.wrang.backup"
