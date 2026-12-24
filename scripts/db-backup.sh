#!/bin/sh
# Daily database backup. Runs in the `backup` container (see docker-compose.yml).
#
# Writes $BACKUP_DIR/snoomp-YYYYMMDD-HHMM.dump at 01:00 WIB and keeps the newest $BACKUP_KEEP files.
# Snoomp shows the result in Preferences, Backup & Restore, and sends a warning when a day is missing.
# Restore: bash scripts/restore.sh <file>
#
#   db-backup.sh         wait for 01:00 WIB, back up, repeat
#   db-backup.sh once    back up now
set -u
umask 022

DIR="${BACKUP_DIR:-/backups}"
KEEP="${BACKUP_KEEP:-7}"
HOUR_UTC=18
PART="$DIR/.partial.$$"
export PGCONNECT_TIMEOUT=10

fail() {
  echo "Backup failed: $1"
  printf '%s\n' "$1" > "$DIR/last-error.txt"
  rm -f "$PART"
  return 1
}

backup() {
  # A full disk would stop the database too, so the dump needs room for the whole database, twice.
  size=$(psql -Atc "SELECT pg_database_size(current_database())") || { fail "The database does not answer"; return 1; }
  free=$(( $(df -Pk "$DIR" | awk 'NR==2 {print $4}') * 1024 ))
  if [ "$free" -lt $(( size * 2 )) ]; then
    fail "Not enough disk space: $(( free / 1048576 )) MB free, $(( size * 2 / 1048576 )) MB necessary"; return 1
  fi

  name="snoomp-$(date -u +%Y%m%d-%H%M).dump"
  echo "Backup of $(( size / 1048576 )) MB to $name"
  # The dump holds passwords of monitored systems: only root may read it.
  ( umask 077; pg_dump -Fc -f "$PART" 2> /tmp/pg_dump.log ) \
    || { fail "pg_dump: $(grep -m1 -i error /tmp/pg_dump.log || echo 'no details')"; return 1; }
  pg_restore --list "$PART" 2>/dev/null | grep -q "TABLE DATA public targets" \
    || { fail "The backup file is not complete"; return 1; }

  mv "$PART" "$DIR/$name"
  rm -f "$DIR/last-error.txt"
  ls -1 "$DIR"/snoomp-*.dump | sort -r | tail -n +$(( KEEP + 1 )) | while read -r old; do rm -f "$old"; done
  echo "Backup complete: $name, $(( $(wc -c < "$DIR/$name") / 1048576 )) MB"
}

mkdir -p "$DIR"
if [ "${1:-}" = "once" ]; then
  backup
  exit
fi

rm -f "$DIR"/.partial.*
# After an installation or a long stop, do not wait for the night.
if [ -z "$(find "$DIR" -maxdepth 1 -name 'snoomp-*.dump' -mmin -1560)" ]; then
  backup
fi
trap 'exit 0' TERM INT
while true; do
  now=$(date +%s)
  sleep $(( 86400 - (now - HOUR_UTC * 3600) % 86400 )) &
  wait $!
  backup
done
