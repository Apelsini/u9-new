#!/usr/bin/env bash
# Starts the single Translator worker unless one is already running. Safe to call from cron
# every minute: while a worker holds the lock this script exits 0 straight away.
set -uo pipefail

DEPLOYPATH="${DEPLOYPATH:-/home/uby/website4}"
VIRTUALENV="${VIRTUALENV:-/home/uby/virtualenv/website4/3.12}"
LOCKFILE="${LOCKFILE:-$DEPLOYPATH/tmp/translator_worker.lock}"
LOGFILE="${LOGFILE:-$DEPLOYPATH/tmp/translator_worker.log}"
BUSY=75

mkdir -p "$(dirname "$LOCKFILE")"
cd "$DEPLOYPATH" || exit 1

# Two inference threads keep live text fast while staying inside the shared host's CPU limits.
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-2}"
export PYTHONUNBUFFERED=1
# glibc otherwise keeps a memory arena per thread, which counts against the hosting memory limit.
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"

# Lock through a file descriptor so older flock builds without -E work too.
exec 9>>"$LOCKFILE"
if ! flock -n 9; then
  exit 0
fi

"$VIRTUALENV/bin/python" -u manage.py run_translator_worker --poll-seconds 2 >>"$LOGFILE" 2>&1 9>&-
status=$?

if [ "$status" -ne "$BUSY" ]; then
  hint=''
  if [ "$status" -eq 137 ]; then
    hint=' (SIGKILL: the hosting memory limit killed the worker)'
  elif [ "$status" -gt 128 ]; then
    hint=" (killed by signal $((status - 128)))"
  fi
  printf '%s worker exited with status %s%s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$status" "$hint" >>"$LOGFILE"
fi
exit "$status"
