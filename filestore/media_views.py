"""Per-file downloads and browser playback for file-share links and private torrent files."""
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import services
from .media import download_response, media_details, media_response
from .models import ShareLink, StoredFile, TorrentJob
from .transcode import conversion_response, ffmpeg_path, parse_start, probe_duration
from .translit import ascii_filename


def _media_page(request, *, filename, size, media, stream_url, convert_url, download_url, back_url):
    use_conversion = not media['native'] and bool(convert_url)
    duration = probe_duration(stream_url['path']) if use_conversion else None
    response = render(request, 'filestore/media_player.html', {
        'media_name': filename,
        'media_size': size,
        'content_type': media['content_type'],
        'media_kind': media['kind'],
        'stream_url': stream_url['url'],
        'convert_url': convert_url or '',
        'playback_mode': 'convert' if use_conversion else 'native',
        'duration': f'{duration:.3f}' if duration else '',
        'unsupported': not media['native'] and not convert_url,
        'download_url': download_url,
        'back_url': back_url,
    })
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Frame-Options'] = 'SAMEORIGIN'
    response['Content-Security-Policy'] = "default-src 'self'; media-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; base-uri 'none'; frame-ancestors 'self'"
    response['Referrer-Policy'] = 'no-referrer'
    return response


def _attachment(path, filename):
    response = FileResponse(path.open('rb'), as_attachment=True, filename=filename, content_type='application/octet-stream')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response


# File-share links -----------------------------------------------------------

def _share_media(token):
    link = get_object_or_404(ShareLink.objects.select_related('stored_file'), token=token)
    stored = link.stored_file
    media = media_details(stored.original_name)
    if media is None or stored.namespace != StoredFile.NAMESPACE_FILESHARE:
        raise Http404('Media file not found')
    if stored.is_expired():
        services.delete_stored_file(stored)
        raise Http404('Media file expired')
    try:
        path = services.stored_file_path(stored)
    except ValueError as exc:
        raise Http404('Media file not found') from exc
    if not path.is_file():
        raise Http404('Media file not found')
    return stored, path, media


def _is_owner(request, stored):
    return bool(request.user.is_authenticated and request.user.is_staff and stored.owner_id == request.user.pk)


@require_http_methods(['GET', 'HEAD'])
def fileshare_play(request, token):
    stored, path, media = _share_media(token)
    # Conversion costs server CPU, so only the owner of the file may start it.
    can_convert = _is_owner(request, stored) and ffmpeg_path() is not None
    return _media_page(
        request,
        filename=stored.original_name,
        size=path.stat().st_size,
        media=media,
        stream_url={'url': reverse('polls:fileshare_media_stream', args=[token]), 'path': path},
        convert_url=reverse('polls:fileshare_media_convert', args=[token]) if can_convert else None,
        download_url=reverse('polls:fileshare_download', args=[token]),
        back_url=reverse('polls:fileshare'),
    )


@require_http_methods(['GET', 'HEAD'])
def fileshare_media_stream(request, token):
    stored, path, media = _share_media(token)
    return media_response(request, lambda: path.open('rb'), path.stat().st_size, media['content_type'], stored.original_name)


@require_http_methods(['GET', 'HEAD'])
def fileshare_media_convert(request, token):
    stored, path, media = _share_media(token)
    if not _is_owner(request, stored):
        raise Http404('Media file not found')
    return conversion_response(request, path, media['kind'], parse_start(request))


# Private torrent files -----------------------------------------------------

def _file_query(relative):
    return urlencode({'path': relative})


def torrent_file_entries(job):
    """One entry per downloaded file with its download link and, for media, a player link."""
    from .torrent_services import job_files

    entries = []
    for item in job_files(job):
        query = _file_query(item['path'])
        media = media_details(item['name'])
        entries.append({
            'name': item['name'],
            'path': item['path'],
            'size': item['size'],
            'media_kind': media['kind'] if media else None,
            'download_url': f"{reverse('polls:torrent_file', args=[job.pk])}?{query}",
            'play_url': f"{reverse('polls:torrent_media_play', args=[job.pk])}?{query}" if media else None,
        })
    return entries


def _owned_torrent_file(request, pk):
    from .torrent_services import delete_torrent_job, resolve_job_file

    if not request.user.is_authenticated or not request.user.is_staff:
        raise Http404('File not found')
    job = get_object_or_404(TorrentJob.objects.select_related('delivery_file', 'source_file'), pk=pk, owner=request.user)
    if job.status not in (TorrentJob.READY, TorrentJob.TRANSFERRING):
        raise Http404('File not found')
    if job.status == TorrentJob.READY and job.expires_at and job.expires_at <= timezone.now():
        delete_torrent_job(job)
        raise Http404('File expired')
    relative = request.GET.get('path', '')
    try:
        path = resolve_job_file(job, relative)
    except (OSError, ValueError) as exc:
        # Links opened before the files were renamed still carry the original Cyrillic path.
        renamed = '/'.join(ascii_filename(part) for part in relative.split('/') if part)
        try:
            path = resolve_job_file(job, renamed)
        except (OSError, ValueError):
            raise Http404('File not found') from exc
        relative = renamed
    return job, path, relative


@login_required(login_url=reverse_lazy('auth:login'))
@require_http_methods(['GET', 'HEAD'])
def torrent_file_download(request, pk):
    from .torrent_services import display_name

    job, path, relative = _owned_torrent_file(request, pk)
    return download_response(request, path, ascii_filename(display_name(path.name)))


def _owned_torrent_media(request, pk):
    job, path, relative = _owned_torrent_file(request, pk)
    media = media_details(path.name)
    if media is None:
        raise Http404('Media file not found')
    return job, path, relative, media


@login_required(login_url=reverse_lazy('auth:login'))
@require_http_methods(['GET', 'HEAD'])
def torrent_media_play(request, pk):
    from .torrent_services import display_name

    job, path, relative, media = _owned_torrent_media(request, pk)
    query = _file_query(relative)
    return _media_page(
        request,
        filename=display_name(path.name),
        size=path.stat().st_size,
        media=media,
        stream_url={'url': f"{reverse('polls:torrent_media_stream', args=[job.pk])}?{query}", 'path': path},
        convert_url=f"{reverse('polls:torrent_media_convert', args=[job.pk])}?{query}" if ffmpeg_path() else None,
        download_url=f"{reverse('polls:torrent_file', args=[job.pk])}?{query}",
        back_url=f"{reverse('polls:torrent')}#torrent-job-{job.pk}",
    )


@login_required(login_url=reverse_lazy('auth:login'))
@require_http_methods(['GET', 'HEAD'])
def torrent_media_stream(request, pk):
    job, path, relative, media = _owned_torrent_media(request, pk)
    from .torrent_services import display_name

    return media_response(
        request, lambda: path.open('rb'), path.stat().st_size, media['content_type'], display_name(path.name),
    )


@login_required(login_url=reverse_lazy('auth:login'))
@require_http_methods(['GET', 'HEAD'])
def torrent_media_convert(request, pk):
    job, path, relative, media = _owned_torrent_media(request, pk)
    return conversion_response(request, path, media['kind'], parse_start(request))
