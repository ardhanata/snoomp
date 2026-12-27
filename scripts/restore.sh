#!/usr/bin/env bash
# Restores the Snoomp database from a daily backup (data/backups/snoomp-*.dump) or from an archive
# of scripts/backup.sh (.tar.gz).
#
#   bash scripts/restore.sh <file> [--restore-env]
#
# The backup goes into a new database first. Only when it is complete does it take the place of the
# current one, which stays as <name>_old until the next restore. A failed restore changes nothing.
set -euo pipefail
umask 077

cd "$(dirname "${BASH_SOURCE[0]}")/.."

stop() { echo "[ERROR] $1" >&2; exit 1; }
step() { echo "  • $1"; }

FILE="${1:-}"
[ -n "$FILE" ] || stop "Usage: bash scripts/restore.sh <backup file> [--restore-env]"
[ -r "$FILE" ] || stop "Cannot read $FILE. Backup files belong to root: use sudo."

if docker compose version >/dev/null 2>&1; then COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then COMPOSE="docker-compose"
else stop "Docker Compose not found."; fi

TMP="$(mktemp -d -t snoomp-restore-XXXXXX)"
STOPPED=false
RESTORE_ENV=false
NEW_CREATED=false
SWAPPED=false
PG_USER=""
NEW=""
# SQL in <database>; stops at the first error
sql() { $COMPOSE exec -T db psql -X -q -At -v ON_ERROR_STOP=1 -U "$PG_USER" -d "$1" -c "$2" </dev/null; }
finish() {
  code=$?
  if [ "$code" -ne 0 ] && [ "$NEW_CREATED" = true ] && [ "$SWAPPED" = false ]; then
    sql postgres "DROP DATABASE IF EXISTS \"$NEW\" WITH (FORCE)" >/dev/null 2>&1 || true
  fi
  rm -rf "$TMP"
  if [ "$STOPPED" = true ]; then
    step "Starting Snoomp..."
    $COMPOSE up -d api worker backup </dev/null || true
  fi
  if [ "$code" -ne 0 ]; then echo "[ERROR] The restore did not complete. The current database is unchanged." >&2; fi
}
trap finish EXIT

