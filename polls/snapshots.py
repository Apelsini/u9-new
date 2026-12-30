"""Local Chromium site snapshots with outbound requests pinned to public IPs.

The temporary browser uses a private forward proxy for both page loads and
subresources. DNS is resolved by the proxy and all private, reserved, and
non-public addresses are rejected before any socket is opened.
"""
import http.client
import ipaddress
import os
import select
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings

MAX_PROXY_BODY = 8 * 1024 * 1024
SNAPSHOT_TIMEOUT = 14
SNAPSHOT_WIDTH = 1024
SNAPSHOT_HEIGHT = 768


def _resolve_public_ip(host, port):
    if port not in (80, 443):
        raise ValueError('Only standard web ports are allowed')
    try:
        literal = ipaddress.ip_address(host)
        addresses = [literal]
    except ValueError:
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError('Host could not be resolved') from exc
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError('Private and non-public network addresses are not allowed')
    return str(addresses[0])


class _PublicSnapshotProxy(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), _SnapshotProxyHandler)


class _SnapshotProxyHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, format_string, *args):
        return

    def _deny(self, message='Blocked by snapshot network policy'):
        body = message.encode('utf-8')
        self.send_response(403)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_CONNECT(self):
        target = self.path.rsplit(':', 1)
        if len(target) != 2:
            return self._deny()
        host = target[0].strip('[]')
        try:
            port = int(target[1])
            address = _resolve_public_ip(host, port)
            upstream = socket.create_connection((address, port), timeout=4)
        except (OSError, ValueError):
            return self._deny()

        self.send_response(200, 'Connection Established')
        self.end_headers()
        self.wfile.flush()
        try:
            self.connection.setblocking(False)
            upstream.setblocking(False)
            sockets = (self.connection, upstream)
            while True:
                readable, _, exceptional = select.select(sockets, (), sockets, 8)
                if exceptional or not readable:
                    return
                for source in readable:
                    destination = upstream if source is self.connection else self.connection
                    try:
                        data = source.recv(65536)
                        if not data:
                            return
                        destination.sendall(data)
                    except (BlockingIOError, BrokenPipeError, ConnectionResetError, OSError):
                        return
        finally:
            upstream.close()

    def do_GET(self):
        try:
            target = urlsplit(self.path)
            if target.scheme != 'http' or not target.hostname or target.username or target.password:
                return self._deny()
            port = target.port or 80
            address = _resolve_public_ip(target.hostname, port)
            path = urlunsplit(('', '', target.path or '/', target.query, ''))
            headers = {
                key: value for key, value in self.headers.items()
                if key.lower() not in {'connection', 'proxy-connection', 'proxy-authorization', 'host'}
            }
            headers['Host'] = target.netloc
            headers['Connection'] = 'close'
            upstream = http.client.HTTPConnection(address, port, timeout=5)
            upstream.request('GET', path, headers=headers)
            result = upstream.getresponse()
            declared_length = result.getheader('Content-Length')
            if declared_length and int(declared_length) > MAX_PROXY_BODY:
                result.close()
                upstream.close()
                return self._deny('Snapshot resource is too large')

            self.send_response(result.status, result.reason)
            for key, value in result.getheaders():
                if key.lower() not in {'connection', 'transfer-encoding', 'content-length'}:
                    self.send_header(key, value)
            self.send_header('Connection', 'close')
            self.end_headers()
            sent = 0
            while sent < MAX_PROXY_BODY:
                chunk = result.read(min(65536, MAX_PROXY_BODY - sent))
                if not chunk:
                    break
                self.wfile.write(chunk)
                sent += len(chunk)
        except (OSError, ValueError, http.client.HTTPException):
            if not self.wfile.closed:
                self.close_connection = True
        finally:
            try:
                upstream.close()
            except (UnboundLocalError, OSError):
                pass
            self.close_connection = True

    def do_HEAD(self):
        self._deny()

    def do_POST(self):
        self._deny()

    def do_PUT(self):
        self._deny()

    def do_DELETE(self):
        self._deny()



def _browser_binary():
    configured = os.environ.get('SNAPSHOT_CHROME_BINARY')
    candidates = [configured] if configured else []
    candidates.extend([
        '/usr/bin/google-chrome-stable', '/usr/bin/google-chrome',
        '/usr/bin/chromium', '/usr/bin/chromium-browser',
    ])
    for candidate in candidates:
        if candidate and (Path(candidate).is_file() or shutil.which(candidate)):
            return candidate
    return None


def _valid_target(url):
    try:
        parsed = urlsplit((url or '').strip())
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return None
        if parsed.username or parsed.password or parsed.port not in (None, 80, 443):
            return None
        _resolve_public_ip(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80))
    except (ValueError, OSError):
        return None
    return parsed.geturl()


def generate_snapshot(url, short_code):
    """Render an isolated 1024×768 PNG; return its media-relative path or None."""
    target = _valid_target(url)
    browser = _browser_binary()
    if not target or not browser:
        return None

    try:
        media_root = Path(settings.MEDIA_ROOT).resolve()
        destination_dir = media_root / 'link-snapshots'
        destination_dir.mkdir(parents=True, exist_ok=True)
        relative_name = f'link-snapshots/{uuid.uuid4().hex}.png'
        destination = destination_dir / Path(relative_name).name
    except OSError:
        return None

    proxy = _PublicSnapshotProxy()
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix='u9-snapshot-') as profile_dir:
            command = [
                browser,
                '--headless',
                '--no-sandbox',
                '--disable-gpu',
                '--disable-javascript',
                '--disable-extensions',
                '--disable-background-networking',
                '--disable-sync',
                '--hide-scrollbars',
                '--disable-dev-shm-usage',
                f'--user-data-dir={profile_dir}',
                f'--proxy-server=http://127.0.0.1:{proxy.server_address[1]}',
                '--proxy-bypass-list=<-loopback>',
                '--disable-quic',
                f'--window-size={SNAPSHOT_WIDTH},{SNAPSHOT_HEIGHT}',
                '--virtual-time-budget=5000',
                f'--screenshot={destination}',
                target,
            ]
            subprocess.run(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=SNAPSHOT_TIMEOUT,
            )
        if not destination.is_file() or destination.stat().st_size < 8:
            destination.unlink(missing_ok=True)
            return None
        with destination.open('rb') as image:
            if image.read(8) != b'\x89PNG\r\n\x1a\n':
                destination.unlink(missing_ok=True)
                return None
        return relative_name
    except (OSError, subprocess.SubprocessError):
        destination.unlink(missing_ok=True)
        return None
    finally:
        proxy.shutdown()
        proxy.server_close()


def snapshot_file(relative_name):
    """Resolve only generated snapshot paths beneath MEDIA_ROOT."""
    if not relative_name or not relative_name.startswith('link-snapshots/'):
        return None
    root = Path(settings.MEDIA_ROOT).resolve()
    path = (root / relative_name).resolve()
    if root not in path.parents:
        return None
    return path if path.is_file() else None


def delete_snapshot(relative_name):
    path = snapshot_file(relative_name)
    if path:
        path.unlink(missing_ok=True)
