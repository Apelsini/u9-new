"""Keeps one Xray process running with exactly the keys of current customers.

Every few seconds it reads the active keys from the database. When the set changes (a user
gains or loses Customer status, or replaces their key) the config is rewritten, tested with
``xray run -test`` and Xray is restarted. It runs as the hosting user and listens on localhost;
Apache forwards the public tunnel path to it, so no root access or open port is needed.
"""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time

from django.conf import settings
from django.db import close_old_connections

from . import vpn_services

MAX_LOG_BYTES = 5 * 1024 * 1024


class VpnWorker:
    def __init__(self, poll_seconds=None, stream=None):
        self.poll_seconds = poll_seconds or settings.VPN_POLL_SECONDS
        self.stream = stream or sys.stdout
        self.process = None
        self.digest = None
        self.active = 0
        self.started_at = None
        self.last_error = ''
        self.stopping = False

    def log(self, message):
        self.stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + message + '\n')
        self.stream.flush()

    def _lock(self):
        handle = open(vpn_services.runtime_dir() / 'worker.lock', 'w')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        return handle

    def _write_status(self):
        vpn_services.heartbeat_path().parent.mkdir(parents=True, exist_ok=True)
        vpn_services.heartbeat_path().touch()
        status = {
            'running': self.process is not None and self.process.poll() is None,
            'pid': self.process.pid if self.process else None,
            'active_keys': self.active,
            'started_at': self.started_at,
            'error': self.last_error,
            'updated_at': time.time(),
        }
        tmp = vpn_services.status_path().with_suffix('.tmp')
        tmp.write_text(json.dumps(status))
        os.replace(tmp, vpn_services.status_path())

    def _stop_xray(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None

    def _start_xray(self, config):
        binary = vpn_services.xray_path()
        if not binary.exists():
            self.last_error = 'Xray is not installed. Run: manage.py download_vpn_engine'
            self.log(self.last_error)
            return False
        candidate = vpn_services.runtime_dir() / 'server.next.json'
        candidate.write_text(json.dumps(config, indent=1))
        test = subprocess.run(
            [str(binary), 'run', '-test', '-c', str(candidate)],
            capture_output=True, text=True, timeout=30,
        )
        if test.returncode != 0:
            self.last_error = 'Config test failed: ' + (test.stdout + test.stderr).strip()[-400:]
            self.log(self.last_error)
            return False
        os.replace(candidate, vpn_services.config_path())
        self._stop_xray()
        log_path = vpn_services.runtime_dir() / 'xray.log'
        if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
            log_path.unlink()
        log_file = open(log_path, 'a')
        env = dict(os.environ, XRAY_LOCATION_ASSET=str(vpn_services.engine_dir()))
        self.process = subprocess.Popen(
            [str(binary), 'run', '-c', str(vpn_services.config_path())],
            stdout=log_file, stderr=subprocess.STDOUT, env=env, start_new_session=True,
        )
        log_file.close()
        self.started_at = time.time()
        self.last_error = ''
        self.log(f'Xray started (pid {self.process.pid}) with {self.active} active key(s)')
        return True

    def tick(self):
        close_old_connections()
        keys = list(vpn_services.active_accounts().values_list('slot', 'key'))
        digest = vpn_services.keys_digest(keys)
        crashed = self.process is not None and self.process.poll() is not None
        if crashed:
            self.log(f'Xray exited with code {self.process.returncode}; restarting')
        if digest != self.digest or crashed or self.process is None:
            self.active = len(keys)
            if self._start_xray(vpn_services.server_config(keys)):
                self.digest = digest
        self._write_status()

    def _handle_signal(self, *_):
        self.stopping = True

    def run(self, once=False):
        lock = self._lock()
        if lock is None:
            self.log('Another VPN worker is already running.')
            return 1
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        self.log(f'VPN worker started; tunnel 127.0.0.1:{settings.VPN_LOCAL_PORT}{settings.VPN_PATH}')
        try:
            while not self.stopping:
                try:
                    self.tick()
                except Exception as error:  # keep the tunnel up through database hiccups
                    self.last_error = f'{type(error).__name__}: {error}'
                    self.log(self.last_error)
                if once:
                    break
                for _ in range(self.poll_seconds):
                    if self.stopping:
                        break
                    time.sleep(1)
        finally:
            if not once:
                self._stop_xray()
            lock.close()
        return 0
