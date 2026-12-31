#!/usr/bin/env bash
# Starts the single Photo Restore worker unless one is already running. Safe to call from cron
# every minute: flock exits immediately (status 75, not logged) while a worker holds the lock.
set -uo pipefail

DEPLOYPATH="${DEPLOYPATH:-/home/uby/website4}"
VIRTUALENV="${VIRTUALENV:-/home/uby/virtualenv/website4/3.12}"
LOCKFILE="${LOCKFILE:-$DEPLOYPATH/tmp/photo_worker.lock}"
LOGFILE="${LOGFILE:-$DEPLOYPATH/tmp/photo_worker.log}"
BUSY=75

mkdir -p "$(dirname "$LOCKFILE")"
cd "$DEPLOYPATH" || exit 1

# One inference thread keeps the job inside the shared host's CPU limits.
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-1}"
export PHOTO_RESTORE_THREADS="${PHOTO_RESTORE_THREADS:-1}"
export PYTHONUNBUFFERED=1
# glibc otherwise keeps a memory arena per thread, which counts against the 1.5 GB hosting limit.
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"

# Lock through a file descriptor: older flock builds (util-linux < 2.25) have no -E option and
# would exit 1 before the worker starts. A held lock means a worker is already running.
exec 9>>"$LOCKFILE"
if ! flock -n 9; then
  exit 0
fi

"$VIRTUALENV/bin/python" -u manage.py run_photo_worker --poll-seconds 2 >>"$LOGFILE" 2>&1 9>&-
status=$?

if [ "$status" -ne "$BUSY" ]; then
  hint=''
  if [ "$status" -eq 137 ]; then
    hint=' (SIGKILL: the hosting memory limit killed the worker - raise the cPanel memory limit or use smaller settings)'
  elif [ "$status" -gt 128 ]; then
    hint=" (killed by signal $((status - 128)))"
  fi
  printf '%s worker exited with status %s%s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$status" "$hint" >>"$LOGFILE"
fi
exit "$status"
