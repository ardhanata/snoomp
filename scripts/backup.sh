#!/usr/bin/env bash
# Creates a migration archive: PostgreSQL custom dump, .env, and manifest.json.
# Usage: ./scripts/backup.sh [output_directory]

set -euo pipefail
umask 077

BOLD='\033[1m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "$ROOT_DIR"

OUTPUT_DIR="${1:-${ROOT_DIR}/backups}"
mkdir -p "$OUTPUT_DIR"
chmod 700 "$OUTPUT_DIR"

TIMESTAMP="$(date +"%Y%m%d_%H%M%S")"
ARCHIVE_NAME="snoomp-migration-${TIMESTAMP}.tar.gz"
TMP_DIR="$(mktemp -d -t snoomp-backup-XXXXXX)"

cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

echo -e "${BOLD}${CYAN}Starting Snoomp Instance Backup...${NC}"

DOCKER_COMPOSE_CMD=""
if docker compose version >/dev/null 2>&1; then
  DOCKER_COMPOSE_CMD="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  DOCKER_COMPOSE_CMD="docker-compose"
else
  echo -e "${RED}[ERROR] Docker Compose not found.${NC}"
  exit 1
fi

if ! $DOCKER_COMPOSE_CMD ps --services --filter "status=running" | grep -q "^db$"; then
  echo -e "${RED}[ERROR] Database container (snoomp-db) is not running.${NC}"
  echo "  Start it with: ${DOCKER_COMPOSE_CMD} up -d db"
  exit 1
fi

PG_USER="$(grep "^POSTGRES_USER=" .env 2>/dev/null | cut -d'=' -f2- | tr -d '\r"' || echo "snoomp_admin")"
PG_DB="$(grep "^POSTGRES_DB=" .env 2>/dev/null | cut -d'=' -f2- | tr -d '\r"' || echo "snoomp_db")"

echo -e "  • Dumping database '${PG_DB}' (TimescaleDB / PostgreSQL)..."
$DOCKER_COMPOSE_CMD exec -T db pg_dump -U "${PG_USER}" -d "${PG_DB}" -Fc > "${TMP_DIR}/database.dump"

DUMP_SIZE="$(du -h "${TMP_DIR}/database.dump" | cut -f1)"
echo -e "  ${GREEN}[OK]${NC} Database dumped successfully (${DUMP_SIZE})."

if [ -f .env ]; then
  cp .env "${TMP_DIR}/snoomp.env"
  echo -e "  ${GREEN}[OK]${NC} Environment configuration copied."
fi

VERSION="$(cat VERSION 2>/dev/null || echo '1.2.0')"
GIT_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo 'unknown')"

cat <<EOF > "${TMP_DIR}/manifest.json"
{
  "backup_type": "full_migration",
  "version": "${VERSION}",
  "git_commit": "${GIT_COMMIT}",
  "created_at": "$(date -u +"%Y-%m-%dT%H:%M:%SZ")",
  "database_name": "${PG_DB}",
  "database_user": "${PG_USER}"
}
EOF

ARCHIVE_PATH="${OUTPUT_DIR}/${ARCHIVE_NAME}"
TMP_ARCHIVE="${TMP_DIR}/${ARCHIVE_NAME}"
STAGE_FILES=(database.dump manifest.json)
[ -f "${TMP_DIR}/snoomp.env" ] && STAGE_FILES+=(snoomp.env)
tar -czf "${TMP_ARCHIVE}" -C "${TMP_DIR}" "${STAGE_FILES[@]}"
chmod 600 "${TMP_ARCHIVE}"
mv -f "${TMP_ARCHIVE}" "${ARCHIVE_PATH}"
chmod 600 "${ARCHIVE_PATH}"

TOTAL_SIZE="$(du -h "${ARCHIVE_PATH}" | cut -f1)"
echo ""
echo -e "${BOLD}${GREEN}======================================================================${NC}"
echo -e "${BOLD}  Backup Complete! 📦${NC}"
echo -e "${BOLD}${GREEN}======================================================================${NC}"
echo -e "  Archive file:  ${BOLD}${CYAN}${ARCHIVE_PATH}${NC} (${TOTAL_SIZE})"
echo ""
echo -e "${BOLD}To migrate to another server:${NC}"
echo "  1. Copy archive: scp ${ARCHIVE_PATH} user@new-server:/opt/snoomp/"
echo "  2. On new server: bash scripts/restore.sh ${ARCHIVE_NAME}"
echo ""
