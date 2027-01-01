"""Relays the XHTTP tunnel path from Django to the local Xray worker.

Shared LiteSpeed hosting ignores `RewriteRule ... [P]`, so requests to VPN_PATH reach the app.
Every relayed request holds one app process, and the host allows only a handful
(LSAPI_CHILDREN), so download streams and uploads each get a small pool of lock-file slots
shared by all app processes. Requests beyond the pool get 503 instead of starving the site.
"""
import fcntl
import http.client
import time

from django.conf import settings
from django.http import HttpResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt

from . import vpn_services

HOP_BY_HOP = {
    'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailer',
    'trailers', 'transfer-encoding', 'upgrade', 'content-length', 'host', 'cookie',
}
CHUNK = 64 * 1024


def _request_headers(request):
    headers = {}
    for key, value in request.META.items():
        if key.startswith('HTTP_'):
            name = key[5:].replace('_', '-').title()
            if name.lower() not in HOP_BY_HOP:
                headers[name] = value
    if request.META.get('CONTENT_TYPE'):
        headers['Content-Type'] = request.META['CONTENT_TYPE']
    headers['Host'] = settings.VPN_PUBLIC_HOST
    return headers


def _try_slot(kind, count):
    for index in range(count):
        handle = open(vpn_services.runtime_dir() / f'relay-{kind}-{index}.lock', 'w')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            handle.close()
    return None


def _acquire_slot(kind, count, wait_seconds=0.0):
    """Returns a held lock file, or None when every slot of this kind stays busy.

    The slots are the only thing keeping VPN traffic from occupying every app process,
    so callers must reject the request rather than proceed without one.
    """
    if count <= 0:
        return None
    deadline = time.monotonic() + wait_seconds
    while True:
        handle = _try_slot(kind, count)
        if handle is not None or time.monotonic() >= deadline:
            return handle
        time.sleep(0.05)


def _busy():
    response = HttpResponse('VPN relay is busy.', status=503, content_type='text/plain')
    response['Retry-After'] = '1'
    return response


def _copy_headers(upstream, response):
    for name, value in upstream.getheaders():
        if name.lower() not in HOP_BY_HOP:
            response[name] = value
    response['Cache-Control'] = 'no-store'
    response['X-Accel-Buffering'] = 'no'


@csrf_exempt
def vpn_tunnel(request, rest=''):
    if not settings.VPN_RELAY_ENABLED:
        return HttpResponse('VPN relay is disabled.', status=503, content_type='text/plain')
    if not vpn_services.worker_alive():
        return HttpResponse('VPN server is not running.', status=503, content_type='text/plain')

    streaming = request.method == 'GET'
    if streaming:
        slot = _acquire_slot('stream', settings.VPN_RELAY_MAX_STREAMS)
    else:
        slot = _acquire_slot('upload', settings.VPN_RELAY_MAX_UPLOADS, wait_seconds=2.0)
    if slot is None:
        return _busy()

    target = request.get_full_path()
    body = request.body if request.method not in ('GET', 'HEAD') else None
    connection = http.client.HTTPConnection(
        '127.0.0.1', settings.VPN_LOCAL_PORT,
        timeout=settings.VPN_RELAY_IDLE_SECONDS if streaming else 10,
    )
    try:
        connection.request(request.method, target, body=body, headers=_request_headers(request))
        upstream = connection.getresponse()
    except (OSError, http.client.HTTPException):
        connection.close()
        slot.close()
        return HttpResponse('VPN server is not reachable.', status=502, content_type='text/plain')

    if not streaming or upstream.status != 200:
        try:
            payload = upstream.read()
        except (OSError, http.client.HTTPException):
            payload = b''
        finally:
            connection.close()
            slot.close()
        response = HttpResponse(payload, status=upstream.status)
        _copy_headers(upstream, response)
        return response

    stop_at = time.monotonic() + settings.VPN_RELAY_MAX_SECONDS

    def relay():
        try:
            while time.monotonic() < stop_at:
                chunk = upstream.read1(CHUNK)
                if not chunk:
                    break
                yield chunk
        except (OSError, http.client.HTTPException):
            return
        finally:
            connection.close()
            slot.close()

    response = StreamingHttpResponse(relay(), status=upstream.status)
    _copy_headers(upstream, response)
    return response
