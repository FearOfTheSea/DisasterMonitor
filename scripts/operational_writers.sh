# Sourced by the POSIX backup and restore entry points from the project root.
# Keep the lock through restart so overlapping commands cannot unpause a restore.
exec 9>>data/backups/.operational.lock
if ! flock -n 9; then
  echo "Cannot acquire the backup and restore lock." >&2
  exit 2
fi

active_writers=$(docker compose ps --status running --services api scheduler worker)

restart_writers() {
  set --
  for service in $active_writers; do
    case "$service" in
      api|scheduler|worker) set -- "$@" "$service" ;;
    esac
  done
  if [ "$#" -gt 0 ]; then
    docker compose start "$@" >/dev/null
  fi
}

trap restart_writers EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker compose stop api scheduler worker
