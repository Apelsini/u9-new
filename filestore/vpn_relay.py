"""Relays the XHTTP tunnel path from Django to the local Xray worker.

Shared LiteSpeed hosting ignores `RewriteRule ... [P]`, so requests to VPN_PATH reach the app.
Uploads are short POSTs; downloads are long GET streams, each holding one app process, so the
number of concurrent streams is capped with lock files shared by all app processes.
"""
import fcntl
import http.client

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


def _acquire_stream_slot():
    for index in range(settings.VPN_RELAY_MAX_STREAMS):
        handle = open(vpn_services.runtime_dir() / f'relay-{index}.lock', 'w')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            handle.close()
    return None


def _copy_headers(upstream, response):
    for name, value in upstream.getheaders():
        if name.lower() not in HOP_BY_HOP:
            response[name] = value
    response['Cache-Control'] = 'no-store'
    response['X-Accel-Buffering'] = 'no'


@csrf_exempt
def vpn_tunnel(request, rest=''):
    if not vpn_services.worker_alive():
        return HttpResponse('VPN server is not running.', status=503, content_type='text/plain')

    streaming = request.method == 'GET'
    slot = _acquire_stream_slot() if streaming else None
    if streaming and slot is None:
        return HttpResponse('All VPN streams are busy.', status=503, content_type='text/plain')

    target = request.get_full_path()
    body = request.body if request.method not in ('GET', 'HEAD') else None
    connection = http.client.HTTPConnection(
        '127.0.0.1', settings.VPN_LOCAL_PORT,
        timeout=settings.VPN_RELAY_IDLE_SECONDS if streaming else 30,
    )
    try:
        connection.request(request.method, target, body=body, headers=_request_headers(request))
        upstream = connection.getresponse()
    except (OSError, http.client.HTTPException):
        connection.close()
        if slot:
            slot.close()
        return HttpResponse('VPN server is not reachable.', status=502, content_type='text/plain')

    if not streaming or upstream.status != 200:
        payload = upstream.read()
        connection.close()
        if slot:
            slot.close()
        response = HttpResponse(payload, status=upstream.status)
        _copy_headers(upstream, response)
        return response

    def relay():
        try:
            while True:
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
