#!/usr/bin/env bash
# Starts the single Photo Restore worker unless one is already running. Safe to call from cron
# every minute: flock exits immediately while a worker holds the lock, and the worker also takes
# a PostgreSQL advisory lock so two jobs never run in parallel.
set -uo pipefail

DEPLOYPATH="${DEPLOYPATH:-/home/uby/website4}"
VIRTUALENV="${VIRTUALENV:-/home/uby/virtualenv/website4/3.12}"
LOCKFILE="${LOCKFILE:-$DEPLOYPATH/tmp/photo_worker.lock}"
LOGFILE="${LOGFILE:-$DEPLOYPATH/tmp/photo_worker.log}"

mkdir -p "$(dirname "$LOCKFILE")"
cd "$DEPLOYPATH" || exit 1

# One inference thread keeps the job inside the shared host's CPU limits.
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-1}"
export PHOTO_RESTORE_THREADS="${PHOTO_RESTORE_THREADS:-1}"

exec flock -n "$LOCKFILE" \
  "$VIRTUALENV/bin/python" manage.py run_photo_worker --poll-seconds 2 >>"$LOGFILE" 2>&1
