"""Browser playback routes for public file-share links and private torrent files."""
import zipfile
from pathlib import Path
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import services
from .media import media_details, media_response
from .models import ShareLink, StoredFile, TorrentJob


def _media_page(request, filename, size, media, stream_url, back_url):
    response = render(request, 'filestore/media_player.html', {
        'media_name': filename,
        'media_size': size,
        'content_type': media['content_type'],
        'media_kind': media['kind'],
        'stream_url': stream_url,
        'back_url': back_url,
    })
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Frame-Options'] = 'SAMEORIGIN'
    response['Content-Security-Policy'] = "default-src 'self'; media-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; base-uri 'none'; frame-ancestors 'self'"
    response['Referrer-Policy'] = 'no-referrer'
    return response


def _share_media(link):
    stored = link.stored_file
    media = media_details(stored.original_name)
    if media is None or stored.namespace != StoredFile.NAMESPACE_FILESHARE:
        raise Http404('Media file not found')
    try:
        path = services.stored_file_path(stored)
    except ValueError as exc:
        raise Http404('Media file not found') from exc
    if not path.is_file():
        raise Http404('Media file not found')
    return stored, path, media


@require_http_methods(['GET', 'HEAD'])
def fileshare_play(request, token):
    link = get_object_or_404(ShareLink.objects.select_related('stored_file'), token=token)
    stored, path, media = _share_media(link)
    if stored.is_expired():
        services.delete_stored_file(stored)
        raise Http404('Media file expired')
    stream_url = reverse('polls:fileshare_media_stream', args=[token])
    return _media_page(request, stored.original_name, path.stat().st_size, media, stream_url, reverse('polls:fileshare'))


@require_http_methods(['GET', 'HEAD'])
def fileshare_media_stream(request, token):
    link = get_object_or_404(ShareLink.objects.select_related('stored_file'), token=token)
    stored, path, media = _share_media(link)
    if stored.is_expired():
        services.delete_stored_file(stored)
        raise Http404('Media file expired')
    return media_response(request, lambda: path.open('rb'), path.stat().st_size, media['content_type'], stored.original_name)


def _owned_torrent_job(request, pk):
    if not request.user.is_authenticated or not request.user.is_staff:
        raise Http404('Media file not found')
    job = get_object_or_404(TorrentJob.objects.select_related('delivery_file'), pk=pk, owner=request.user)
    if job.status != TorrentJob.READY or not job.delivery_file_id:
        raise Http404('Media file not found')
    stored = job.delivery_file
    if stored.is_expired():
        from .torrent_services import delete_torrent_job
        delete_torrent_job(job)
        raise Http404('Media file expired')
    try:
        archive_path = services.stored_file_path(stored)
    except ValueError as exc:
        raise Http404('Media file not found') from exc
    if not archive_path.is_file():
        raise Http404('Media file not found')
    return job, archive_path


def torrent_media_files(job):
    """Return a bounded list of audio/video members in the private delivery archive."""
    if job.status != TorrentJob.READY or not job.delivery_file_id:
        return []
    try:
        archive_path = services.stored_file_path(job.delivery_file)
        with zipfile.ZipFile(archive_path) as archive:
            media_files = []
            for info in archive.infolist():
                media = media_details(info.filename)
                if info.is_dir() or not media or info.flag_bits & 1:
                    continue
                query = urlencode({'member': info.filename})
                media_files.append({
                    'name': info.filename,
                    'url': f"{reverse('polls:torrent_media_play', args=[job.pk])}?{query}",
                })
                if len(media_files) >= 100:
                    break
            return media_files
    except (OSError, ValueError, zipfile.BadZipFile):
        return []


def _torrent_member(request, pk):
    job, archive_path = _owned_torrent_job(request, pk)
    member_name = request.GET.get('member', '')
    if not member_name or len(member_name) > 1024:
        raise Http404('Media file not found')
    try:
        with zipfile.ZipFile(archive_path) as archive:
            info = archive.getinfo(member_name)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise Http404('Media file not found') from exc
    media = media_details(info.filename)
    if media is None or info.is_dir() or info.flag_bits & 1:
        raise Http404('Media file not found')
    return job, archive_path, info, media


def _zip_member_opener(archive_path, member_name):
    def opener():
        archive = zipfile.ZipFile(archive_path)
        try:
            return _ZipMemberHandle(archive, archive.open(member_name, 'r'))
        except Exception:
            archive.close()
            raise
    return opener


class _ZipMemberHandle:
    def __init__(self, archive, member):
        self.archive = archive
        self.member = member

    def seek(self, position):
        return self.member.seek(position)

    def read(self, size):
        return self.member.read(size)

    def close(self):
        try:
            self.member.close()
        finally:
            self.archive.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()


@login_required(login_url=reverse_lazy('auth:login'))
@require_http_methods(['GET', 'HEAD'])
def torrent_media_play(request, pk):
    job, archive_path, info, media = _torrent_member(request, pk)
    stream_url = f"{reverse('polls:torrent_media_stream', args=[job.pk])}?{urlencode({'member': info.filename})}"
    return _media_page(request, info.filename, info.file_size, media, stream_url, reverse('polls:torrent'))


@login_required(login_url=reverse_lazy('auth:login'))
@require_http_methods(['GET', 'HEAD'])
def torrent_media_stream(request, pk):
    job, archive_path, info, media = _torrent_member(request, pk)
    opener = _zip_member_opener(archive_path, info.filename)
    return media_response(request, opener, info.file_size, media['content_type'], Path(info.filename).name)
