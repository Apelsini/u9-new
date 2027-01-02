# Deploying U9 (Django) on cPanel

This guide installs the app on a cPanel account using **Setup Python App** (CloudLinux Passenger) and PostgreSQL.

## 0. About the "OpenBLAS blas_thread_init: pthread_create failed" error

```
Watching for file changes with StatReloader
Performing system checks...
OpenBLAS blas_thread_init: pthread_create failed for thread 62 of 64: Resource temporarily unavailable
OpenBLAS blas_thread_init: RLIMIT_NPROC -1 current, -1 max
```

Three things cause it together:

1. `python manage.py runserver` (the lines `Watching for file changes with StatReloader` /
   `Performing system checks...`) was used. `runserver` is Django's development server and is
   not meant to run on shared hosting. cPanel runs Python apps through **Passenger** and
   `passenger_wsgi.py` instead.
2. The code imported the PyPI package `iptocc==2.1.x`, which imports **pandas -> numpy -> OpenBLAS**.
   OpenBLAS creates one thread per CPU core (64 on this server) at import time.
3. CloudLinux LVE limits the number of processes/threads per account (`RLIMIT_NPROC`). Thread
   creation fails at ~64 threads, so Django crashes during `django.setup()`.

What was changed in this repository to fix it permanently:

* Link clicks now resolve public IP addresses through the HTTPS `ipwho.is` API and save the
  returned city/country in the click record. Results are cached in PostgreSQL for 30 days; failed
  lookups are retried after an hour. Private, loopback and reserved IPs are never sent to the API.
* This sends visitors’ public IP addresses to `ipwho.is`; update the site privacy notice to explain
  the processing. `setlocation_records.py` is now an optional batched backfill for older clicks.
* `passenger_wsgi.py`, `manage.py` and cron scripts keep the existing single-thread BLAS safety
  settings for other shared-host packages. The link shortener no longer imports `iptocc`, pandas,
  or NumPy for click geolocation.

## 1. Requirements

* cPanel with **Setup Python App** (Passenger / CloudLinux).
* **Python 3.9 – 3.12** (the project uses Django 4.2 LTS). Python 3.13 is not supported by Django 4.2.
* A PostgreSQL database and user (created in cPanel -> **PostgreSQL Databases**).
* A host-installed Chrome/Chromium binary for local site snapshots. Set `SNAPSHOT_CHROME_BINARY`
  in the cPanel Python app if it is not at a detected system path. The isolated headless renderer
  disables page JavaScript and routes remote requests through a proxy that blocks non-public IPs.
  Snapshots return a clear unavailable response until a compatible browser is installed.

The paths below assume the cPanel account is `uby`, the app is in `/home/uby/website4` and
public files are in `/home/uby/public_html`. Replace them if your account differs.

## 2. First-time installation

### 2.1 Get the code

```bash
cd ~
git clone https://github.com/Apelsini/u9-new.git website4
```

Or use cPanel -> **Git Version Control** and clone to `/home/uby/website4_git`, then run the
deployment tasks from `.cpanel.yml` (adjust the exported paths to your account/venv first).

### 2.2 Create `secrets.json`

`secrets.json` is never committed. Create it in the project root:

```bash
cd ~/website4
cp secrets.example.json secrets.json
chmod 600 secrets.json
nano secrets.json
```

```json
{
  "DB_PASSWORDDEF": "your PostgreSQL password",
  "EMAIL_NOTIFY": "support@u9.by",
  "EMAIL_PASSWORD": "mailbox password",
  "SECRET_KEY": "codeword customers type to become Customer (max 16 chars)"
}
```

Notes:

* `DB_PASSWORDDEF` is used when `DB_PASSWORD` env var is not set.
* `EMAIL_NOTIFY` / `EMAIL_PASSWORD` are the SMTP login (`mail.u9.by:465`, SSL).
* `SECRET_KEY` in `secrets.json` is the **customer upgrade codeword** checked on the
  "Upgrade to Customer" page. The Django signing key is `DJANGO_SECRET_KEY` (see section 5).

### 2.2.1 Create `polls/usrhash.py`

`polls/usrhash.py` (the profile hashcode / codeword module with `cypher`, `uncypher`,
`codeword`, `uncodeword`) is **not in git** – it is listed in `.gitignore` and a fresh clone
does not contain it. `authentication/views.py` imports it on every page, so the site fails
with `ModuleNotFoundError: No module named 'polls.usrhash'` until the file exists in the
application root. Create it there from your secure copy (keep it out of every commit):

