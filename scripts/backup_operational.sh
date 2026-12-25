#!/usr/bin/env sh
set -eu

repository_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repository_root"
timestamp=$(date -u +%Y%m%d-%H%M%S)
archive=${1:-"$repository_root/data/backups/operational-$timestamp.tar.gz"}
archive_name=$(basename -- "$archive")
mkdir -p "$repository_root/data/backups"

if [ -e "data/backups/$archive_name" ]; then
  echo "Backup destination already exists. Choose a new filename." >&2
  exit 2
fi
. ./scripts/operational_writers.sh
# Map only the new archive to the caller. The tool still needs volume access.
docker compose --profile tools run --rm -e "DM_BACKUP_OWNER_UID=$(id -u)" backup-tool backup \
  --archive "/backups/$archive_name" \
  --application-state /application-state \
  --country-catalog /country-catalog \
  --operational-blobs /operational-blobs \
  --event-media /event-media \
  --ground-imagery /ground-imagery \
  --field-reports /field-reports \
  --operator-workspace /operator-workspace \
  --writers-paused
