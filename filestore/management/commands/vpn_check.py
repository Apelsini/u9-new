import json
import socket
import subprocess
import time

import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from filestore import vpn_services


def _free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Command(BaseCommand):
    help = 'Diagnose the VPN: engine, worker, local tunnel, Apache proxy and (with --tunnel) a real connection.'

    def add_arguments(self, parser):
        parser.add_argument('--tunnel', action='store_true', help='Connect through the public URL with the first active key.')

    def line(self, ok, text):
        style = self.style.SUCCESS if ok else self.style.ERROR
        self.stdout.write(style(('OK    ' if ok else 'FAIL  ') + text))

    def handle(self, *args, **options):
        binary = vpn_services.xray_path()
        self.line(binary.exists(), f'Xray binary {binary}' + ('' if binary.exists() else ' - run download_vpn_engine'))

        stats = vpn_services.pool_stats()
        self.line(stats['pool'] > 0, f"Slots: pool {stats['pool']}, reserved {stats['reserved']}, active customers {stats['active']}"
                  + ('' if stats['pool'] else ' - run vpn_sync'))

        status = vpn_services.worker_status()
        alive = vpn_services.worker_alive()
        self.line(alive and status.get('running'), f'Worker alive={alive}, xray running={status.get("running")}, '
                  f'keys={status.get("active_keys")}' + (f', error: {status["error"]}' if status.get('error') else ''))

        path = settings.VPN_PATH + '/'
        try:
            local = requests.get(f'http://127.0.0.1:{settings.VPN_LOCAL_PORT}{path}', timeout=5)
            self.line(local.status_code == 400, f'Local tunnel answers on 127.0.0.1:{settings.VPN_LOCAL_PORT} (HTTP {local.status_code})')
        except requests.RequestException as error:
            self.line(False, f'Local tunnel is not listening: {error}')

        public_url = f'https://{settings.VPN_PUBLIC_HOST}:{settings.VPN_PUBLIC_PORT}{path}'
        try:
            public = requests.get(public_url, timeout=10)
            hints = {
                404: 'Apache does not forward the path: run vpn_install_htaccess',
                403: 'Apache refused to proxy: mod_proxy is probably disabled for .htaccess on this host',
                500: 'Apache could not proxy: check the error log / ask the host to enable mod_proxy_http',
                502: 'Apache forwards, but Xray is not running',
                503: 'Apache forwards, but Xray is not running',
            }
            ok = public.status_code == 400 and '<html' not in public.text.lower()
            self.line(ok, f'Public path {public_url} (HTTP {public.status_code})'
                      + ('' if ok else ' - ' + hints.get(public.status_code, 'unexpected answer')))
        except requests.RequestException as error:
            self.line(False, f'Public path {public_url} unreachable: {error}')

        if options['tunnel']:
            self._tunnel_test()

    def _tunnel_test(self):
        account = vpn_services.active_accounts().select_related('user').first()
        if account is None:
            self.line(False, 'Tunnel test skipped: no active customer key')
            return
        config = vpn_services.client_config(account)
        http_port = _free_port()
        config['inbounds'] = [{'listen': '127.0.0.1', 'port': http_port, 'protocol': 'http'}]
        config_file = vpn_services.runtime_dir() / 'check-client.json'
        config_file.write_text(json.dumps(config))
        process = subprocess.Popen([str(vpn_services.xray_path()), 'run', '-c', str(config_file)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(2)
            proxies = {'http': f'http://127.0.0.1:{http_port}', 'https': f'http://127.0.0.1:{http_port}'}
            direct_ip = requests.get('https://api.ipify.org', timeout=10).text.strip()
            tunnel_ip = requests.get('https://api.ipify.org', proxies=proxies, timeout=20).text.strip()
            self.line(bool(tunnel_ip), f'Tunnel works with slot {account.slot}: exit IP {tunnel_ip} (server IP {direct_ip})')
        except requests.RequestException as error:
            self.line(False, f'Tunnel test failed: {error}')
        finally:
            process.terminate()
            process.wait(timeout=5)
            config_file.unlink(missing_ok=True)
