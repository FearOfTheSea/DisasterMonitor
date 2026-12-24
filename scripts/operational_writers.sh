# Sourced by the POSIX backup and restore entry points from the project root.
# Keep the lock through restart so overlapping commands cannot unpause a restore.
exec 9>>data/backups/.operational.lock
if ! flock -n 9; then
  echo "Cannot acquire the backup and restore lock." >&2
  exit 2
fi

check_recovery() {
  for recovery in data/backups/.operational-restore-*; do
    if [ -d "$recovery" ]; then
      echo "Restore needs operator review. Keep writers stopped and inspect $recovery." >&2
      return 1
    fi
  done
  return 0
}

check_recovery || exit 2
active_writers=$(docker compose ps --status running --services api scheduler worker)

restart_writers() {
  check_recovery || exit 2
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
