#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QUICK_TUNNEL=0
for arg in "$@"; do
  case "$arg" in
    --quick-tunnel) QUICK_TUNNEL=1 ;;
    *)
      echo "usage: $0 [--quick-tunnel]" >&2
      exit 2
      ;;
  esac
done

if [ "$(uname)" != "Darwin" ]; then
  echo "launchd install is macOS only (uname=$(uname))" >&2
  exit 1
fi
for bin in docker uv; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "missing required command: $bin" >&2
    exit 1
  fi
done
if [ "$QUICK_TUNNEL" -eq 0 ] && ! command -v cloudflared >/dev/null 2>&1; then
  echo "missing required command: cloudflared (or pass --quick-tunnel)" >&2
  exit 1
fi

REPO_PATH="${REPO_PATH:-$REPO_ROOT}"
CLOUDFLARED_TUNNEL="${CLOUDFLARED_TUNNEL:-}"
BACKUP_HOUR="${BACKUP_HOUR:-6}"

read -r -p "Repo path [$REPO_PATH]: " input || true
REPO_PATH="${input:-$REPO_PATH}"
if [ "$QUICK_TUNNEL" -eq 0 ]; then
  read -r -p "cloudflared tunnel name [${CLOUDFLARED_TUNNEL}]: " input || true
  CLOUDFLARED_TUNNEL="${input:-$CLOUDFLARED_TUNNEL}"
fi
read -r -p "Daily backup hour (0-23) [$BACKUP_HOUR]: " input || true
BACKUP_HOUR="${input:-$BACKUP_HOUR}"

if [ "$QUICK_TUNNEL" -eq 0 ] && [ -z "$CLOUDFLARED_TUNNEL" ]; then
  echo "cloudflared tunnel name is required (or pass --quick-tunnel)" >&2
  exit 1
fi
if ! [[ "$REPO_PATH" =~ ^/ ]] || [ ! -d "$REPO_PATH" ]; then
  echo "repo path must be an existing absolute directory: $REPO_PATH" >&2
  exit 1
fi
if ! [[ "$BACKUP_HOUR" =~ ^([0-9]|1[0-9]|2[0-3])$ ]]; then
  echo "backup hour must be 0-23: $BACKUP_HOUR" >&2
  exit 1
fi

TEMPLATE_DIR="$REPO_ROOT/scripts/launchd"
AGENTS_DIR="$HOME/Library/LaunchAgents"
mkdir -p "$AGENTS_DIR"

render() {
  local src="$1" dest="$2" content
  content="$(cat "$src")"
  content="${content//__REPO_PATH__/$REPO_PATH}"
  content="${content//__CLOUDFLARED_TUNNEL__/$CLOUDFLARED_TUNNEL}"
  content="${content//__BACKUP_HOUR__/$BACKUP_HOUR}"
  printf '%s\n' "$content" > "$dest"
}

PILOT_PLIST="$AGENTS_DIR/com.wrang.pilot.plist"
BACKUP_PLIST="$AGENTS_DIR/com.wrang.backup.plist"
if [ "$QUICK_TUNNEL" -eq 1 ]; then
  render "$TEMPLATE_DIR/com.wrang.pilot-quick.plist.template" "$PILOT_PLIST"
else
  render "$TEMPLATE_DIR/com.wrang.pilot.plist.template" "$PILOT_PLIST"
fi
render "$TEMPLATE_DIR/com.wrang.backup.plist.template" "$BACKUP_PLIST"
plutil -lint "$PILOT_PLIST" >/dev/null
plutil -lint "$BACKUP_PLIST" >/dev/null

DOMAIN="gui/$(id -u)"
launchctl bootout "$DOMAIN/com.wrang.pilot" 2>/dev/null || true
launchctl bootout "$DOMAIN/com.wrang.backup" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PILOT_PLIST"
launchctl bootstrap "$DOMAIN" "$BACKUP_PLIST"

echo "loaded com.wrang.pilot and com.wrang.backup"
echo "logs: /tmp/wrang-pilot.log /tmp/wrang-pilot.err /tmp/wrang-backup.log /tmp/wrang-backup.err"
if [ "$QUICK_TUNNEL" -eq 1 ]; then
  echo "Quick Tunnel mode: cloudflared is not supervised. In another terminal run:"
  echo "  cloudflared tunnel --url http://localhost:8000"
  echo "Copy the https://<random>.trycloudflare.com URL into Telegram setWebhook and Razorpay."
fi
