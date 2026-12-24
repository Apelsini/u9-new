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

* `iptocc.py` is now a **standard-library-only** IP-to-country module (RIR delegation files,
  bisect lookup). `pandas`, `numpy` and `iptocc` are no longer installed, so OpenBLAS never loads.
* `passenger_wsgi.py`, `manage.py` and all cron scripts (`notify.py`, `setlocation_records.py`,
  `wc*.py`) set `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`,
  `NUMEXPR_NUM_THREADS=1`, `VECLIB_MAXIMUM_THREADS=1` before Django starts, as a safety net.
* Do **not** `pip install pandas numpy iptocc` on the server. If another tool needs NumPy, export
  `OPENBLAS_NUM_THREADS=1` before running it.

## 1. Requirements

* cPanel with **Setup Python App** (Passenger / CloudLinux).
* **Python 3.9 – 3.12** (the project uses Django 4.2 LTS). Python 3.13 is not supported by Django 4.2.
* A PostgreSQL database and user (created in cPanel -> **PostgreSQL Databases**).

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

### 2.3 Create the Python application

cPanel -> **Setup Python App** -> **Create Application**:

| Field | Value |
| --- | --- |
| Python version | 3.10 (or 3.9 / 3.11 / 3.12) |
| Application root | `website4` (=> `/home/uby/website4`) |
| Application URL | `u9.by` (add `www.u9.by` too if needed) |
| Application startup file | `passenger_wsgi.py` |
| Application Entry point | `application` |

cPanel shows an activation command, e.g.

```bash
source /home/uby/virtualenv/website4/3.10/bin/activate && cd /home/uby/website4
```

Use that path in `.cpanel.yml` (`VIRTUALENV`) if your version number differs.

Optional environment variables can be added in the same screen (section 5). At minimum set
`DEBUG=0` (already the default) and a unique `DJANGO_SECRET_KEY`.

### 2.4 Install dependencies

```bash
source /home/uby/virtualenv/website4/3.10/bin/activate
cd /home/uby/website4
pip install --upgrade pip
pip install -r requirements.txt
```

`requirements.txt` contains only Django 4.2, `psycopg2-binary` and `requests`.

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

The new migrations (`authentication/0004...`, `polls/0007...`) are idempotent: they add only
missing columns/table, so they work both on a fresh database and on the existing u9.by database.

Warm the IP-location cache once (downloads ~45 MB of RIR files into `iptocc_cache/`, reusable for
7 days):

```bash
python -c "import iptocc; iptocc.load_rir_databases()"
```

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
with your values):

```cron
* * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.10/bin/python notify.py >> /home/uby/logs/notify.log 2>&1
*/2 * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.10/bin/python setlocation_records.py >> /home/uby/logs/setlocation.log 2>&1
*/15 * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.10/bin/python wc15m.py >> /home/uby/logs/wc.log 2>&1
0 * * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.10/bin/python wc60m.py >> /home/uby/logs/wc.log 2>&1
0 */2 * * * cd /home/uby/website4 && /home/uby/virtualenv/website4/3.10/bin/python wc2h.py >> /home/uby/logs/wc.log 2>&1
```

Add `wc4h.py`, `wc8h.py`, `wc24h.py`, `wc2d.py`, `wc4d.py`, `wc7d.py` with matching schedules
(`0 */4`, `0 */8`, `15 0`, `30 0`, `45 0`, `0 0` respectively) if those polling frequencies are
used. Create the log directory first: `mkdir -p /home/uby/logs`.

## 4. Updating the deployed site

With cPanel **Git Version Control** the tasks in `.cpanel.yml` copy the checkout to
`/home/uby/website4`, sync `assets` to `public_html/assets`, install requirements, run
`migrate` and `collectstatic`, and touch `tmp/restart.txt` to restart Passenger.

The rsync step uses `--delete`, so everything that lives only on the server is explicitly
excluded and survives each deploy: `secrets.json`, `iptocc_cache/`, `stderr.log`,
`db.sqlite3` and the runtime state files (`notify.txt`, `cronlog.txt`,
`locationsrobot.txt`, `tmp/`). Never commit real data from these files; they are in
`.gitignore`.

Manual update:

```bash
cd /home/uby/website4
git pull origin main
source /home/uby/virtualenv/website4/3.10/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
touch tmp/restart.txt
```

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
| `IPT_OCC_CACHE_DIR` | `iptocc_cache/` in project root | RIR cache folder |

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

* **OpenBLAS / pthread error** – you are running `manage.py runserver` or something imports
  NumPy/pandas. Use the Passenger URL instead of `runserver`. Management commands work with the
  thread limits already set in `manage.py`. Never install `iptocc` from PyPI (it pulls pandas).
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
