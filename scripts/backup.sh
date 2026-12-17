#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

BACKUP_DIR="${BACKUP_DIR:-$HOME/wrang-backups}"
BACKUP_DIR="${BACKUP_DIR/#\~/$HOME}"
BACKUP_RETAIN_DAYS="${BACKUP_RETAIN_DAYS:-7}"
POSTGRES_SERVICE="${POSTGRES_SERVICE:-db}"
POSTGRES_USER="${POSTGRES_USER:-wrang}"
POSTGRES_DB="${POSTGRES_DB:-wrang}"

mkdir -p "$BACKUP_DIR"
OUT="$BACKUP_DIR/wrang-$(date +%Y%m%d-%H%M%S).sql.gz"

if ! docker compose exec -T "$POSTGRES_SERVICE" pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  | gzip > "$OUT"; then
  rm -f "$OUT"
  echo "backup failed: pg_dump error" >&2
  exit 1
fi

SIZE="$(wc -c < "$OUT" | tr -d ' ')"
if [ "$SIZE" -lt 1024 ]; then
  rm -f "$OUT"
  echo "backup failed: output is empty or too small (${SIZE} bytes)" >&2
  exit 1
fi

find "$BACKUP_DIR" -maxdepth 1 -type f -name 'wrang-*.sql.gz' \
  -mtime +"$BACKUP_RETAIN_DAYS" -delete

echo "backup written: $OUT"
ls -lh "$OUT"