```bash
cd ~/website4
nano polls/usrhash.py     # paste the original module
chmod 644 polls/usrhash.py
```

The rsync steps in `.cpanel.yml` and `deploy.sh` use `--exclude 'usrhash.py'`, so a deploy
never copies over or deletes the file, and both stop early with a clear message if
`/home/uby/website4/polls/usrhash.py` (or `secrets.json`) is missing.

### 2.3 Create the Python application

cPanel -> **Setup Python App** -> **Create Application**:

| Field | Value |
| --- | --- |
| Python version | 3.12 (or 3.9 / 3.10 / 3.11) |
| Application root | `website4` (=> `/home/uby/website4`) |
| Application URL | `u9.by` (add `www.u9.by` too if needed) |
| Application startup file | `passenger_wsgi.py` |
| Application Entry point | `application` |

cPanel shows an activation command, e.g.

```bash
source /home/uby/virtualenv/website4/3.12/bin/activate && cd /home/uby/website4
```

Use that path in `.cpanel.yml` (`VIRTUALENV`) if your version number differs.

Optional environment variables can be added in the same screen (section 5). At minimum set
`DEBUG=0` (already the default) and a unique `DJANGO_SECRET_KEY`.

### 2.4 Install dependencies

```bash
source /home/uby/virtualenv/website4/3.12/bin/activate
cd /home/uby/website4
pip install --upgrade pip
pip install -r requirements.txt
```

`requirements.txt` installs Django 4.2, `psycopg2-binary`, `requests`, and `qrcode[pil]` for first-party QR PNG rendering.

### 2.4.1 Install the torrent engine and keep its worker running

The torrent client uses the libtorrent **Python binding** (`import libtorrent`). PyPI ships a
self-contained manylinux wheel (`libtorrent==2.1.3`) for Python 3.12, listed in
`requirements-torrent.txt`. `deploy.sh` installs it into the virtualenv as an optional step.
To install it by hand and check it:

```bash
/home/uby/virtualenv/website4/3.12/bin/pip install -r /home/uby/website4/requirements-torrent.txt
/home/uby/virtualenv/website4/3.12/bin/python -c "import libtorrent as lt; print(lt.__version__)"
```

Downloads only happen in the separate worker process. Passenger never downloads, so queued jobs
stay "В очереди" until the worker runs. `torrent_worker.sh` starts the worker unless one is already
running, and `deploy.sh` restarts it after each deploy. To bring it back after a reboot or crash,
add this cPanel cron job (every minute):

```bash
* * * * * /home/uby/website4/torrent_worker.sh
```

The script uses `flock`, so extra cron runs exit at once. The worker also holds a PostgreSQL
advisory lock, so two copies can never download in parallel. Its log is
`/home/uby/website4/tmp/torrent_worker.log`. The hosting plan must
allow a long-running background process and outbound tracker/peer traffic; if cPanel or the host
prohibits persistent workers, the queue cannot download on that plan. Keep outbound firewall rules
in place, including restrictions against private and link-local destinations. The worker listens
on port 6881 for peer connections; inbound access improves peer reachability but is not required
for every torrent.

### 2.4.2 VPN tunnel (no root needed)

