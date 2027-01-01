#!/usr/bin/env bash
# Starts the single VPN worker unless one is already running. Safe to call from cron
# every minute: while a worker holds the lock this script exits 0 straight away.
set -uo pipefail

DEPLOYPATH="${DEPLOYPATH:-/home/uby/website4}"
VIRTUALENV="${VIRTUALENV:-/home/uby/virtualenv/website4/3.12}"
LOCKFILE="${LOCKFILE:-$DEPLOYPATH/tmp/vpn_worker.sh.lock}"
LOGFILE="${LOGFILE:-$DEPLOYPATH/tmp/vpn_worker.log}"

mkdir -p "$(dirname "$LOCKFILE")"
cd "$DEPLOYPATH" || exit 1

export PYTHONUNBUFFERED=1
export GOMAXPROCS="${GOMAXPROCS:-2}"
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"

exec 9>>"$LOCKFILE"
if ! flock -n 9; then
  exit 0
fi

"$VIRTUALENV/bin/python" -u manage.py run_vpn_worker >>"$LOGFILE" 2>&1 9>&-
status=$?
printf '%s VPN worker exited with status %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$status" >>"$LOGFILE"
exit "$status"
