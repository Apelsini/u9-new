"""HTTP API for the u9 Torrent Sync Android app.

The app authenticates every request with HTTP Basic credentials (the customer's u9.by
login) instead of a session, so it never needs cookies or CSRF tokens. All endpoints
are GET, as the app polls once a minute.
"""

import base64
import binascii
import logging
from functools import wraps
from urllib.parse import urlencode

from django.contrib.auth import authenticate
from django.core.cache import cache
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import services
from .media import download_response, media_details
from .models import TorrentDevice, TorrentJob
from .torrent_services import (
    delete_torrent_job,
    display_name,
    job_files,
    release_stale_transfers,
    resolve_job_file,
)
from .translit import ascii_filename

logger = logging.getLogger(__name__)

POLL_SECONDS = 60
FAILED_LOGIN_LIMIT = 10
FAILED_LOGIN_WINDOW_SECONDS = 15 * 60
DELIVERABLE = (TorrentJob.READY, TorrentJob.TRANSFERRING)
_DJANGO_HANDLED_EXCEPTIONS = (Http404, PermissionDenied, SuspiciousOperation, BadRequest)


def _error(code, status):
    response = JsonResponse({'error': code}, status=status)
    if status == 401:
        response['WWW-Authenticate'] = 'Basic realm="u9.by torrent sync", charset="UTF-8"'
    return response


def _basic_credentials(request):
    header = request.META.get('HTTP_AUTHORIZATION', '')
    scheme, _, encoded = header.partition(' ')
    if scheme.lower() != 'basic' or not encoded:
        return None
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode('utf-8')
    except (binascii.Error, UnicodeDecodeError):
        return None
    username, sep, password = decoded.partition(':')
    if not sep or not username or len(username) > 150 or len(password) > 1024:
        return None
    return username, password


def _throttle_key(request):
    return f'torrent-device-failures:{services.client_ip(request) or "unknown"}'


def device_api(view):
    """Authenticate the device with HTTP Basic credentials; only customers may sync."""

    @wraps(view)
    @never_cache
    @require_http_methods(['GET', 'HEAD'])
    def wrapper(request, *args, **kwargs):
        key = _throttle_key(request)
        failures = cache.get(key, 0)
        if failures >= FAILED_LOGIN_LIMIT:
            return _error('too_many_attempts', 429)
        credentials = _basic_credentials(request)
        user = authenticate(request, username=credentials[0], password=credentials[1]) if credentials else None
        if user is None or not user.is_active:
            cache.set(key, failures + 1, FAILED_LOGIN_WINDOW_SECONDS)
            return _error('invalid_credentials', 401)
        if not user.is_staff:
            return _error('customers_only', 403)
        device, _ = TorrentDevice.objects.get_or_create(owner=user)
        device.last_seen_at = timezone.now()
        device.user_agent = request.META.get('HTTP_USER_AGENT', '')[:255]
        device.save(update_fields=['last_seen_at', 'user_agent'])
        request.device_user = user
        request.device = device
        try:
            return view(request, *args, **kwargs)
        except _DJANGO_HANDLED_EXCEPTIONS:
            raise
        except Exception as exc:
            logger.exception('Torrent device API failed: %s', request.path)
            return JsonResponse({
                'error': 'server_error',
                'detail': f'{type(exc).__name__}: {exc}'[:300],
            }, status=500)

    return wrapper


def _deliverable_job(request, pk):
    job = get_object_or_404(TorrentJob, pk=pk, owner=request.device_user)
    if job.status not in DELIVERABLE:
        raise Http404('Torrent is not ready')
    return job


@device_api
def device_ping(request):
    return JsonResponse({
        'ok': True,
        'username': request.device_user.get_username(),
        'poll_seconds': POLL_SECONDS,
    })


FILES_PAGE_SIZE = 100


def _file_entry(job, item):
    return {
        'name': display_name(item['name']),
        'path': item['path'],
        'size': item['size'],
        'url': f"{reverse('polls:torrent_device_file', args=[job.pk])}?{urlencode({'path': item['path']})}",
    }


