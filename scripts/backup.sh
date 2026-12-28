#!/bin/sh
# Saves everything Applywell knows in one file. Usage: sh scripts/backup.sh [folder]
set -eu
umask 077

folder=${1:-"$(dirname "$0")/../backups"}
mkdir -p "$folder"
folder=$(cd "$folder" && pwd)
cd "$(dirname "$0")/.."

backup="$folder/applywell-$(date +%Y%m%d-%H%M%S).dump"
trap 'rm -f "$backup.part"' EXIT
trap 'exit 1' HUP INT TERM

docker compose exec -T db sh -c \
  'exec pg_dump --format=custom --username="$POSTGRES_USER" "$POSTGRES_DB"' >"$backup.part"
docker compose exec -T db pg_restore --file=/dev/null <"$backup.part"
mv "$backup.part" "$backup"
echo "Saved $backup"
echo "It holds private data and is not encrypted. Keep it somewhere safe, with a copy of .env."
