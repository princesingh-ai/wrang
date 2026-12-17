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

POSTGRES_SERVICE="${POSTGRES_SERVICE:-db}"
POSTGRES_USER="${POSTGRES_USER:-wrang}"
POSTGRES_DB="${POSTGRES_DB:-wrang}"
TARGET_DB="$POSTGRES_DB"
YES=0

if [ $# -lt 1 ]; then
  echo "usage: $0 <backup-file> [--target-db DBNAME] [--yes]" >&2
  exit 2
fi

BACKUP_FILE="$1"
shift
while [ $# -gt 0 ]; do
  case "$1" in
    --target-db)
      if [ $# -lt 2 ]; then
        echo "--target-db requires a database name" >&2
        exit 2
      fi
      TARGET_DB="$2"
      shift 2
      ;;
    --yes)
      YES=1
      shift
      ;;
    *)
      echo "unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [ ! -f "$BACKUP_FILE" ]; then
  echo "backup file not found: $BACKUP_FILE" >&2
  exit 1
fi
if ! [[ "$TARGET_DB" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "invalid target database name: $TARGET_DB" >&2
  exit 1
fi
if ! gzip -t "$BACKUP_FILE"; then
  echo "backup file is not a valid gzip archive: $BACKUP_FILE" >&2
  exit 1
fi

if [ "$YES" -ne 1 ]; then
  if [ ! -t 0 ]; then
    echo "refusing to restore without --yes (stdin is not a TTY)" >&2
    exit 1
  fi
  read -r -p "Type target database name '$TARGET_DB' to confirm DROP and restore: " CONFIRM
  if [ "$CONFIRM" != "$TARGET_DB" ]; then
    echo "aborted: confirmation did not match" >&2
    exit 1
  fi
fi

echo "restoring $BACKUP_FILE into database $TARGET_DB via service $POSTGRES_SERVICE"
docker compose exec -T "$POSTGRES_SERVICE" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -v ON_ERROR_STOP=1 -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$TARGET_DB' AND pid <> pg_backend_pid();" \
  >/dev/null
docker compose exec -T "$POSTGRES_SERVICE" dropdb -U "$POSTGRES_USER" --if-exists "$TARGET_DB"
docker compose exec -T "$POSTGRES_SERVICE" createdb -U "$POSTGRES_USER" "$TARGET_DB"
gunzip -c "$BACKUP_FILE" \
  | docker compose exec -T "$POSTGRES_SERVICE" psql -U "$POSTGRES_USER" -d "$TARGET_DB" \
    -v ON_ERROR_STOP=1 --quiet
echo "restore complete: $TARGET_DB"