@device_api
def device_jobs(request):
    """Finished torrents waiting for the device, oldest first.

    By default every file is listed (older app versions rely on that). With ``?files=0`` only
    the file count and total size are returned, and the device pages through ``files_url``.
    """
    release_stale_transfers()
    user = request.device_user
    with_files = request.GET.get('files', '1') != '0'
    jobs = []
    for job in TorrentJob.objects.filter(owner=user, status__in=DELIVERABLE).order_by('finished_at', 'pk'):
        items = job_files(job, limit=None)
        entry = {
            'id': job.pk,
            'name': job.name,
            'total_bytes': sum(item['size'] for item in items),
            'file_count': len(items),
            'files_url': reverse('polls:torrent_device_job_files', args=[job.pk]),
            'progress_url': reverse('polls:torrent_device_progress', args=[job.pk]),
            'done_url': reverse('polls:torrent_device_done', args=[job.pk]),
        }
        if with_files:
            entry['files'] = [_file_entry(job, item) for item in items]
        jobs.append(entry)
    pending = TorrentJob.objects.filter(
        owner=user, status__in=[TorrentJob.QUEUED, TorrentJob.PAUSED, TorrentJob.DOWNLOADING],
    ).count()
    return JsonResponse({'jobs': jobs, 'pending_on_server': pending, 'poll_seconds': POLL_SECONDS})


@device_api
def device_job_files(request, pk):
    """One page of a torrent's files, in a stable order, so the device can queue them a few at a time."""
    job = _deliverable_job(request, pk)
    try:
        offset = max(0, int(request.GET.get('offset', '0')))
        limit = min(FILES_PAGE_SIZE, max(1, int(request.GET.get('limit', str(FILES_PAGE_SIZE)))))
    except ValueError:
        return _error('invalid_page', 400)
    items = job_files(job, limit=None)
    page = items[offset:offset + limit]
    return JsonResponse({
        'total': len(items),
        'offset': offset,
        'files': [_file_entry(job, item) for item in page],
    })


@device_api
def device_file(request, pk):
    job = _deliverable_job(request, pk)
    try:
        path = resolve_job_file(job, request.GET.get('path', ''))
    except (OSError, ValueError) as exc:
        raise Http404('File not found') from exc
    media = media_details(path.name)
    response = download_response(
        request, path, ascii_filename(display_name(path.name)),
        content_type=media['content_type'] if media else 'application/octet-stream',
    )
    response['X-U9-Torrent-Sync'] = '1'
    return response


@device_api
def device_progress(request, pk):
    """The device reports how many bytes of this torrent it already holds."""
    job = _deliverable_job(request, pk)
    try:
        received = max(0, int(request.GET.get('bytes', '0')))
    except ValueError:
        return _error('invalid_bytes', 400)
    total = sum(item['size'] for item in job_files(job, limit=None)) or 1
    progress = min(100.0, received * 100.0 / total)
    TorrentJob.objects.filter(pk=job.pk, status__in=DELIVERABLE).update(
        status=TorrentJob.TRANSFERRING, transfer_progress=progress, updated_at=timezone.now(),
    )
    return JsonResponse({'ok': True, 'transfer_progress': progress})


@device_api
def device_done(request, pk):
    """Every file reached the device: drop the torrent, its data, and its Fileshare copies."""
    with transaction.atomic():
        # No select_related here: delivery_file is nullable, and PostgreSQL refuses FOR UPDATE on the
        # nullable side of the LEFT JOIN it produces (SQLite ignores FOR UPDATE, so tests never saw it).
        job = get_object_or_404(
            TorrentJob.objects.select_for_update(), pk=pk, owner=request.device_user,
        )
        if job.status not in DELIVERABLE:
            return _error('not_ready', 409)
        delivered = sum(item['size'] for item in job_files(job, limit=None))
        name = job.name
        delete_torrent_job(job, remove_fileshare=True)
        device = request.device
        device.delivered_count += 1
        device.delivered_bytes += delivered
        device.save(update_fields=['delivered_count', 'delivered_bytes'])
    return JsonResponse({'ok': True, 'deleted': pk, 'name': name})