DUMP="$FILE"
case "$FILE" in
  *.tar.gz|*.tgz)
    [ -f "$FILE" ] && [ ! -L "$FILE" ] || stop "Archive must be a regular non-symlink file: $FILE"
    step "Validating archive members..."
    ARCHIVE_LIST="$(tar -tzf "$FILE")" || stop "Failed to read archive listing."
    while IFS= read -r member; do
      [ -n "$member" ] || continue
      case "$member" in
        /*|..|../*|*/..|*/../*)
          stop "Refusing unsafe archive member: $member" ;;
      esac
    done <<< "$ARCHIVE_LIST"
    step "Extracting the archive..."
    tar -xzf "$FILE" -C "$TMP"
    DUMP="$TMP/database.dump"
    [ -f "$DUMP" ] && [ ! -L "$DUMP" ] || stop "The archive has no valid database.dump."
    if [ -e "$TMP/snoomp.env" ] || [ -L "$TMP/snoomp.env" ]; then
      [ -f "$TMP/snoomp.env" ] && [ ! -L "$TMP/snoomp.env" ] || stop "Archive snoomp.env must be a regular non-symlink file."
      if [ "${2:-}" = "--restore-env" ]; then
        [ ! -L .env ] || stop "Existing .env is a symlink; refusing to overwrite."
        RESTORE_ENV=true
      else
        step "The archive has an .env file. Use --restore-env to restore it too."
      fi
    fi ;;
  *)
    [ -f "$DUMP" ] && [ ! -L "$DUMP" ] || stop "Backup file must be a regular non-symlink file: $DUMP" ;;
esac

step "Starting the database..."
$COMPOSE up -d db </dev/null
PG_USER="$($COMPOSE exec -T db printenv POSTGRES_USER </dev/null | tr -d '\r')"
PG_DB="$($COMPOSE exec -T db printenv POSTGRES_DB </dev/null | tr -d '\r')"
[[ "$PG_USER" =~ ^[A-Za-z0-9_]+$ ]] || stop "Invalid POSTGRES_USER identifier."
[[ "$PG_DB" =~ ^[A-Za-z0-9_]+$ ]] || stop "Invalid POSTGRES_DB identifier."
for try in $(seq 1 30); do
  if $COMPOSE exec -T db pg_isready -q -U "$PG_USER" -d "$PG_DB" </dev/null; then break; fi
  [ "$try" -lt 30 ] || stop "The database did not become ready."
  sleep 2
done

NEW="${PG_DB}_new"
OLD="${PG_DB}_old"

step "Restoring into a new database..."
sql postgres "DROP DATABASE IF EXISTS \"$NEW\" WITH (FORCE)"
sql postgres "CREATE DATABASE \"$NEW\""
NEW_CREATED=true
# TimescaleDB needs these two calls around a restore; without them the metrics table is damaged.
sql "$NEW" "CREATE EXTENSION IF NOT EXISTS timescaledb"
sql "$NEW" "SELECT timescaledb_pre_restore()" >/dev/null
$COMPOSE exec -T db pg_restore -U "$PG_USER" -d "$NEW" --no-owner --no-privileges --exit-on-error < "$DUMP"
sql "$NEW" "SELECT timescaledb_post_restore()" >/dev/null

MONITORS="$(sql "$NEW" "SELECT count(*) FROM targets")"
CHECKS="$(sql "$NEW" "SELECT count(*) FROM heartbeats")"
LAST="$(sql "$NEW" "SELECT coalesce(to_char(max(checked_at) + interval '7 hours', 'YYYY-MM-DD HH24:MI') || ' WIB', 'none') FROM heartbeats")"

# Invalidate sessions and password reset tokens that may predate credential changes since this backup.
sql "$NEW" "UPDATE users SET token_version = GREATEST(COALESCE(token_version, 0) + 1, CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT)), reset_token = NULL, reset_token_expires = NULL;"
ACTIVE_USERS="$(sql "$NEW" "SELECT username || ' (' || role || ')' FROM users WHERE is_active = true ORDER BY username")"

step "Changing to the restored database..."
STOPPED=true
$COMPOSE stop api worker backup </dev/null
sql postgres "DROP DATABASE IF EXISTS \"$OLD\" WITH (FORCE)"
# The workers of TimescaleDB hold a connection, and a database in use cannot get a new name.
swap() {
  sql postgres "ALTER DATABASE \"$1\" WITH ALLOW_CONNECTIONS false" &&
  sql postgres "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$1'" >/dev/null && sleep 1 &&
  sql postgres "ALTER DATABASE \"$1\" RENAME TO \"$2\"" &&
  sql postgres "ALTER DATABASE \"$2\" WITH ALLOW_CONNECTIONS true"
}
swap "$PG_DB" "$OLD" || { sql postgres "ALTER DATABASE \"$PG_DB\" WITH ALLOW_CONNECTIONS true"; exit 1; }
if ! swap "$NEW" "$PG_DB"; then
  swap "$OLD" "$PG_DB"
  exit 1
fi
SWAPPED=true

if [ "$RESTORE_ENV" = true ]; then
  if [ -f .env ]; then
    cp .env ".env.before-restore"
    chmod 600 ".env.before-restore"
  fi
  cp "$TMP/snoomp.env" .env
  chmod 600 .env
  step ".env restored. The previous file is .env.before-restore."
fi

echo ""
echo "Restore complete: $MONITORS monitors, $CHECKS checks, last check $LAST."
echo "Active accounts in restored database (review for removed or demoted users):"
if [ -n "$ACTIVE_USERS" ]; then
  while IFS= read -r account; do
    echo "  - $account"
  done <<< "$ACTIVE_USERS"
else
  echo "  (none)"
fi
echo "The credentials need the key file of the time of this backup. Test it: $COMPOSE exec api python -m app.vault status"
echo "The previous database is still there as $OLD. Delete it when Snoomp is correct:"
echo "  $COMPOSE exec db dropdb -U $PG_USER --force $OLD"
