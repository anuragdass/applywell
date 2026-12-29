#!/bin/sh
# Puts the data of a backup in place of the present data. Usage: sh scripts/restore.sh <file>
set -eu

if [ $# -ne 1 ] || [ ! -r "$1" ]; then
  echo "Give the backup file to restore: sh scripts/restore.sh <file>" >&2
  exit 1
fi
backup=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
cd "$(dirname "$0")/.."

in_db() {
  docker compose exec -T db sh -c "$1"
}

restored=applywell_being_restored
drop_unfinished() {
  in_db "PGOPTIONS=--client-min-messages=warning dropdb --if-exists --force --username=\"\$POSTGRES_USER\" $restored" </dev/null
}

printf 'This replaces all present data with %s. Type yes to go on: ' "$backup"
read -r answer
if [ "$answer" != yes ]; then
  echo "Nothing was changed."
  exit 1
fi

docker compose up --detach --wait db redis
drop_unfinished
trap 'echo "The backup could not be restored. The present data was not changed." >&2; drop_unfinished' EXIT
trap 'exit 1' HUP INT TERM

echo "Reading the backup ..."
in_db "createdb --username=\"\$POSTGRES_USER\" $restored" </dev/null
in_db "exec pg_restore --exit-on-error --single-transaction --no-owner \
  --username=\"\$POSTGRES_USER\" --dbname=$restored" <"$backup"
docker compose run --rm --no-deps -T -e POSTGRES_DB=$restored migrate </dev/null
docker compose run --rm --no-deps -T -e POSTGRES_DB=$restored migrate \
  python -m applywell.secure_restored_data </dev/null

echo "Saving the present data ..."
docker compose stop web worker slow-worker board-worker browser-worker beat
trap 'echo "The backup was not restored. Start again with: docker compose up --detach" >&2' EXIT
sh scripts/backup.sh

trap 'echo "Stopped in the middle. Restore the file named above to have the former data." >&2' EXIT
in_db "exec psql --quiet --set=ON_ERROR_STOP=1 --set=present=\"\$POSTGRES_DB\" \
  --username=\"\$POSTGRES_USER\" --dbname=template1" <<SQL
DROP DATABASE IF EXISTS :"present" WITH (FORCE);
ALTER DATABASE $restored RENAME TO :"present";
SQL
trap - EXIT

docker compose up --detach --wait
cat <<'TEXT'
The backup is restored. Everybody has to sign in again, and nothing is sent for now: the agent is
paused, autopilot is off, and approvals were taken back. Applications sent after the backup are not
known any more, so look through what waits before you approve it.
TEXT
