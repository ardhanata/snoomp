#!/bin/sh
# Makes the master key that protects the stored credentials of monitored systems.
#
#   sudo sh scripts/create-key.sh
#
# It writes 32 random bytes to /etc/snoomp/kek (or SNOOMP_KEK_PATH in .env) and never replaces a key.
# The key must not be in .env, in the database or in the folder of the backups: who has a backup
# and the key can read every credential. Keep a copy of the key at another place; without it the
# credentials in a backup are lost.
set -eu
cd "$(dirname "$0")/.."

FILE="${SNOOMP_KEK_PATH:-}"
if [ -z "$FILE" ] && [ -f .env ]; then
  FILE="$(sed -n 's/^SNOOMP_KEK_PATH=//p' .env | tail -n 1 | tr -d '\r"')"
fi
FILE="${FILE:-/etc/snoomp/kek}"

if [ -d "$FILE" ]; then
  # Docker can make a folder with this name when the file is missing.
  rmdir "$FILE" 2>/dev/null || { echo "[ERROR] $FILE is a folder." >&2; exit 1; }
fi
if [ -e "$FILE" ]; then
  echo "The key exists already: $FILE. Nothing changed."
  exit 0
fi
[ "$(id -u)" = 0 ] || { echo "[ERROR] Run this as root: sudo sh scripts/create-key.sh" >&2; exit 1; }
command -v openssl >/dev/null || { echo "[ERROR] openssl is not installed." >&2; exit 1; }

mkdir -p "$(dirname "$FILE")"
umask 077
openssl rand -base64 32 > "$FILE.new"
[ "$(openssl base64 -d -in "$FILE.new" | wc -c)" -eq 32 ] || { rm -f "$FILE.new"; echo "[ERROR] No key was made." >&2; exit 1; }
# The user of the containers (backend/Dockerfile) reads it, and nobody else.
chown 10001:10001 "$FILE.new"
chmod 0400 "$FILE.new"
mv "$FILE.new" "$FILE"

echo "Key made: $FILE"
echo "Now make a copy that only a passphrase opens, and keep it away from this server and its backups:"
echo "  sudo openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -in $FILE -out snoomp-kek.enc"
