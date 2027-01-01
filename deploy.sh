#!/usr/bin/env bash
# Terminal deployment for the cPanel host. Mirrors the tasks in .cpanel.yml so the
# site can be updated over SSH or cPanel -> Terminal when "Deploy HEAD Commit"
# is unavailable. Paths can be overridden with environment variables.
set -euo pipefail

SOURCE="${SOURCE:-/home/uby/website4_git/}"
DEPLOYPATH="${DEPLOYPATH:-/home/uby/website4/}"
PUBLICHTML="${PUBLICHTML:-/home/uby/public_html/}"
VIRTUALENV="${VIRTUALENV:-/home/uby/virtualenv/website4/3.12/}"

step() { printf '\n== %s ==\n' "$1"; }

if [ "${SKIP_PULL:-0}" != "1" ]; then
  step "Pulling the latest commit into $SOURCE"
  git -C "$SOURCE" pull --ff-only
fi

for required in "$DEPLOYPATH/secrets.json" "$DEPLOYPATH/polls/usrhash.py"; do
  if [ ! -f "$required" ]; then
    printf 'Missing server-only file %s - see DEPLOY_CPANEL.md\n' "$required" >&2
    exit 1
  fi
done

step "Syncing $SOURCE -> $DEPLOYPATH"
rsync -a --delete \
  --exclude '.git' --exclude '.idea' --exclude '__pycache__' --exclude '*.pyc' \
  --exclude 'secrets.json' --exclude 'usrhash.py' --exclude 'iptocc_cache' \
  --exclude 'stderr.log' --exclude 'db.sqlite3' --exclude 'notify.txt' \
  --exclude 'cronlog.txt' --exclude 'locationsrobot.txt' --exclude 'tmp' \
  --exclude 'file_storage' --exclude 'photo_models' --exclude 'translator_models' --exclude 'vpn_engine' \
  "$SOURCE" "$DEPLOYPATH"

step "Updating public assets and directories"
mkdir -p "$PUBLICHTML/assets" "$PUBLICHTML/static" "$PUBLICHTML/media" "$DEPLOYPATH/tmp"
cp -a "$DEPLOYPATH/assets/." "$PUBLICHTML/assets/"

step "Installing dependencies"
"$VIRTUALENV/bin/pip" install --no-input --disable-pip-version-check --timeout 30 --retries 2 \
  -r "$DEPLOYPATH/requirements.txt"

step "Installing the torrent engine (optional)"
if ! "$VIRTUALENV/bin/pip" install --no-input --disable-pip-version-check --timeout 30 --retries 2 \
  -r "$DEPLOYPATH/requirements-torrent.txt"; then
  printf 'libtorrent could not be installed; torrent downloads stay queued.\n' >&2
fi
chmod +x "$DEPLOYPATH/torrent_worker.sh"

step "Installing the Photo Restore engine (optional)"
if "$VIRTUALENV/bin/pip" install --no-input --disable-pip-version-check --timeout 60 --retries 2 \
  -r "$DEPLOYPATH/requirements-photo.txt"; then
  "$VIRTUALENV/bin/python" "$DEPLOYPATH/manage.py" download_photo_models \
    || printf 'Some photo models could not be downloaded; photo jobs stay queued.\n' >&2
else
  printf 'onnxruntime could not be installed; photo jobs stay queued.\n' >&2
fi
chmod +x "$DEPLOYPATH/photo_worker.sh"

step "Installing the Translator engine (optional)"
if "$VIRTUALENV/bin/pip" install --no-input --disable-pip-version-check --timeout 60 --retries 2 \
  -r "$DEPLOYPATH/requirements-translator.txt"; then
  "$VIRTUALENV/bin/python" "$DEPLOYPATH/manage.py" download_translator_models \
    || printf 'The translation models could not be downloaded; documents stay queued.\n' >&2
else
  printf 'ctranslate2 could not be installed; documents stay queued.\n' >&2
fi
chmod +x "$DEPLOYPATH/translator_worker.sh"

step "Installing the VPN engine (optional)"
"$VIRTUALENV/bin/python" "$DEPLOYPATH/manage.py" download_vpn_engine \
  || printf 'Xray could not be downloaded; VPN keys stay reserved but cannot connect.\n' >&2
chmod +x "$DEPLOYPATH/vpn_worker.sh"

step "Applying database migrations"
"$VIRTUALENV/bin/python" "$DEPLOYPATH/manage.py" migrate --noinput

step "Reserving VPN keys and installing the tunnel rule"
"$VIRTUALENV/bin/python" "$DEPLOYPATH/manage.py" vpn_sync
"$VIRTUALENV/bin/python" "$DEPLOYPATH/manage.py" vpn_install_htaccess \
  || printf 'Could not update public_html/.htaccess for the VPN.\n' >&2

step "Collecting static files"
"$VIRTUALENV/bin/python" "$DEPLOYPATH/manage.py" collectstatic --noinput

step "Restarting Passenger"
touch "$DEPLOYPATH/tmp/restart.txt"

step "Restarting the torrent worker"
pkill -f "manage.py run_torrent_worker" || true
sleep 2
nohup "$DEPLOYPATH/torrent_worker.sh" >/dev/null 2>&1 &
printf 'Worker log: %s/tmp/torrent_worker.log\n' "$DEPLOYPATH"

step "Restarting the Photo Restore worker"
pkill -f "manage.py run_photo_worker" || true
sleep 2
nohup "$DEPLOYPATH/photo_worker.sh" >/dev/null 2>&1 &
printf 'Worker log: %s/tmp/photo_worker.log\n' "$DEPLOYPATH"

step "Restarting the Translator worker"
pkill -f "manage.py run_translator_worker" || true
sleep 2
nohup "$DEPLOYPATH/translator_worker.sh" >/dev/null 2>&1 &
printf 'Worker log: %s/tmp/translator_worker.log\n' "$DEPLOYPATH"

step "Restarting the VPN worker"
pkill -f "manage.py run_vpn_worker" || true
sleep 3
nohup "$DEPLOYPATH/vpn_worker.sh" >/dev/null 2>&1 &
printf 'Worker log: %s/tmp/vpn_worker.log  (check with: manage.py vpn_check)\n' "$DEPLOYPATH"

printf '\nDeployment finished.\n'