`/tools/vpn/` gives every customer (a user with customer access, `is_staff`) a personal VPN key.
The hosting plan has no root, so there is no kernel VPN (WireGuard/OpenVPN). Instead an unprivileged
[Xray](https://github.com/XTLS/Xray-core) process listens on `127.0.0.1:10443` and speaks VLESS over
XHTTP. Apache forwards `https://u9.by/vpn-tunnel` to it, so the tunnel uses the site's own TLS
certificate on port 443 and looks like ordinary HTTPS traffic.

- `deploy.sh` downloads the Xray binary into `vpn_engine/` (`manage.py download_vpn_engine`),
  pre-creates the key pool (`manage.py vpn_sync`, `VPN_MAX_ACCOUNTS`, default 1000, always
  at least the highest user ID) and adds the forwarding rule to `public_html/.htaccess`
  (`manage.py vpn_install_htaccess`). It needs `mod_proxy` + `mod_proxy_http`, which cPanel
  (EasyApache) enables by default.
- Slot N is reserved for the user with ID N; new users are linked to their slot on signup.
  Reserved keys of non-customers are never written into the server config, so Xray rejects them.
  Granting or removing customer access takes effect within `VPN_POLL_SECONDS` (15 s).
- Keep the worker alive with a second cron job (every minute):

```bash
* * * * * /home/uby/website4/vpn_worker.sh
```

Check it with `manage.py vpn_check` (add `--tunnel` to open a real connection through
`https://u9.by/vpn-tunnel` with the first active key). The log is
`/home/uby/website4/tmp/vpn_worker.log`. The server config blocks private/local networks and
outbound SMTP ports (25, 465, 587) to prevent abuse. Clients: v2rayN (Windows), v2rayNG
(Android), Streisand/V2Box (iOS/macOS), Nekoray or the `xray` binary (Linux); the page offers a
`vless://` link, a QR code, a subscription URL and a full JSON config.

### 2.5 Prepare directories, database and static files

```bash
mkdir -p /home/uby/public_html/assets /home/uby/public_html/static /home/uby/public_html/media
cp -a /home/uby/website4/assets/. /home/uby/public_html/assets/

cd /home/uby/website4
mkdir -p tmp
touch notify.txt cronlog.txt locationsrobot.txt
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser
```

`notify.txt`, `cronlog.txt`, `locationsrobot.txt` and `tmp/` are runtime state: they are
ignored by git and preserved across deploys (never created from the repository), so create
them once on the server. The cron scripts expect them to exist.

The new migrations (`authentication/0004...`, `filestore/0002_torrentjob`, `polls/0007...` and
`polls/0008_iplocationcache_leads_city_leads_country`) are idempotent: they add only missing
columns/tables, so they work both on a fresh database and on the existing u9.by database.

No GeoIP dataset needs to be downloaded or warmed. New clicks are resolved as they arrive and
cached in the database; the optional `setlocation_records.py` cron only backfills older records.

### 2.6 Restart and open the site

```bash
mkdir -p /home/uby/website4/tmp
touch /home/uby/website4/tmp/restart.txt
```

Open `https://u9.by/`. For logs use cPanel -> **Setup Python App** / `stderr.log` in the app root.

### 2.7 Apache static files (optional)

With `DEBUG=0` the app itself serves `/static/` and `/media/` from `STATIC_ROOT` / `MEDIA_ROOT`
through Django, so the site works even without extra Apache rules. For speed you can let Apache
serve the same folders from `public_html/static` and `public_html/media` (default paths already
point there).

## 3. Cron jobs

cPanel -> **Cron Jobs**. Always run with the virtualenv Python and `cd` into the project first
(cron starts in the home directory). Example commands (replace `/home/uby` and the Python version
with your values). New clicks do not depend on a cron job; the following `setlocation_records.py`
entry is optional and only backfills older click records missing city/country. It keeps only the
newest 10 entries in `locationsrobot.txt` (shown in the admin profile), trimming older lines on each run:

```cron
* * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.12/bin/python notify.py >> /home/uby/logs/notify.log 2>&1
*/2 * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.12/bin/python setlocation_records.py >> /home/uby/logs/setlocation.log 2>&1
0 * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.12/bin/python purgefiles.py >> /home/uby/logs/files.log 2>&1
*/15 * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.12/bin/python wc15m.py >> /home/uby/logs/wc.log 2>&1
0 * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.12/bin/python wc60m.py >> /home/uby/logs/wc.log 2>&1
0 */2 * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.12/bin/python wc2h.py >> /home/uby/logs/wc.log 2>&1
```

Add `wc4h.py`, `wc8h.py`, `wc24h.py`, `wc2d.py`, `wc4d.py`, `wc7d.py` with matching schedules
(`0 */4`, `0 */8`, `15 0`, `30 0`, `45 0`, `0 0` respectively) if those polling frequencies are
used. Create the log directory first: `mkdir -p /home/uby/logs`.

## 4. Updating the deployed site

With cPanel **Git Version Control** the tasks in `.cpanel.yml` copy the checkout to
`/home/uby/website4`, sync `assets` to `public_html/assets`, install requirements, run
`migrate` and `collectstatic`, and touch `tmp/restart.txt` to restart Passenger.

The rsync step uses `--delete`, so everything that lives only on the server is explicitly
excluded and survives each deploy: `secrets.json`, `polls/usrhash.py`, `iptocc_cache/`,
`stderr.log`, `db.sqlite3` and the runtime state files (`notify.txt`, `cronlog.txt`,
`locationsrobot.txt`, `tmp/`). Never commit real data from these files; they are in
`.gitignore`. The deploy stops before syncing when `polls/usrhash.py` or `secrets.json` is
missing from `/home/uby/website4`.

### Deploy from the terminal

`deploy.sh` in the repository root runs the same tasks as `.cpanel.yml` over SSH (or
cPanel -> **Terminal**):

```bash
cd /home/uby/website4_git
bash deploy.sh
```

It pulls the checked-out branch, syncs the clone into `/home/uby/website4`, updates the public
assets, installs requirements, runs `migrate` and `collectstatic`, and touches `tmp/restart.txt`.
Options:

* `SKIP_PULL=1 bash deploy.sh` – re-sync the commit that is already checked out.
* `SOURCE=... DEPLOYPATH=... PUBLICHTML=... VIRTUALENV=... bash deploy.sh` – other paths.
* `bash -x deploy.sh` – print every command while it runs.

Keep the SSH session open until `Deployment finished.` is printed (or run it inside
`screen`/`tmux`); closing the session can kill `collectstatic` halfway.

## 5. Environment variables

All are optional; defaults are production-safe. Set them in cPanel **Setup Python App** or in the
shell before commands.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DEBUG` | `0` | `1` only for local development |
| `DJANGO_SECRET_KEY` | fallback literal | Set a unique random value in production |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost,test.u9.by,preclass.u9.by,www.preclass.u9.by,u9.by,www.u9.by` | Comma-separated host names |
| `DB_NAME` / `DB_USER` / `DB_PASSWORD` / `DB_HOST` / `DB_PORT` | `uby_urls` / `uby_postgres` / `secrets.json` / `localhost` / empty | PostgreSQL connection |
| `DB_ENGINE` | `django.db.backends.postgresql` | Set `sqlite3` only for local tests |
| `PUBLIC_HTML` | `/home/uby/public_html` | Base folder for static/media |
| `STATIC_ROOT` / `MEDIA_ROOT` | `$PUBLIC_HTML/static` / `$PUBLIC_HTML/media` | Override if needed |
| `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | `mail.u9.by` / `465` / `secrets.json` | SMTP settings |
| `SECRETS_FILE` | `secrets.json` in project root | Alternative secrets location |
| `PUBLIC_SITE_URL` | `https://u9.by` | Canonical origin embedded in locally rendered QR codes |
| `SNAPSHOT_CHROME_BINARY` | Detected system Chrome/Chromium path | Override the executable used by the local snapshot renderer |
| `FILE_STORAGE_ROOT` | `file_storage/` in project root | Private uploads for File Sharing (kept outside `public_html`) |
| `FILESHARE_TTL_HOURS` | `48` | Hours before an uploaded file auto-deletes |
| `FILESHARE_MAX_UPLOAD_MB` | `200` | Largest accepted upload |

## 6. Troubleshooting

* **cPanel shows `The system cannot deploy`** – this callout is generic: whenever the
  cPanel-managed repository is not deployable, cPanel always lists the same requirements
  ("A valid .cpanel.yml file exists", "No uncommitted changes exist on the checked-out
  branch", "A checked-out branch or working tree exists"). The list does not say which one
  failed. The `.cpanel.yml` in `main` is valid YAML and has the required
  `deployment:` / `tasks:` structure, so the cause is almost always one of:
  1. The cPanel repository is still on an old commit (click **Update from Remote** to pull
     `main`), or is on a detached HEAD (check out `main`).
  2. The cPanel repository has a dirty working tree – modified tracked files or untracked
     files that are not ignored. cPanel's check runs `git status` in the repository
     directory, so anything Python, cron or Passenger writes there blocks deployment.

  Check and clean the repository directory over SSH (replace the path with the cPanel
  clone path if it differs):

  ```bash
  cd /home/uby/website4_git
  git branch --show-current                 # must print main; if empty: git checkout main
  git status --short --untracked-files=all  # must print nothing before deploying
  ```

  If the status list is not empty, park the local changes (they are kept in the stash,
  nothing is lost) or remove stray untracked files, then pull:

  ```bash
  git stash push --include-untracked -m "cpanel pre-deploy cleanup"
  git pull --ff-only origin main
  ```

  Then click **Deploy HEAD Commit** in cPanel. Common untracked clutter in this project:
  `__pycache__/` and `*.pyc` (covered by `.gitignore` since `ffd3036`), `iptocc_cache/`,
  `db.sqlite3`, `secrets.json`, `stderr.log`, and the cron state files `notify.txt`,
  `cronlog.txt`, `locationsrobot.txt`, `tmp/` (now untracked and ignored). If you ever
  want to discard the stash: `git stash drop`.

* **`The deployment that you triggered on … is in progress …` never finishes** – cPanel
  allows one deployment per repository at a time. While a task runs, the button keeps showing
  "in progress"; a stuck deployment is normally terminated after about 20 minutes. Over SSH
  (or cPanel -> **Terminal**) read the deployment log to see where it stopped:

  ```bash
  ls -lt ~/.cpanel/logs/*git_deploy.log | head
  tail -n 200 "$(ls -t ~/.cpanel/logs/*git_deploy.log | head -1)"
  ```

  Check for a still-running process and the deployment record:

  ```bash
  ps -eo pid,etime,cmd | grep -E 'git_deploy|rsync|pip|manage\.py|collectstatic' | grep -v grep
  /usr/local/cpanel/bin/uapi VersionControlDeployment retrieve
  ```

  `retrieve` lists the deployments with their `deploy_id`, status and log path. If no process
  is running and the record is still marked in progress, delete it to clear the state and
  retry (or use `deploy.sh` from section 4 instead of the button):

  ```bash
  /usr/local/cpanel/bin/uapi VersionControlDeployment delete deploy_id=<id from retrieve>
  ```

  Where deployments usually stop:
  1. A guard task (`/usr/bin/test -f $DEPLOYPATH/polls/usrhash.py` or `secrets.json`) – the
     server-only file is missing in `/home/uby/website4` (section 2.2.1).
  2. `pip install` – the log shows it waiting on the network. The task now uses
     `--no-input --timeout 30 --retries 2`; if the host cannot reach PyPI, install the
     requirements manually over SSH (section 2.4) and check the log again.
  3. `manage.py migrate` – a database password or connection problem; the traceback is in the
     same log.

  The newest `~/.cpanel/logs/vc_*_git_deploy.log` contains the full command output and is safe
  to share for diagnosis (it has paths, not passwords).

* **OpenBLAS / pthread error** – use the Passenger URL instead of `runserver`, and keep the
  existing single-thread settings. This app no longer imports NumPy/pandas for click geolocation.
* **`DisallowedHost` / 400 Bad Request** – add the hostname to `ALLOWED_HOSTS` env var and restart
  (`touch tmp/restart.txt`).
* **`relation "polls_webrecords" does not exist` / missing column** – run `python manage.py migrate`.
* **500 after updating code** – restart Passenger: `touch /home/uby/website4/tmp/restart.txt`.
  Check `/home/uby/website4/stderr.log` (created by Passenger) and your cron logs in `~/logs`.
* **Static files 404** – run `collectstatic --noinput` and make sure
  `/home/uby/public_html/static` and `/home/uby/public_html/assets` are readable (755/644).
* **CSRF verification failed behind the domain** – use `https://` and the exact host; the app
  trusts Apache's `X-Forwarded-Proto` header.
* **Password reset / email errors** – verify `EMAIL_NOTIFY`, `EMAIL_PASSWORD` (or
  `EMAIL_HOST_USER`/`EMAIL_HOST_PASSWORD`) and that `mail.u9.by:465` SSL is reachable from the
  server.
* **`pip install psycopg2-binary` fails** – choose Python 3.9–3.12; on very old cPanel Python
  versions install `psycopg2-binary` matching the Python version or use the system `postgresql-devel`.

## 7. Local development / checks

```bash
python3.9 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
DEBUG=1 DB_ENGINE=sqlite3 DB_NAME=db.sqlite3 python manage.py migrate
DEBUG=1 DB_ENGINE=sqlite3 DB_NAME=db.sqlite3 python manage.py runserver 0.0.0.0:8000
```

`runserver` is for local development only — never keep it running on cPanel.
