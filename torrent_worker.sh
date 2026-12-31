#!/usr/bin/env bash
# Starts the single torrent worker unless one is already running. Safe to call from cron every
# minute: flock exits immediately while a worker holds the lock, and the worker also takes a
# PostgreSQL advisory lock so a second copy can never download in parallel.
set -uo pipefail

DEPLOYPATH="${DEPLOYPATH:-/home/uby/website4}"
VIRTUALENV="${VIRTUALENV:-/home/uby/virtualenv/website4/3.12}"
LOCKFILE="${LOCKFILE:-$DEPLOYPATH/tmp/torrent_worker.lock}"
LOGFILE="${LOGFILE:-$DEPLOYPATH/tmp/torrent_worker.log}"

mkdir -p "$(dirname "$LOCKFILE")"
cd "$DEPLOYPATH" || exit 1

exec flock -n "$LOCKFILE" \
  "$VIRTUALENV/bin/python" manage.py run_torrent_worker --poll-seconds 2 >>"$LOGFILE" 2>&1
