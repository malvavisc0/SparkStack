#!/usr/bin/env bash
# Back up SparkStack configuration, apps state and database dumps.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BACKUP_DIR="${1:-$ROOT/data/backups}"
# Keep the newest N archives: at least 1 (the one just written), numeric only.
KEEP="${BACKUP_KEEP:-7}"
case "$KEEP" in ''|*[!0-9]*) KEEP=7 ;; esac
[ "$KEEP" -ge 1 ] || KEEP=1
STAMP="$(date -u +%Y%m%d-%H%M%S)"
ARCHIVE="$BACKUP_DIR/sparkstack-backup-$STAMP.tar.gz"
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/sparkstack-backup.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$BACKUP_DIR" "$STAGE/config" "$STAGE/state" "$STAGE/state/librechat"

cp -a "$ROOT/config/." "$STAGE/config/"
cp -a "$ROOT/docker-compose.yaml" "$STAGE/docker-compose.yaml"
if [ -f "$ROOT/.env" ]; then
  cp -a "$ROOT/.env" "$STAGE/env"
  chmod 600 "$STAGE/env"
fi
for dir in uploads images data; do
  if [ -d "$ROOT/data/librechat/$dir" ]; then
    cp -a "$ROOT/data/librechat/$dir" "$STAGE/state/librechat/$dir"
  fi
done

if docker compose -p sparkstack ps -q litellm-db 2>/dev/null | grep -q .; then
  if docker compose -p sparkstack exec -T litellm-db \
      pg_dump -U litellm -d litellm --clean --if-exists \
      > "$STAGE/state/litellm.sql" 2>/dev/null; then
    echo "dumped litellm database"
  else
    rm -f "$STAGE/state/litellm.sql"
    echo "warn: could not dump litellm database" >&2
  fi
fi

if docker compose -p sparkstack ps -q vectordb 2>/dev/null | grep -q .; then
  if docker compose -p sparkstack exec -T vectordb \
      pg_dump -U raguser -d ragdb --clean --if-exists \
      > "$STAGE/state/rag.sql" 2>/dev/null; then
    echo "dumped rag database"
  else
    rm -f "$STAGE/state/rag.sql"
    echo "warn: could not dump rag database" >&2
  fi
fi

if docker compose -p sparkstack ps -q librechat-db 2>/dev/null | grep -q .; then
  if docker compose -p sparkstack exec -T librechat-db \
      mongodump --db=LibreChat --archive \
      > "$STAGE/state/librechat-mongo.archive" 2>/dev/null; then
    echo "dumped librechat database"
  else
    rm -f "$STAGE/state/librechat-mongo.archive"
    echo "warn: could not dump librechat database" >&2
  fi
fi

tar -czf "$ARCHIVE" -C "$STAGE" .
chmod 600 "$ARCHIVE"

mapfile -t old < <(find "$BACKUP_DIR" -maxdepth 1 -type f \
  -name 'sparkstack-backup-*.tar.gz' -printf '%T@ %p\n' \
  | sort -nr | awk -v keep="$KEEP" 'NR > keep { $1=""; sub(/^ /,""); print }')
for file in "${old[@]}"; do
  rm -f "$file"
done

size="$(du -h "$ARCHIVE" | cut -f1)"
echo "backup written: $ARCHIVE ($size, keeping $KEEP)"
