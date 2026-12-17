#!/usr/bin/env bash
set -euo pipefail

AGENTS_DIR="$HOME/Library/LaunchAgents"
for label in com.wrang.pilot com.wrang.backup; do
  plist="$AGENTS_DIR/$label.plist"
  launchctl unload "$plist" 2>/dev/null || true
  rm -f "$plist"
done
echo "unloaded and removed com.wrang.pilot and com.wrang.backup"
